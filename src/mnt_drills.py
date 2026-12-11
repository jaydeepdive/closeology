"""Every drill result released in the last N days, straight from MiningNewsTerminal.

This drives the email's "Act now" section. It does NOT depend on a release having
collar coordinates (most don't): every MNT drill release in the window is listed.
When Closeology can place the drilling and finds open, stakeable ground beside it
(an edge play from news.py / drill_edges.py), the open hectares + map are attached.

Jurisdiction, best available first:
  1. the matching edge play's region
  2. the drill bank's geolocated holes / province for the same release URL
  3. the province where the announcing company holds the most claims
  4. the bank's country label (Nevada, Mexico, ...) or "INTL"
Falls back to the drill bank (data/keep/drillbank.sqlite) if the MNT API is down.
"""
import os
import re
import json
import sqlite3
import datetime
import urllib.parse
import urllib.request

API = "https://miningnewsterminal.com/api/v1/drills"
_UA = {"User-Agent": "closeology-daily/1.0"}
DB = "data/keep/drillbank.sqlite"
REGISTRY = "data/keep/claim_registry.parquet"

PROV = {"British Columbia": "BC", "Ontario": "ON", "Quebec": "QC", "Québec": "QC", "Yukon": "YK",
        "Newfoundland & Labrador": "NL", "Newfoundland and Labrador": "NL", "Newfoundland": "NL",
        "Labrador": "NL", "Saskatchewan": "SK", "Manitoba": "MB", "Northwest Territories": "NT",
        "Nova Scotia": "NS", "New Brunswick": "NB", "Alberta": "AB", "Nunavut": "NU",
        "Prince Edward Island": "PE"}
CANADA = set(PROV.values())
SLUG2AB = {"bc": "BC", "on": "ON", "qc": "QC", "yk": "YK", "nl": "NL", "sk": "SK", "mb": "MB",
           "nt": "NT", "ns": "NS", "nb": "NB", "ab": "AB", "nu": "NU"}
AB2SLUG = {v: k for k, v in SLUG2AB.items()}
US = {"Nevada": "NV", "Alaska": "AK", "Idaho": "ID", "Arizona": "AZ", "Montana": "MT",
      "Utah": "UT", "Wyoming": "WY", "Colorado": "CO", "California": "CA", "Washington": "WA",
      "Oregon": "OR", "New Mexico": "NM", "South Dakota": "SD", "Minnesota": "MN"}


# place name -> jurisdiction label (Canadian provinces -> 2-letter, US states -> 2-letter,
# everything else -> country name). Longest phrases are tested first.
LOC = dict(PROV)
LOC.update(US)
LOC.update({k: k for k in [
    "Mexico", "Chile", "Peru", "Argentina", "Brazil", "Colombia", "Ecuador", "Bolivia", "Guyana",
    "Australia", "Finland", "Sweden", "Norway", "Serbia", "Ireland", "Spain", "Portugal", "Greenland",
    "Ghana", "Mali", "Burkina Faso", "Côte d'Ivoire", "Cote d'Ivoire", "Tanzania", "Namibia",
    "Zambia", "Botswana", "Saudi Arabia", "Kazakhstan", "Mongolia", "Philippines", "Indonesia",
    "Papua New Guinea", "New Zealand", "Guatemala", "Honduras", "Nicaragua", "Panama",
    "Dominican Republic", "Turkey", "Türkiye", "Bosnia", "Armenia", "Morocco", "Egypt",
    "Senegal", "Guinea", "Niger", "Nigeria", "Kenya", "Ethiopia", "Eritrea", "Sudan", "Liberia",
    "Sierra Leone", "Democratic Republic of the Congo", "DRC", "Congo", "South Africa", "Zimbabwe",
    "Madagascar", "Mozambique", "Malawi", "Uganda", "Rwanda", "Angola", "Cameroon", "Gabon",
    "Uzbekistan", "Kyrgyzstan", "Kyrgyz Republic", "Vietnam", "Laos", "Japan", "China", "Fiji",
    "Solomon Islands", "Uruguay", "Paraguay", "Venezuela", "El Salvador", "Costa Rica", "Jamaica",
    "Cuba", "Poland", "Germany", "France", "Italy", "Greece", "Bulgaria", "Romania", "Slovakia",
    "Czech Republic", "Austria", "Scotland", "Wales", "England", "Northern Ireland", "Cyprus", "Oman",
    "Kosovo", "North Macedonia", "Montenegro", "Albania", "Georgia", "Malaysia", "Thailand", "India",
    "Pakistan", "Afghanistan", "Iran", "Iraq", "Jordan", "Israel"]})
LOC.update({"Rouyn-Noranda": "QC", "Val-d'Or": "QC", "Val-d’Or": "QC", "Chibougamau": "QC",
            "Duparquet": "QC", "Matagami": "QC", "Nunavik": "QC", "Gaspé": "QC", "Témiscamingue": "QC",
            "Kirkland Lake": "ON", "Sudbury": "ON", "Thunder Bay": "ON", "Wawa": "ON", "Dryden": "ON",
            "Beardmore": "ON", "Geraldton": "ON", "Hemlo": "ON", "Ring of Fire": "ON", "Cobalt, Ontario": "ON",
            "Flin Flon": "MB", "Snow Lake": "MB", "Thompson Nickel Belt": "MB", "La Ronge": "SK",
            "Kivalliq": "NU", "Kitikmeot": "NU", "Baffin Island": "NU", "Dawson": "YK", "Whitehorse": "YK",
            "Mayo": "YK", "Klondike": "YK", "Smithers": "BC", "Stewart": "BC", "Kamloops": "BC",
            "Quesnel": "BC", "Toodoggone": "BC", "Baie Verte": "NL", "Gander": "NL", "Bathurst": "NB",
            "Bathurst Mining Camp": "NB"})
LOC.update({"Sonora": "Mexico", "Durango": "Mexico", "Chihuahua": "Mexico", "Sinaloa": "Mexico",
            "Zacatecas": "Mexico", "Jalisco": "Mexico", "Guerrero": "Mexico", "Oaxaca": "Mexico",
            "Lapland": "Finland", "Western Australia": "Australia", "Queensland": "Australia",
            "New South Wales": "Australia", "Yellowknife": "NT", "Red Lake": "ON", "Timmins": "ON",
            "Abitibi": "QC", "James Bay": "QC", "Eeyou Istchee": "QC", "Golden Triangle": "BC",
            "Atlin": "BC", "Cariboo": "BC", "Labrador Trough": "QC", "Athabasca Basin": "SK"})
_LOC_RE = [(re.compile(r"\b" + re.escape(k) + r"\b"), v) for k, v in
           sorted(LOC.items(), key=lambda kv: -len(kv[0]))]


def _strip_boiler(text):
    """Drop the dateline (head-office city) and the About/QP/forward-looking tail so a
    Vancouver head office doesn't make a Chilean project look like BC."""
    t = re.sub(r"\s+", " ", text or "")
    m = re.search(r"--\)|/CNW/|\(Newsfile Corp\.[^)]*\)|/PRNewswire/|GLOBE NEWSWIRE\)|ACCESS Newswire|"
                  r"\(BUSINESS WIRE\)--", t[:600])
    if m:
        t = t[m.end():]
    cut = re.search(r"\b(About [A-Z][^.]{0,60}(Corp|Ltd|Inc|Limited|Resources|Metals|Gold|Mining)|"
                    r"Qualified Person|Forward[- ]Looking (Statements|Information)|Cautionary)", t)
    if cut and cut.start() > 400:
        t = t[:cut.start()]
    return t


def _where(headline, body):
    """Most-mentioned jurisdiction in the headline (x5) + body (boilerplate removed)."""
    score = {}
    for txt, w in ((headline or "", 5), (_strip_boiler(re.sub(r"<[^>]+>", " ", body or "")), 1)):
        work = txt
        for rx, lab in _LOC_RE:
            n = len(rx.findall(work))
            if n:
                score[lab] = score.get(lab, 0) + n * w
                work = rx.sub(" ", work)      # 'Western Australia' doesn't also count 'Australia'
    if not score:
        return ""
    best = sorted(score.items(), key=lambda kv: -kv[1])
    if len(best) > 1 and best[0][1] == best[1][1]:
        return ""                             # a tie is not an answer
    return best[0][0]


def _article(event_id, timeout=30):
    try:
        req = urllib.request.Request(f"https://miningnewsterminal.com/api/v1/news/article/{event_id}",
                                     headers={"User-Agent": "closeology-daily/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
        return ((d.get("article") or {}).get("body_html")) or ""
    except Exception:
        return ""


def _url_key(u):
    """Identity of a release URL. The QUERY STRING IS PART OF IT: QuoteMedia filings
    are all app.quotemedia.com/data/downloadFiling?...&ref=<id>, so dropping the query
    made every QuoteMedia release look like the same one (2026-12-10: one Nova Scotia
    play was attached to every result in the email)."""
    if not u:
        return ""
    p = urllib.parse.urlsplit(str(u).strip())
    q = urllib.parse.urlencode(sorted(urllib.parse.parse_qsl(p.query)))
    return (p.netloc.lower().replace("www.", "") + p.path.rstrip("/") + ("?" + q if q else ""))


def _fetch(since, timeout=90, tries=4):
    import time
    out, page, pages = [], 1, 1
    while page <= pages and page <= 20:
        q = f"{API}?limit=200&page={page}&include=intervals&since={since}"
        req = urllib.request.Request(q, headers=_UA)
        for a in range(tries):          # MNT is sometimes slow: retry before falling back
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    d = json.loads(r.read().decode("utf-8"))
                break
            except Exception:
                if a == tries - 1:
                    raise
                time.sleep(15 * (a + 1))
        if not d.get("ok"):
            raise RuntimeError("MNT api not ok")
        out += d.get("items", []) or []
        pages = int(d.get("pages") or 1)
        page += 1
    return out


def _bank_fallback(since, db=DB):
    """Same shape as the MNT feed, from the drill bank, if the API is unreachable."""
    if not os.path.exists(db):
        return []
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    rows = con.execute("""select id, company, project, published, url, title from releases
                          where published >= ? and n_intervals > 0 order by published desc""",
                       (since,)).fetchall()
    out = []
    for r in rows:
        # headline interval: best grade x length among PLAUSIBLE intervals only (a
        # parsed "228 m @ 20 g/t" is almost always two numbers glued together)
        iv = con.execute("""select hole_id, length_m, grade, unit, element from intervals
                            where release_id=? and grade is not null and length_m > 0
                              and length_m <= 150
                              and not (lower(coalesce(unit,'')) like 'g/t%' and grade > 500)
                              and not (coalesce(unit,'') like '%\%%' escape '\\' and grade > 60)
                              and (length_m * grade) <= 2500
                            order by (length_m * grade) desc limit 1""", (r["id"],)).fetchone()
        best = None
        if iv:
            best = {"hole_id": iv["hole_id"], "length_m": iv["length_m"], "grade": iv["grade"],
                    "unit": iv["unit"], "metal": iv["element"]}
        out.append({"company": r["company"], "project": r["project"], "date": r["published"],
                    "headline": r["title"], "source_url": r["url"], "release_url": r["url"],
                    "best": best})
    con.close()
    return out


def _bank_index(db=DB):
    """url-key -> (province/country label, lat, lon) from the drill bank."""
    idx = {}
    if not os.path.exists(db):
        return idx
    con = sqlite3.connect(db)
    cut = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    for rid, url, country, comp, pub in con.execute(
            "select id, url, country, company, published from releases where published >= ?", (cut,)):
        h = con.execute("""select avg(lat), avg(lon) from holes where release_id=?
                           and lat is not null and lon is not null""", (rid,)).fetchone()
        v = (country, h[0], h[1])
        idx[_url_key(url)] = v
        k = (_norm(comp), str(pub or "")[:10])
        if k[0] and (k not in idx or (h[0] is not None and idx[k][1] is None)):
            idx[k] = v
    con.close()
    return idx


_SUFFIX = {"corp", "corporation", "ltd", "limited", "inc", "incorporated", "ulc", "lp", "llc",
           "co", "company", "holdings", "the", "plc", "sa", "nl", "pty", "canada"}


def _norm(name):
    return " ".join(t for t in re.sub(r"[^a-z0-9 ]", " ", str(name or "").lower()).split()
                    if t not in _SUFFIX)


def _registry_place(entries, registry=REGISTRY):
    """For items with a Canadian jurisdiction but no coordinates: a map position from
    the claim registry — claims NAMED after the project (option-proof) first, else the
    median of the announcing company's own claims in that province. Returns
    {i: (juris_or_None, lat, lon)}; juris is filled only when it was unknown."""
    if not entries or not os.path.exists(registry):
        return {}
    import pandas as pd
    r = pd.read_parquet(registry, columns=["prov", "owner", "name", "lat", "lon"])
    r = r[r["lat"].notna() & r["lon"].notna()]
    own = r["owner"].fillna("").astype(str).str.replace(r"\(?\d+(\.\d+)?\s*%\)?", "", regex=True)
    r = r.assign(_own=own.map(lambda o: tuple(_norm(p) for p in re.split(r"[;/]", o))),
                 _name=r["name"].fillna("").astype(str).str.lower())
    out = {}
    for i, (comp, proj, juris) in entries.items():
        slug = AB2SLUG.get(juris) if juris else None
        sub = r[r["prov"] == slug] if slug else r
        c = _norm(comp)
        mine = sub[sub["_own"].map(lambda t: c in t)] if c else sub.iloc[0:0]
        pt = [t for t in _norm(proj).split() if len(t) >= 4 and t not in
              {"gold", "copper", "silver", "project", "property", "zone", "mine", "lake", "creek", "river"}]
        hit = mine.iloc[0:0]
        if pt:
            pool = mine if len(mine) else sub
            hit = pool[pool["_name"].map(lambda n: all(t in n for t in pt))]
            if not len(mine) and len(hit) > 400:     # too generic without the owner
                hit = hit.iloc[0:0]
        if not len(hit):
            if not juris:          # owner name alone can't say WHERE (Senegal project, BC claims)
                continue
            hit = mine
        if not len(hit):
            continue
        if not slug:
            slug = hit["prov"].value_counts().index[0]
            hit = hit[hit["prov"] == slug]
        out[i] = (None if juris else SLUG2AB.get(slug, slug.upper()),
                  float(hit["lat"].median()), float(hit["lon"].median()))
    return out


def _best_txt(b):
    if not b:
        return ""
    if b.get("summary") and not b.get("length_m"):
        return str(b["summary"])
    parts = []
    try:
        if b.get("length_m"):
            parts.append(f"{float(b['length_m']):g} m")
    except Exception:
        pass
    try:
        if b.get("grade") is not None:
            parts.append(f"@ {float(b['grade']):g} {b.get('unit') or ''} {b.get('metal') or ''}".strip())
    except Exception:
        pass
    s = " ".join(parts)
    if b.get("hole_id"):
        s = f"{s} ({b['hole_id']})" if s else str(b["hole_id"])
    return s


CACHE = "site/mnt_drills.json"


def collect(days=3, fetch=True, cache=CACHE):
    """Pull every drill result released in the last `days` days and work out WHERE
    each one is. Writes `cache` and returns the list. Run BEFORE the region builds so
    located Canadian items can be edge-tested for open ground (drillbank_news)."""
    today = datetime.date.today()
    since = (today - datetime.timedelta(days=days)).isoformat()
    src = "miningnewsterminal"
    items = []
    if fetch:
        try:
            items = _fetch(since)
        except Exception as e:
            print("[mnt_drills] MNT API unavailable, using drill bank:", str(e)[:120])
            items, src = _bank_fallback(since), "drillbank"
    else:
        items, src = _bank_fallback(since), "drillbank"
    items = [i for i in items if str(i.get("date") or "")[:10] >= since]
    bank = _bank_index()

    rows, seen = [], set()
    for it in items:
        comp = (it.get("company") or "").strip() or "Unknown company"
        proj = (it.get("project") or "").strip()
        date = str(it.get("date") or "")[:10]
        key = (_norm(comp), _norm(proj), date)
        if key in seen:
            continue
        seen.add(key)
        b = bank.get((_norm(comp), date))
        bu = bank.get(_url_key(it.get("source_url")))
        if bu is not None and (b is None or b[1] is None):
            b = bu
        # what the release itself says comes first: the bank's province label is often
        # the head office (Vancouver), and its collars can be mis-zoned.
        body = _article(it["event_id"]) if (fetch and it.get("event_id")) else ""
        if fetch and it.get("event_id"):
            import time; time.sleep(1.1)                 # stay well under MNT's 60 req/min
        said = _where(it.get("headline"), body)
        juris, lat, lon, how = said, None, None, ""
        if b and b[1] is not None:                       # our own geolocated collars
            cj = PROV.get(b[0] or "", "") or US.get(b[0] or "", "") or (b[0] or "")
            if not said or said == cj:
                juris, lat, lon, how = cj or said, float(b[1]), float(b[2]), "collars"
        rows.append({"company": comp, "project": proj, "date": date,
                     "headline": it.get("headline") or "", "best": _best_txt(it.get("best")),
                     "url": it.get("release_url") or it.get("source_url") or "",
                     "source_url": it.get("source_url") or "",
                     "juris": juris, "lat": lat, "lon": lon, "placed_by": how})

    # Canadian (or unknown) items without coordinates: place from the claim registry
    need = {i: (r["company"], r["project"], r["juris"]) for i, r in enumerate(rows)
            if r["lat"] is None and (r["juris"] in CANADA or not r["juris"])}
    for i, (jur, la, lo) in _registry_place(need).items():
        r = rows[i]
        r["lat"], r["lon"] = la, lo
        r["placed_by"] = "claims"
        if jur:
            r["juris"] = jur
    meta = {"source": src, "since": since, "n": len(rows),
            "n_canada": sum(1 for r in rows if r["juris"] in CANADA),
            "n_located": sum(1 for r in rows if r["lat"] is not None)}
    print(f"[mnt_drills] collected {meta}")
    try:
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        json.dump({"meta": meta, "items": rows}, open(cache, "w"))
    except Exception:
        pass
    return rows


# ---------------------------------------------------------------------------
# OPEN GROUND NEXT TO THE DRILLING — the only thing the "Act now" email section is for.
# For each Canadian drill result we find the drilled PROPERTY (the claim block) and
# measure open, stakeable ground along its boundary using the province's full claim
# fabric (+ leases, parks, reserves). No match on a shared URL or a name elsewhere in
# the country can produce a result: the open ground is computed here, at the place.
PROPERTY_KM = 15.0        # holder's claims within this of the drill point = the property
RING_M = 1000.0           # how far out from the property boundary we look for open ground
GAP_CLOSE_M = 40.0        # close slivers between adjacent (generalized) claim polygons
MIN_PIECE_HA = 5.0        # ignore open fragments smaller than this
MIN_OPEN_HA = 15.0        # report an opportunity only with at least this much open ground
COLLAR_KM = 3.0           # with real collar coordinates, open ground must be within this of the holes
ANCHOR_KM = 5.0           # project matched to a named deposit: open ground within this of it


def _owner_key_series(claims):
    oc = next((c for c in ("OWNER_NAME", "owner", "HOLDER", "TITULAIRE") if c in claims.columns), None)
    if oc is None:
        return None
    own = claims[oc].fillna("").astype(str).str.replace(r"\(?\d+(\.\d+)?\s*%\)?", "", regex=True)
    return own.map(lambda o: tuple(_norm(p) for p in re.split(r"[;/,]", o) if _norm(p)))


def _bearing(dx, dy):
    import math
    a = (math.degrees(math.atan2(dx, dy)) + 360) % 360
    return ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][int((a + 22.5) // 45) % 8]


def _clusters(points, dist):
    """Single-linkage clusters of a GeoSeries of points (metric): list of index lists."""
    from shapely.strtree import STRtree
    geoms = list(points.values)
    if not geoms:
        return []
    tree = STRtree(geoms)
    parent = list(range(len(geoms)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    for a, g in enumerate(geoms):
        for b in tree.query(g.buffer(dist)):
            b = int(b)
            if b != a:
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[ra] = rb
    groups = {}
    for a in range(len(geoms)):
        groups.setdefault(find(a), []).append(a)
    return list(groups.values())


_PROJ_STOP = {"project", "property", "properties", "gold", "copper", "silver", "zone", "deposit",
              "mine", "main", "north", "south", "east", "west", "lake", "creek", "river", "the"}


def _project_anchor(project, occ, strict=False):
    """Point of a known mineral occurrence whose name matches the project name.
    strict (nothing else ties the place to the driller): the name must be distinctive
    — two or more words, or one word of 6+ letters."""
    if occ is None or not project:
        return None
    toks = [t for t in _norm(re.sub(r"\(.*?\)", " ", project)).split() if len(t) >= 4 and t not in _PROJ_STOP]
    if not toks or (strict and len(toks) < 2 and len(toks[0]) < 6):
        return None
    names = occ["name"].fillna("").astype(str).map(_norm)
    m = names.map(lambda n: all(t in n.split() for t in toks))
    if not m.any():
        return None
    pts = occ[m.values].geometry.centroid
    # a name shared by deposits in different places ("Roger") says nothing: all the
    # matches must sit together (one deposit / its zones) or there is no anchor
    if len(pts) > 1:
        c = pts.unary_union.centroid
        if float(pts.distance(c).max()) > 10000:
            return None
        return c
    return pts.iloc[0]


def open_ground(rows, regions, cache=CACHE):
    """Fill open_ha / open_dir / open_lat / open_lon / property_note on each Canadian
    row that can be placed. regions: [{"slug", "dir", "metric_crs"}]. Rewrites cache."""
    import geopandas as gpd
    from shapely.geometry import Point
    from shapely.ops import unary_union
    import drill_edges as de
    by_slug = {}
    for i, r in enumerate(rows or []):
        r.update({"open_ha": 0, "open_dir": "", "open_lat": None, "open_lon": None, "property_note": ""})
        slug = AB2SLUG.get(r.get("juris"))
        if slug and r.get("lat") is not None:
            by_slug.setdefault(slug, []).append(i)
    rcfg = {x["slug"]: x for x in regions or []}
    for slug, idxs in by_slug.items():
        cfg = rcfg.get(slug)
        if not cfg:
            continue
        try:
            claims, held, nostake = de._layers(cfg["dir"], cfg["metric_crs"])
            bound = de.boundary(cfg["dir"], cfg["metric_crs"])
        except Exception as e:
            print(f"[mnt_drills] {slug}: layers unavailable ({str(e)[:80]})")
            continue
        if claims is None or held is None or not len(claims):
            continue
        metric = cfg["metric_crs"]
        csi, hsi = claims.sindex, held.sindex
        nsi = nostake.sindex if nostake is not None else None
        okey = _owner_key_series(claims)
        inv = {}                                   # normalized holder -> claim positions
        if okey is not None:
            for pos, t in enumerate(okey.values):
                for k in t:
                    inv.setdefault(k, []).append(pos)
        cent = claims.geometry.centroid
        occ = None
        try:
            op_ = os.path.join(cfg["dir"], "occurrences.parquet")
            if os.path.exists(op_):
                occ = gpd.read_parquet(op_)[["name", "geometry"]].to_crs(metric)
        except Exception:
            occ = None
        for i in idxs:
            r = rows[i]
            try:
                P = gpd.GeoSeries([Point(float(r["lon"]), float(r["lat"]))], crs="EPSG:4326").to_crs(metric).iloc[0]
            except Exception:
                continue
            comp = _norm(r.get("company"))
            mine = None
            if comp and comp in inv:
                pos = inv[comp]
                if r.get("placed_by") == "collars":
                    d = cent.iloc[pos].distance(P).values
                    keep = [p_ for p_, dd in zip(pos, d) if dd <= d.min() + PROPERTY_KM * 1000]
                    if d.min() > 3000:
                        keep = []  # the driller holds nothing at the collars: optioned ground
                else:
                    # no collar coordinates: WHICH of the company's properties was drilled?
                    # Split its claims into properties (clusters) and pick one only when
                    # it is certain: a single property, or the project name matches a
                    # known mineral occurrence inside one of them. Otherwise report nothing.
                    clus = _clusters(cent.iloc[pos], PROPERTY_KM * 1000)
                    keep, r["_near_m"] = [], None
                    anchor = _project_anchor(r.get("project"), occ)
                    if anchor is not None:
                        best = min(clus, key=lambda c: cent.iloc[[pos[k] for k in c]].distance(anchor).min())
                        if cent.iloc[[pos[k] for k in best]].distance(anchor).min() <= 5000:
                            keep = [pos[k] for k in best]
                            P = anchor                      # the named deposit = where they drill
                            r["_near_m"] = ANCHOR_KM * 1000
                    if (not keep and anchor is not None
                            and float(cent.iloc[pos].distance(anchor).min()) <= PROPERTY_KM * 1000):
                        # the named deposit is next to the driller's ground but the claims at
                        # it are in another name (JV / option): use the claims at the deposit.
                        # (A same-named deposit far from all of the driller's claims is a
                        # different place — e.g. a "Roger" 300 km from Auriginal's ground.)
                        hit = list(csi.query(anchor.buffer(1000), predicate="intersects"))
                        if hit:
                            mine, note = claims.iloc[hit], "the claims at the named deposit"
                            P, r["_near_m"] = anchor, ANCHOR_KM * 1000
                    # NB: no "the company has one property, so it must be that one" guess —
                    # a JV/optioned project sits in a partner's name and that guess
                    # pointed at the wrong ground (Maple Gold / Douay, 2026-12-11).
                    if mine is None and not keep:
                        r["property_note"] = ("the drilled spot can't be pinned down within "
                                              f"{r.get('company')}'s ground ({len(clus)} propert"
                                              f"{'y' if len(clus) == 1 else 'ies'}, no named deposit match)")
                        continue
                if keep:
                    mine = claims.iloc[keep]
                    note = "the driller's claims"
            if mine is None and r.get("placed_by") != "collars" and not (comp and comp in inv):
                # holder name not in the registry (French name, subsidiary, JV): the
                # project's named deposit still tells us where the drilling is
                anchor = _project_anchor(r.get("project"), occ, strict=True)
                hit = list(csi.query(anchor.buffer(1000), predicate="intersects")) if anchor is not None else []
                if hit:
                    mine, note = claims.iloc[hit], "the claims at the named deposit"
                    P, r["_near_m"] = anchor, ANCHOR_KM * 1000
            if mine is None and r.get("placed_by") == "collars":
                # optionee drilling an optionor's claims (or no holder names, e.g. Ontario):
                # the property = the recorded claims at the collars
                hit = list(csi.query(P.buffer(1000), predicate="intersects"))
                if hit:
                    mine = claims.iloc[hit]
                    note = "the claims at the drill collars"
            if mine is None:
                r["property_note"] = ("drilling not on a recorded claim" if r.get("placed_by") == "collars"
                                      else "driller's claims not found in the registry")
                continue
            if len(mine) > 4000:
                mine = mine.iloc[cent.loc[mine.index].distance(P).values.argsort()[:4000]]
            try:
                block = unary_union([de._valid(g) for g in mine.geometry.values if g is not None])
                ring = block.buffer(RING_M).difference(block.buffer(GAP_CLOSE_M))
                pieces = []
                for k in hsi.query(ring, predicate="intersects"):
                    pieces.append(de._valid(held.geometry.iloc[int(k)]).buffer(GAP_CLOSE_M))
                if nsi is not None:
                    for k in nsi.query(ring, predicate="intersects"):
                        pieces.append(de._valid(nostake.geometry.iloc[int(k)]))
                cover = unary_union(pieces) if pieces else None
                op = ring.difference(cover) if cover is not None else ring
                if bound is not None:
                    op = op.intersection(de._valid(bound))
                if r.get("placed_by") == "collars":
                    # we know where the holes are: only open ground near the drilling counts
                    op = op.intersection(P.buffer(COLLAR_KM * 1000))
                elif r.get("_near_m"):
                    op = op.intersection(P.buffer(r["_near_m"]))
            except Exception as e:
                r["property_note"] = f"geometry error {str(e)[:40]}"
                continue
            parts = [g for g in getattr(op, "geoms", [op]) if not g.is_empty and g.area / 1e4 >= MIN_PIECE_HA]
            ha = sum(g.area for g in parts) / 1e4
            if ha < MIN_OPEN_HA:
                r["property_note"] = f"property is surrounded by staked or closed ground ({ha:.0f} ha open)"
                continue
            big = max(parts, key=lambda g: g.area)
            bc, oc = block.centroid, big.representative_point()
            ll = gpd.GeoSeries([oc], crs=metric).to_crs("EPSG:4326").iloc[0]
            r.update({"open_ha": round(ha), "open_dir": _bearing(oc.x - bc.x, oc.y - bc.y),
                      "open_lat": round(ll.y, 5), "open_lon": round(ll.x, 5),
                      "property_note": f"open ground on the edge of {note}"})
        n = sum(1 for i in idxs if rows[i].get("open_ha"))
        print(f"[mnt_drills] {slug}: {len(idxs)} placed drill results, {n} with open ground beside the property")
    try:
        d = json.load(open(cache))
        d["items"] = rows
        d["meta"]["n_open"] = sum(1 for r in rows if r.get("open_ha"))
        for r in rows:
            r.pop("_near_m", None)
        json.dump(d, open(cache, "w"))
    except Exception:
        pass
    return rows


def news_items(rows):
    """Located Canadian rows -> {slug: [news_items.json items]} for news.py's edge test."""
    out = {}
    for r in rows or []:
        slug = AB2SLUG.get(r.get("juris"))
        if not slug:
            continue
        it = {"date": r["date"], "company": r["company"], "ticker": "", "project": r["project"],
              "location": r["juris"], "highlight": r["best"], "url": r["source_url"] or r["url"]}
        # only real collar coordinates are passed as a point; a claims-registry position
        # is approximate, so news.py places those by project/occurrence/driller instead
        if r.get("lat") is not None and r.get("placed_by") == "collars":
            it["lat"], it["lon"] = round(r["lat"], 6), round(r["lon"], 6)
        out.setdefault(slug, []).append(it)
    return out


def _km(lat1, lon1, lat2, lon2):
    import math
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2 +
         math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def _same_play(r, hit):
    """An open-ground edge may only be attached to a drill result if it is the same
    company, in the same jurisdiction, and (when both are placed) near the same spot."""
    ab, e = hit
    ec, rc = _norm(e.get("company")), _norm(r.get("company"))
    if not ec or not rc:
        return False
    et, rt = set(ec.split()), set(rc.split())
    if not (et & rt) or (len(et & rt) < min(2, len(et), len(rt))):
        return False
    j = r.get("juris") or ""
    if j and j != ab:
        return False
    if r.get("lat") is not None and e.get("lat") is not None:
        try:
            if _km(float(r["lat"]), float(r["lon"]), float(e["lat"]), float(e["lon"])) > 50:
                return False
        except Exception:
            return False
    return True


def lines(regions=None, site="", cache=CACHE, rows=None, limit=60):
    """Email rows. Each row: juris, text, url, map_url, open_ha, canada, date."""
    if rows is None:
        try:
            rows = json.load(open(cache)).get("items", [])
        except Exception:
            rows = []

    def _abs(u):
        return (site + u) if (u and site and not u.startswith("http")) else u

    out = []
    for r in rows:
        juris = r.get("juris") or "—"
        comp, proj = r["company"], r["project"]
        txt = comp + (f" — {proj}" if proj and _norm(proj) not in _norm(comp) else "")
        if r.get("best"):
            txt += f" · {r['best']}"
        map_url = ""
        if r.get("open_ha"):
            txt += f" · {r['open_ha']} ha open on the {r['open_dir']} side"
            map_url = (f"app.html?lat={r['open_lat']}&lon={r['open_lon']}&z=13&region={AB2SLUG.get(juris, '')}"
                       f"&label={urllib.parse.quote(comp + ' — open ground')}&kind=drill")
        txt += f" · {r['date']}"
        out.append({"juris": juris, "text": txt, "date": r["date"], "hot": bool(r.get("open_ha")),
                    "open_ha": r.get("open_ha") or 0, "canada": juris in CANADA,
                    "url": r.get("url", ""), "map_url": _abs(map_url)})
    out.sort(key=lambda l: (-(l["open_ha"] or 0), [-ord(c) for c in l["date"]]))
    return out[:limit]


if __name__ == "__main__":
    import sys
    sys.path.insert(0, "src")
    regs = []
    if os.path.exists("site/daily_email.json"):
        regs = json.load(open("site/daily_email.json")).get("regions", [])
    rows = collect(days=int(sys.argv[1]) if len(sys.argv) > 1 else 3, cache="/tmp/mnt_drills_test.json")
    for l in lines(rows=rows):
        print(f"  {l['juris']:6} {l['text']}  {'[map]' if l['map_url'] else ''}")
