"""Quebec ingest. SIGEOM geoscience + GESTIM titles are served differently from the
other provinces (no ArcGIS REST), so Quebec has its own module:
  • occurrences  -> from the SIGEOM GPKG (F4E02 mineralized bodies + F4R21 elements);
                    grade/assay text is carried in `capsule` so the pipeline's text
                    grade-extractor gives Quebec real value-based scores.
  • claims       -> GESTIM 'Titres miniers actifs' via the public WFS (paged).
  • reserves     -> 'Contraintes majeures' (withdrawn/restricted) via the same WFS.
"""
import os
import io
import time
import zipfile
import requests
import pandas as pd
import geopandas as gpd
from shapely.geometry import shape

UA = {"User-Agent": "closeology-qc/1.0"}
GPKG_ZIP = ("https://gq.mines.gouv.qc.ca/documents/SIGEOM/TOUTQC/FRA/GPKG/"
            "SIGEOM_QC_Indices_gites_mines_et_carrieres_GPKG.zip")
WFS = "https://servicesvectoriels.atlas.gouv.qc.ca/IDS_SGM_WFS/service.svc/get"

# SIGEOM 'état du corps minéralisé' code -> pipeline status
ETAT = {"I": "Showing", "P": "Prospect", "G": "Deposit",
        "MF": "Past Producer", "MA": "Producer"}     # MA (active mine) is excluded by the pipeline
# chemical symbol -> commodity name (so metal_bucket / value scoring resolve them)
SYM = {
    "Au": "Gold", "Ag": "Silver", "Cu": "Copper", "Pb": "Lead", "Zn": "Zinc",
    "Ni": "Nickel", "Co": "Cobalt", "Mo": "Molybdenum", "W": "Tungsten", "Sn": "Tin",
    "Fe": "Iron", "Mn": "Manganese", "Cr": "Chromium", "Ti": "Titanium", "V": "Vanadium",
    "U": "Uranium", "Th": "Thorium", "Li": "Lithium", "Be": "Beryllium", "Ta": "Tantalum",
    "Nb": "Niobium", "REE": "Rare earths", "Pt": "Platinum", "Pd": "Palladium",
    "Sb": "Antimony", "Bi": "Bismuth", "As": "Arsenic", "Ga": "Gallium", "Ge": "Germanium",
    "In": "Indium", "Te": "Tellurium", "Se": "Selenium", "Cd": "Cadmium", "Hg": "Mercury",
    "P": "Phosphate", "S": "Sulphur", "Ba": "Barium", "F": "Fluorite", "Graphite": "Graphite",
}


def _gpkg_path():
    p = "data/qc/_gpkg/sigeom.gpkg"
    if os.path.exists(p):
        return p
    os.makedirs("data/qc/_gpkg", exist_ok=True)
    r = requests.get(GPKG_ZIP, headers=UA, timeout=300)
    r.raise_for_status()
    zipfile.ZipFile(io.BytesIO(r.content)).extractall("data/qc/_gpkg")
    return p


# precious metals reported as g/t; everything else as %
_PRECIOUS_SYM = {"Au", "Ag", "Pt", "Pd"}
# sample-type -> grade confidence (drill > channel/other > grab)
_TYPE_CONF = {"D": 0.8, "R": 0.7, "C": 0.7, "T": 0.6, "V": 0.6, "G": 0.5}


def _grade_token(sym, tenr, unit):
    """(symbol, value, unit) -> ('Au 5.20 g/t' | 'Cu 1.08%', is_gpt)."""
    u = str(unit or "").lower()
    try:
        v = float(tenr)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    if sym in _PRECIOUS_SYM:
        gpt = v / 1000.0 if "ppb" in u else (v * 10000.0 if "%" in u else v)   # ppm≈g/t
        return f"{sym} {gpt:.2f} g/t"
    pct = v if "%" in u else (v / 1e4 if "ppm" in u else v / 1e7)
    return f"{sym} {pct:.3g}%"


def _qc_grades(gpkg):
    """Best grade per (corps, element) from F4E14, preferring drill over grab; returns
    {corps: (grade_str, grade_conf, has_drill)}."""
    t = pd.DataFrame(gpd.read_file(gpkg, layer="F4E14_SUBSTANCE_TENEUR").drop(
        columns="geometry", errors="ignore"))
    t = t.dropna(subset=["NUMR_CORPS_MINR", "CODE_ELMN_CHIM", "TENR"]).copy()
    t["TENR"] = pd.to_numeric(t["TENR"], errors="coerce")
    t = t[t["TENR"] > 0]
    t["conf"] = t["CODE_TYPE_ECHN_MINR"].map(_TYPE_CONF).fillna(0.5)
    out = {}
    from config import PRICE_KG
    import enrich_facts as EF
    for cid, grp in t.groupby("NUMR_CORPS_MINR"):
        has_drill = bool((grp["CODE_TYPE_ECHN_MINR"] == "D").any())
        toks = []
        for sym, g2 in grp.groupby("CODE_ELMN_CHIM"):
            g2 = g2.sort_values("TENR", ascending=False)
            best = g2.iloc[0]
            tok = _grade_token(str(sym), best["TENR"], best["CODE_UNITE_TENR"])
            if not tok:
                continue
            # value for ranking (0 for unpriced elements, still displayed)
            val, _ = EF.value_parts(tok)
            toks.append((val, float(best["conf"]), tok))
        if not toks:
            continue
        toks.sort(key=lambda x: -x[0])
        grade_str = ", ".join(t3 for _, _, t3 in toks[:5])
        # confidence of the value-dominant element (fall back to best available)
        conf = toks[0][1] if toks[0][0] > 0 else max(c for _, c, _ in toks)
        out[cid] = (grade_str, conf, has_drill)
    return out


def _qc_production(gpkg):
    """{corps: (y0, y1, tonnes)} from F4E06 production periods (YYYYMMDD dates)."""
    p = pd.DataFrame(gpd.read_file(gpkg, layer="F4E06_PERIODE_PRODUCTION").drop(
        columns="geometry", errors="ignore"))
    p = p.dropna(subset=["NUMR_CORPS_MINR"]).copy()

    def _yr(v):
        s = "" if v is None or (isinstance(v, float) and v != v) else str(v).strip()
        if s.endswith(".0"):
            s = s[:-2]
        return int(s[:4]) if len(s) >= 4 and s[:4].isdigit() else None
    out = {}
    for cid, grp in p.groupby("NUMR_CORPS_MINR"):
        ys = [y for v in list(grp["DATE_DEBUT_PROD"]) + list(grp["DATE_FIN_PROD"])
              for y in [_yr(v)] if y]
        ton = pd.to_numeric(grp["F4E06_TONNA"], errors="coerce").sum()
        out[cid] = (min(ys) if ys else None, max(ys) if ys else None,
                    float(ton) if ton == ton else 0.0)
    return out


def _fmt_t(t):
    if not t:
        return ""
    if t >= 1e6:
        return f"{t/1e6:.1f} Mt"
    if t >= 1e3:
        return f"{t/1e3:.0f} kt"
    return f"{t:.0f} t"


def fetch_occurrences():
    g = _gpkg_path()
    occ = gpd.read_file(g, layer="F4E02_CORPS_MINERALISE").to_crs("EPSG:4326")
    el = pd.DataFrame(gpd.read_file(g, layer="F4R21_CORPS_MINR_ELMN_CHIMIQUE").drop(
        columns="geometry", errors="ignore"))
    el = el.dropna(subset=["NUMR_CORPS_MINR"]).copy()
    el["ord"] = (el["CODE_INDC_PRIN_SECN"].astype(str) != "P").astype(int)
    comm = {}
    for cid, grp in el.sort_values("ord").groupby("NUMR_CORPS_MINR"):
        names = []
        for sym in grp["CODE_ELMN_CHIM_PERD"].astype(str):
            nm = SYM.get(sym, sym.title() if len(sym) > 2 else sym)
            if nm not in names:
                names.append(nm)
        comm[cid] = names
    grades = _qc_grades(g)          # real assays w/ confidence + drill flag
    prod = _qc_production(g)        # production years + tonnage

    rows, geoms = [], []
    for _, r in occ.iterrows():
        gm = r.geometry
        if gm is None or gm.is_empty:
            continue
        pt = gm if gm.geom_type == "Point" else gm.representative_point()
        cid = r.get("NUMR_CORPS_MINR")
        cl = comm.get(cid, [])
        status = ETAT.get(str(r.get("CODE_ETAT_CORPS_MINR") or "").strip(), "Occurrence")
        text = " ".join(str(r.get(c) or "") for c in
                        ("COMN_SUBS", "COMN_MINR", "COMN_PROD", "COMN_DECV"))
        nid = r.get("NUMR_INTER")
        url = f"https://sigeom.mines.gouv.qc.ca/signet/classes/I1102_afchDetlLien?l=f&entt=I0001_corpsMineralise&noSeqnEntt={int(nid)}" if pd.notna(nid) else ""
        gs, gconf, hdrill = grades.get(cid, ("", 1.0, False))
        y0, y1, ton = prod.get(cid, (None, None, 0.0))
        production = ""
        if y1:
            production = f"Produced {y0}–{y1}" + (f": {_fmt_t(ton)}" if ton else "")
        rows.append({"minfile": str(r.get("NUMR_IDNT_CORPS_MINR") or cid or "").strip(),
                     "name": str(r.get("NOM_CORPS_MINR") or "").strip() or "(sans nom)",
                     "status": status, "commodities": cl, "commodity": ", ".join(cl),
                     "deposit_type": "", "minfile_url": url,
                     "prod_ind": "Y" if status in ("Past Producer", "Producer") else "N",
                     "township": "", "capsule": text[:1500],
                     "grade_str": gs, "grade_conf": gconf,
                     "drill_highlights": ("drill-tested" if hdrill else ""),
                     "tonnes": ton or None, "tonnes_str": _fmt_t(ton) if ton else "",
                     "production": production, "last_prod_year": y1})
        geoms.append(pt)
    gdf = gpd.GeoDataFrame(rows, geometry=geoms, crs="EPSG:4326")
    gdf.to_parquet("data/qc/occurrences.parquet")
    ng = int((gdf.grade_str.str.len() > 0).sum())
    print(f"[qc] occurrences {len(gdf)} (producers {int((gdf.prod_ind=='Y').sum())}, graded {ng})")


def _wfs_all(typename, colmap, out, count=40000):
    """Single-shot WFS fetch (this server rejects startIndex paging). Used for the
    smaller layers (reserves) that fit one response."""
    params = {"service": "wfs", "version": "2.0.0", "request": "GetFeature",
              "typeNames": typename, "count": count,
              "outputFormat": "application/json", "srsName": "EPSG:4326"}
    for a in range(4):
        try:
            r = requests.get(WFS, params=params, headers=UA, timeout=300)
            r.raise_for_status()
            d = r.json()
            break
        except Exception:
            if a == 3:
                raise
            time.sleep(3 * (a + 1))
    feats = d.get("features", [])
    rows, geoms = [], []
    for f in feats:
        gj = f.get("geometry")
        if not gj:
            continue
        try:
            gm = shape(gj)
        except Exception:
            continue
        if gm.is_empty:
            continue
        p = f.get("properties", {})
        rows.append({k: p.get(v) for k, v in colmap.items()})
        geoms.append(gm)
    gdf = gpd.GeoDataFrame(rows, geometry=geoms, crs="EPSG:4326")
    gdf.to_parquet(out)
    print(f"[qc] {os.path.basename(out)} {len(gdf)}")
    return gdf


def _wfs_bbox(typename, bbox, count=8000):
    """One WFS GetFeature over a bbox (lon,lat order + EPSG:4326). The server rejects
    startIndex paging, so we tile instead — each tile is small enough to fit one page."""
    p = {"service": "wfs", "version": "2.0.0", "request": "GetFeature",
         "typeNames": typename, "count": count, "outputFormat": "application/json",
         "srsName": "EPSG:4326", "bbox": "%f,%f,%f,%f,EPSG:4326" % bbox}
    for a in range(4):
        try:
            r = requests.get(WFS, params=p, headers=UA, timeout=180)
            r.raise_for_status()
            return r.json().get("features", [])
        except Exception:
            if a == 3:
                raise
            time.sleep(3 * (a + 1))


def _candidate_points():
    """Reproduce the pipeline's candidate selection so we only fetch the 237k-claim
    layer around ground we'll actually screen."""
    import pipeline as P
    occ = gpd.read_parquet("data/qc/occurrences.parquet")
    occ = P.prep(occ, None)
    st = occ["status"].str.lower()
    active = (st.str.contains("producing") & ~st.str.contains("past")) | (st.str.strip() == "producer")
    hit = st.str.contains("|".join(P.STATUS_CAND)) | occ["has_resource"]
    if not hit.any():
        hit = pd.Series(True, index=occ.index)
    cand = occ[hit & (occ["primary_metal"] != "Industrial") & ~active]
    cand = cand.sort_values("base_score", ascending=False).head(P.TOP_N)
    return cand


def _drill_points_qc():
    """Quebec drill-result collar locations from the drill bank, so the claim
    fabric is fetched where companies are actually DRILLING, not only near
    catalogued SIGEOM occurrences. Without this, a fresh drill play away from a
    known occurrence (e.g. Cupani's Blue Lake) pulls zero claims even though the
    GESTIM registry holds them."""
    import sqlite3
    db = os.path.join("data", "keep", "drillbank.sqlite")
    if not os.path.exists(db):
        return []
    try:
        from newswire import geolocate as _G
    except Exception:
        _G = None
    try:
        con = sqlite3.connect(db)
        rows = con.execute(
            "SELECT lat, lon FROM holes WHERE lat IS NOT NULL AND lon IS NOT NULL "
            "AND lat BETWEEN 44 AND 63 AND lon BETWEEN -80 AND -57").fetchall()
        con.close()
    except Exception:
        return []
    out = []
    for lat, lon in rows:
        if _G is None or _G.region_from_latlon(lat, lon) == "Quebec":
            out.append((lon, lat))
    return out


def _wfs_shapezip(bbox, count=50000):
    """Fetch SGM:Actifs for a bbox as a zipped shapefile (compact, and the WFS caps
    JSON/paging) -> GeoDataFrame in EPSG:4326. Raises on persistent failure."""
    params = {"service": "wfs", "version": "2.0.0", "request": "GetFeature",
              "typeNames": "SGM:Actifs", "outputFormat": "SHAPE-ZIP",
              "srsName": "EPSG:4326", "count": count,
              "bbox": "%f,%f,%f,%f,EPSG:4326" % bbox}
    tmp = os.path.join("data", "qc", "_tile.zip")
    last = None
    for a in range(4):
        try:
            r = requests.get(WFS, params=params, headers=UA, timeout=180)
            r.raise_for_status()
            if r.content[:2] != b"PK":
                raise RuntimeError("not a zip: " + r.content[:120].decode("latin1", "ignore"))
            with open(tmp, "wb") as fh:
                fh.write(r.content)
            g = gpd.read_file("zip://" + os.path.abspath(tmp))
            try:
                os.remove(tmp)
            except Exception:
                pass
            if g.crs is None:
                g = g.set_crs("EPSG:4326")
            elif str(g.crs).upper() not in ("EPSG:4326",):
                g = g.to_crs("EPSG:4326")
            return g
        except Exception as e:
            last = e
            time.sleep(3 * (a + 1))
    raise last if last else RuntimeError("wfs shapezip failed")


# The public WFS caps one response at 50k features and rejects startIndex paging,
# so we can't page. Instead we tile with an ADAPTIVE QUADTREE: fetch a bbox, and
# whenever it comes back at the cap, split it into four and recurse. This pulls the
# ENTIRE active-titles layer (~235k) so Quebec matches every other province.
_WFS_CAP = 50000


# GESTIM's weekly public export of ACTIVE mining titles (shapefile in a zip). The
# SIGEOM WFS layer we used before (SGM:Actifs) was removed in Nov 2026, which left
# Quebec without claims; this file is the ministry's own digital product and adds
# holder client numbers, % interest, title status and title type.
# Terms: the GESTIM digital-data user agreement allows redistribution of derived
# products with the source referenced (see the agreement shipped in the zip).
TITRES_ACTIFS_ZIP = ("https://diffusion.mern.gouv.qc.ca/Public/GESTIM/telechargements/"
                     "Province_shape/TITRES_ACTIFS_ACTIVE_TITLES.zip")
QC_AGREEMENT_URL = ("https://diffusion.mern.gouv.qc.ca/Public/GESTIM/telechargements/"
                    "USER_GUIDE_NUM_PROD.pdf")
# GESTIM title-type codes (TER_CODE), from the GESTIM digital-products user guide;
# codes not in the guide (e.g. AMO) are passed through as-is
QC_TENURE = {"CDC": "Map-designated claim", "CL": "Staked claim", "CLD": "Designated claim (LSM 1988)",
             "BM": "Mining lease", "CM": "Mining concession", "BEP": "Particular mining lease",
             "BEX": "Exclusive lease to mine surface mineral substances",
             "BNE": "Non-exclusive lease to mine surface mineral substances",
             "ASB": "Authorization without lease", "PEM": "Exploration permit"}


def _fmt_pct(v):
    try:
        f = float(v)
        return f"{f:g}"
    except Exception:
        return ""


def fetch_claims():
    """Download ALL active Quebec mining titles from GESTIM's TITRES_ACTIFS export.
    One output row per title (multi-polygon titles are merged; a title with several
    holders arrives as one row per holder and is collapsed)."""
    import tempfile
    import pyogrio
    from shapely.ops import unary_union
    os.makedirs("data/qc", exist_ok=True)
    tmpd = tempfile.mkdtemp(prefix="qc_titres_")
    zp = os.path.join(tmpd, "titres.zip")
    with requests.get(TITRES_ACTIFS_ZIP, headers=UA, timeout=600, stream=True) as r:
        r.raise_for_status()
        with open(zp, "wb") as fh:
            for chunk in r.iter_content(1 << 20):
                fh.write(chunk)
    with open(zp, "rb") as fh:
        if fh.read(2) != b"PK":
            raise RuntimeError("GESTIM TITRES_ACTIFS download is not a zip (site down?)")
    with zipfile.ZipFile(zp) as z:
        shp = [n for n in z.namelist() if n.upper().endswith(".SHP")][0]
        base = shp[:-4]
        for ext in (".shp", ".shx", ".dbf", ".prj", ".cpg"):
            for n in z.namelist():
                if n.lower() == (base + ext).lower():
                    z.extract(n, tmpd)
    cols = ["POL_NO_SEQ", "TER_CODE", "TIT_NO", "STI_DES_AN", "TIT_DAT_EM", "TIT_DAT_EX",
            "TIT_SUPRF", "DET_POURC", "DET_NO", "DET_NOM", "REN_TRAI"]
    g = pyogrio.read_dataframe(os.path.join(tmpd, shp), columns=cols)
    try:
        import shutil
        shutil.rmtree(tmpd, ignore_errors=True)
    except Exception:
        pass
    if g.crs is None:
        g = g.set_crs("EPSG:4269")
    g = g.to_crs("EPSG:4326")
    g = g[g.geometry.notna() & ~g.geometry.is_empty]
    if len(g) < 50000:
        raise RuntimeError(f"GESTIM TITRES_ACTIFS has only {len(g)} rows — refusing a partial file")

    def _d(v):
        try:
            return "" if pd.isna(v) else pd.Timestamp(v).strftime("%Y-%m-%d")
        except Exception:
            return ""
    g["_key"] = g["TER_CODE"].astype(str) + "|" + g["TIT_NO"].astype(str)
    # holders: one row per (title, holder), largest share first
    h = (g.drop_duplicates(subset=["_key", "DET_NO"])
          .sort_values(["_key", "DET_POURC"], ascending=[True, False]))
    h["_nm"] = h["DET_NOM"].fillna("").astype(str).str.strip()
    h["_id"] = h["DET_NO"].map(lambda x: str(int(x)) if pd.notna(x) else "")
    h["_pc"] = h["DET_POURC"].map(_fmt_pct)
    hagg = h.groupby("_key", sort=False).agg(nm=("_nm", list), id=("_id", list), pc=("_pc", list))
    # geometry: distinct polygons per title, merged only where a title has several
    p = g.drop_duplicates(subset=["_key", "POL_NO_SEQ"])
    first = g.drop_duplicates(subset=["_key"]).set_index("_key")
    multi = p["_key"].value_counts()
    multi = set(multi[multi > 1].index)
    geoms = dict(zip(p.loc[~p["_key"].isin(multi), "_key"], p.loc[~p["_key"].isin(multi)].geometry.values))
    for k, grp in p[p["_key"].isin(multi)].groupby("_key"):
        geoms[k] = unary_union(list(grp.geometry.values))
    rows = []
    for key, f in first.iterrows():
        ter, tit = key.split("|", 1)
        a = hagg.loc[key]
        names, ids, pcts = a["nm"], a["id"], a["pc"]
        # same holder format the old WFS feed used ("Name 100%"), all holders listed
        holder = "; ".join(f"{n} {q}%" if q else n for n, q in zip(names, pcts))
        status = str(f["STI_DES_AN"] or "").strip()
        if str(f.get("REN_TRAI") or "").strip().lower() == "oui" and status == "Active":
            status = "Active (renewal being processed)"
        rows.append({
            "TENURE_NUMBER_ID": f"{ter}-{tit}",        # e.g. CDC-2845746 — same ids as before
            "OWNER_NAME": holder, "CLAIM_NAME": "",
            "ISSUE_DATE": _d(f["TIT_DAT_EM"]), "GOOD_TO_DATE": _d(f["TIT_DAT_EX"]),
            "AREA_HA": float(f["TIT_SUPRF"]) if pd.notna(f["TIT_SUPRF"]) else None,
            "HOLDER_ID": ";".join(ids), "HOLDER_PCT": ";".join(pcts),
            "STATUS": status, "TENURE_TYPE": QC_TENURE.get(ter, ter),
            "geometry": geoms[key]})
    out = gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326")
    out.to_parquet("data/qc/claims.parquet")
    print(f"[qc] claims {len(out)} active titles from GESTIM TITRES_ACTIFS "
          f"({(out['HOLDER_ID'].str.contains(';')).sum()} multi-holder)")


def fetch_reserves():
    _wfs_all("SGM:Contraintes_majeures", {"name": "CMI_NOM"}, "data/qc/reserves.parquet")


def boundary():
    dst = "data/keep/qc_boundary.parquet"
    if os.path.exists(dst):
        return
    os.makedirs("data/keep", exist_ok=True)
    d = requests.get("https://raw.githubusercontent.com/codeforgermany/click_that_hood/"
                     "main/public/data/canada.geojson", headers=UA, timeout=90).json()
    for f in d["features"]:
        if f["properties"].get("name") == "Quebec":
            gpd.GeoDataFrame({"name": ["Quebec"]}, geometry=[shape(f["geometry"])],
                             crs="EPSG:4326").to_parquet(dst)
            print("[qc] boundary saved")
            return


def run():
    os.makedirs("data/qc", exist_ok=True)
    boundary()
    fetch_occurrences()
    # QC 'Contraintes majeures' (withdrawn areas) WFS is pathologically slow server-side
    # (tens of seconds per small tile). Use a cached copy in data/keep if present; else
    # run claims-only (like NB) — held claims still drive the open-ground screen.
    cached = "data/keep/qc_reserves.parquet"
    if os.path.exists(cached):
        import shutil
        shutil.copy(cached, "data/qc/reserves.parquet")
        print("[qc] reserves from cache")
    fetch_claims()      # tiled around candidates (fast: ~1s/tile)


if __name__ == "__main__":
    run()
