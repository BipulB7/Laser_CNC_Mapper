"""Self-contained 3-D HTML report of one scan session (Plotly inlined, opens offline).

Every number in the report comes from analysis.analyze() (the same results the app shows and saves
in results.json), and every surface is built from the same corrected points (analysis.prepare()),
in the same frame and with the same fits as analysis.surface_metrics(). So, by construction:

  PV of the Cleaned surface        == warpage_pv_um
  PV of the Leveled surface        == raw.warpage_pv_um   (or warpage_pv_um when nothing was cleaned)
  bow-fit centre - mean of corners == bow_um   (round regions: mean of 4 points on the edge circle)
  RMS of the Bow off surface       == quad_fit_rms_um

check_layers() asserts these; the report refuses to build if any of them fails.

Layers, per region (heights in um):
  raw    height - its lowest point (tilt included), as measured (after drift / baseline correction)
  lev    as-measured heights minus their own best-fit plane
  clean  cleaned heights minus their best-fit plane (what every headline metric uses)
  dome   the 2nd-order (bow) fit minus that plane
  flat   cleaned heights minus the bow fit
"""

from __future__ import annotations

import html
import json
import math
import time
from pathlib import Path

import numpy as np

from . import __version__, analysis, scan
from .machine import Refused
from .sessions import Session

VENDOR_PLOTLY = Path(__file__).resolve().parent / "static" / "vendor" / "plotly.min.js"
TOL_UM = 1e-6


# ------------------------------------------------------------------ data
def _region_grid(raw_rows: list[dict], cl_rows: list[dict], circle: tuple | None = None) -> dict | None:
    """Grid layers for one region, or None when it is not a 2-D grid (line scan, point list).
    circle = (cx, cy, r) for a round region: bow points are the centre and 4 points on its edge."""
    try:
        ij = [(int(p["iy"]), int(p["ix"])) for p in cl_rows]
    except (KeyError, ValueError, TypeError):
        return None
    if not ij:
        return None
    ny, nx = max(i for i, _ in ij) + 1, max(j for _, j in ij) + 1
    if nx < 2 or ny < 2:
        return None
    # exactly the points and frame surface_metrics() used for this region
    xc, yc, hc, rc = analysis._valid(cl_rows, die_axes=True)
    xr, yr, hr, rr = analysis._valid(raw_rows, die_axes=True)
    if len(hc) < 6:
        return None
    pc = analysis.plane_fit(xc, yc, hc)
    pr = analysis.plane_fit(xr, yr, hr)
    plane_c = lambda x, y: pc[0] * x + pc[1] * y + pc[2]
    plane_r = lambda x, y: pr[0] * x + pr[1] * y + pr[2]
    cx, cy = (xc.max() + xc.min()) / 2, (yc.max() + yc.min()) / 2
    hx, hy = (xc.max() - xc.min()) / 2, (yc.max() - yc.min()) / 2
    if circle:
        cx, cy, R = (float(v) for v in circle)
    A = lambda x, y: np.c_[np.ones_like(x), x - cx, y - cy, (x - cx) ** 2, (x - cx) * (y - cy), (y - cy) ** 2]
    q, *_ = np.linalg.lstsq(A(xc, yc), hc, rcond=None)
    fit = lambda x, y: A(np.atleast_1d(x), np.atleast_1d(y)) @ q
    hmin = float(hr.min())

    def grid():
        return [[None] * nx for _ in range(ny)]
    L = {k: grid() for k in ("raw", "lev", "clean", "dome", "flat", "plane_raw", "fit_raw")}
    flag = [[0] * nx for _ in range(ny)]
    colx = [[] for _ in range(nx)]
    rowy = [[] for _ in range(ny)]
    um = lambda v: round(float(v) * 1000, 3)
    for x, y, h, p in zip(xr, yr, hr, rr):
        i, j = int(p["iy"]), int(p["ix"])
        L["raw"][i][j] = um(h - hmin)
        L["lev"][i][j] = um(h - plane_r(x, y))
        L["plane_raw"][i][j] = um(plane_r(x, y) - hmin)
    for x, y, h, p in zip(xc, yc, hc, rc):
        i, j = int(p["iy"]), int(p["ix"])
        f = float(fit(x, y)[0])
        L["clean"][i][j] = um(h - plane_c(x, y))
        L["dome"][i][j] = um(f - plane_c(x, y))
        L["flat"][i][j] = um(h - f)
        L["fit_raw"][i][j] = um(f - hmin)
        flag[i][j] = {"replaced": 1, "gap50": 2}.get(p.get("clean") or "", 0)
    # axis positions from every planned point (invalid readings still have their position), same frame
    die = all(analysis._isnum(p.get("u")) and analysis._isnum(p.get("v")) for p in rc)
    kx, ky = ("u", "v") if die else ("x_work", "y_work")
    for p in cl_rows:
        if analysis._isnum(p.get(kx)) and analysis._isnum(p.get(ky)):
            colx[int(p["ix"])].append(float(p[kx]))
            rowy[int(p["iy"])].append(float(p[ky]))
    xs = [round(float(np.mean(c)), 4) if c else None for c in colx]
    ys = [round(float(np.mean(r)), 4) if r else None for r in rowy]
    if any(v is None for v in xs + ys):
        return None   # a planned row or column with no position at all: not a regular grid
    if circle:   # the same mean surface_metrics() takes round the edge: 4 points 90 deg apart give it exactly
        corners = [(cx + R, cy), (cx, cy + R), (cx - R, cy), (cx, cy - R)]
    else:
        corners = [(cx + sx * hx, cy + sy * hy) for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1))]
    bow = {"kind": "edge" if circle else "corners", "centre": [round(float(cx), 4), round(float(cy), 4), um(fit(cx, cy)[0] - plane_c(cx, cy))],
           "corners": [[round(float(x), 4), round(float(y), 4), um(fit(x, y)[0] - plane_c(x, y))] for x, y in corners],
           "centre_raw": um(fit(cx, cy)[0] - hmin),
           "corners_raw": [um(fit(x, y)[0] - hmin) for x, y in corners]}
    t = [float(p["t"]) for p in raw_rows if analysis._isnum(p.get("t"))]
    sd = [float(p["std_um"]) for p in raw_rows if analysis._isnum(p.get("std_um"))]
    return {"x": xs, "y": ys, "flag": flag, "bow": bow, **L,
            "frame": "die (u, v)" if die else "work (x, y)", "round": bool(circle),
            "diameter": round(2 * R, 3) if circle else None,
            "n_grid": [nx, ny], "n_valid": int(len(hc)), "n_cells": len(cl_rows),
            "scan_min": (max(t) - min(t)) / 60 if len(t) > 1 else None,
            "noise_um": float(np.median(sd)) if sd else None,
            "pitch": [round(float(np.median(np.diff(xs))), 3), round(float(np.median(np.diff(ys))), 3)]}


def _vals(g, key):
    return [v for row in g[key] for v in row if v is not None]


def check_layers(g: dict, m: dict) -> list[str]:
    """The identities in the module docstring. Returns the failures (empty = all good)."""
    bad = []
    near = lambda a, b, tol=0.002: a is not None and b is not None and abs(a - b) <= tol
    pv = lambda k: max(_vals(g, k)) - min(_vals(g, k))
    rms = lambda k: math.sqrt(sum(v * v for v in _vals(g, k)) / len(_vals(g, k)))
    if not near(pv("clean"), m["warpage_pv_um"]):
        bad.append(f"Cleaned PV {pv('clean'):.3f} != warpage_pv_um {m['warpage_pv_um']:.3f}")
    raw_pv = (m.get("raw") or {}).get("warpage_pv_um", m["warpage_pv_um"])
    if not near(pv("lev"), raw_pv):
        bad.append(f"Leveled PV {pv('lev'):.3f} != as-measured PV {raw_pv:.3f}")
    if "bow_um" in m:
        b = g["bow"]
        got = b["centre"][2] - sum(c[2] for c in b["corners"]) / 4
        if not near(got, m["bow_um"]):
            bad.append(f"bow fit centre-{b.get('kind', 'corners')} {got:.3f} != bow_um {m['bow_um']:.3f}")
    if "quad_fit_rms_um" in m and not near(rms("flat"), m["quad_fit_rms_um"]):
        bad.append(f"Bow off RMS {rms('flat'):.3f} != quad_fit_rms_um {m['quad_fit_rms_um']:.3f}")
    if not near(rms("clean"), m["rms_um"]):
        bad.append(f"Cleaned RMS {rms('clean'):.3f} != rms_um {m['rms_um']:.3f}")
    return bad


# ------------------------------------------------------------------ words
def _f(v, d=1):
    return "--" if v is None else f"{v:.{d}f}"


def _sg(v, d=1):
    return "--" if v is None else f"{v:+.{d}f}"


def _rng(vals, d=0, signed=True):
    a, b = min(vals), max(vals)
    fm = _sg if signed else _f
    return f"{fm(a, d)} µm" if round(a, d) == round(b, d) else f"{fm(a, d)} to {fm(b, d)} µm"


def _chips(g: dict, m: dict, cleaned: bool) -> list[list[str]]:
    deg = math.degrees(m["tilt_mrad"] / 1000)
    flat = _vals(g, "flat")
    c = [["PV", f"{_f(m['warpage_pv_um'])} µm", "tilt removed, cleaned" if cleaned else "tilt removed"],
         ["Flatness", f"{_f(m['rms_um'], 2)} µm", "RMS, tilt removed"],
         ["Bow", f"{_sg(m.get('bow_um'))} µm", m.get("shape", "")],
         ["Tilt", f"{_f(m['tilt_mrad'], 2)} mrad", f"{deg:.2f}°"]]
    if "quad_fit_rms_um" in m:
        c.append(["After bow", f"{_f(m['quad_fit_rms_um'], 2)} µm", f"RMS · {_f(max(flat) - min(flat))} µm PV"])
    if cleaned and m.get("raw"):
        c.append(["PV as measured", f"{_f(m['raw']['warpage_pv_um'])} µm", "tilt removed, not cleaned"])
    raw = _vals(g, "raw")
    c.append(["Raw range", f"{_f(max(raw) - min(raw))} µm", "tilt included"])
    if m.get("radius_x_m") is not None:
        c.append(["Radius", f"X {_sg(m['radius_x_m'])} m · Y {_sg(m.get('radius_y_m'))} m", "+ = dome"])
    if "twist_um" in m:
        c.append(["Twist", f"{_sg(m['twist_um'])} µm", "xy term on the edge" if g.get("round") else "xy term at the corners"])
    c += [["Slope X", f"{_f(m['slope_x_um_per_mm'], 2)} µm/mm", ""], ["Slope Y", f"{_f(m['slope_y_um_per_mm'], 2)} µm/mm", ""],
          ["Grid", f"{g['n_grid'][0]} × {g['n_grid'][1]}", f"{g['pitch'][0]} × {g['pitch'][1]} mm"],
          (["Area", f"Ø {_f(g['diameter'], 2)} mm", "round, " + g["frame"]] if g.get("round") else
           ["Area", f"{_f(m['extent_mm'][0], 2)} × {_f(m['extent_mm'][1], 2)} mm", g["frame"]]),
          ["Points", f"{g['n_valid']} of {g['n_cells']}", "valid"]]
    if g["noise_um"] is not None:
        c.append(["Noise", f"{_f(g['noise_um'], 2)} µm", "median σ per point"])
    return c


def _notes(g: dict, m: dict, corr: dict, region: str, flags: dict) -> list[str]:
    e = html.escape
    out = [f"<b>Tilt:</b> best-fit plane {_f(m['slope_x_um_per_mm'], 2)} µm/mm in X, {_f(m['slope_y_um_per_mm'], 2)} µm/mm in Y "
           f"({_f(m['tilt_mrad'], 2)} mrad toward {_f(m['tilt_dir_deg'], 0)}° from +X). It is removed from every number except Raw range."]
    if "bow_um" in m:
        cxp, cyp = m.get("curv_x_per_m"), m.get("curv_y_per_m")
        where = (f"its mean round the edge of the scanned circle (Ø {_f(g['diameter'], 2)} mm)" if g.get("round")
                 else "the mean of its four corners")
        s = (f"<b>Bow:</b> {_sg(m['bow_um'])} µm, {e(m['shape'])}. The 2nd-order fit's centre sits {_f(abs(m['bow_um']))} µm "
             f"{'above' if m['bow_um'] > 0 else 'below'} {where}")
        if m.get("radius_x_m") is not None and m.get("radius_y_m") is not None:
            s += f"; radius {_sg(m['radius_x_m'])} m along X, {_sg(m['radius_y_m'])} m along Y"
        s += "."
        if cxp is not None and cyp is not None and cxp * cyp < 0:
            s += " X and Y curve in opposite directions (saddle), so the bow is the net of the two."
        if abs(m.get("twist_um", 0)) > 0.5 * abs(m["bow_um"]):
            s += f" The twist ({_sg(m['twist_um'])} µm) is large next to the bow, so the shape is partly a twist."
        s += f" With the fit taken off, {_f(m['quad_fit_rms_um'], 2)} µm RMS is left (from {_f(m['rms_um'], 2)})."
        out.append(s)
    d, b = corr.get("drift") or {}, corr.get("baseline") or {}
    s = "<b>Corrections:</b> "
    if d.get("applied"):
        s += f"drift corrected from {d['n']} checks of the first point (it moved {_f(d['span_um'], 2)} µm over {_f(d['duration_s'] / 60, 1)} min). "
    else:
        s += "no drift correction" + (" (turned off). " if d.get("n") else " (no drift checks in this scan). ")
    if b.get("applied"):
        s += f"Reference flat subtracted (its own PV {_f(b['baseline_pv_um'], 2)} µm)."
        if b.get("points_outside"):
            s += f" {b['points_outside']} points were outside the reference map and are not corrected."
    else:
        s += "No reference-flat baseline subtracted, so the stage's own flatness error is included in these numbers."
    if g["scan_min"]:
        s += f" Scan took {_f(g['scan_min'], 1)} min."
    out.append(s)
    c = corr.get("cleaning") or {}
    if not c.get("applied"):
        out.append("<b>Cleaning:</b> off; every point is shown and analysed as measured.")
    else:
        gs = [x for x in c.get("groups", []) if x.get("region") == region]
        rg = next((x for x in c.get("regions", []) if x.get("region") == region), {})
        thr = rg.get("thr_um")
        if not gs:
            out.append(f"<b>Cleaning:</b> no dust spikes or streaks found" + (f" (spike threshold {_f(thr, 0)} µm)" if thr else "") +
                       ", so every point is shown as measured.")
        else:
            rl = [x for x in gs if x["kind"] == "raised line"]
            sp = [x for x in gs if x["kind"] == "spike"]
            gp = [x for x in gs if x["kind"].startswith("gap")]
            n = sum(x["n"] for x in gs)
            parts = []
            if rl:
                parts.append(f"{len(rl)} raised streak{'s' if len(rl) > 1 else ''} along Y ({_rng([x['d_um'] for x in rl])})")
            if sp:
                parts.append(f"{len(sp)} spike group{'s' if len(sp) > 1 else ''} ({_rng([x['d_um'] for x in sp])}, threshold {_f(thr, 0)} µm)")
            if gp:
                parts.append(f"{len(gp)} sunken streak{'s' if len(gp) > 1 else ''} ({_rng([x['d_um'] for x in gp])}), kept at half depth")
            out.append(f"<b>Cleaning:</b> {n} of {g['n_valid']} points changed: " + "; ".join(parts) +
                       ". Cleaned, Bow off and every headline number use the replaced values; Leveled shows every point as measured. "
                       "Turn on Points to see them (orange = replaced" + (", purple = half depth" if gp else "") + ").")
    if flags:
        out.append("<b>Point flags:</b> " + ", ".join(f"{e(k)} × {v}" for k, v in flags.items()) + ".")
    return out


# ------------------------------------------------------------------ build
def build(sess: Session) -> tuple[str, dict]:
    """(HTML, summary). Re-runs the session's analysis with its saved choices first, so results.json,
    the app and the report always show the same numbers."""
    meta = sess.meta()
    if meta.get("kind") == "locate":
        raise Refused("Locate runs are edge profiles, not a surface: no 3-D report.")
    if meta.get("status") == "running":
        raise Refused("The scan is still running.")
    res = scan.analyze_session(sess)
    circles = analysis.round_regions(sess.recipe().get("regions"))
    _, base_pts, drift_correct, clean = scan.session_inputs(sess)
    raw_pts, pts, corr = analysis.prepare(sess.points(), sess.drift(), base_pts, drift_correct, clean)
    regions = []
    for m in res.get("regions", []):
        if not m.get("ok"):
            continue
        name = m["region"]
        g = _region_grid([p for p in raw_pts if (p.get("region") or "Region") == name],
                         [p for p in pts if (p.get("region") or "Region") == name],
                         circles.get(name) if m.get("region_shape") == "circle" else None)
        if g is None:
            continue
        bad = check_layers(g, m)
        if bad:
            raise RuntimeError(f"3-D report does not match the analysis for {name}: " + "; ".join(bad))
        cleaned = bool(m.get("raw"))
        flags = {}
        for p in pts:
            if (p.get("region") or "Region") == name:
                for k in (p.get("flag") or "").split():
                    flags[k] = flags.get(k, 0) + 1
        regions.append({"name": name, "cleaned": cleaned, "metrics": m, "chips": _chips(g, m, cleaned),
                        "notes": _notes(g, m, corr, name, flags), **g})
    if not regions:
        raise Refused("No region of this scan is a 2-D grid with enough valid points for a 3-D map.")
    info = {"title": meta.get("name") or sess.id, "sample": meta.get("sample_id") or "", "created": meta.get("created") or "",
            "session": sess.id, "kind": meta.get("kind") or "", "app": __version__,
            "analysis_version": res.get("analysis_version"), "generated": time.strftime("%Y-%m-%d %H:%M"),
            "baseline": res.get("baseline_id"),
            "original": meta["original_name"] if meta.get("original_name") not in (None, meta.get("name")) else ""}
    data = {"info": info, "regions": regions}
    return render(data), {"regions": [r["name"] for r in regions]}


def render(data: dict) -> str:
    plotly = VENDOR_PLOTLY.read_text(encoding="utf-8").replace("�", "\\ufffd")
    blob = json.dumps(data, separators=(",", ":"), default=float).replace("</", "<\\/")
    title = html.escape(data["info"]["title"])
    return (_HEAD.replace("__TITLE__", title) + "<script>" + plotly + "</script>\n<script>\nconst DATA = " + blob + ";\n" + _JS
            + "</script></body></html>")


_HEAD = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__ · 3-D height map</title>
<style>
:root{--bg:#0c1014;--panel:rgba(20,26,33,.86);--line:#2a333d;--fg:#e6eaee;--mut:#8995a1;--acc:#46a8ff}
*{box-sizing:border-box}[hidden]{display:none!important}html,body{margin:0;height:100%;background:var(--bg);color:var(--fg);font:13px/1.35 "Segoe UI",system-ui,sans-serif;overflow:hidden}
#plot{position:absolute;inset:0}
.hud{position:absolute;z-index:5;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px 12px;backdrop-filter:blur(6px)}
#info{top:14px;left:14px;display:grid;gap:8px;max-width:min(600px,calc(100vw - 28px));max-height:calc(100vh - 28px);overflow:auto}
#info h1{margin:0;font-size:15px;font-weight:650;letter-spacing:.02em;display:flex;align-items:center;gap:8px}
#info h1 span{color:var(--mut);font-weight:400;font-size:12px;flex:1}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{border:1px solid var(--line);border-radius:999px;padding:3px 10px;font-family:Consolas,"Cascadia Mono",monospace;font-size:12px;white-space:nowrap}
.chip b{color:var(--acc);font-weight:600}
#more{border:1px solid var(--line);background:transparent;color:var(--acc);border-radius:7px;padding:3px 9px;cursor:pointer;font:inherit;font-size:12px;font-weight:500}
#info.min .more{display:none}#info.min{max-width:min(460px,calc(100vw - 28px))}
#note{font-size:11.5px;color:var(--mut);display:grid;gap:4px}
#note b{color:var(--fg);font-weight:600}
#foot{font-size:10.5px;color:#5f6b77}
#ctl{top:14px;right:14px;display:grid;gap:8px;width:250px}
.seg{display:flex;border:1px solid var(--line);border-radius:7px;overflow:hidden}
.seg button{flex:1;border:0;background:transparent;color:var(--fg);padding:6px 3px;cursor:pointer;font:inherit;font-size:11.5px;border-right:1px solid var(--line)}
.seg button:last-child{border-right:0}.seg button.on{background:var(--acc);color:#06121f;font-weight:600}
label.r{display:grid;grid-template-columns:auto 1fr auto;gap:8px;align-items:center;font-size:12px;color:var(--mut)}
label.r output{font-family:Consolas,monospace;color:var(--fg);min-width:44px;text-align:right}
input[type=range]{accent-color:var(--acc);width:100%}
.tg{display:flex;gap:6px}
.tg button{flex:1;border:1px solid var(--line);background:transparent;color:var(--mut);border-radius:7px;padding:5px 0;cursor:pointer;font:inherit;font-size:12px}
.tg button.on{border-color:var(--acc);color:var(--acc)}
#pln.on{border-color:#3fd0c9;color:#3fd0c9}#bow.on{border-color:#ff6fa8;color:#ff6fa8}#pv.on{border-color:#ffd166;color:#ffd166}
#mdesc{font-size:11.5px;color:var(--mut)}
@media (max-width:700px){#ctl{top:auto;bottom:14px;right:14px;left:14px;width:auto}#info{max-width:calc(100vw - 28px);max-height:45vh}}
</style></head><body>
<div id="plot"></div>
<div class="hud min" id="info">
  <h1>__TITLE__ · height map<span id="date"></span><button id="more" title="Show or hide the details">Details ▾</button></h1>
  <div class="chips" id="chips"></div>
  <div id="note" class="more"></div>
  <div id="foot" class="more"></div>
</div>
<div class="hud" id="ctl">
  <div class="seg" id="reg" hidden></div>
  <div class="seg" id="mode"></div>
  <div id="mdesc"></div>
  <label class="r">Z scale<input type="range" id="zs" min="0.05" max="0.9" step="0.01" value="0.35"><output id="zo"></output></label>
  <div class="seg" id="view"><button data-v="iso" class="on">3D</button><button data-v="top">Top</button><button data-v="sx">Side X</button><button data-v="sy">Side Y</button></div>
  <div class="tg"><button id="rot" class="on">Rotate</button><button id="pts">Points</button><button id="cnt" class="on">Contours</button></div>
  <div class="tg"><button id="srf" class="on">Surface</button><button id="pln">Plane</button><button id="bow">Bow</button><button id="pv">PV</button></div>
</div>
'''

_JS = r'''
const $ = (s) => document.querySelector(s);
const f = (v, d = 1) => (v == null ? '--' : (+v).toFixed(d)), sg = (v, d = 1) => (v == null ? '--' : (v >= 0 ? '+' : '') + (+v).toFixed(d));
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const I = DATA.info;
$('#date').textContent = [I.sample, I.created].filter(Boolean).join(' · ');
$('#foot').textContent = `${I.original ? `Renamed from “${I.original}” · ` : ''}Session ${I.session} · BowMapper ${I.app} · analysis v${I.analysis_version} · report ${I.generated}. Numbers are the app's own analysis of this session.`;
$('#more').addEventListener('click', () => { const m = $('#info').classList.toggle('min'); $('#more').textContent = m ? 'Details ▾' : 'Hide ▴'; });
const state = { r: 0, mode: 'clean', zs: 0.35, rot: true, pts: false, srf: true, pln: false, bow: false, pv: false, cnt: true, ang: 0.9, view: 'iso' };
let D = null;
const fl = (g) => g.flat().filter((v) => v != null);
const mm = (g) => { let lo = Infinity, hi = -Infinity; for (const r of g) for (const v of r) if (v != null) { if (v < lo) lo = v; if (v > hi) hi = v; } return [lo, hi]; };
const arg = (g, best) => { let b = null, p = [0, 0]; g.forEach((r, i) => r.forEach((v, j) => { if (v != null && (b == null || best(v, b))) { b = v; p = [i, j]; } })); return [b, p]; };
function MD() {
  return { raw: 'Height above the lowest point, tilt included.', lev: 'Best-fit plane removed. Every point as measured.',
    clean: 'Best-fit plane removed, flagged points replaced. Every headline number is computed on this.',
    flat: (D.cleaned ? 'Cleaned' : 'Leveled') + ' minus the 2nd-order bow fit: local texture only.' };
}
function setRegion(k) {
  state.r = k; D = DATA.regions[k];
  const modes = [['raw', 'Raw'], ['lev', 'Leveled'], ...(D.cleaned ? [['clean', 'Cleaned']] : []), ['flat', 'Bow off']];
  if (!modes.some(([v]) => v === state.mode)) state.mode = D.cleaned ? 'clean' : 'lev';
  if (state.mode === 'clean' && !D.cleaned) state.mode = 'lev';
  $('#mode').innerHTML = modes.map(([v, t]) => `<button data-v="${v}"${v === state.mode ? ' class="on"' : ''}>${t}</button>`).join('');
  $('#chips').innerHTML = D.chips.map(([k, v, s], i) => `<span class="chip${i > 3 ? ' more' : ''}">${esc(k)} <b>${esc(v)}</b>${s ? ' ' + esc(s) : ''}</span>`).join('');
  $('#note').innerHTML = D.notes.map((n) => `<span>${n}</span>`).join('');
}
const zOf = () => D[state.mode === 'clean' && !D.cleaned ? 'lev' : state.mode];
const isRaw = () => state.mode === 'raw';
function zLim() {
  const g = [zOf(), isRaw() ? D.fit_raw : D.dome, ...(isRaw() ? [D.plane_raw] : [])];
  let lo = Infinity, hi = -Infinity; for (const x of g) { const [a, b] = mm(x); lo = Math.min(lo, a); hi = Math.max(hi, b); }
  if (!isRaw()) { lo = Math.min(lo, 0); hi = Math.max(hi, 0); }
  const p = (hi - lo) * 0.04 || 1; return [lo - p, hi + p];
}
function exag() { const [a, b] = zLim(); return state.zs * (D.x[D.x.length - 1] - D.x[0]) / ((b - a) / 1000); }
function niceStep(span) { const r = span / 12 || 1, p = Math.pow(10, Math.floor(Math.log10(r))); return [1, 2, 5, 10].map((m) => m * p).find((s) => s >= r); }
let ANN = [];
const an = (x, y, z, text, color, ay, ax = 0, size = 12) => ANN.push({ x, y, z, text, showarrow: true, arrowhead: 0, arrowwidth: 1, arrowcolor: color, ax, ay, font: { color, size }, bgcolor: 'rgba(12,16,20,0.85)', bordercolor: color, borderwidth: 1, borderpad: 3 });
const X0 = () => D.x[0], X1 = () => D.x[D.x.length - 1], Y0 = () => D.y[0], Y1 = () => D.y[D.y.length - 1];
const lvl = (v, c, op) => ({ type: 'surface', x: [X0(), X1()], y: [Y0(), Y1()], z: [[v, v], [v, v]], colorscale: [[0, c], [1, c]], showscale: false, opacity: op, hoverinfo: 'skip' });
const solid = (zz, c, op, name) => ({ type: 'surface', x: D.x, y: D.y, z: zz, colorscale: [[0, c], [1, c]], showscale: false, opacity: op, hovertemplate: name + '<br>X %{x:.2f} Y %{y:.2f}<br>%{z:.1f} µm<extra></extra>', lighting: { ambient: 0.9, diffuse: 0.3 } });
function traces() {
  ANN = [];
  const z = zOf(), [lo, hi] = mm(z), div = !isRaw(), m = Math.max(-lo, hi);
  const t = [{
    type: 'surface', x: D.x, y: D.y, z, visible: state.srf, connectgaps: false,
    ...(div ? { colorscale: 'RdBu', reversescale: true, cmid: 0, cmin: -m, cmax: m } : { colorscale: 'Viridis', cmin: lo, cmax: hi }),
    colorbar: { title: { text: 'µm', side: 'top' }, thickness: 14, len: 0.6, x: 1.0, tickfont: { color: '#c9d1d9' }, outlinewidth: 0 },
    contours: { z: { show: state.cnt, usecolormap: false, color: 'rgba(255,255,255,0.45)', width: 1, start: lo, end: hi, size: niceStep(hi - lo), project: { z: false } } },
    lighting: { ambient: 0.65, diffuse: 0.7, specular: 0.15, roughness: 0.6 }, lightposition: { x: 100, y: 200, z: 1000 },
    hovertemplate: 'X %{x:.2f} mm<br>Y %{y:.2f} mm<br><b>%{z:.1f} µm</b><extra></extra>',
  }];
  if (state.pts) {
    const P = [[[], [], []], [[], [], []], [[], [], []]];
    z.forEach((row, i) => row.forEach((v, j) => { if (v == null) return; const b = P[D.flag[i][j]] || P[0]; b[0].push(D.x[j]); b[1].push(D.y[i]); b[2].push(v); }));
    t.push({ type: 'scatter3d', mode: 'markers', x: P[0][0], y: P[0][1], z: P[0][2], marker: { size: 2, color: '#ffffff', opacity: 0.8 }, hoverinfo: 'skip' });
    t.push({ type: 'scatter3d', mode: 'markers', x: P[1][0], y: P[1][1], z: P[1][2], marker: { size: 4, color: '#ffb000', line: { color: '#000', width: 1 } }, hovertemplate: 'Replaced in Cleaned<br>X %{x:.2f} Y %{y:.2f}<br>%{z:.1f} µm<extra></extra>' });
    t.push({ type: 'scatter3d', mode: 'markers', x: P[2][0], y: P[2][1], z: P[2][2], marker: { size: 4, color: '#c77dff', line: { color: '#000', width: 1 } }, hovertemplate: 'Kept at half depth in Cleaned<br>X %{x:.2f} Y %{y:.2f}<br>%{z:.1f} µm<extra></extra>' });
  }
  if (state.pln) t.push(isRaw() ? solid(D.plane_raw, '#3fd0c9', 0.45, 'Best-fit plane') : lvl(0, '#3fd0c9', 0.4));
  const M = D.metrics;
  if (state.bow && M.bow_um != null) {
    const B = D.bow, raw = isRaw();
    t.push(solid(raw ? D.fit_raw : D.dome, '#ff6fa8', state.srf ? 0.6 : 0.85, 'Bow fit'));
    const cz = raw ? B.centre_raw : B.centre[2], kz = raw ? B.corners_raw : B.corners.map((c) => c[2]), km = kz.reduce((a, b) => a + b, 0) / 4;
    t.push({ type: 'scatter3d', mode: 'markers', x: [B.centre[0], ...B.corners.map((c) => c[0])], y: [B.centre[1], ...B.corners.map((c) => c[1])], z: [cz, ...kz],
      text: ['Bow fit, centre', ...B.corners.map(() => B.kind === 'edge' ? 'Bow fit, edge' : 'Bow fit, corner')],
      marker: { size: 5, color: '#ff6fa8', symbol: 'diamond', line: { color: '#000', width: 1 } }, hovertemplate: '%{text}<br>X %{x:.2f} Y %{y:.2f}<br>%{z:.1f} µm<extra></extra>' });
    if (!raw) {
      t.push(lvl(km, '#ff6fa8', 0.12));
      t.push({ type: 'scatter3d', mode: 'lines', x: [B.centre[0], B.centre[0]], y: [B.centre[1], B.centre[1]], z: [km, cz], line: { color: '#ff6fa8', width: 6 }, hoverinfo: 'skip' });
      const edge = B.kind === 'edge';
      an(B.centre[0], B.centre[1], cz, `<b>Bow ${sg(M.bow_um)} µm</b> (centre − ${edge ? 'edge' : 'corners'})`, '#ff8fbd', cz >= km ? -95 : 95, -150, 14);
      an(B.corners[1][0], B.corners[1][1], kz[1], `${edge ? 'Edge' : 'Corner'} mean ${sg(km)} µm`, '#ff8fbd', cz >= km ? 30 : -30);
    } else an(B.centre[0], B.centre[1], cz, `<b>Bow ${sg(M.bow_um)} µm</b> (tilt removed)`, '#ff8fbd', -40, 0, 14);
  }
  if (state.pv) {
    const [mn, a] = arg(z, (v, b) => v < b), [mx, b] = arg(z, (v, c) => v > c);
    t.push(lvl(mn, '#ffd166', 0.16), lvl(mx, '#ffd166', 0.16));
    t.push({ type: 'scatter3d', mode: 'markers', x: [D.x[b[1]], D.x[a[1]]], y: [D.y[b[0]], D.y[a[0]]], z: [mx, mn], text: ['High', 'Low'],
      marker: { size: 5, color: ['#ff5d5d', '#5da9ff'], line: { color: '#000', width: 1 } }, hovertemplate: '%{text}<br>X %{x:.2f} Y %{y:.2f}<extra></extra>' });
    an(D.x[b[1]], D.y[b[0]], mx, `High ${f(mx)} µm`, '#ffd166', -30);
    an(D.x[a[1]], D.y[a[0]], mn, `Low ${f(mn)} µm`, '#ffd166', 30);
    const cx = X1() + 4, cy = Y1() + 4, x1 = X1(), y1 = Y1();
    t.push({ type: 'scatter3d', mode: 'lines', x: [cx, cx, null, x1, cx, null, x1, cx], y: [cy, cy, null, y1, cy, null, y1, cy], z: [mn, mx, null, mx, mx, null, mn, mn], line: { color: '#ffd166', width: 5 }, hoverinfo: 'skip' });
    an(cx, cy, (mn + mx) / 2, `<b>PV ${f(mx - mn)} µm</b>`, '#ffd166', 0, 70, 14);
  }
  return t;
}
const ax = (t) => ({ title: { text: t, font: { color: '#c9d1d9', size: 12 } }, tickfont: { color: '#9aa5b1', size: 10 }, gridcolor: '#2a333d', zerolinecolor: '#3a4551', backgroundcolor: '#0c1014', showbackground: true });
function camera() {
  if (state.view === 'top') return { eye: { x: 0, y: 0, z: 3.0 }, up: { x: 0, y: 1, z: 0 } };
  if (state.view === 'sx') return { eye: { x: 0, y: -2.3, z: 0.05 } };
  if (state.view === 'sy') return { eye: { x: 2.3, y: 0, z: 0.05 } };
  return { eye: { x: 2.1 * Math.cos(state.ang), y: 2.1 * Math.sin(state.ang), z: 0.95 } };
}
function layout() {
  const w = X1() - X0(), h = Y1() - Y0(), lab = D.frame.startsWith('die') ? ['u', 'v'] : ['X', 'Y'];
  return { paper_bgcolor: '#0c1014', margin: { l: 0, r: 0, t: 0, b: 0 }, showlegend: false,
    scene: { xaxis: ax(`${lab[0]} (mm)`), yaxis: ax(`${lab[1]} (mm)`), zaxis: { ...ax('Height (µm)'), range: zLim() }, aspectmode: 'manual', aspectratio: { x: 1, y: h / w, z: state.zs }, camera: camera(), annotations: ANN } };
}
const el = $('#plot');
const lbl = () => { $('#zo').textContent = `×${Math.round(exag())}`; $('#mdesc').textContent = MD()[state.mode]; };
function redraw() { Plotly.react(el, traces(), layout()); lbl(); }
if (DATA.regions.length > 1) { $('#reg').hidden = false; $('#reg').innerHTML = DATA.regions.map((r, k) => `<button data-v="${k}"${k ? '' : ' class="on"'}>${esc(r.name)}</button>`).join(''); }
setRegion(0);
Plotly.newPlot(el, traces(), layout(), { responsive: true, displaylogo: false });
lbl();
let last = performance.now();
function spin(now) { const dt = (now - last) / 1000; last = now; if (state.rot && state.view === 'iso') { state.ang += dt * 0.25; Plotly.relayout(el, { 'scene.camera': camera() }); } requestAnimationFrame(spin); }
requestAnimationFrame(spin);
el.addEventListener('pointerdown', () => { if (state.rot) { state.rot = false; $('#rot').classList.remove('on'); } });
const seg = (id, key, after) => $(id).addEventListener('click', (e) => { const b = e.target.closest('button'); if (!b) return; state[key] = b.dataset.v; [...$(id).children].forEach((x) => x.classList.toggle('on', x === b)); after ? after() : redraw(); });
seg('#mode', 'mode');
seg('#reg', 'r', () => { setRegion(+state.r); redraw(); });
seg('#view', 'view', () => { if (state.view !== 'iso') { state.rot = false; $('#rot').classList.remove('on'); } Plotly.relayout(el, { 'scene.camera': camera() }); });
$('#zs').addEventListener('input', (e) => { state.zs = +e.target.value; Plotly.relayout(el, { 'scene.aspectratio.z': state.zs }); lbl(); });
const tog = (id, key) => $(id).addEventListener('click', () => { state[key] = !state[key]; $(id).classList.toggle('on', state[key]); if (key === 'rot') { if (state.rot && state.view !== 'iso') { state.view = 'iso'; [...$('#view').children].forEach((x) => x.classList.toggle('on', x.dataset.v === 'iso')); } } else redraw(); });
['rot', 'pts', 'cnt', 'srf', 'pln', 'bow', 'pv'].forEach((k) => tog('#' + k, k));
'''
