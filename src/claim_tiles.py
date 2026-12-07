"""Static claim-polygon tiles for the Explore map's "Staked claims" layer.

The old layer drew claim CENTROIDS as fixed-size squares, so real contiguous
claim blocks looked like scattered dots. This writes the ACTUAL claim polygons,
tiled on a 0.5-degree geographic grid, so the client loads just the boundaries in
the current viewport and they render as true blocks (adjacent cells share edges).

All jurisdictions merge into ONE geographic tile set:
    site/claimtiles/<ix>_<iy>.geojson   (ix=floor(lon/T), iy=floor(lat/T))
    site/claimtiles/index.json          {"t": T, "tiles": ["ix_iy", ...]}
Each feature (EPSG:4326 polygon) carries:
    c  claim / tenure number          (always)
    j  jurisdiction code, e.g. "ON"   (always)
    o  holder                         ("" when the source does not publish it)
    e  good-to / anniversary date     (YYYY-MM-DD, "" when not published)
    n  claim / property name          (only when present)
    i  issue / staking date           (only when present, YYYY-MM-DD)
    a  area in hectares               (only when known)
index.json also carries "juris": {J: {claims, data_date, build_date, stale, reason}}.
Extra registry fields (status, tenure type, holder ids/%) are NOT in the tiles; they
go to data/keep/claim_extras.json.gz for the API's bulk CSV / lookup.

PUBLIC API CONTRACT: these tiles are the GeoJSON layer of the public claims API
(/api/v1, see build_api.py and api_static/). Keys may be ADDED but existing keys
must not be renamed or change meaning without bumping the API version.
"""
import os, glob
import json
import math

T = 0.5  # tile size in degrees (~35 km); a z>=10 viewport spans a few tiles

# internal region slug -> standard Canadian province/territory code
JURIS_CODE = {"ab": "AB", "bc": "BC", "mb": "MB", "nb": "NB", "nl": "NL", "ns": "NS",
              "nt": "NT", "nu": "NU", "on": "ON", "qc": "QC", "sk": "SK", "yk": "YT"}

_JUNK = {"nan", "nat", "none", "null", "<na>"}


def _txt(v):
    """'' for None/NaN/junk, otherwise the stripped string."""
    if v is None:
        return ""
    try:
        if v != v:            # NaN
            return ""
    except Exception:
        pass
    s = str(v).strip()
    return "" if s.lower() in _JUNK else s


def _date(v):
    """Normalise a source date to YYYY-MM-DD; keep the raw text if unparseable."""
    s = _txt(v)
    if not s:
        return ""
    try:
        from claim_watch import _parse_date
        d = _parse_date(s)
        if d:
            return d.strftime("%Y-%m-%d")
    except Exception:
        pass
    return s[:10]


def _standardize(g, slug=""):
    import geopandas as gpd

    def col(*names):
        for n in names:
            if n in g.columns:
                return n
        return None
    # column candidates mirror claim_watch._current_claims so the map, the watch
    # page and the API all read the same fields from each provincial source
    idc = col("TENURE_NUMBER_ID", "claim", "tenure", "NO_TITRE")
    oc = col("OWNER_NAME", "owner", "HOLDER", "TITULAIRE")
    ec = col("GOOD_TO_DATE", "EXPIRY_DATE", "expiry", "ANNIV_DT", "GOODSTANDI")
    nc = col("CLAIM_NAME", "name", "CNAME")
    ic = col("ISSUE_DATE", "issue", "STAKING_DT")
    ac = col("AREA_IN_HECTARES", "area_ha", "AREA_HA")
    # extra registry fields (API bulk CSV / lookup only — not drawn into the tiles)
    sc = col("STATUS", "CLAIM_STAT", "TENURE_STATUS")
    tc = col("TENURE_TYPE", "TENURE_TYPE_DESCRIPTION")
    stc = col("TENURE_SUB_TYPE_DESCRIPTION")
    hc = col("HOLDER_ID")
    pc = col("HOLDER_PCT")
    n = len(g)
    if g.crs is None:
        g = g.set_crs("EPSG:4326")
    elif str(g.crs).upper() not in ("EPSG:4326",):
        g = g.to_crs("EPSG:4326")
    area = [None] * n
    if ac:
        area = list(g[ac].values)
    else:
        try:
            area = list((g.to_crs("EPSG:3978").area / 1e4).values)   # Canada Atlas Lambert
        except Exception:
            pass

    def _area(v):
        try:
            f = float(v)
            return round(f, 2) if math.isfinite(f) and f > 0 else ""
        except Exception:
            return ""
    out = gpd.GeoDataFrame({
        "c": [_txt(v) for v in g[idc].values] if idc else [""] * n,
        "o": [_txt(v) for v in g[oc].values] if oc else [""] * n,
        "e": [_date(v) for v in g[ec].values] if ec else [""] * n,
        "n": [_txt(v) for v in g[nc].values] if nc else [""] * n,
        "i": [_date(v) for v in g[ic].values] if ic else [""] * n,
        "a": [_area(v) for v in area],
    }, geometry=g.geometry.values, crs="EPSG:4326")
    out["j"] = JURIS_CODE.get(slug, slug.upper())
    tt = [_txt(v) for v in g[tc].values] if tc else [""] * n
    if stc:     # BC: "Mineral" + "Claim" -> "Mineral Claim"
        tt = [(a + " " + b).strip() if b and b.lower() not in a.lower() else a
              for a, b in zip(tt, [_txt(v) for v in g[stc].values])]
    out["xs"] = [_txt(v) for v in g[sc].values] if sc else [""] * n
    out["xt"] = tt
    out["xh"] = [_txt(v) for v in g[hc].values] if hc else [""] * n
    out["xp"] = [_txt(v) for v in g[pc].values] if pc else [""] * n
    return out


EXTRAS = os.path.join("data", "keep", "claim_extras.json.gz")
MIN_KEEP_RATIO = 0.5      # a jurisdiction that comes back with < half its last count
                          # is treated as a failed download, not a real drop


def _load_extras():
    import gzip
    try:
        with gzip.open(EXTRAS, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def build(slugs, site_dir="site", stale=None, today=None):
    """Tile every jurisdiction in `slugs`. A jurisdiction whose claims are missing,
    empty or under MIN_KEEP_RATIO of its last good count keeps its LAST GOOD
    polygons (read back from the previous tiles) and is flagged stale in
    claimtiles/index.json -> juris, so API users can tell a failed build from a
    real drop. `stale` = {slug: data_date} for regions rebuilt from cached inputs."""
    import gzip
    import datetime
    import geopandas as gpd
    from shapely.geometry import mapping
    try:
        from shapely import set_precision
    except Exception:
        set_precision = None
    today = today or datetime.date.today().isoformat()
    stale = stale or {}

    root = os.path.join(site_dir, "claimtiles")
    os.makedirs(root, exist_ok=True)
    try:
        prev_meta = json.load(open(os.path.join(root, "index.json"))).get("juris", {})
    except Exception:
        prev_meta = {}
    prev_extras = _load_extras()

    # 1) read every jurisdiction; decide fresh vs failed
    fresh, failed, reason = {}, set(), {}
    for slug in slugs:
        J = JURIS_CODE.get(slug, slug.upper())
        fp = os.path.join("data", slug, "claims.parquet")
        g = None
        if os.path.exists(fp):
            try:
                g = gpd.read_parquet(fp)
                g = g[g.geometry.notna() & ~g.geometry.is_empty]
            except Exception as e:
                print(f"[claimtiles] {slug}: read failed {str(e)[:60]}")
                g = None
        n = 0 if g is None else len(g)
        pn = int((prev_meta.get(J) or {}).get("claims") or 0)
        if n == 0:          # every slug passed in is expected to have claims
            failed.add(J); reason[J] = "source download failed"
            continue
        if pn and n < MIN_KEEP_RATIO * pn:
            failed.add(J)
            reason[J] = f"only {n} claims vs {pn} last good — treated as a partial download"
            continue
        fresh[J] = _standardize(g, slug)

    # 2) last-good polygons for failed jurisdictions, read back from the old tiles
    carried = {}
    if failed:
        seen = set()
        for fp in glob.glob(os.path.join(root, "*.geojson")):
            try:
                fc = json.load(open(fp))
            except Exception:
                continue
            for ft in fc.get("features", []):
                p = ft.get("properties") or {}
                if p.get("j") not in failed:
                    continue
                k = (p.get("j"), p.get("c"), json.dumps(ft.get("geometry"), separators=(",", ":")))
                if k in seen:
                    continue
                seen.add(k)
                carried.setdefault(p["j"], []).append(ft)
        for J in sorted(failed):
            print(f"[claimtiles] {J}: {reason[J]} — keeping last good "
                  f"({len(carried.get(J, []))} polygons, data of "
                  f"{(prev_meta.get(J) or {}).get('data_date', 'an earlier build')})")

    for _old in glob.glob(os.path.join(root, "*.geojson")):   # drop stale tiles so a
        try: os.remove(_old)                                  # removed region can't
        except OSError: pass                                  # leave orphans
    buckets = {}          # (ix, iy) -> list of feature dicts
    cov = {}              # coarse staked-AREA cells for the zoomed-out overview
    COVR = 0.05           # ~5 km coverage cell
    total = 0
    meta, extras = {}, {}

    def _place(feat, minx, miny, maxx, maxy):
        ccx = (minx + maxx) / 2.0
        ccy = (miny + maxy) / 2.0
        ck = (int(math.floor(ccx / COVR)), int(math.floor(ccy / COVR)))
        cov[ck] = cov.get(ck, 0) + 1
        ix0, ix1 = int(math.floor(minx / T)), int(math.floor(maxx / T))
        iy0, iy1 = int(math.floor(miny / T)), int(math.floor(maxy / T))
        if (ix1 - ix0) > 8 or (iy1 - iy0) > 8:      # stray bad geometry spanning the globe
            ix0 = ix1 = int(math.floor(ccx / T))
            iy0 = iy1 = int(math.floor(ccy / T))
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                buckets.setdefault((ix, iy), []).append(feat)

    for J, g in fresh.items():
        ndone, ids = 0, set()
        ex = {}
        for c, o, e, nm, iss, ar, xs, xt, xh, xp, geom in zip(
                g["c"], g["o"], g["e"], g["n"], g["i"], g["a"],
                g["xs"], g["xt"], g["xh"], g["xp"], g.geometry):
            if geom is None or geom.is_empty:
                continue
            gg = geom
            if set_precision is not None:
                try:
                    gg = set_precision(geom, 1e-5)      # snap to ~1 m grid -> smaller
                    if gg.is_empty:
                        gg = geom
                except Exception:
                    gg = geom
            try:
                minx, miny, maxx, maxy = gg.bounds
            except Exception:
                continue
            props = {"c": c, "o": o, "e": e, "j": J}
            if nm:
                props["n"] = nm
            if iss:
                props["i"] = iss
            if ar != "":
                props["a"] = ar
            _place({"type": "Feature", "properties": props, "geometry": mapping(gg)},
                   minx, miny, maxx, maxy)
            x = {k: v for k, v in (("s", xs), ("t", xt), ("h", xh), ("p", xp)) if v}
            if x:
                ex[c] = x
            ids.add(c)
            ndone += 1
        total += ndone
        extras[J] = ex
        slug = next((k for k, v in JURIS_CODE.items() if v == J), J.lower())
        meta[J] = {"claims": len(ids), "data_date": stale.get(slug, today),
                   "build_date": today, "stale": slug in stale,
                   "reason": "source down — rebuilt from the last data that downloaded cleanly"
                             if slug in stale else ""}
        print(f"[claimtiles] {J}: {ndone} claim polygons tiled")

    for J in sorted(failed):
        fts = carried.get(J, [])
        if not fts:
            continue
        ids = set()
        for ft in fts:
            try:
                from shapely.geometry import shape as _shape
                minx, miny, maxx, maxy = _shape(ft["geometry"]).bounds
            except Exception:
                continue
            _place(ft, minx, miny, maxx, maxy)
            ids.add(ft["properties"].get("c"))
        total += len(fts)
        extras[J] = prev_extras.get(J, {})
        pm = prev_meta.get(J) or {}
        meta[J] = {"claims": len(ids), "data_date": pm.get("data_date", "unknown"),
                   "build_date": today, "stale": True, "reason": reason[J]}

    tiles = []
    for (ix, iy), feats in buckets.items():
        key = f"{ix}_{iy}"
        with open(os.path.join(root, key + ".geojson"), "w") as fh:
            json.dump({"type": "FeatureCollection", "features": feats}, fh,
                      separators=(",", ":"))
        tiles.append(key)
    json.dump({"t": T, "tiles": tiles, "juris": meta}, open(os.path.join(root, "index.json"), "w"),
              separators=(",", ":"))
    try:
        os.makedirs(os.path.dirname(EXTRAS), exist_ok=True)
        with gzip.open(EXTRAS, "wt", encoding="utf-8") as fh:
            json.dump(extras, fh, separators=(",", ":"), ensure_ascii=False)
    except Exception as e:
        print("[claimtiles] extras not saved:", str(e)[:80])
    # staked-area overview: one point per populated ~5 km cell, rendered as
    # fixed-pixel marks so claims stay VISIBLE when zoomed out (polygons shrink to
    # nothing there). count 'n' lets the client fade sparse cells.
    cov_feats = []
    for (cx, cy), n in cov.items():
        lon = round((cx + 0.5) * COVR, 4)
        lat = round((cy + 0.5) * COVR, 4)
        cov_feats.append({"type": "Feature", "properties": {"n": n},
                          "geometry": {"type": "Point", "coordinates": [lon, lat]}})
    json.dump({"type": "FeatureCollection", "features": cov_feats},
              open(os.path.join(site_dir, "claim_coverage.geojson"), "w"),
              separators=(",", ":"))
    print(f"[claimtiles] wrote {len(tiles)} tiles ({total} polygons), "
          f"{len(cov_feats)} coverage cells, from {len(meta)} jurisdictions"
          + (f"; STALE: {sorted(failed)}" if failed else ""))
    return len(tiles)


if __name__ == "__main__":
    import sys
    build(sys.argv[1:] or ["bc", "on", "yk", "qc", "sk", "mb", "nl", "nt", "ns", "ab", "nu", "nb"])
