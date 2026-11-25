"""Explore map = ONE unified all-Canada map of every opportunity. Every
jurisdiction's leads on a single filterable layer (colour by dominant metal,
sized by score); clicking a lead opens its FULL detail in the sidebar (the same
data as the priority page) and draws its actual open, stakeable ground on the
map automatically."""
import os
import re
import json
import shutil
import geopandas as gpd
from shapely.geometry import mapping
import site_theme as T
from build_priority import _load as load_leads, GROUPS
from config import METAL_COLOR, METAL_ORDER

VEN = os.path.join(os.path.dirname(__file__), "vendor")


def _r(p):
    return open(os.path.join(VEN, p)).read()


def _borders(regions_cfg):
    feats, labels, bboxes = [], [], {}
    for rc in regions_cfg:
        bp = os.path.join("data", "keep", f"{rc['slug']}_boundary.parquet")
        if not os.path.exists(bp):
            continue
        try:
            g = gpd.read_parquet(bp).to_crs(4326)
            geom = g.geometry.union_all() if hasattr(g.geometry, "union_all") else g.geometry.unary_union
            simp = geom.simplify(0.03)
            feats.append({"type": "Feature", "properties": {"n": rc["name"]}, "geometry": mapping(simp)})
            c = simp.representative_point()
            labels.append({"n": rc["slug"].upper(), "lat": round(c.y, 4), "lon": round(c.x, 4)})
            mnx, mny, mxx, mxy = simp.bounds
            bboxes[rc["slug"].lower()] = [round(mny, 3), round(mnx, 3), round(mxy, 3), round(mxx, 3)]  # [s,w,n,e]
        except Exception:
            continue
    return {"type": "FeatureCollection", "features": feats}, labels, bboxes


def build(regions_cfg, html_path):
    site_dir = os.path.dirname(html_path) or "site"
    leads = []
    claim_regions = []
    jname = {}
    for rc in regions_cfg:
        csv = os.path.join(rc["dir"], "out", "leads.csv")
        if not (rc.get("live") and os.path.exists(csv)):
            continue
        juris = rc["slug"].upper()
        jname[juris] = rc["name"]
        for p in load_leads(csv, juris):
            if not p.get("lat") or not p.get("lon"):
                continue
            p["id"] = juris + "_" + str(p.get("lead_id"))
            p["region"] = rc["slug"].lower()
            leads.append(p)
        oc = os.path.join(rc["dir"], "out", "opencells.geojson")
        if os.path.exists(oc):
            shutil.copy(oc, os.path.join(site_dir, f"{rc['slug'].lower()}_opencells.geojson"))
        cn = os.path.join(rc["dir"], "out", "claims_near.geojson")
        if os.path.exists(cn):
            shutil.copy(cn, os.path.join(site_dir, f"{rc['slug'].lower()}_claims_near.geojson"))
            claim_regions.append(rc["slug"].lower())
    leads.sort(key=lambda x: -x["score"])

    counts_j, counts_m = {}, {}
    for l in leads:
        counts_j[l["juris"]] = counts_j.get(l["juris"], 0) + 1
        counts_m[l["dmetal"]] = counts_m.get(l["dmetal"], 0) + 1
    jopts = ['<option value="all">All jurisdictions ({0})</option>'.format(len(leads))]
    for j in sorted(counts_j, key=lambda x: -counts_j[x]):
        jopts.append('<option value="{0}">{1} ({2})</option>'.format(j, jname.get(j, j), counts_j[j]))
    order = {m: i for i, m in enumerate(METAL_ORDER)}

    def _gc(g):
        return sum(counts_m.get(m, 0) for m in g)
    mopts = ['<option value="all">All metals ({0})</option>'.format(len(leads)),
             '<optgroup label="Groups">',
             '<option value="prec">Precious — Au, Ag, PGE ({0})</option>'.format(_gc(GROUPS["prec"])),
             '<option value="base">Base — Cu, Pb, Zn, Ni, Sn ({0})</option>'.format(_gc(GROUPS["base"])),
             '<option value="crit">Critical / specialty ({0})</option>'.format(_gc(GROUPS["crit"])),
             '</optgroup><optgroup label="Single metal">']
    for m in sorted(counts_m, key=lambda x: (order.get(x, 99), -counts_m[x])):
        mopts.append('<option value="{0}">{0} ({1})</option>'.format(m, counts_m[m]))
    mopts.append("</optgroup>")

    borders, blabels, rbboxes = _borders(regions_cfg)
    html = TEMPLATE.format(
        fonts=T.FONTS, theme_css=T.THEME_CSS, header=T.header("app.html"),
        leaflet_css=_r("leaflet.css"), mc_css=_r("mc.css") + _r("mcd.css"),
        leaflet_js=_r("leaflet.js"), mc_js=_r("mc.js"),
        leads_json=json.dumps(leads, separators=(",", ":")),
        metal_color=json.dumps(METAL_COLOR),
        groups_json=json.dumps({k: sorted(v) for k, v in GROUPS.items()}),
        borders_json=json.dumps(borders, separators=(",", ":")),
        blabels_json=json.dumps(blabels, separators=(",", ":")),
        regionbbox_json=json.dumps(rbboxes, separators=(",", ":")),
        claim_regions_json=json.dumps(claim_regions),
        jopts="".join(jopts), mopts="".join(mopts),
    )
    open(html_path, "w").write(html)
    body = html
    for pat in [r'<!DOCTYPE html>', r'<html[^>]*>', r'</html>', r'<head>', r'</head>',
                r'<body>', r'</body>', r'<meta[^>]*>', r'<title>.*?</title>']:
        body = re.sub(pat, '', body, flags=re.I | re.S)
    open(html_path.replace('.html', '_artifact.html'), "w").write(body.strip())
    print(f"[app] {html_path} ({os.path.getsize(html_path)//1024} KB) — {len(leads)} leads, one unified map")


TEMPLATE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Explore map · Project Closeology</title>
{fonts}
<style>{leaflet_css}</style><style>{mc_css}</style>
<script>{leaflet_js}</script><script>{mc_js}</script>
<style>{theme_css}
html,body{{height:100%;}} body{{display:flex;flex-direction:column;height:100vh;overflow:hidden;}}
#app{{display:flex;flex:1;min-height:0;}}
#map{{flex:1;height:100%;}}
#side{{width:420px;max-width:44vw;background:#fff;border-left:1px solid var(--line);display:flex;flex-direction:column;min-height:0;}}
.filters{{padding:11px 14px;border-bottom:1px solid var(--line);display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:8px;}}
.filters .fsel{{display:flex;flex-direction:column;gap:4px;min-width:0;}} .filters .fsel.wide{{grid-column:1/3;}}
.filters label{{font-size:10px;text-transform:uppercase;letter-spacing:.5px;color:var(--mut);font-weight:700;}}
.filters input,.filters select{{width:100%;min-width:0;height:36px;padding:0 10px;border:1px solid var(--line);border-radius:8px;font-size:13.5px;background:#fff;color:var(--ink);}}
.filters input[type=range]{{height:auto;padding:0;border:0;}}
.cnt{{padding:7px 14px;color:var(--mut);font-size:12.5px;border-bottom:1px solid var(--line);}}
#list{{flex:1;overflow:auto;}}
.row{{padding:9px 14px;border-bottom:1px solid var(--line);cursor:pointer;display:flex;gap:10px;align-items:baseline;}}
.row:hover{{background:var(--panel);}} .row.sel{{background:#fdeaea;}}
.row .sc{{font-family:'Bitter',serif;font-weight:800;color:var(--red);min-width:26px;}}
.row .nm{{font-weight:600;font-size:13.5px;}} .row .mt{{color:var(--mut);font-size:11.5px;margin-top:2px;}}
.jp{{font-size:9.5px;font-weight:700;padding:1px 6px;border-radius:10px;background:var(--chip);color:#333;margin-left:5px;}}
/* detail panel */
#detail{{flex:1;overflow:auto;display:none;}}
.dback{{position:sticky;top:0;background:#fff;border-bottom:1px solid var(--line);padding:9px 14px;font-size:13px;font-weight:600;color:var(--red);cursor:pointer;z-index:2;}}
.dhd{{padding:14px 16px 6px;}} .dhd .dn{{font-family:'Bitter',serif;font-weight:800;font-size:20px;line-height:1.1;}}
.dhd .dsub{{color:var(--mut);font-size:12.5px;margin-top:3px;}}
.pill{{font-size:10px;font-weight:700;padding:2px 8px;border-radius:20px;margin-left:6px;vertical-align:middle;}}
.p-open{{background:#e7f6ec;color:#127a3a;}} .p-hard{{background:#fff4e5;color:#9a5b00;}}
.dscore{{display:inline-block;font-family:'Bitter',serif;font-weight:800;font-size:22px;color:var(--red);}}
.chips{{padding:0 16px 6px;}} .chip{{display:inline-block;background:var(--chip);color:#2d3748;font-size:11px;font-weight:600;padding:2px 8px;border-radius:6px;margin:2px 5px 2px 0;}}
.sec{{padding:10px 16px;border-top:1px solid var(--line);}}
.sechd{{font-size:10.5px;letter-spacing:1px;text-transform:uppercase;color:var(--mut);font-weight:700;margin-bottom:7px;}}
.fact{{margin:5px 0;font-size:13px;}} .fact .k{{color:var(--mut);font-weight:600;display:inline-block;min-width:92px;}}
.prow{{display:flex;gap:9px;align-items:baseline;margin:4px 0;font-size:12.5px;}}
.pbadge{{flex:0 0 auto;font-family:'Bitter',serif;font-weight:800;color:var(--red);min-width:30px;}}
.prow .pl{{font-weight:600;}} .prow .pn{{color:var(--mut);}}
.ground{{background:#eafaf0;border:1px solid #b7e4c7;border-radius:8px;padding:9px 11px;font-size:12.5px;color:#155e34;margin:0 16px 10px;}}
.intercept{{font-size:12px;padding:5px 9px;margin-top:5px;background:#f0f9f4;border-left:3px solid #127a3a;border-radius:0 6px 6px 0;}}
.prodbox{{font-size:12px;background:#fbf6ef;border-left:3px solid #9a5b00;padding:6px 9px;border-radius:0 6px 6px 0;margin-top:6px;}}
.dbtn{{display:inline-block;background:var(--red);color:#fff;font-size:12.5px;font-weight:600;padding:7px 13px;border-radius:8px;margin:2px 16px 14px;}} .dbtn:hover{{text-decoration:none;opacity:.92;}}
.legend{{background:rgba(255,255,255,.95);padding:7px 9px;border-radius:8px;font-size:10.5px;line-height:1.5;border:1px solid var(--line);max-width:160px;}}
.legend i{{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:5px;vertical-align:-1px;}}
.own{{font-weight:600;color:var(--ink);}}
.claimtip{{font-size:11.5px;line-height:1.35;}}
.drillctl button{{font:600 12px/1 'Roboto',sans-serif;background:#fff;border:1px solid var(--line);border-radius:8px;padding:7px 11px;cursor:pointer;box-shadow:0 1px 4px rgba(0,0,0,.12);}}
.drillctl button.on{{background:#ff7a00;color:#fff;border-color:#c85f00;}}
/* layer-switcher icon (Leaflet's PNG isn't bundled, it showed as a blank white box) */
.leaflet-control-layers-toggle{{background-image:none!important;width:36px!important;height:36px!important;}}
.leaflet-control-layers-toggle::after{{content:"\1F5FA";display:block;text-align:center;font-size:18px;line-height:36px;}}
.legend .lgh{{font-weight:700;cursor:pointer;user-select:none;}}
.legend .lgh::after{{content:" \25BE";color:var(--mut);}}
.legend.closed .lgh::after{{content:" \25B8";}}
.legend.closed .lgb{{display:none;}}
.chipstrip{{position:absolute;top:8px;left:8px;right:54px;z-index:1000;display:flex;gap:6px;overflow-x:auto;-webkit-overflow-scrolling:touch;scrollbar-width:none;padding:2px;}}
.chipstrip::-webkit-scrollbar{{display:none;}}
.chipstrip button{{flex:0 0 auto;white-space:nowrap;margin:0!important;font:600 12px/1 'Roboto',sans-serif;background:#fff;border:1px solid var(--line);border-radius:16px;padding:8px 11px;box-shadow:0 1px 4px rgba(0,0,0,.18);color:var(--ink);}}
.chipstrip button.on{{background:#ff7a00;color:#fff;border-color:#c85f00;}}
.drillctl:empty{{display:none;}}
@media(max-width:820px){{
 html,body{{height:auto;}}
 body{{display:block;height:auto;min-height:100%;overflow-x:hidden;overflow-y:auto;}}
 #app{{display:block;}}
 #map{{height:68vh;height:68dvh;min-height:320px;}}
 #side{{width:100%;max-width:100%;height:auto;border-left:0;border-top:1px solid var(--line);}}
 #list,#detail{{overflow:visible;}}
 .dback{{top:var(--hdrh,0px);}}
 #detail{{scroll-margin-top:var(--hdrh,0px);}}
 .legend{{font-size:11px;max-width:200px;}}
 .filters input,.filters select{{font-size:16px;height:40px;}}   /* 16px stops iOS zooming on focus */
 .row{{padding:11px 14px;}}
}}
</style></head><body>
{header}
<div id="app">
  <div id="map"></div>
  <div id="side">
    <div class="filters">
      <div class="fsel wide"><label>Search</label><input id="q" placeholder="Name, metal, community…"/></div>
      <div class="fsel"><label>Jurisdiction</label><select id="jsel">{jopts}</select></div>
      <div class="fsel"><label>Dominant metal</label><select id="msel">{mopts}</select></div>
      <div class="fsel wide"><label>Minimum score: <span id="sv">0</span></label>
        <input id="sc" type="range" min="0" max="90" value="0" step="5"></div>
    </div>
    <div class="cnt" id="cnt"></div>
    <div id="list"></div>
    <div id="detail"></div>
  </div>
</div>
<script>
const LEADS={leads_json}, MC={metal_color}, GROUPS={groups_json};
const BORDERS={borders_json}, BLABELS={blabels_json};
const BY={{}}; LEADS.forEach(p=>BY[p.id]=p);
const esc=s=>(s==null?'':String(s)).replace(/[&<>]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;'}}[c]));
const col=m=>MC[m]||'#8091a5';
const topo=L.tileLayer('https://{{s}}.tile.opentopomap.org/{{z}}/{{x}}/{{y}}.png',{{maxZoom:17,attribution:'&copy; OpenTopoMap'}});
const osm=L.tileLayer('https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png',{{maxZoom:19,attribution:'&copy; OpenStreetMap'}});
const IS_PHONE=window.matchMedia('(max-width:820px)').matches;
if(IS_PHONE){{ const tb=document.querySelector('.topbar'); const setH=()=>document.documentElement.style.setProperty('--hdrh',(tb?tb.offsetHeight:0)+'px'); setH(); addEventListener('resize',setH); }}
const map=L.map('map',{{layers:[topo],preferCanvas:true,zoomControl:!IS_PHONE}}).setView([58,-96],IS_PHONE?3:4);
// Claim/coverage vectors draw in a LOWER pane so the opportunity (lead) markers
// stay ON TOP and clickable. Lead markers use an SVG renderer, whose empty area
// passes pointer events THROUGH to the claim canvas below — so claim hover
// tooltips still work where no lead marker sits on top.
map.createPane('claims'); map.getPane('claims').style.zIndex=410;   // above the base overlay canvas
map.createPane('leads');  map.getPane('leads').style.zIndex=420;    // leads on top, clickable
const claimRenderer=L.canvas({{pane:'claims',padding:0.5}});
const leadRenderer=L.svg({{pane:'leads',padding:0.5}});
map.on('moveend',()=>{{if(drawClaims)drawClaims();}});
L.control.layers({{'Topographic':topo,'Street':osm}}).addTo(map);
L.geoJSON(BORDERS,{{interactive:false,style:{{color:'#334155',weight:1.4,opacity:.6,fill:false,dashArray:'4 3'}}}}).addTo(map);
L.layerGroup(BLABELS.map(b=>L.marker([b.lat,b.lon],{{interactive:false,icon:L.divIcon({{className:'',html:`<span style="font:700 11px Bitter,serif;color:#475569;text-shadow:0 0 3px #fff,0 0 3px #fff">${{b.n}}</span>`}})}}))).addTo(map);
const cluster=L.markerClusterGroup({{chunkedLoading:true,maxClusterRadius:48,disableClusteringAtZoom:9}});
map.addLayer(cluster);
let groundLayer=null, claimLayer=null, selMarker=null, selId=null, claimPts=null, drawClaims=null;
// ---- persistent "Staked claims" layer: every claim block in the CURRENT view,
// at any zoom (>=8), loaded per region on demand and capped for rendering speed.
const REGION_BBOX={regionbbox_json};
const CLAIM_REGIONS={claim_regions_json};
let claimsOn=true, claimAllLayer=null, claimCache={{}}, claimLoading={{}};   // staked ground visible by default
async function _loadClaims(slug){{
  if(claimCache[slug]) return claimCache[slug];
  if(claimLoading[slug]) return null;
  claimLoading[slug]=true;
  try{{
    const r=await fetch(slug+'_claims_near.geojson');
    const d=r.ok?await r.json():{{features:[]}};
    const pts=[];
    for(const f of (d.features||[])){{
      const g=f.geometry; if(!g) continue;
      let c=g.coordinates; while(Array.isArray(c)&&Array.isArray(c[0])) c=c[0];
      if(!(Array.isArray(c)&&c.length>=2)) continue;
      pts.push({{lat:c[1],lng:c[0],pr:f.properties||{{}}}});
    }}
    claimCache[slug]=pts;
  }}catch(e){{ claimCache[slug]=[]; }}
  claimLoading[slug]=false;
  return claimCache[slug];
}}
function _regionsInView(){{
  const b=map.getBounds(), out=[];
  for(const slug of CLAIM_REGIONS){{
    const bb=REGION_BBOX[slug]; if(!bb) continue;
    if(b.getSouth()<=bb[2] && b.getNorth()>=bb[0] && b.getWest()<=bb[3] && b.getEast()>=bb[1]) out.push(slug);
  }}
  return out;
}}
async function drawAllClaims(){{
  const btn=document.getElementById('claimbtn');
  if(!claimsOn){{ if(claimAllLayer){{map.removeLayer(claimAllLayer);claimAllLayer=null;}} return; }}
  if(map.getZoom()<8){{
    if(claimAllLayer){{map.removeLayer(claimAllLayer);claimAllLayer=null;}}
    if(btn) btn.textContent='⛏ Staked claims — zoom in';
    return;
  }}
  if(btn) btn.textContent='⛏ Loading claims…';
  const inview=_regionsInView();
  await Promise.all(inview.map(_loadClaims));
  if(!claimsOn) return;
  if(claimAllLayer){{map.removeLayer(claimAllLayer);claimAllLayer=null;}}
  const b=map.getBounds(), grp=L.layerGroup(); let shown=0; const CAP=6000;
  for(const slug of inview){{
    for(const q2 of (claimCache[slug]||[])){{
      if(!b.contains([q2.lat,q2.lng])) continue;
      const pr=q2.pr, own=(pr.owner||'').replace(/\s*-\s*100%$/,'').trim();
      const dLa=0.0024, dLo=0.0024/Math.max(0.2,Math.cos(q2.lat*Math.PI/180));
      const mk=L.rectangle([[q2.lat-dLa/2,q2.lng-dLo/2],[q2.lat+dLa/2,q2.lng+dLo/2]],{{color:'#6b4e0a',weight:.9,opacity:.95,fillColor:'#f2b50a',fillOpacity:.55}});
      const tip=`${{own?'<b>'+esc(own)+'</b><br>':''}}${{pr.cname?esc(pr.cname)+' ':''}}${{pr.claim?'#'+esc(pr.claim):''}}${{pr.staked?'<br>staked '+esc(pr.staked):''}}${{pr.expiry?'<br>good to '+esc(pr.expiry):''}}`;
      if(tip.trim()) mk.bindTooltip(tip,{{sticky:true,direction:'top',className:'claimtip'}});
      grp.addLayer(mk); if(++shown>=CAP) break;
    }}
    if(shown>=CAP) break;
  }}
  claimAllLayer=grp.addTo(map);
  if(btn) btn.textContent = shown>=CAP ? ('⛏ Staked claims ('+CAP+'+)') : ('⛏ Staked claims ('+shown+')');
}}
// ---- REAL claim-polygon tiles: load the actual boundaries for the current
// viewport so the map shows true claim BLOCKS (not centroid dots), refreshed as
// you pan/zoom. One geographic 0.5-deg tile set across every province.
let claimTileIdx=null, claimTileCache={{}}, claimTileLayer=null;
async function _claimTileIdx(){{
  if(claimTileIdx) return claimTileIdx;
  try{{ const r=await fetch('claimtiles/index.json'); claimTileIdx = r.ok ? await r.json() : {{t:0.5,tiles:[]}}; }}
  catch(e){{ claimTileIdx={{t:0.5,tiles:[]}}; }}
  claimTileIdx._set = new Set(claimTileIdx.tiles||[]);
  return claimTileIdx;
}}
async function drawClaimTiles(){{
  const btn=document.getElementById('claimbtn');
  if(!claimsOn){{ if(claimTileLayer){{map.removeLayer(claimTileLayer);claimTileLayer=null;}} return; }}
  const idx=await _claimTileIdx(); const T=idx.t||0.5; const b=map.getBounds();
  const ix0=Math.floor(b.getWest()/T), ix1=Math.floor(b.getEast()/T);
  const iy0=Math.floor(b.getSouth()/T), iy1=Math.floor(b.getNorth()/T);
  const need=[];
  for(let ix=ix0;ix<=ix1;ix++){{ for(let iy=iy0;iy<=iy1;iy++){{ const k=ix+'_'+iy; if(idx._set.has(k)) need.push(k); }} }}
  if(btn) btn.textContent='⛏ Loading claims…';
  await Promise.all(need.map(async k=>{{ if(claimTileCache[k]) return; try{{ const r=await fetch('claimtiles/'+k+'.geojson'); claimTileCache[k]= r.ok? await r.json():{{features:[]}}; }}catch(e){{ claimTileCache[k]={{features:[]}}; }} }}));
  if(!claimsOn || map.getZoom()<8) return;            // view changed while loading
  if(claimTileLayer){{map.removeLayer(claimTileLayer);claimTileLayer=null;}}
  const feats=[], seen=new Set();   // render EVERY distinct claim polygon in view
  for(const k of need){{ const d=claimTileCache[k]; if(!d) continue;
    for(const f of (d.features||[])){{
      // Dedup only true cross-tile duplicates of the SAME polygon. The tenure id is
      // NOT unique per polygon in every province (Yukon cells share a claim number),
      // so key on id + the polygon's first vertex instead of id alone.
      let cc=f.geometry&&f.geometry.coordinates;
      try{{ while(Array.isArray(cc[0])) cc=cc[0]; }}catch(e){{ cc=null; }}
      const key=((f.properties&&f.properties.c)||'')+'@'+(cc?cc[0].toFixed(4)+','+cc[1].toFixed(4):String(seen.size));
      if(seen.has(key)) continue; seen.add(key); feats.push(f);
    }}
  }}
  const shown=feats.length;
  claimTileLayer=L.geoJSON({{type:'FeatureCollection',features:feats}},{{
    renderer:claimRenderer,
    style:{{color:'#2a1f00',weight:1,opacity:.95,fillColor:'#f4b400',fillOpacity:.5}},
    onEachFeature:(f,l)=>{{ const p=f.properties||{{}}; const own=(p.o||'').replace(/\s*-?\s*100%$/,'').trim();
      const tip=(own?'<b>'+esc(own)+'</b><br>':'')+(p.c?'claim #'+esc(p.c):'')+(p.e?'<br><span style="color:#555">good to '+esc((''+p.e).slice(0,10))+'</span>':'');
      if(tip.trim()) l.bindTooltip(tip,{{sticky:true,direction:'top',className:'claimtip'}}); }}
  }}).addTo(map);
  if(btn) btn.textContent = '⛏ Staked claims ('+shown+')';
}}
// staked-AREA overview for zoomed-out views: fixed-PIXEL marks (so they stay
// visible when the polygons would shrink to nothing), one per ~5 km staked cell.
let covData=null, covLayer=null;
async function _cov(){{
  if(covData) return covData;
  try{{ const r=await fetch('claim_coverage.geojson'); covData = r.ok ? await r.json() : {{features:[]}}; }}
  catch(e){{ covData={{features:[]}}; }}
  return covData;
}}
async function drawCoverage(){{
  const btn=document.getElementById('claimbtn');
  if(!claimsOn){{ if(covLayer){{map.removeLayer(covLayer);covLayer=null;}} return; }}
  const d=await _cov();
  if(!claimsOn || map.getZoom()>=8 || map.getZoom()<6){{ if(covLayer){{map.removeLayer(covLayer);covLayer=null;}} if(btn&&map.getZoom()<6) btn.textContent='⛏ Staked claims — zoom in'; return; }}
  const b=map.getBounds(); const feats=[]; let shown=0; const CAP=80000;
  for(const f of (d.features||[])){{ const c=f.geometry.coordinates; if(!b.contains([c[1],c[0]])) continue; feats.push(f); if(++shown>=CAP) break; }}
  if(covLayer){{map.removeLayer(covLayer);covLayer=null;}}
  const z=map.getZoom(); const rad = z>=9?4:(z>=7?3:2);
  covLayer=L.geoJSON({{type:'FeatureCollection',features:feats}},{{
    renderer:claimRenderer,
    pointToLayer:(f,ll)=>L.circleMarker(ll,{{radius:rad,color:'#4a3500',weight:.4,opacity:.9,fillColor:'#f4b400',fillOpacity:.9}})
  }}).addTo(map);
  if(btn) btn.textContent='⛏ Staked areas ('+shown+') — zoom in for boundaries';
}}
// choose the staked-claims rendering by zoom: real polygon BLOCKS up close (>=10),
// a light centroid overview when a bit zoomed out (8-9), a hint below that.
function refreshClaims(){{
  const btn=document.getElementById('claimbtn');
  if(!claimsOn){{ if(claimTileLayer){{map.removeLayer(claimTileLayer);claimTileLayer=null;}} if(claimAllLayer){{map.removeLayer(claimAllLayer);claimAllLayer=null;}} if(covLayer){{map.removeLayer(covLayer);covLayer=null;}} if(btn) btn.textContent='⛏ Staked claims'; return; }}
  const z=map.getZoom();
  if(z>=8){{ if(covLayer){{map.removeLayer(covLayer);covLayer=null;}} drawClaimTiles(); }}
  else {{ if(claimTileLayer){{map.removeLayer(claimTileLayer);claimTileLayer=null;}} drawCoverage(); }}
}}
const claimCtl=L.control({{position:'topright'}});
claimCtl.onAdd=function(){{
  const d=L.DomUtil.create('div','drillctl');
  d.innerHTML='<button id=claimbtn class="'+(claimsOn?'on':'')+'">⛏ Staked claims</button>';
  L.DomEvent.disableClickPropagation(d);
  d.querySelector('button').onclick=function(){{
    claimsOn=!claimsOn;
    const btn=document.getElementById('claimbtn'); if(btn) btn.classList.toggle('on',claimsOn);
    if(claimsOn){{ refreshClaims(); }}
    else {{ if(claimAllLayer){{map.removeLayer(claimAllLayer);claimAllLayer=null;}} if(claimTileLayer){{map.removeLayer(claimTileLayer);claimTileLayer=null;}} if(covLayer){{map.removeLayer(covLayer);covLayer=null;}} if(btn) btn.textContent='⛏ Staked claims'; }}
  }};
  return d;
}};
claimCtl.addTo(map);
map.on('moveend',function(){{ if(claimsOn) refreshClaims(); }});

// ---- CLAIM WATCH overlays: expiring-soon (<=7d) and recently-dropped (30d).
// Points render in the 'leads' pane (SVG) so they sit above the claim canvas and
// are hoverable/clickable; both default OFF to keep the map uncluttered.
let expOn=false, dropOn=false, expLayer=null, dropLayer=null, expData=null, dropData=null;
async function _loadJSON(u){{ try{{ const r=await fetch(u); return r.ok? await r.json():{{features:[]}}; }}catch(e){{ return {{features:[]}}; }} }}
function _expColor(p){{ const d=p.days_to_expiry; if(d===null||d===undefined) return '#e4572e'; if(d<0) return '#b00020'; if(d<=2) return '#e4572e'; return '#f59e0b'; }}
async function drawExpiring(){{
  const btn=document.getElementById('expbtn');
  if(!expOn){{ if(expLayer){{map.removeLayer(expLayer);expLayer=null;}} if(btn) btn.textContent='⏳ Expiring <7d'; return; }}
  if(!expData) expData=await _loadJSON('expiring.geojson');
  if(expLayer){{map.removeLayer(expLayer);expLayer=null;}}
  const feats=(expData.features||[]);
  expLayer=L.geoJSON({{type:'FeatureCollection',features:feats}},{{
    renderer:leadRenderer, pane:'leads',
    pointToLayer:(f,ll)=>L.circleMarker(ll,{{radius:6,color:'#3a0a0a',weight:1,fillColor:_expColor(f.properties),fillOpacity:.95}}),
    onEachFeature:(f,l)=>{{ const p=f.properties||{{}}; const d=p.days_to_expiry;
      const when = (d===null||d===undefined)?'good-to date unknown':(d<0?('past good-to by '+(-d)+'d — may lapse'):('expires in '+d+' day'+(d===1?'':'s')));
      const own=(p.owner||'').replace(/\s*-?\s*100%$/,'').trim();
      const anni=p.anniversary?'<br><span style="color:#888">(territorial anniversary date — grace period may apply)</span>':'';
      l.bindTooltip((own?'<b>'+esc(own)+'</b><br>':'')+'claim #'+esc(p.tid)+' · '+esc(p.prov)+'<br><b style="color:'+_expColor(p)+'">'+esc(when)+'</b>'+(p.expiry?'<br>good to '+esc(p.expiry):'')+(p.area_ha?'<br>'+esc(p.area_ha)+' ha':'')+anni,
        {{sticky:true,direction:'top',className:'claimtip'}}); }}
  }}).addTo(map);
  if(btn) btn.textContent='⏳ Expiring <7d ('+feats.length+')';
}}
async function drawDropped(){{
  const btn=document.getElementById('dropbtn');
  if(!dropOn){{ if(dropLayer){{map.removeLayer(dropLayer);dropLayer=null;}} if(btn) btn.textContent='🔓 Just dropped (30d)'; return; }}
  if(!dropData) dropData=await _loadJSON('dropped.geojson');
  if(dropLayer){{map.removeLayer(dropLayer);dropLayer=null;}}
  const feats=(dropData.features||[]);
  dropLayer=L.geoJSON({{type:'FeatureCollection',features:feats}},{{
    renderer:leadRenderer, pane:'leads',
    pointToLayer:(f,ll)=>L.circleMarker(ll,{{radius:6,color:'#064e1f',weight:1,fillColor:'#17b26a',fillOpacity:.95}}),
    onEachFeature:(f,l)=>{{ const p=f.properties||{{}}; const own=(p.owner||'').replace(/\s*-?\s*100%$/,'').trim();
      l.bindTooltip('<b style="color:#0a7a3d">JUST OPENED</b><br>'+(own?'was: <b>'+esc(own)+'</b><br>':'')+'claim #'+esc(p.tid)+' · '+esc(p.prov)+(p.drop_after?'<br>active until ~'+esc(p.drop_after):'')+(p.area_ha?'<br>'+esc(p.area_ha)+' ha':'')+'<br><span style="color:#888">no longer in the registry — verify before staking</span>',
        {{sticky:true,direction:'top',className:'claimtip'}}); }}
  }}).addTo(map);
  if(btn) btn.textContent='🔓 Just dropped (30d) ('+feats.length+')';
}}
const watchCtl=L.control({{position:'topright'}});
watchCtl.onAdd=function(){{
  const d=L.DomUtil.create('div','drillctl');
  d.innerHTML='<button id=expbtn>⏳ Expiring <7d</button><button id=dropbtn style="margin-top:4px">🔓 Just dropped (30d)</button>';
  L.DomEvent.disableClickPropagation(d);
  d.querySelector('#expbtn').onclick=function(){{ expOn=!expOn; this.classList.toggle('on',expOn); drawExpiring(); }};
  d.querySelector('#dropbtn').onclick=function(){{ dropOn=!dropOn; this.classList.toggle('on',dropOn); drawDropped(); }};
  return d;
}};
watchCtl.addTo(map);
const markers={{}};
let jf='all', mf='all', mins=0, q='';
function metalMatch(dm){{ if(mf==='all')return true; if(GROUPS[mf])return GROUPS[mf].includes(dm); return dm===mf; }}
function pass(p){{ return (jf==='all'||p.juris===jf) && metalMatch(p.dmetal) && p.score>=mins &&
  (!q || (p.name+' '+p.dmetal+' '+p.commodity+' '+p.community).toLowerCase().includes(q)); }}
LEADS.forEach(p=>{{
  const r=3.5+Math.max(0,Math.min(p.score,90))/13, op=0.5+Math.max(0,Math.min(p.score,90))/180;
  const m=L.circleMarker([p.lat,p.lon],{{radius:r,color:'#0b1526',weight:.8,fillColor:col(p.dmetal),fillOpacity:op,renderer:leadRenderer}});
  m.on('click',()=>select(p.id)); markers[p.id]=m;
}});
function refresh(){{
  cluster.clearLayers();
  const vis=LEADS.filter(pass);
  vis.forEach(p=>cluster.addLayer(markers[p.id]));
  document.getElementById('cnt').textContent=vis.length.toLocaleString()+' opportunities'+(mins>0?(' scoring ≥ '+mins):'');
  document.getElementById('list').innerHTML=vis.slice(0,500).map(p=>`<div class=row data-id="${{p.id}}"><span class=sc>${{p.score}}</span>
    <div><span class=nm>${{esc(p.name)}}</span><span class=jp>${{p.juris}}</span>
    <div class=mt><span style="color:${{col(p.dmetal)}}">●</span> ${{esc(p.dmetal)}}${{p.deposit_open?' · deposit open':''}} · ${{esc(p.community||'')}}</div></div></div>`).join('')
    ||'<div class=row>No opportunities match the filters.</div>';
}}
function clearOverlays(){{
  if(groundLayer){{map.removeLayer(groundLayer);groundLayer=null;}}
  if(claimLayer){{map.removeLayer(claimLayer);claimLayer=null;}}
  claimPts=null; drawClaims=null;
  if(companyClaimLayer){{map.removeLayer(companyClaimLayer);companyClaimLayer=null;}}
  if(drillGround){{map.removeLayer(drillGround);drillGround=null;}}
}}
async function showGround(p){{
  clearOverlays();
  let bounds=null;
  try{{
    const r=await fetch(p.region+'_opencells.geojson'); const d=await r.json();
    // the dissolved open-ground block(s) this lead belongs to (shared with any
    // neighbouring occurrence sitting in the same open ground)
    const fs=d.features.filter(f=>{{const q=f.properties||{{}};return String(q.lead_id)===String(p.lead_id)||String(q.lead_ids||'').split(',').indexOf(String(p.lead_id))>=0;}});
    if(fs.length){{
      groundLayer=L.geoJSON({{type:'FeatureCollection',features:fs}},
        {{interactive:false,style:{{color:'#7a0050',weight:2,opacity:1,fillColor:'#ff2fbf',fillOpacity:.5}}}}).addTo(map);
      bounds=groundLayer.getBounds();
    }}
  }}catch(e){{}}
  // real neighbouring STAKED claims. Load every claim around this lead (up to
  // ~200 km) once, then draw whatever falls in the CURRENT map view as small gold
  // markers -- pan or zoom out and more staked ground appears, at any zoom. The
  // per-view draw is capped so a dense camp stays fast.
  const owners={{}}; let nearCount=0;
  try{{
    const cr=await fetch(p.region+'_claims_near.geojson');
    if(cr.ok){{
      const cd=await cr.json();
      const cpts=[];
      for(const f of (cd.features||[])){{
        const g=f.geometry; if(!g) continue;
        let c=g.coordinates; while(Array.isArray(c)&&Array.isArray(c[0])) c=c[0];
        if(!(Array.isArray(c)&&c.length>=2)) continue;
        cpts.push({{lat:c[1],lng:c[0],pr:f.properties||{{}}}});
      }}
      claimPts=cpts;
      // the real claim BLOCK polygons are drawn by the global viewport tile layer
      // (drawClaimTiles); here we only tally who holds the ground within ~50 km for
      // the "who's nearby" sidebar. No per-lead centroid squares anymore.
      drawClaims=null;
      const cphi=Math.cos(p.lat*Math.PI/180);
      for(const q of claimPts){{
        const dk=Math.hypot((q.lat-p.lat)*111,(q.lng-p.lon)*111*cphi);
        if(dk<=50){{ nearCount++; const own=(q.pr.owner||'').replace(/\s*-\s*100%$/,'').trim(); if(own) owners[own]=(owners[own]||0)+1; }}
      }}
      if(claimsOn) refreshClaims();
    }}
  }}catch(e){{}}
  // fill the "who's nearby" list in the sidebar detail
  const nb=document.getElementById('nearby');
  if(nb){{
    const ranked=Object.keys(owners).sort((a,b)=>owners[b]-owners[a]);
    if(ranked.length){{
      nb.innerHTML=`<div class=sechd>Who's nearby — ${{ranked.length}} holder(s) within ~50 km</div>`+
        ranked.slice(0,12).map(o=>`<div class=fact><span class=own>${{esc(o)}}</span> <span class=pn>${{owners[o]}} claim${{owners[o]>1?'s':''}}</span></div>`).join('')+
        `<div class=pn style="margin-top:5px">Hover any gold claim on the map for the holder and tenure number.</div>`;
    }} else if(nearCount>0){{
      nb.innerHTML=`<div class=sechd>Who's nearby — ${{nearCount}} claim(s) within ~50 km</div><div class=pn>Neighbouring ground is staked (shown in gold), but this jurisdiction's dataset doesn't publish holder names. Check the provincial registry for the current holders.</div>`;
    }} else {{
      nb.innerHTML=`<div class=sechd>Who's nearby</div><div class=pn>No active claims recorded within ~50 km — this ground looks open with no immediate neighbours.</div>`;
    }}
  }}
  if(bounds && bounds.isValid()){{ map.fitBounds(bounds.pad(0.55)); }}
  else {{ map.setView([p.lat,p.lon],12); }}
}}
function detailHTML(p){{
  const parts=(p.parts||[]).map(x=>`<div class=prow><span class=pbadge>+${{x.pts}}</span><span><span class=pl>${{esc(x.label)}}.</span> <span class=pn>${{esc(x.note)}}</span></span></div>`).join('');
  const facts=[];
  facts.push(`<div class=fact><span class=k>Status</span>${{esc(p.status)||'—'}}</div>`);
  if(p.commodity) facts.push(`<div class=fact><span class=k>Commodities</span>${{esc(p.commodity)}}</div>`);
  if(p.grade) facts.push(`<div class=fact><span class=k>Grade</span>${{esc(p.grade)}}</div>`);
  if(p.value_parts&&p.value_parts.length) facts.push(`<div class=fact><span class=k>Value split</span>${{p.value_parts.map(x=>esc(x[0])+' <b>$'+x[1]+'</b>').join(' · ')}} <span class=pn>/t in-situ</span></div>`);
  if(p.size) facts.push(`<div class=fact><span class=k>Size</span>${{esc(p.size)}}</div>`);
  if(p.spend_str) facts.push(`<div class=fact><span class=k>Expl. spend</span>${{esc(p.spend_str)}}${{p.operators?(' · '+esc(p.operators)):''}}</div>`);
  if(p.community) facts.push(`<div class=fact><span class=k>Nearest town</span>${{esc(p.community)}}${{p.community_km!==''?(' · '+esc(p.community_km)+' km'):''}}</div>`);
  const drill=(p.drill_top&&p.drill_top.length)?p.drill_top.map(x=>`<div class=intercept><b>${{esc(x.text)}}</b> ≈ $${{x.vpt}}/t</div>`).join(''):(p.drill?`<div class=intercept>${{esc(p.drill)}}</div>`:'');
  return `<div class="dback" onclick="deselect()">← All opportunities</div>
    <div class=dhd><span class=dscore>${{p.score}}</span>
      <span class=dn style="margin-left:8px">${{esc(p.name)}}</span>
      <span class="pill" style="background:${{col(p.dmetal)}}22;color:${{col(p.dmetal)}}">${{esc(p.dmetal)}}</span>
      ${{p.deposit_open?'<span class="pill p-open">deposit open</span>':''}}${{p.hard?'<span class="pill p-hard">harder to stake</span>':''}}
      <div class=dsub>${{esc(p.juris)}} · ${{esc(p.minfile||'')}}</div></div>
    ${{(p.n_cells)?`<div class=ground>◎ <b>Stakeable ground</b> — ${{esc(p.n_cells)}} open cell(s), ~${{esc(p.cells_ha)}} ha ${{p.deposit_open?'on and around the deposit':'adjacent to the deposit'}}. The magenta block on the map is the real open ground carved around any existing claims (shown in gold). Verify exact cells in the official registry before staking.</div>`:''}}
    <div class=chips>${{p.metals?`<span class=chip>${{esc(p.metals)}}</span>`:''}}${{p.grade?`<span class=chip>${{esc(p.grade)}}</span>`:''}}</div>
    <div class=sec><div class=sechd>Qualifying details</div>${{facts.join('')}}
      ${{p.production?`<div class=prodbox><b>Past production.</b> ${{esc(p.production)}}</div>`:''}}
      ${{drill?(`<div class=sechd style="margin-top:10px">⛏ Drill results</div>`+drill):''}}</div>
    <div class=sec><div class=sechd>Claims — is the ground actually stakeable</div>
      <div class=fact><span class=k>Available now</span>${{p.n_cells?('<b>'+esc(p.n_cells)+'</b> open cell(s) · ~'+esc(p.cells_ha)+' ha — the magenta block'):'no open cells carved around the deposit right now'}}</div>
      <div class=fact><span class=k>Staked nearby</span>existing claims are drawn in gold; holders are listed below</div>
      <div class=pn style="margin-top:4px">What <i>historically</i> made up this property (past tenure since lapsed, or ground now held by others) is not in the public claim dataset — the layers show <b>current</b> open ground vs <b>current</b> claims. Confirm the full tenure history in the provincial registry before assuming every key claim is free.</div></div>
    <div class=sec id=nearby><div class=sechd>Who's nearby</div><div class=pn>Loading neighbouring claim holders…</div></div>
    <div class=sec><div class=sechd>Why it ranks here</div>${{parts}}</div>
    ${{p.url?`<a class=dbtn href="${{esc(p.url)}}" target=_blank>Full record ↗</a>`:''}}`;
}}
function select(id){{
  const p=BY[id]; if(!p) return; selId=id;
  document.querySelectorAll('.row').forEach(r=>r.classList.toggle('sel',r.dataset.id===id));
  document.getElementById('list').style.display='none';
  document.getElementById('cnt').style.display='none';
  const det=document.getElementById('detail'); det.style.display='block'; det.innerHTML=detailHTML(p); det.scrollTop=0;
  if(IS_PHONE) setTimeout(()=>document.getElementById('detail').scrollIntoView({{behavior:'smooth',block:'start'}}),350);
  showGround(p);
}}
function deselect(){{
  selId=null; selRid=null;
  clearOverlays();
  document.getElementById('detail').style.display='none';
  document.getElementById('list').style.display='block';
  document.getElementById('cnt').style.display='block';
  document.querySelectorAll('.row.sel').forEach(r=>r.classList.remove('sel'));
}}
document.getElementById('list').addEventListener('click',e=>{{const r=e.target.closest('.row');if(r&&r.dataset.id)select(r.dataset.id);}});
document.getElementById('jsel').addEventListener('change',e=>{{jf=e.target.value;deselect();refresh();}});
document.getElementById('msel').addEventListener('change',e=>{{mf=e.target.value;deselect();refresh();}});
document.getElementById('sc').addEventListener('input',e=>{{mins=+e.target.value;document.getElementById('sv').textContent=mins;deselect();refresh();}});
document.getElementById('q').addEventListener('input',e=>{{q=e.target.value.toLowerCase();deselect();refresh();}});
const legend=L.control({{position:'bottomleft'}});
legend.onAdd=()=>{{const d=L.DomUtil.create('div','legend'+(IS_PHONE?' closed':''));
  const ms=['Gold','Silver','Copper','Zinc','Lead','Nickel','Uranium','Lithium','Other metallic'];
  L.DomEvent.disableClickPropagation(d);
  d.innerHTML='<div class=lgh>Legend</div><div class=lgb>Marker = lead (size = score)<br>'+ms.map(m=>`<i style="background:${{col(m)}}"></i>${{m}}`).join('<br>')
    +'<br><i style="background:#ff2fbf;border:1px solid #7a0050;border-radius:2px"></i>Open ground (stakeable)'
    +'<br><i style="background:#c9a227;border:1px solid #8a6d3b;border-radius:2px"></i>Existing claims (staked)'
    +'<br><i style="background:#e11d38;border:1px solid #a10f28;border-radius:2px"></i>Driller\'s own claims'
    +'<br><i style="background:#ff7a00"></i>Recent drill hole (⛏ toggle)</div>';
  d.querySelector('.lgh').onclick=()=>d.classList.toggle('closed');return d;}};
legend.addTo(map);
refresh();

// ---- recent drill results from the newswire bank, as a toggleable layer, so you
// can see drill holes sitting against the open ground (magenta) and claims (gold)
let drillLayer=L.layerGroup(), drillLoaded=false, drillOn=false;
let drillGround=null, drillOpenData=null, drillByRid={{}};
let drillProg={{}}, drillClaimsData=null, drillClaimByRid=null, companyClaimLayer=null, selRid=null;
async function drillOpen(){{
  if(drillOpenData) return drillOpenData;
  try{{ const r=await fetch('drill_open.geojson'); drillOpenData = r.ok ? await r.json() : {{features:[]}}; }}
  catch(e){{ drillOpenData={{features:[]}}; }}
  return drillOpenData;
}}
async function showProgramGround(rid){{
  if(drillGround){{map.removeLayer(drillGround);drillGround=null;}}
  const holes=(drillByRid[rid]||[]);
  const bounds=[];
  holes.forEach(ll=>bounds.push(ll));
  const d=await drillOpen();
  const fs=(d.features||[]).filter(f=>f.properties&&f.properties.rid===rid);
  if(fs.length){{
    drillGround=L.geoJSON({{type:'FeatureCollection',features:fs}},
      {{interactive:false,style:{{color:'#7a0050',weight:1,opacity:.9,fillColor:'#ff2fbf',fillOpacity:.4}}}}).addTo(map);
    try{{drillGround.getBounds().getNorthEast()&&bounds.push([drillGround.getBounds().getNorth(),drillGround.getBounds().getEast()],[drillGround.getBounds().getSouth(),drillGround.getBounds().getWest()]);}}catch(e){{}}
  }}
  if(bounds.length){{ try{{map.fitBounds(bounds,{{padding:[50,50],maxZoom:14}});}}catch(e){{}} }}
}}
async function loadDrill(){{
  if(drillLoaded) return true; drillLoaded=true;
  try{{
    const r=await fetch('drill_holes.geojson'); if(!r.ok) return false; const d=await r.json();
    (d.features||[]).forEach(f=>{{
      const p=f.properties||{{}}, c=f.geometry.coordinates;
      if(p.rid){{
        (drillByRid[p.rid]=drillByRid[p.rid]||[]).push([c[1],c[0]]);
        const pr=drillProg[p.rid]||(drillProg[p.rid]={{rid:p.rid,company:p.company,project:p.project,
          region:p.region,date:p.date,url:p.url,holes:[]}});
        pr.holes.push({{hole:p.hole,depth_m:p.depth_m,azimuth:p.azimuth,dip:p.dip,
          intervals:p.intervals||[],lat:c[1],lon:c[0]}});
      }}
      const m=L.circleMarker([c[1],c[0]],{{radius:5,color:'#111',weight:1,fillColor:'#ff7a00',fillOpacity:.95}});
      m.on('click',()=>{{ if(p.rid) selectDrill(p.rid); }});
      const g=v=>(v==null?'?':(''+v));
      const ivs=(p.intervals||[]).map(x=>`<div style="font-size:11.5px${{x.s?';color:#777;padding-left:8px':''}}">`+
        `${{x.s?'incl. ':''}}${{x.f!=null?g(x.f)+'–'+g(x.t)+'m':(g(x.l)+' m')}} · <b>${{g(x.g)}} ${{esc(x.u)}} ${{esc(x.e)}}</b></div>`).join('');
      m.bindPopup(`<b>${{esc(p.company)}}</b>${{p.project?(' — '+esc(p.project)):''}}<br>`+
        `Hole <b>${{esc(p.hole)}}</b><br>`+
        `<span style="color:#555">${{p.depth_m!=null?('depth '+g(p.depth_m)+' m'):''}}${{p.azimuth!=null?(' · az '+g(p.azimuth)):''}}${{p.dip!=null?(' · dip '+g(p.dip)):''}}</span>`+
        `${{ivs?('<div style="margin-top:4px;border-top:1px solid #eee;padding-top:4px">'+ivs+'</div>'):''}}`+
        `<div style="color:#888;margin-top:3px">${{esc(p.region||'')}}${{p.date?(' · '+esc(p.date)):''}}</div>`+
        `<a href="${{esc(p.url)}}" target=_blank>release ↗</a>`,{{maxHeight:260}});
      drillLayer.addLayer(m);
    }});
  }}catch(e){{return false;}}
  return true;
}}
async function showDrill(on){{ drillOn=on; await loadDrill();
  if(on) map.addLayer(drillLayer); else map.removeLayer(drillLayer);
  const b=document.getElementById('drillbtn'); if(b) b.classList.toggle('on',on);
}}
// ---- drilling company's claims (the staked ground the holes sit on) + the
// drill program's full detail in the sidebar, opened when a drill hole is clicked
async function drillClaimsLoad(){{
  if(drillClaimByRid) return drillClaimByRid;
  drillClaimByRid={{}};
  try{{ const r=await fetch('drill_claims.geojson'); drillClaimsData = r.ok ? await r.json() : {{features:[]}}; }}
  catch(e){{ drillClaimsData={{features:[]}}; }}
  (drillClaimsData.features||[]).forEach(f=>{{
    const rid=f.properties&&f.properties.rid; if(!rid) return;
    (drillClaimByRid[rid]=drillClaimByRid[rid]||[]).push(f);
  }});
  return drillClaimByRid;
}}
async function showCompanyClaims(rid){{
  if(companyClaimLayer){{map.removeLayer(companyClaimLayer);companyClaimLayer=null;}}
  const by=await drillClaimsLoad(); const fs=by[rid]||[];
  const outline=fs.find(f=>f.properties.matched==='outline');
  const cells=fs.filter(f=>f.properties.matched!=='outline'&&f.properties.matched!=='info');
  companyClaimLayer=L.layerGroup();
  if(cells.length){{
    L.geoJSON({{type:'FeatureCollection',features:cells}},{{
      style:f=>(f.properties.matched==='nearby'
        ?({{color:'#9a7d0a',weight:.5,opacity:.65,fillColor:'#f2c200',fillOpacity:.15}})
        :({{color:'#c33',weight:.5,opacity:.7,fillColor:'#e11d38',fillOpacity:(f.properties.matched==='owner'?.22:.16)}})),
      onEachFeature:(f,lyr)=>{{
        const pr=f.properties||{{}};
        const tip=`${{pr.kind==='lease'?'<b>Mining lease / patent</b><br>':''}}${{pr.owner?'<b>'+esc(pr.owner)+'</b><br>':''}}`+
          `${{pr.cname?esc(pr.cname)+' ':''}}${{pr.claim?'#'+esc(pr.claim):''}}`+
          `${{pr.expiry?'<br><span style=\"color:#666\">good to '+esc(pr.expiry)+'</span>':''}}`;
        if(tip.trim()) lyr.bindTooltip(tip,{{sticky:true,direction:'top',className:'claimtip'}});
      }}
    }}).addTo(companyClaimLayer);
  }}
  if(outline){{   // the property BOUNDARY drawn bold on top — where the ground starts/ends
    L.geoJSON(outline,{{interactive:false,style:{{color:'#7a0f22',weight:3,opacity:.98,fill:false,dashArray:'1'}}}}).addTo(companyClaimLayer);
  }}
  if(cells.length||outline) companyClaimLayer.addTo(map);
  // frame the property so its full extent is visible
  try{{ if(outline){{ const b=L.geoJSON(outline).getBounds(); if(b.isValid()) map.fitBounds(b.pad(0.4),{{maxZoom:13}}); }} }}catch(e){{}}
  const box=document.getElementById('coclaims');
  if(box){{
    const info=((fs.find(f=>f.properties.matched==='info')||{{}}).properties)||{{}};
    const op=outline?outline.properties:{{}};
    const nearby=cells.filter(f=>f.properties.matched==='nearby').length;
    const hasBlock=(info.has_block)|| !!outline;
    const nc=outline?op.n_cells:0;
    const km=info.nearby_km||6;
    if(!hasBlock && !nearby){{
      box.innerHTML=`<div class=sechd>Company property</div><div class=pn>These holes don't line up with any mapped claim near here — the ground either isn't in our claim fabric yet or the collars need repositioning. Confirm the holder and boundaries in the provincial registry.</div>`;
      return;
    }}
    const size=`<div class=fact><span class=k>Claim cells</span>${{nc||nearby}}</div>`+
      (op.area_ha!=null?`<div class=fact><span class=k>Area</span>≈ ${{op.area_ha.toLocaleString()}} ha</div>`:'');
    if(hasBlock && op.holder_known){{
      box.innerHTML=`<div class=sechd>Company property — where their claims start &amp; end</div>`+
        (op.holder?`<div class=fact><span class=k>Holder</span><span class=own>${{esc(op.holder)}}</span></div>`:'')+size+
        `<div class=pn style="margin-top:6px">Bold red outline = this holder's property boundary. Gold cells = other staked ground within ~${{km}} km. Magenta cells (⛏ open ground) are what's still stakeable. Hover any cell for its tenure/holder and expiry.</div>`;
    }} else if(hasBlock){{
      box.innerHTML=`<div class=sechd>Claim block around the holes${{op.bounded?' (local footprint)':''}}</div>`+size+
        `<div class=pn style="margin-top:6px">${{esc(info.province||'This province')}} doesn't publish claim holders in bulk, so the red block is the <b>contiguous staked ground the holes sit in</b>. Gold cells = other staked ground within ~${{km}} km; magenta cells (⛏ open ground) show what's open. Confirm the holder in the provincial registry.</div>`;
    }} else {{
      box.innerHTML=`<div class=sechd>Staked ground nearby</div>`+
        `<div class=fact><span class=k>Staked cells</span>${{nearby}} within ~${{km}} km</div>`+
        `<div class=pn style="margin-top:6px">These holes plot just off the mapped claim fabric, so we can't outline the driller's exact block — but this is what's staked around them (gold). ${{info.publishes_holders?'Hover any cell for the holder and tenure.':esc(info.province||'This province')+" doesn't publish holders in bulk — check the provincial registry for who holds them."}} Magenta cells (⛏ open ground) show what's open.</div>`;
    }}
  }}
}}
function drillDetailHTML(rid){{
  const pr=drillProg[rid]; if(!pr) return '';
  const g=v=>(v==null?'?':(''+v));
  const holesHTML=(pr.holes||[]).map(h=>{{
    const main=(h.intervals||[]).filter(x=>!x.s).map(x=>`<div class=intercept>`+
      `${{x.f!=null?g(x.f)+'–'+g(x.t)+' m':(g(x.l)+' m')}} · <b>${{g(x.g)}} ${{esc(x.u)}} ${{esc(x.e)}}</b></div>`).join('');
    const subs=(h.intervals||[]).filter(x=>x.s).map(x=>`<div class=intercept style="opacity:.7;border-left-color:#8aa">`+
      `incl. ${{x.f!=null?g(x.f)+'–'+g(x.t)+' m':(g(x.l)+' m')}} · <b>${{g(x.g)}} ${{esc(x.u)}} ${{esc(x.e)}}</b></div>`).join('');
    const meta=[h.depth_m!=null?('depth '+g(h.depth_m)+' m'):'',h.azimuth!=null?('az '+g(h.azimuth)):'',h.dip!=null?('dip '+g(h.dip)):''].filter(Boolean).join(' · ');
    return `<div style="margin:8px 0 10px"><div style="font-weight:600;font-size:13px">Hole ${{esc(h.hole)}}</div>`+
      `${{meta?('<div class=pn style="font-size:11.5px">'+meta+'</div>'):''}}${{main}}${{subs}}`+
      `${{(!main&&!subs)?'<div class=pn style="font-size:11.5px">No assays reported for this hole.</div>':''}}</div>`;
  }}).join('');
  const nh=(pr.holes||[]).length;
  return `<div class="dback" onclick="deselect()">← All opportunities</div>
    <div class=dhd><span class=dn>${{esc(pr.company||'Drill program')}}</span>
      <span class="pill p-open">⛏ drill result</span>
      <div class=dsub>${{esc(pr.region||'')}}${{pr.date?(' · '+esc(pr.date)):''}}${{pr.project?(' · '+esc(pr.project)):''}}</div></div>
    <div class=sec id=coclaims><div class=sechd>Company ground</div><div class=pn>Loading the company's claims…</div></div>
    <div class=sec><div class=sechd>⛏ Drill results — ${{nh}} hole(s)</div>${{holesHTML||'<div class=pn>No holes located.</div>'}}</div>
    ${{pr.url?`<a class=dbtn href="${{esc(pr.url)}}" target=_blank>Full release ↗</a>`:''}}`;
}}
async function selectDrill(rid){{
  if(!drillProg[rid]) await loadDrill();
  if(!drillProg[rid]) return;
  selRid=rid; selId=null;
  clearOverlays();
  document.querySelectorAll('.row.sel').forEach(r=>r.classList.remove('sel'));
  document.getElementById('list').style.display='none';
  document.getElementById('cnt').style.display='none';
  const det=document.getElementById('detail'); det.style.display='block'; det.innerHTML=drillDetailHTML(rid); det.scrollTop=0;
  if(IS_PHONE) setTimeout(()=>document.getElementById('detail').scrollIntoView({{behavior:'smooth',block:'start'}}),350);
  if(!drillOn) showDrill(true);
  await showProgramGround(rid);
  await showCompanyClaims(rid);   // runs last so the property extent frames the view
}}
const drillCtl=L.control({{position:'topright'}});
drillCtl.onAdd=()=>{{const d=L.DomUtil.create('div','drillctl');
  d.innerHTML='<button id=drillbtn>⛏ Drill results</button>';
  L.DomEvent.disableClickPropagation(d);
  d.querySelector('button').onclick=()=>showDrill(!drillOn); return d;}};
drillCtl.addTo(map);
if(IS_PHONE){{
  const strip=L.DomUtil.create('div','chipstrip',map.getContainer());
  L.DomEvent.disableClickPropagation(strip); L.DomEvent.disableScrollPropagation(strip);
  ['claimbtn','drillbtn','dropbtn','expbtn'].forEach(id=>{{const b=document.getElementById(id); if(b) strip.appendChild(b);}});
}}

// ---- deep-link: center on a point from the daily radar / email and, if a lead
// sits right there, open it; otherwise drop a labelled pin so the spot is obvious
(function(){{
  const q=new URLSearchParams(location.search);
  const lat=parseFloat(q.get('lat')), lon=parseFloat(q.get('lon'));
  const region=(q.get('region')||'').toLowerCase();
  if(isNaN(lat)||isNaN(lon)){{
    // no specific point — if a region was named, frame that region's leads, but
    // leave EVERY Canadian lead on the map so you can just zoom out to see them all
    if(region){{
      const pts=LEADS.filter(p=>p.region===region).map(p=>[p.lat,p.lon]);
      if(pts.length){{ try{{ map.fitBounds(pts,{{padding:[40,40],maxZoom:8}}); }}catch(e){{}} }}
    }}
    return;
  }}
  const z=parseInt(q.get('z'))||12, kind=q.get('kind')||'', label=q.get('label')||'';
  try{{ map.invalidateSize(); }}catch(e){{}}   // size the map before any fitBounds
  if(kind==='drill'){{ map.setView([lat,lon], z); showDrill(true).then(async ()=>{{
      let brid=null,bd=1e9;   // the program (release) whose holes are nearest
      Object.keys(drillByRid).forEach(rid=>drillByRid[rid].forEach(ll=>{{
        const dd=Math.hypot(ll[0]-lat,ll[1]-lon); if(dd<bd){{bd=dd;brid=rid;}}}}));
      if(!brid && label){{        // no geolocated holes at this point — match the program by company/project name
        const lc=label.toLowerCase();
        brid=Object.keys(drillProg).find(rid=>(((drillProg[rid].company||'')+' '+(drillProg[rid].project||'')).toLowerCase().includes(lc)))||null;
      }}
      if(brid){{ await selectDrill(brid); }}
      else {{ L.circleMarker([lat,lon],{{radius:9,color:'#fff',weight:2,fillColor:'#ff7a00',fillOpacity:.95}}).addTo(map)
              .bindPopup(`<b>${{(label||'Drill program').replace(/[<>]/g,'')}}</b><br><span style="color:#555">Collar coordinates weren\'t published in this release, so there are no hole pins — open the release for the drill section.</span>`).openPopup(); }}
      // fitBounds during async load can land at world zoom when the map container
      // isn't sized yet — recompute size and re-assert a sane view on the play.
      setTimeout(()=>{{ try{{ map.invalidateSize(); if(map.getZoom()<8) map.setView([lat,lon], Math.max(z,12)); }}catch(e){{}} }}, 300);
    }}); return; }}
  // nearest lead to the target (match a radar item to its lead card)
  let best=null, bd=1e9;
  LEADS.forEach(p=>{{const d=Math.hypot((p.lat-lat)*111,(p.lon-lon)*111*Math.cos(lat*Math.PI/180));
    if(d<bd){{bd=d;best=p;}}}});
  map.setView([lat,lon], z);
  if(best && bd<1.2){{ select(best.id); return; }}   // a lead is right here — open it
  // otherwise mark the spot (dropped ground / drill play with no lead card)
  const c=kind==='drop'?'#0f766e':(kind==='edge'?'#D71920':'#334155');
  const pin=L.circleMarker([lat,lon],{{radius:9,color:'#fff',weight:2,fillColor:c,fillOpacity:.95}}).addTo(map);
  pin.bindPopup(`<b>${{(label||'Location').replace(/[<>]/g,'')}}</b>`+
    (kind==='drop'?'<br>Dropped ground — freshly stakeable':kind==='edge'?'<br>Fresh drill play':'')).openPopup();
  // show open ground + claims context here even without a lead selected
  showGround({{region:(q.get('region')||'').toLowerCase(), lead_id:'__none__', lat:lat, lon:lon}});
}})();
</script></body></html>
"""
