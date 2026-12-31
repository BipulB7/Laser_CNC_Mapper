"""Height-map analysis: tilt, warpage, signed bow, curvature, region steps.

Conventions
  height  = machine Z of the sensor - distance from the sensor face (mm),
            so larger height = surface closer to the laser (higher).
  bow     = (fitted quadratic at the centre) - (mean of it at the four
            corners), after removing the best-fit plane. Positive = dome
            (centre high, convex toward the laser), negative = dish.
            Round regions (disks, wafers): the centre minus the mean of the
            fit round the edge circle of the scanned area, so a disk's bow is
            centre vs edge (corners would sit outside the part).
  radial  = round regions only: ring-averaged height vs distance from the
            centre, relative to the outermost ring (so its centre value is
            close to the bow), with the bow fit's own ring average alongside.
  warpage = peak-to-valley of the residual after removing the best-fit plane.
  radius  = principal-axis radius of the fitted quadratic, signed like bow:
            positive = dome, negative = dish.

Cleaning (on by default, see clean_points): before the metrics are computed, single-point
spikes (dust) and short raised lines are replaced by the median of their good neighbours,
and short sunken lines (likely seams between dies/XCDs) are kept at half depth. Metrics
are reported on the cleaned surface, with the raw-data values alongside in overall["raw"].
"""

from __future__ import annotations

import math

import numpy as np

ANALYSIS_VERSION = 2          # bump when results change, so saved sessions are re-analysed
CLEAN_LINE_UM = 25.0          # a streak point stands out from its row by more than this
CLEAN_LINE_MIN_PTS = 3        # ...for at least this many points in a column
CLEAN_SPIKE_MIN_UM = 30.0     # spike threshold floor
CLEAN_SPIKE_MADS = 5.0        # spike threshold = max(floor, this x robust sigma of the local residual)


def _valid(points: list[dict], key: str = "height_mm", die_axes: bool = False):
    """x, y, h of the valid points. die_axes: use the scan's own (u, v) frame, aligned to the
    located part outline, when every valid point has it; otherwise work XY."""
    rows = [p for p in points if p.get(key) not in (None, "") and _isnum(p.get(key))]
    if not rows:
        return np.empty(0), np.empty(0), np.empty(0), rows
    ux, vy = ("u", "v") if die_axes and all(_isnum(p.get("u")) and _isnum(p.get("v")) for p in rows) else ("x_work", "y_work")
    x = np.array([float(p[ux]) for p in rows])
    y = np.array([float(p[vy]) for p in rows])
    h = np.array([float(p[key]) for p in rows])
    return x, y, h, rows


def _isnum(v) -> bool:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return False
    return math.isfinite(f)


def plane_fit(x, y, h):
    A = np.c_[x, y, np.ones_like(x)]
    coef, *_ = np.linalg.lstsq(A, h, rcond=None)
    return coef  # a, b, c : h = a x + b y + c


def round_regions(regions: list | None) -> dict:
    """{region name: (cx, cy, r)} for the round regions of a recipe (part frame, mm)."""
    out = {}
    for i, g in enumerate(regions or []):
        if not isinstance(g, dict) or str(g.get("shape") or "").lower() not in ("circle", "round"):
            continue
        try:
            d = float(g["diameter"]) if g.get("diameter") not in (None, "") else 2 * float(g["r"])
            out[g.get("name") or f"Region {i + 1}"] = (float(g.get("cx") or 0.0), float(g.get("cy") or 0.0), d / 2)
        except (KeyError, TypeError, ValueError):
            continue
    return out


def surface_metrics(x, y, h, circle: tuple | None = None) -> dict:
    """Metrics for one surface (heights in mm, coordinates in mm).

    circle = (cx, cy, r) for a round region: the fit is centred on the circle and the bow
    and twist are taken round its edge instead of at the corners of the bounding box."""
    n = len(h)
    if n < 3:
        return {"n_valid": int(n), "ok": False, "reason": "fewer than 3 valid points"}
    a, b, c = plane_fit(x, y, h)
    resid = h - (a * x + b * y + c)
    out = {
        "n_valid": int(n),
        "ok": True,
        "mean_height_mm": float(h.mean()),
        "slope_x_um_per_mm": float(a * 1000),
        "slope_y_um_per_mm": float(b * 1000),
        "tilt_mrad": float(math.atan(math.hypot(a, b)) * 1000),
        "tilt_dir_deg": float(math.degrees(math.atan2(b, a))),
        "warpage_pv_um": float((resid.max() - resid.min()) * 1000),
        "rms_um": float(np.sqrt(np.mean(resid ** 2)) * 1000),
        "resid_min_um": float(resid.min() * 1000),
        "resid_max_um": float(resid.max() * 1000),
        "extent_mm": [float(x.max() - x.min()), float(y.max() - y.min())],
        "center_mm": [float((x.max() + x.min()) / 2), float((y.max() + y.min()) / 2)],
    }
    span_x = x.max() - x.min()
    span_y = y.max() - y.min()
    if n >= 6 and span_x > 0 and span_y > 0:
        if circle:
            xc, yc, R = (float(v) for v in circle)
            out["center_mm"] = [xc, yc]
        else:
            xc, yc = out["center_mm"]
        u, v = x - xc, y - yc
        A = np.c_[np.ones_like(u), u, v, u * u, u * v, v * v]
        q, *_ = np.linalg.lstsq(A, h, rcond=None)
        cxx, cxy, cyy = q[3], q[4], q[5]
        if circle:
            # mean of the quadratic round the circle of radius R about the centre: (cxx + cyy) R^2 / 2
            bow = -(cxx + cyy) * R * R / 2 * 1000
            twist = cxy * R * R / 2 * 1000                  # the uv term at 45 deg on the edge
            out.update({"bow_def": "edge", "scan_diameter_mm": float(2 * R)})
        else:
            hx, hy = span_x / 2, span_y / 2
            bow = -(cxx * hx * hx + cyy * hy * hy) * 1000
            twist = cxy * hx * hy * 1000
        out.update({
            "bow_um": float(bow),
            "shape": "dome (centre high)" if bow > 0 else "dish (centre low)",
            "curv_x_per_m": float(-2 * cxx * 1000),          # + = dome, like bow
            "curv_y_per_m": float(-2 * cyy * 1000),
            "radius_x_m": float(-1 / (2 * cxx) / 1000) if abs(cxx) > 1e-12 else None,
            "radius_y_m": float(-1 / (2 * cyy) / 1000) if abs(cyy) > 1e-12 else None,
            "twist_um": float(twist),
            "quad_fit_rms_um": float(np.sqrt(np.mean((h - A @ q) ** 2)) * 1000),
        })
    elif n >= 3:
        # A line scan: fit a parabola along the longer direction.
        t = x if span_x >= span_y else y
        tc = (t.max() + t.min()) / 2
        if t.max() > t.min():
            p = np.polyfit(t - tc, h, 2)
            half = (t.max() - t.min()) / 2
            bow = -p[0] * half * half * 1000
            out.update({"bow_um": float(bow), "shape": "dome (centre high)" if bow > 0 else "dish (centre low)",
                        "radius_m": float(-1 / (2 * p[0]) / 1000) if abs(p[0]) > 1e-12 else None})
    return out


def radial_profile(x, y, h, circle: tuple, bow_um: float | None = None) -> dict | None:
    """Ring-averaged height (tilt removed) vs distance from the centre of a round region.

    Rings are one grid pitch wide. Values are um relative to the outermost ring, so a dome
    starts high at the centre and comes down to 0 at the edge; fit_um is the bow fit's own
    ring average, bow * (1 - (rho / r)^2)."""
    if len(h) < 6:
        return None
    xc, yc, R = (float(v) for v in circle)
    a, b, c = plane_fit(x, y, h)
    res = (h - (a * x + b * y + c)) * 1000
    rho = np.hypot(x - xc, y - yc)
    w = _typical_pitch(x, y)
    if not w > 0:
        return None
    Rf = R if R > 0 else float(rho.max())
    fit = bow_um * (1 - (rho / Rf) ** 2) if bow_um is not None else None
    k = np.floor(rho / w + 0.5).astype(int)
    bins = sorted(set(k.tolist()))
    rows = []
    for b_ in bins:
        m = k == b_
        rows.append((float(rho[m].mean()), float(res[m].mean()), float(res[m].min()), float(res[m].max()), int(m.sum()),
                     float(fit[m].mean()) if fit is not None else None))
    if len(rows) < 2:
        return None
    edge, fedge = rows[-1][1], rows[-1][5]
    out = {"r_mm": [round(r[0], 4) for r in rows], "mean_um": [round(r[1] - edge, 3) for r in rows],
           "min_um": [round(r[2] - edge, 3) for r in rows], "max_um": [round(r[3] - edge, 3) for r in rows],
           "n": [r[4] for r in rows], "ring_mm": round(w, 4), "radius_mm": round(Rf, 4)}
    if fit is not None:                       # same rings, same reference, so it overlays the data
        out["fit_um"] = [round(r[5] - fedge, 3) for r in rows]
    return out


def grid_maps(points: list[dict], key: str = "height_mm") -> list[dict]:
    """Per-region 2-D arrays (row = iy) of raw height and plane-removed residual (um)."""
    regions: dict[str, list[dict]] = {}
    for p in points:
        regions.setdefault(p.get("region") or "Region", []).append(p)
    out = []
    for name, rows in regions.items():
        try:
            nx = max(int(p["ix"]) for p in rows) + 1
            ny = max(int(p["iy"]) for p in rows) + 1
        except (KeyError, ValueError, TypeError):
            continue
        xs = [None] * nx
        ys = [None] * ny
        raw = [[None] * nx for _ in range(ny)]
        res = [[None] * nx for _ in range(ny)]
        cflag = [[0] * nx for _ in range(ny)]
        x, y, h, vrows = _valid(rows, key)
        plane = plane_fit(x, y, h) if len(h) >= 3 else None
        for p in rows:
            ix, iy = int(p["ix"]), int(p["iy"])
            xs[ix] = float(p["u"]) if _isnum(p.get("u")) else float(p["x_work"])
            ys[iy] = float(p["v"]) if _isnum(p.get("v")) else float(p["y_work"])
            cflag[iy][ix] = {"replaced": 1, "gap50": 2}.get(p.get("clean") or "", 0)
            v = p.get(key)
            if _isnum(v):
                v = float(v)
                raw[iy][ix] = round(v, 6)
                if plane is not None:
                    a, b, c = plane
                    res[iy][ix] = round((v - (a * float(p["x_work"]) + b * float(p["y_work"]) + c)) * 1000, 3)
        out.append({"region": name, "x": xs, "y": ys, "height_mm": raw, "residual_um": res, "clean_flag": cflag})
    return out


# ------------------------------------------------------------------ cleaning
def _nanmed(vals) -> float:
    vals = [v for v in vals if math.isfinite(v)]
    return float(np.median(vals)) if vals else math.nan


def _plane_grid(H, X, Y, mask):
    m = mask & np.isfinite(H)
    if m.sum() < 3:
        return np.zeros_like(H)
    a, b, c = plane_fit(X[m], Y[m], H[m])
    return a * X + b * Y + c


def clean_points(points: list[dict], key: str = "height_mm") -> tuple[list[dict], dict]:
    """Replace dust spikes and raised streaks; keep sunken streaks (likely die/XCD seams) at half depth.

    Works per region on the scan grid (ix, iy). Returns new point dicts with `key` cleaned,
    the original kept in `<key>_raw`, and `clean` = "replaced" / "gap50" on changed points.
    Regions without a usable grid (line scans, point lists) are passed through unchanged.
    """
    out = [dict(p) for p in points]
    info = {"applied": True, "n_replaced": 0, "n_gap_half": 0, "groups": [], "regions": []}
    regions: dict[str, list[int]] = {}
    for k, p in enumerate(out):
        regions.setdefault(p.get("region") or "Region", []).append(k)
    for name, idx in regions.items():
        try:
            ij = [(int(out[k]["iy"]), int(out[k]["ix"])) for k in idx]
        except (KeyError, ValueError, TypeError):
            continue
        ny = max(i for i, _ in ij) + 1
        nx = max(j for _, j in ij) + 1
        if nx < 5 or ny < 5:
            continue
        H = np.full((ny, nx), np.nan)
        X = np.full((ny, nx), np.nan)
        Y = np.full((ny, nx), np.nan)
        K = np.full((ny, nx), -1, int)
        for k, (i, j) in zip(idx, ij):
            p = out[k]
            if _isnum(p.get(key)) and _isnum(p.get("x_work")) and _isnum(p.get("y_work")):
                H[i, j] = float(p[key]) * 1000          # um
                X[i, j] = float(p["x_work"])
                Y[i, j] = float(p["y_work"])
                K[i, j] = k
        ok = np.isfinite(H)
        if ok.sum() < 25:
            continue
        lev = H - _plane_grid(H, X, Y, ok)
        # (1) streaks: runs down a column that stand out from their own row (+-2 cols)
        dh = np.full_like(H, np.nan)
        for i in range(ny):
            for j in range(nx):
                if ok[i, j]:
                    dh[i, j] = lev[i, j] - _nanmed([lev[i, b] for b in range(max(0, j - 2), min(nx, j + 3)) if b != j])
        flag = np.zeros_like(ok)
        for j in range(1, nx - 1):          # edge columns only have one-sided neighbours: skip
            i = 0
            while i < ny:
                s0 = np.sign(dh[i, j]) if math.isfinite(dh[i, j]) else 0
                k2 = i
                while k2 < ny and math.isfinite(dh[k2, j]) and abs(dh[k2, j]) > CLEAN_LINE_UM and np.sign(dh[k2, j]) == s0:
                    k2 += 1
                if k2 - i >= CLEAN_LINE_MIN_PTS:
                    flag[i:k2, j] = True
                i = max(k2, i + 1)
        # (2) spikes: single points far from their 5x5 neighbourhood
        med = np.full_like(H, np.nan)
        for i in range(ny):
            for j in range(nx):
                if ok[i, j]:
                    med[i, j] = _nanmed([lev[a, b] for a in range(max(0, i - 2), min(ny, i + 3))
                                         for b in range(max(0, j - 2), min(nx, j + 3)) if (a, b) != (i, j) and not flag[a, b]])
        d = lev - med
        good = ok & ~flag & np.isfinite(d)
        mad = 1.4826 * float(np.median(np.abs(d[good]))) if good.any() else 0.0
        thr = max(CLEAN_SPIKE_MIN_UM, CLEAN_SPIKE_MADS * mad)
        flag |= ok & np.isfinite(d) & (np.abs(d) > thr)
        if not flag.any():
            info["regions"].append({"region": name, "thr_um": round(thr, 1), "n": 0})
            continue
        # re-level without the flagged points, then fill each flagged point from its good neighbours
        lev = H - _plane_grid(H, X, Y, ok & ~flag)
        clean = lev.copy()
        for i, j in zip(*np.where(flag)):
            clean[i, j] = _nanmed([lev[a, b] for a in range(max(0, i - 2), min(ny, i + 3))
                                   for b in range(max(0, j - 2), min(nx, j + 3)) if ok[a, b] and not flag[a, b]])
            if not math.isfinite(clean[i, j]):
                clean[i, j] = lev[i, j]
        # group flagged points (8-connected); sunken lines keep half their depth
        seen = np.zeros_like(flag)
        nreg = 0
        for i0, j0 in zip(*np.where(flag)):
            if seen[i0, j0]:
                continue
            stack, g = [(i0, j0)], []
            while stack:
                a, b = stack.pop()
                if seen[a, b]:
                    continue
                seen[a, b] = True
                g.append((a, b))
                for di in (-1, 0, 1):
                    for dj in (-1, 0, 1):
                        a2, b2 = a + di, b + dj
                        if 0 <= a2 < ny and 0 <= b2 < nx and flag[a2, b2] and not seen[a2, b2]:
                            stack.append((a2, b2))
            dd = float(np.mean([lev[p] - clean[p] for p in g]))
            line = len(g) >= CLEAN_LINE_MIN_PTS
            gap = line and dd < 0
            for a, b in g:
                if gap:
                    clean[a, b] += 0.5 * (lev[a, b] - clean[a, b])
                k = K[a, b]
                p = out[k]
                p[key + "_raw"] = p[key]
                p[key] = float((H[a, b] + clean[a, b] - lev[a, b]) / 1000)
                p["clean"] = "gap50" if gap else "replaced"
                nreg += 1
                info["n_gap_half" if gap else "n_replaced"] += 1
            xs = [X[p] for p in g]
            ys = [Y[p] for p in g]
            info["groups"].append({"region": name, "n": len(g), "kind": "gap (kept 50%)" if gap else ("raised line" if line else "spike"),
                                   "d_um": round(dd, 1), "x": [round(min(xs), 2), round(max(xs), 2)], "y": [round(min(ys), 2), round(max(ys), 2)]})
        info["regions"].append({"region": name, "thr_um": round(thr, 1), "n": nreg})
    info["groups"].sort(key=lambda g: -g["n"])
    return out, info


# ------------------------------------------------------------------ corrections
def drift_correction(points: list[dict], drift: list[dict]) -> tuple[list[dict], dict]:
    """Subtract the drift-point change (linear in time) from each height."""
    d = [r for r in drift if _isnum(r.get("height_mm")) and _isnum(r.get("t"))]
    info = {"applied": False, "n": len(d)}
    if len(d) < 2:
        return points, info
    t = np.array([float(r["t"]) for r in d])
    h = np.array([float(r["height_mm"]) for r in d])
    order = np.argsort(t)
    t, h = t[order], h[order]
    out = []
    for p in points:
        q = dict(p)
        if _isnum(p.get("height_mm")) and _isnum(p.get("t")):
            corr = float(np.interp(float(p["t"]), t, h)) - h[0]
            q["height_mm"] = float(p["height_mm"]) - corr
            q["drift_um"] = round(corr * 1000, 3)
        out.append(q)
    info.update({"applied": True, "span_um": float((h.max() - h.min()) * 1000),
                 "end_minus_start_um": float((h[-1] - h[0]) * 1000), "duration_s": float(t[-1] - t[0])})
    return out, info


def baseline_correction(points: list[dict], baseline: list[dict]) -> tuple[list[dict], dict]:
    """Subtract the reference-flat map (plane removed) at each point's machine XY."""
    bx = np.array([float(p["x_mach"]) for p in baseline if _isnum(p.get("height_mm"))])
    by = np.array([float(p["y_mach"]) for p in baseline if _isnum(p.get("height_mm"))])
    bh = np.array([float(p["height_mm"]) for p in baseline if _isnum(p.get("height_mm"))])
    info = {"applied": False}
    if bh.size < 3:
        info["reason"] = "baseline has fewer than 3 valid points"
        return points, info
    a, b, c = plane_fit(bx, by, bh)
    br = bh - (a * bx + b * by + c)
    pitch = _typical_pitch(bx, by)
    lo_x, hi_x = bx.min() - pitch, bx.max() + pitch
    lo_y, hi_y = by.min() - pitch, by.max() + pitch
    out = []
    outside = 0
    for p in points:
        q = dict(p)
        if _isnum(p.get("height_mm")):
            x, y = float(p["x_mach"]), float(p["y_mach"])
            if lo_x <= x <= hi_x and lo_y <= y <= hi_y:
                d2 = (bx - x) ** 2 + (by - y) ** 2
                k = min(4, d2.size)
                idx = np.argpartition(d2, k - 1)[:k]
                if d2[idx].min() < 1e-12:
                    corr = float(br[idx[np.argmin(d2[idx])]])
                else:
                    w = 1.0 / d2[idx]
                    corr = float(np.sum(w * br[idx]) / np.sum(w))
                q["height_mm"] = float(p["height_mm"]) - corr
                q["baseline_um"] = round(corr * 1000, 3)
            else:
                outside += 1
                q["flag"] = (q.get("flag") or "") + " no-baseline"
        out.append(q)
    info.update({"applied": True, "baseline_pv_um": float((br.max() - br.min()) * 1000),
                 "points_outside": outside})
    return out, info


def _typical_pitch(x, y) -> float:
    if x.size < 2:
        return 1.0
    ux = np.unique(np.round(x, 3))
    uy = np.unique(np.round(y, 3))
    steps = [np.median(np.diff(u)) for u in (ux, uy) if u.size > 1]
    return float(max(steps)) if steps else 1.0


# ------------------------------------------------------------------ session-level
_RAW_KEYS = ("bow_um", "warpage_pv_um", "rms_um", "radius_x_m", "radius_y_m", "twist_um", "quad_fit_rms_um")


def prepare(points: list[dict], drift: list[dict] | None = None, baseline: list[dict] | None = None,
            drift_correct: bool = True, clean: bool = True) -> tuple[list[dict], list[dict], dict]:
    """The corrected points every metric is computed from: (before cleaning, after cleaning, corrections info).
    analyze() and the 3-D report (report3d.py) both start here, so they always work on identical data."""
    pts = [dict(p) for p in points]
    info: dict = {}
    if drift_correct and drift:
        pts, info["drift"] = drift_correction(pts, drift)
    else:
        info["drift"] = {"applied": False}
    if baseline:
        pts, info["baseline"] = baseline_correction(pts, baseline)
    else:
        info["baseline"] = {"applied": False}
    raw_pts = pts
    if clean:
        pts, info["cleaning"] = clean_points(pts)
    else:
        info["cleaning"] = {"applied": False}
    return raw_pts, pts, info


def _uses_uv(points: list[dict]) -> bool:
    rows = [p for p in points if _isnum(p.get("height_mm"))]
    return bool(rows) and all(_isnum(p.get("u")) and _isnum(p.get("v")) for p in rows)


def analyze(points: list[dict], drift: list[dict] | None = None, baseline: list[dict] | None = None,
            drift_correct: bool = True, clean: bool = True, regions: list | None = None) -> dict:
    """regions: the recipe's regions, so round ones get centre-vs-edge bow and a radial profile."""
    raw_pts, pts, info = prepare(points, drift, baseline, drift_correct, clean)
    changed =bool(clean and (info["cleaning"]["n_replaced"] or info["cleaning"]["n_gap_half"]))
    names = []
    for p in pts:
        r = p.get("region") or "Region"
        if r not in names:
            names.append(r)
    # the circle centre is in the part frame (u, v): only use it where the points have u, v
    circles = round_regions(regions) if _uses_uv(pts) else {}
    one = len(names) == 1          # (u, v) is per region, so only use it overall for a single region
    oc = circles.get(names[0]) if one and names else None
    x, y, h, rows = _valid(pts, die_axes=one)
    overall = surface_metrics(x, y, h, oc)
    overall["n_points"] = len(pts)
    if changed and overall.get("ok"):
        rm = surface_metrics(*_valid(raw_pts, die_axes=one)[:3], oc)
        overall["raw"] = {k: rm.get(k) for k in _RAW_KEYS}
    regions = []
    first_mean = None
    for name in names:
        sub = [p for p in pts if (p.get("region") or "Region") == name]
        rx, ry, rh, _ = _valid(sub, die_axes=True)
        circ = circles.get(name)
        m = surface_metrics(rx, ry, rh, circ)
        if changed and m.get("ok") and any(p.get("clean") for p in sub):
            rm = surface_metrics(*_valid([p for p in raw_pts if (p.get("region") or "Region") == name], die_axes=True)[:3], circ)
            m["raw"] = {k: rm.get(k) for k in _RAW_KEYS}
        if circ and m.get("ok"):
            m["region_shape"] = "circle"
            m["radial"] = radial_profile(rx, ry, rh, circ, m.get("bow_um"))
            if oc:
                overall["radial"] = m["radial"]
        m["region"] = name
        m["n_points"] = len(sub)
        if m.get("ok"):
            if first_mean is None:
                first_mean = m["mean_height_mm"]
            m["step_vs_first_um"] = float((m["mean_height_mm"] - first_mean) * 1000)
        regions.append(m)
    flags = {}
    for p in pts:
        f = (p.get("flag") or "").strip()
        if f:
            for k in f.split():
                flags[k] = flags.get(k, 0) + 1
    return {
        "analysis_version": ANALYSIS_VERSION,
        "overall": overall,
        "regions": regions,
        "corrections": info,
        "flags": flags,
        "maps": grid_maps(pts),
        "points_corrected": [
            {"i": p.get("i"), "x": p.get("x_work"), "y": p.get("y_work"), "h": p.get("height_mm")} for p in pts
        ] if len(pts) <= 20000 else [],
    }


def compare(a: list[dict], b: list[dict]) -> dict:
    """B minus A at matching work XY (plane removed from each first)."""
    def keyed(pts):
        x, y, h, rows = _valid(pts)
        if len(h) < 3:
            return {}
        pa, pb, pc = plane_fit(x, y, h)
        return {(round(float(r["x_work"]), 2), round(float(r["y_work"]), 2)):
                float(r["height_mm"]) - (pa * float(r["x_work"]) + pb * float(r["y_work"]) + pc) for r in rows}
    ka, kb = keyed(a), keyed(b)
    common = sorted(set(ka) & set(kb))
    if len(common) < 3:
        return {"ok": False, "reason": f"only {len(common)} matching points (scan the same grid)"}
    d = np.array([kb[k] - ka[k] for k in common]) * 1000
    return {
        "ok": True,
        "n": len(common),
        "mean_um": float(d.mean()),
        "pv_um": float(d.max() - d.min()),
        "rms_um": float(np.sqrt(np.mean((d - d.mean()) ** 2))),
        "points": [[k[0], k[1], round(float(v), 3)] for k, v in zip(common, d)],
    }
