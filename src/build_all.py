"""Full Canada-wide rebuild for the daily job: fetch/refresh data, run every
pipeline, rebuild every map + daily radar + the combined app + priority front page
+ regions hub. Large source data is re-fetched when absent (kept out of git); small
geology facts / boundaries / snapshots are read from data/keep/. Every region is
guarded so one jurisdiction failing can't stop the others or the site build."""
import os
import shutil
import traceback
import ingest
import on_ingest
import on_prep
import pipeline
import build_map
import build_app
import daily
import build_site
from build_map import BC_WMS
from run_bc import BC
from run_on import ON
from run_yk import YK
import arcgis_common
import ca_provinces
from ca_provinces import PROVINCES, run_region_cfg, TODAY

# QC is WFS/GPKG, not ArcGIS REST — its own module + a run_region config
QC = {"slug": "qc", "name": "Quebec", "dir": "data/qc", "metric_crs": "EPSG:3978",
      "attribution": ("Contains information from SIGEOM (Géologie Québec) and GESTIM "
                      "(titres miniers) under the Open Government Licence – Québec. "
                      "Verify tenure before staking.")}

# NU is NUMIN (CSV POST) + CIRNAC claims (ArcGIS) — its own ingest + run_region config
NU = {"slug": "nu", "name": "Nunavut", "dir": "data/nu", "metric_crs": "EPSG:3978",
      "attribution": ("Contains NUMIN mineral showings (Nunavut Geoscience) and CIRNAC "
                      "Nunavut mineral claims (Crown-administered federal tenure) under the "
                      "Open Government Licence. Verify tenure before staking.")}

# order = user's "fastest-open-data first", then the rest
REGIONS_SITE = ([
    {"name": "British Columbia", "dir": "data/bc", "slug": "bc", "live": True},
    {"name": "Ontario", "dir": "data/on", "slug": "on", "live": True},
    {"name": "Yukon", "dir": "data/yk", "slug": "yk", "live": True},
] + [{"name": p["name"], "dir": p["dir"], "slug": p["slug"], "live": True} for p in PROVINCES]
  + [{"name": "Quebec", "dir": "data/qc", "slug": "qc", "live": True},
     {"name": "Nunavut", "dir": "data/nu", "slug": "nu", "live": True},
     {"name": "Prince Edward Island", "dir": "data/pe", "slug": "pe", "info": True,
      "note": ("No metallic mineral occurrences on record. PEI is underlain entirely by "
               "flat-lying Permian–Carboniferous redbeds (sandstone, siltstone, mudstone) "
               "of the Maritimes Basin — a sedimentary cover with no economic metallic "
               "mineralization and no mineral-claim staking regime. Tracked here for "
               "completeness; there is no open metallic ground to flag.")}])

APP_REGIONS = [   # combined explorer stays scoped to the flagship regions (size)
    {"dir": "data/bc", "slug": "bc", "name": "British Columbia", "metric": "EPSG:3005", "news": "site/news.json"},
    {"dir": "data/on", "slug": "on", "name": "Ontario", "metric": "EPSG:3161", "news": "site/news_on.json"},
    {"dir": "data/yk", "slug": "yk", "name": "Yukon", "metric": "EPSG:3579", "news": "site/news_yk.json"},
]


def _have(p):
    return os.path.exists(p)


def _bc():
    ingest.run()
    keep = "data/keep/bc_minfile_facts.parquet"
    if _have(keep):
        shutil.copy(keep, "data/bc/minfile_facts.parquet")
    pipeline.run_region(BC)
    build_map.build("data/bc/out", "site/bc.html", wms=BC_WMS)
    daily.build("data/bc", "site", "British Columbia", "EPSG:3005",
                news_path="site/news.json", out_name="daily_bc.html")


def _on():
    if os.environ.get("FULL") or not _have("data/on/claims.parquet"):
        on_ingest.run()
    else:
        for fn, fx in [("mdi", on_ingest.fetch_mdi), ("drillholes", on_ingest.fetch_drill),
                       ("parks", on_ingest.fetch_parks), ("communities", on_ingest.fetch_communities)]:
            if not _have(f"data/on/{fn}.parquet"):
                fx()
    on_prep.prep()
    pipeline.run_region(ON)
    try:
        import on_web_facts
        on_web_facts.enrich("data/on")     # grade/tonnage from MDI pages; re-rank
    except Exception as e:
        print("[build_all] ON web-facts enrich skipped (leads already built):", str(e)[:120])
    build_map.build("data/on/out", "site/on.html", inline_claims=True)
    daily.build("data/on", "site", "Ontario", "EPSG:3161",
                news_path="site/news_on.json", out_name="daily_on.html")


def _yk():
    import yk_ingest
    if not _have("data/yk/claims.parquet") or not _have("data/yk/occurrences.parquet"):
        yk_ingest.run()
    pipeline.run_region(YK)
    build_map.build("data/yk/out", "site/yk.html", inline_claims=True)
    daily.build("data/yk", "site", "Yukon", "EPSG:3579",
                news_path="site/news_yk.json", out_name="daily_yk.html")


def _arcgis_province(cfg):
    def _run():
        fresh = os.environ.get("FULL") or not _have(os.path.join(cfg["dir"], "claims.parquet")) \
            or not _have(os.path.join(cfg["dir"], "occurrences.parquet"))
        if fresh:
            arcgis_common.run_fetch(cfg)
        else:
            arcgis_common.boundary(cfg)
        # per-province enrichment (assay tables / detail pages) so leads qualify
        enrich = cfg.get("enrich")
        if enrich and fresh:
            try:
                import region_enrich
                getattr(region_enrich, enrich)(cfg["dir"])
            except Exception as e:
                print(f"[build_all] {cfg['slug']} enrich skipped:", str(e)[:100])
        pipeline.run_region(run_region_cfg(cfg))
        build_map.build(os.path.join(cfg["dir"], "out"), f"site/{cfg['slug']}.html", inline_claims=True)
        daily.build(cfg["dir"], "site", cfg["name"], cfg["metric_crs"],
                    news_path=f"site/news_{cfg['slug']}.json", out_name=f"daily_{cfg['slug']}.html")
    return _run


def _nu():
    import nu_ingest
    if os.environ.get("FULL") or not _have("data/nu/claims.parquet") \
            or not _have("data/nu/occurrences.parquet"):
        nu_ingest.run()
    else:
        arcgis_common.boundary({"slug": "nu", "name": "Nunavut", "boundary_name": "Nunavut"})
    pipeline.run_region({"name": "Nunavut", "dir": "data/nu", "metric_crs": "EPSG:3978",
                         "today": TODAY, "inline_claims": True, "attribution": NU["attribution"]})
    build_map.build("data/nu/out", "site/nu.html", inline_claims=True)
    daily.build("data/nu", "site", "Nunavut", "EPSG:3978",
                news_path="site/news_nu.json", out_name="daily_nu.html")


def _qc():
    import qc_ingest
    if os.environ.get("FULL") or not _have("data/qc/claims.parquet") \
            or not _have("data/qc/occurrences.parquet"):
        qc_ingest.run()
    pipeline.run_region({"name": "Quebec", "dir": "data/qc", "metric_crs": "EPSG:3978",
                         "today": TODAY, "inline_claims": True, "attribution": QC["attribution"]})
    build_map.build("data/qc/out", "site/qc.html", inline_claims=True)
    daily.build("data/qc", "site", "Quebec", "EPSG:3978",
                news_path="site/news_qc.json", out_name="daily_qc.html")


# ---- last-good fallback -------------------------------------------------------
# Provincial data portals go down (Quebec's SIGEOM/WFS showed a maintenance page
# from ~2026-11-26), and a failed download used to drop the whole province from
# the map, the email and the hub. After every SUCCESSFUL region build we keep a
# copy of its downloaded inputs in data/_lastgood/<slug> (persisted between runs
# by the workflow's actions/cache). If a later download fails we rebuild the region
# from that copy; failing that, we fall back to the last published leads in site/.
LASTGOOD = "data/_lastgood"
STALE = {}          # slug -> date of the data actually used, when not today's


def _save_lastgood(slug):
    src = os.path.join("data", slug)
    dst = os.path.join(LASTGOOD, slug)
    try:
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        os.makedirs(dst, exist_ok=True)
        for name in os.listdir(src):
            if name in ("out", "_gpkg") or name.startswith("_"):
                continue
            sp = os.path.join(src, name)
            (shutil.copytree if os.path.isdir(sp) else shutil.copy2)(sp, os.path.join(dst, name))
        open(os.path.join(dst, "_date.txt"), "w").write(TODAY)
    except Exception as e:
        print(f"[build_all] could not save last-good inputs for {slug}:", str(e)[:120])


def _restore_lastgood(slug):
    src = os.path.join(LASTGOOD, slug)
    if not os.path.exists(os.path.join(src, "_date.txt")):
        return None
    dst = os.path.join("data", slug)
    os.makedirs(dst, exist_ok=True)
    for name in os.listdir(src):
        if name == "_date.txt":
            continue
        sp, dp = os.path.join(src, name), os.path.join(dst, name)
        if os.path.isdir(sp):
            shutil.rmtree(dp, ignore_errors=True)
            shutil.copytree(sp, dp)
        else:
            shutil.copy2(sp, dp)
    return open(os.path.join(src, "_date.txt")).read().strip()


def _restore_published(slug):
    """No cached inputs: re-use the leads last published to the site (committed in
    site/) so the province stays on the map/front page instead of vanishing."""
    csv = os.path.join("site", f"{slug}_leads.csv")
    if not os.path.exists(csv):
        return None
    import pandas as pd
    out = os.path.join("data", slug, "out")
    os.makedirs(out, exist_ok=True)
    shutil.copy2(csv, os.path.join(out, "leads.csv"))
    for kind in ("opencells", "claims_near"):
        f = os.path.join("site", f"{slug}_{kind}.geojson")
        if os.path.exists(f):
            shutil.copy2(f, os.path.join(out, f"{kind}.geojson"))
    df = pd.read_csv(csv)
    feats = [{"type": "Feature", "properties": {"name": str(r.get("name", ""))},
              "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]}}
             for _, r in df.iterrows() if pd.notna(r.get("lat")) and pd.notna(r.get("lon"))]
    import json as _j
    _j.dump({"type": "FeatureCollection", "features": feats}, open(os.path.join(out, "leads.geojson"), "w"))
    name = next((r["name"] for r in REGIONS_SITE if r["slug"] == slug), slug.upper())
    _tf = lambda c: int(df[c].astype(str).str.lower().eq("true").sum()) if c in df else 0
    _j.dump({"region": name, "n_leads": int(len(df)), "n_deposit_open": _tf("deposit_open"),
             "n_with_drill_highlights": int(df["drill_highlights"].notna().sum()) if "drill_highlights" in df else 0,
             "n_claims_active": 0}, open(os.path.join(out, "stats.json"), "w"))
    asof = os.path.join("site", f"{slug}_asof.txt")
    d = open(asof).read().strip() if os.path.exists(asof) else ""
    return d or "an earlier build"


def main():
    os.makedirs("site", exist_ok=True)

    try:
        import fetch_prices
        fetch_prices.run()
    except Exception as e:
        print("[build_all] price refresh skipped:", str(e)[:80])

    try:
        import fetch_news
        fetch_news.run(["data/bc", "data/on"])
    except Exception as e:
        print("[build_all] news fetch skipped:", str(e)[:80])

    # region builders in the chosen order
    builders = [("bc", _bc), ("on", _on), ("yk", _yk)]
    builders += [(p["slug"], _arcgis_province(p)) for p in PROVINCES]
    builders += [("qc", _qc), ("nu", _nu)]

    live = []
    for slug, fn in builders:
        try:
            fn()
            live.append(slug)
            _save_lastgood(slug)
            open(os.path.join("site", f"{slug}_asof.txt"), "w").write(TODAY)   # date of this region's data
            continue
        except Exception as e:
            print(f"[build_all] region {slug} FAILED:", str(e)[:140])
            traceback.print_exc()
        # 1) rebuild from the last inputs that downloaded cleanly
        when = _restore_lastgood(slug)
        if when:
            try:
                fn()
                live.append(slug)
                STALE[slug] = when
                print(f"[build_all] region {slug}: source down — rebuilt from last-good data of {when}")
                continue
            except Exception as e:
                print(f"[build_all] region {slug}: last-good rebuild failed:", str(e)[:140])
        # 2) keep the last published leads on the site
        try:
            when = _restore_published(slug)
        except Exception as e:
            when = None
            print(f"[build_all] region {slug}: no published fallback:", str(e)[:140])
        if when:
            live.append(slug)
            STALE[slug] = when
            print(f"[build_all] region {slug}: source down — showing last published leads ({when})")
        else:
            print(f"[build_all] region {slug} skipped (no fallback available)")
    if STALE:
        print("[build_all] STALE regions (source down, older data used):", STALE)

    regions_site = [r for r in REGIONS_SITE if r["slug"] in live
                    and _have(os.path.join(r["dir"], "out", "leads.geojson"))]
    app_regions = [r for r in APP_REGIONS if r["slug"] in live
                   and _have(os.path.join(r["dir"], "out", "leads.geojson"))]

    # info-only regions (e.g. PEI — no metallic ground) carry no leads but are
    # shown on the hub for completeness
    info_regions = [r for r in REGIONS_SITE if r.get("info")]

    build_app.build(regions_site, "site/app.html")   # ONE unified all-Canada map
    # Real claim-polygon tiles for the Explore map's "Staked claims" layer, so the
    # map shows actual claim BLOCK boundaries loaded per-viewport (not centroid dots).
    try:
        import claim_tiles
        # Tile EVERY province that fetched claims — claim tiles need only
        # claims.parquet, not the lead pipeline — so a region whose lead build
        # failed (e.g. ab/nb) still shows correct boundaries, not stale tiles.
        # every claim jurisdiction: one whose download failed keeps its LAST GOOD
        # claims (flagged stale in claimtiles/index.json -> API jurisdictions.json)
        _tile_slugs = [r["slug"] for r in REGIONS_SITE if not r.get("info")]
        claim_tiles.build(_tile_slugs, "site", stale=STALE, today=TODAY)
    except Exception as e:
        print("[build_all] claim tiles skipped:", str(e)[:160])
    # Claim watch: expiring-soon (from today's good-to dates) + recently-dropped
    # (snapshot diff vs the committed registry). Same province set as the tiles.
    try:
        import claim_watch
        _watch_slugs = [r["slug"] for r in REGIONS_SITE
                        if os.path.exists(os.path.join("data", r["slug"], "claims.parquet"))
                        and r["slug"] not in STALE]     # never diff an old snapshot as "dropped"
        claim_watch.run(_watch_slugs, "site")
    except Exception as e:
        print("[build_all] claim watch skipped:", str(e)[:160]); traceback.print_exc()
    # Public claims API (/api/v1): vector tiles, per-claim lookup, bulk CSV, manifests,
    # docs + map examples — built from the claim tiles above. Must never break the
    # build: the site deploys with or without it.
    try:
        import build_api
        build_api.build("site", "api_static")
    except Exception as e:
        print("[build_all] claims API skipped:", str(e)[:160]); traceback.print_exc()
    import build_priority
    build_priority.build("site", regions_site)         # index.html (front page)
    build_site.build("site", regions_site + info_regions)   # regions.html hub + CSV/XLSX

    # daily email digest across every live region
    import json as _json
    metric = {r["slug"]: r["metric_crs"] for r in [
        {"slug": "bc", "metric_crs": "EPSG:3005"}, {"slug": "on", "metric_crs": "EPSG:3161"},
        {"slug": "yk", "metric_crs": "EPSG:3579"}] + [
        {"slug": p["slug"], "metric_crs": p["metric_crs"]} for p in PROVINCES] + [
        {"slug": "qc", "metric_crs": "EPSG:3978"}, {"slug": "nu", "metric_crs": "EPSG:3978"}]}
    name = {r["slug"]: r["name"] for r in REGIONS_SITE}
    # Route the drill bank's FRESH, geolocated releases into each region's
    # news_items.json so the daily email's edge plays reflect current drilling
    # (the bank is filled by drillbank.yml/miningnewsterminal.yml). Without this
    # the email falls back to the 1-3 yr lagging government drill layers and
    # repeats the same plays for days. Non-fatal: a failure just leaves the
    # government layers as the fallback.
    # Re-geolocate banked collars FIRST (repair is idempotent) so US projects that
    # were wrongly snapped into a Canadian province land back in the US and drop
    # out of the Canadian email/radar, and so the bridge below sees correct coords.
    try:
        from newswire import run as _nw_run
        _nw_run.repair()
    except Exception as e:
        print("[build_all] pre-bridge drill repair skipped:", str(e)[:160])
    _mnt_extra = None
    try:
        import mnt_drills
        _mnt_rows = mnt_drills.collect(days=3)
        # open ground along the drilled property's boundary, measured at the place
        # with each province's full claim fabric (regions whose build is live)
        mnt_drills.open_ground(_mnt_rows, [{"slug": sl, "dir": f"data/{sl}",
                                            "metric_crs": metric.get(sl, "EPSG:3978")} for sl in live])
        _mnt_extra = mnt_drills.news_items(_mnt_rows)
    except Exception as e:
        print("[build_all] MiningNewsTerminal drill pull skipped:", str(e)[:160])
    try:
        import drillbank_news
        drillbank_news.build(live, extra=_mnt_extra)
    except Exception as e:
        print("[build_all] drillbank->news_items bridge skipped:", str(e)[:160])
    email = {"generated": TODAY, "site": "https://jaydeepdive.github.io/closeology/", "regions": []}
    for slug in live:
        d = f"data/{slug}"
        news = f"site/news_{slug}.json" if slug != "bc" else "site/news.json"
        try:
            dp = daily.payload(d, metric.get(slug, "EPSG:3978"), news)
        except Exception:
            continue
        import digest
        flagged = [f["properties"] for f in dp["lead_feats"]
                   if f["properties"]["near_a"] or f["properties"]["near_b"]]
        flagged.sort(key=lambda p: -p.get("score", 0))
        # coalesce the per-cell drop rows into the PROPERTIES that were dropped,
        # and give every lead a map deep-link so it can actually be looked at
        dropped_props = digest.group_dropped(dp.get("dropped", []), slug)
        for lf in dp["lead_feats"]:
            p = lf["properties"]
            c = lf["geometry"]["coordinates"]
            p["lat"], p["lon"] = c[1], c[0]
            p["map_url"] = digest.map_url(slug, c[1], c[0], zoom=12,
                                          label=p.get("name"), kind="lead")
        flagged = [f["properties"] for f in dp["lead_feats"]
                   if f["properties"]["near_a"] or f["properties"]["near_b"]]
        flagged.sort(key=lambda p: -p.get("score", 0))
        for e in dp.get("edges", []):
            ll = e.get("lat"), e.get("lon")
            if ll[0] is not None and ll[1] is not None:
                # a news-release play links to the DRILL view (shows the company's
                # staked block, who holds the ground within ~6 km, and the open,
                # stakeable cells); government-DB plays keep the generic edge pin.
                _kind = "drill" if e.get("source") == "News release" else "edge"
                e["map_url"] = digest.map_url(slug, ll[0], ll[1], zoom=12,
                                              label=e.get("company") or e.get("property"), kind=_kind)
        # The opportunity feed shows ONLY plays with real open, stakeable ground.
        # Fresh drilling that is fully surrounded by staked claims (open_ha == 0) is
        # NOT a staking opportunity, so it is excluded here regardless of how good the
        # intercept is (it still lives in the full drill bank / drill_radar). This is
        # why fully-staked plays like Evergold no longer appear as "act now" edges.
        edges_all = [e for e in dp.get("edges", []) if (e.get("open_ha") or 0) > 0]
        email["regions"].append({"slug": slug, "name": name.get(slug, slug.upper()),
                                 "labels": dp["labels"], "counts": dp["counts"],
                                 "map": f"https://jaydeepdive.github.io/closeology/{slug}.html",
                                 "radar": "https://jaydeepdive.github.io/closeology/radar.html",
                                 "edges": edges_all[:40],
                                 "edge_counts": dp.get("edge_counts", {"n": 0, "hot": 0, "open_ha": 0}),
                                 "leads": flagged[:20],
                                 "dropped_properties": dropped_props[:25],
                                 "dropped": dp.get("dropped", [])[:25]})
    # short, ranked teaser for the email (a handful of one-liners across all
    # regions + a link to the radar for the rest) so the email can't be a wall
    import digest as _digest
    email["top"] = _digest.build_top(email["regions"], site=email["site"])
    try:
        import claim_watch as _cw
        email["watch"] = _cw.email_summary("site", site_url=email["site"])
    except Exception as _e:
        print("[build_all] email watch summary skipped:", str(_e)[:100])
    try:
        import build_email as _be
        _be.build(email, "site")          # deterministic daily_email.html + email_subject
    except Exception as _e:
        print("[build_all] daily email render skipped:", str(_e)[:120])
    _json.dump(email, open("site/daily_email.json", "w"))
    import build_radar
    build_radar.build(email, "site")                   # radar.html cross-Canada overview

    # Drill Radar page + MineModelingPro tables are built from the shared bank
    # (data/keep/drillbank.sqlite). The bank is FILLED by a separate scheduled
    # workflow (.github/workflows/drillbank.yml) on rotating runner IPs — the wires
    # rate-limit datacenter crawlers, so collection is decoupled from the site build
    # and can never stall it. Here we only render what's already banked.
    try:
        from newswire import radar as nw_radar
        from newswire import run as nw_run
        nw_run.repair()          # snap wrong-zone collars into their real province + relabel
        nw_radar.build("site")
        # MMP is now its own repo (jaydeepdive/minemodelingpro); it builds itself.
    except Exception as e:
        print("[build_all] drill radar render skipped:", str(e)[:160])
    tot_edges = sum(len(r["edges"]) for r in email["regions"])
    print(f"[build_all] done ({', '.join(live)}) + daily_email.json ({tot_edges} edge plays)")


if __name__ == "__main__":
    main()
