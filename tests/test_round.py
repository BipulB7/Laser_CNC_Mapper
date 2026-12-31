"""Round parts (disks, wafers): circle fit, points by eye, laser refine / auto find, trace, round scans."""

import math
import random
import time

import numpy as np
import pytest

from bowmapper import analysis, locate, report3d, scan
from bowmapper.laser import SimLaser
from bowmapper.machine import Refused
from tests.test_core import home, rig, wait_job  # noqa: F401  (fixture)

DC = SimLaser.DISK_C
TOP_D = 2 * (SimLaser.DISK_R - SimLaser.DISK_BEVEL)     # the flat top's diameter: where the edge stage lands
Z_DISK = SimLaser.BED_Z + SimLaser.DISK_T + 37.5        # ~mid-range standoff on the disk


def ring(c, r, angles):
    return [[c[0] + r * math.cos(math.radians(a)), c[1] + r * math.sin(math.radians(a))] for a in angles]


# ------------------------------------------------------------------ fit
def test_fit_circle_full_partial_and_noise():
    f = locate.fit_circle(ring((3.0, -2.0), 25.4, range(0, 360, 30)))
    assert f["center"] == pytest.approx([3.0, -2.0], abs=1e-9)
    assert f["diameter"] == pytest.approx(50.8, abs=1e-9)
    assert f["rms_mm"] < 1e-9 and f["coverage_deg"] == pytest.approx(330)
    # a quarter of the edge still gives the right circle (geometric fit), but low coverage
    f = locate.fit_circle(ring((0, 0), 50.0, [0, 30, 60, 90]))
    assert f["radius"] == pytest.approx(50.0, abs=1e-9) and f["coverage_deg"] == pytest.approx(90)
    assert locate.round_warnings(f, 0.5)
    # hand-placed points, ~0.1 mm scatter, any order
    rnd = random.Random(4)
    pts = [[x + rnd.gauss(0, 0.1), y + rnd.gauss(0, 0.1)] for x, y in ring((10, 20), 38.1, range(5, 360, 45))]
    rnd.shuffle(pts)
    f = locate.fit_circle(pts)
    assert f["center"] == pytest.approx([10, 20], abs=0.15) and f["diameter"] == pytest.approx(76.2, abs=0.3)
    assert f["coverage_deg"] > 300 and not locate.round_warnings(f, 0.5)
    pts[2] = [pts[2][0] + 1.2, pts[2][1]]          # one mis-placed point is named
    f = locate.fit_circle(pts)
    assert f["worst_point"] == 3 and any("edge point 3" in w for w in locate.round_warnings(f, 0.5))


def test_fit_circle_refuses_bad_input():
    with pytest.raises(Refused):
        locate.fit_circle([[0, 0], [1, 1]])
    with pytest.raises(Refused):
        locate.fit_circle([[0, 0], [10, 0], [20, 0], [30, 0]])          # a straight line
    with pytest.raises(Refused):
        locate.fit_circle([[5, 5], [5.1, 5], [5, 5.1]])                  # all in one spot


def test_robust_fit_drops_a_chipped_edge():
    pts = ring((0, 0), 25.25, range(0, 360, 45))
    pts[3] = [pts[3][0] * 0.97, pts[3][1] * 0.97]                        # a flat / chip: 0.75 mm short
    f, dropped = locate.fit_circle_robust(pts, [f"{a} deg" for a in range(0, 360, 45)], 0.2)
    assert len(dropped) == 1 and dropped[0].startswith("135 deg")
    assert f["radius"] == pytest.approx(25.25, abs=1e-9) and f["n_points"] == 7


# ------------------------------------------------------------------ by eye
def _here(m, x, y, z=None):
    m.goto(x, y, z, coords="machine")
    wait_job(m)
    return list(m.g.mpos[:2])


def test_manual_circle_routes(rig):  # noqa: F811
    m, cfg, bus = rig
    home(m)
    c = [DC[0] + 0.1, DC[1] - 0.05]
    # centre + one edge point: radius is the distance
    f = locate.manual_circle(m, bus, c, [[c[0] + 25.3, c[1]]], {"diameter": 50.8})
    assert f["source"] == "centre + 1 edge point" and f["diameter"] == pytest.approx(50.6)
    assert f["ok"] and not f["warnings"]
    a = cfg["align"]
    assert a["shape"] == "circle" and a["center_machine"] == pytest.approx(c) and "corners_machine" not in a
    assert m.g.wco[0] == pytest.approx(c[0], abs=1e-3) and m.g.wco[1] == pytest.approx(c[1], abs=1e-3)
    # centre + expected diameter only: size is not measured, and says so
    f = locate.manual_circle(m, bus, c, [], {"diameter": 50.8})
    assert f["diameter"] == 50.8 and f["notes"] and f["source"] == "centre + expected diameter"
    # 5 points round the edge (work zero has moved: inputs stay machine X/Y), centre mark compared
    edge = ring(DC, 25.4, [10, 80, 150, 220, 290])
    f = locate.manual_circle(m, bus, [DC[0] + 0.4, DC[1]], edge, {"diameter": 50.8})
    assert f["source"] == "5 edge points (best fit)"
    assert cfg["align"]["center_machine"] == pytest.approx(list(DC), abs=1e-3)
    assert f["centre_mark_offset_mm"] == pytest.approx(0.4, abs=1e-3)
    assert f["ok"]
    # the wrong expected size is flagged; a 2-point spread is flagged
    f = locate.manual_circle(m, bus, None, edge, {"diameter": 76.2})
    assert any("expected 76.2" in w for w in f["warnings"])
    f = locate.manual_circle(m, bus, list(DC), [[DC[0] + 25.4, DC[1]], [DC[0], DC[1] + 24.0]], {})
    assert any("different distances" in w for w in f["warnings"])
    with pytest.raises(Refused):
        locate.manual_circle(m, bus, list(DC), [], {})
    with pytest.raises(Refused):
        locate.manual_circle(m, bus, None, edge[:2], {})
    # switching back to a rectangle replaces the outline whole (no stale circle keys)
    locate.manual_corners(m, bus, locate.die_corners(list(DC), 40, 30, 0.0), {})
    a = cfg["align"]
    assert a["shape"] == "rect" and "radius" not in a and "edge_machine" not in a


# ------------------------------------------------------------------ round scan grid + analysis
def test_round_region_points():
    r = scan.normalize({"regions": [{"name": "Disk", "shape": "circle", "cx": 1.0, "cy": -2.0, "diameter": 50}],
                        "pitch_x": 5}, {})
    g = r["regions"][0]
    assert g["shape"] == "circle" and g["r"] == 25
    pts = scan.build_points(r)
    rho = [math.hypot(p["x"] - 1.0, p["y"] + 2.0) for p in pts]
    assert max(rho) == pytest.approx(25) and min(rho) == pytest.approx(0)          # edge and centre are grid points
    assert all(v <= 25 + 1e-9 for v in rho)
    assert len(pts) == sum(1 for i in range(-5, 6) for j in range(-5, 6) if i * i + j * j <= 25)
    assert sum(p["row_start"] for p in pts) == 11
    # serpentine: consecutive points in a row are one pitch apart, and rows alternate direction
    rows = {}
    for p in pts:
        rows.setdefault(p["iy"], []).append(p["x"])
    assert rows[1] == sorted(rows[1], reverse=True) and rows[0] == sorted(rows[0])
    with pytest.raises(Refused):
        scan.normalize({"regions": [{"shape": "circle", "cx": 0}]}, {})
    out = scan.region_outline(g, 8)
    assert len(out) == 8 and out[0] == pytest.approx((26.0, -2.0))


def _dome_points(bow_um, R, cx=0.0, cy=0.0, pitch=2.5, tilt=(0.002, -0.001)):
    r = scan.normalize({"regions": [{"name": "Disk", "shape": "circle", "cx": cx, "cy": cy, "diameter": 2 * R}],
                        "pitch_x": pitch}, {})
    out = []
    for k, p in enumerate(scan.build_points(r)):
        rho2 = (p["x"] - cx) ** 2 + (p["y"] - cy) ** 2
        h = -125 + bow_um / 1000 * (1 - rho2 / R ** 2) + tilt[0] * p["x"] + tilt[1] * p["y"]
        out.append({"i": k, "region": "Disk", "ix": p["ix"], "iy": p["iy"], "x_work": p["x"], "y_work": p["y"],
                    "u": p["x"], "v": p["y"], "x_mach": p["x"] + 75, "y_mach": p["y"] + 95, "height_mm": h, "t": k})
    return out, r["regions"]


def test_circle_bow_is_centre_minus_edge():
    pts, regs = _dome_points(12.0, 25.0, cx=0.5, cy=-0.3)
    res = analysis.analyze(pts, clean=False, regions=regs)
    m = res["regions"][0]
    assert m["bow_um"] == pytest.approx(12.0, abs=1e-6) and m["bow_def"] == "edge"
    assert res["overall"]["bow_um"] == pytest.approx(12.0, abs=1e-6)
    assert m["scan_diameter_mm"] == 50 and m["region_shape"] == "circle"
    rp = m["radial"]
    # relative to the outermost ring of points (rho ~0.95-1.0 r here), so the centre is just under the bow
    assert rp["r_mm"][0] == 0 and 10.5 < rp["mean_um"][0] < 12.0 and rp["mean_um"][-1] == 0
    assert rp["fit_um"] == pytest.approx(rp["mean_um"], abs=0.01)
    assert rp["mean_um"] == sorted(rp["mean_um"], reverse=True)
    # without the recipe, the same data is treated as a rectangle (corners outside the disk): bigger number
    old = analysis.analyze(pts, clean=False)["regions"][0]
    assert "radial" not in old and old["bow_um"] > 20


# ------------------------------------------------------------------ on the simulated disk
def _setup(m, cfg, bus, dx=1.5, dy=-1.0):
    home(m)
    las = SimLaser(cfg, bus, lambda: list(m.sim.phys))
    las.start()
    m.laser = las
    _here(m, DC[0] + dx, DC[1] + dy, Z_DISK)
    m.set_work_zero("XY")
    return las


FAST = {"samples": 10, "settle_ms": 10}


def test_auto_find_refine_trace_and_round_scan(rig):  # noqa: F811
    m, cfg, bus = rig
    las = _setup(m, cfg, bus)
    try:
        locate.start_find_round(m, las, bus, {**FAST, "diameter": 50.8})
        j = wait_job(m, 400)
        assert j.status == "done", j.error
        a = cfg["align"]
        assert a["shape"] == "circle"
        assert a["center_machine"] == pytest.approx(list(DC), abs=0.05)
        assert a["diameter"] == pytest.approx(TOP_D, abs=0.1)
        fit = j.result["fit"]
        assert fit["n_points"] == 8 and fit["coverage_deg"] == pytest.approx(315, abs=1)
        assert fit["ok"], fit["warnings"]
        assert m.g.wco[0] == pytest.approx(DC[0], abs=0.05)
        # refine from a hand-placed circle that is off by ~0.4 mm
        locate.manual_circle(m, bus, [DC[0] + 0.4, DC[1] - 0.3], [[DC[0] + 25.0, DC[1] - 0.3]], {})
        locate.start_refine_round(m, las, bus, {**FAST, "directions": 12})
        j = wait_job(m, 400)
        assert j.status == "done", j.error
        assert cfg["align"]["center_machine"] == pytest.approx(list(DC), abs=0.05)
        assert cfg["align"]["diameter"] == pytest.approx(TOP_D, abs=0.1)
        assert j.result["fit"]["n_points"] == 12
        # trace: stops at +X, +Y, -X, -Y on the circle
        a = cfg["align"]
        c, r = a["center_machine"], a["radius"]
        locate.start_trace(m, bus, {"feed": 3000, "stop_at_corners": True})
        seen = []
        t0 = time.time()
        while m.job and time.time() - t0 < 120:
            if m.job.paused:
                seen.append([round(v, 3) for v in m.g.mpos[:2]])
                m.resume_job()
            time.sleep(0.05)
        assert m.last_job.status == "done", m.last_job.error
        assert len(seen) == 4
        for p_, (ex, ey) in zip(seen, [(r, 0), (0, r), (-r, 0), (0, -r)]):
            assert p_ == pytest.approx([c[0] + ex, c[1] + ey], abs=0.01)
        # a round scan inside the outline stays on the flat top, and reads the dome as centre vs edge
        rec = {"name": "disk", "regions": [{"name": "Disk", "shape": "circle", "cx": 0, "cy": 0, "diameter": a["diameter"] - 2}],
               "pitch_x": 6, "samples": 10, "settle_ms": 10, "drift_every": 0}
        scan.start_scan(m, las, bus, rec)
        j = wait_job(m, 200)
        assert j.status == "done", j.error
        from bowmapper.sessions import Session
        sess = Session.open(j.result["session"])
        hs = [float(p["height_mm"]) for p in sess.points()]
        assert max(hs) - min(hs) < 0.05                       # none on the bevel
        res = sess.results()
        m0 = res["regions"][0]
        rs = (a["diameter"] - 2) / 2 / (SimLaser.DISK_R - SimLaser.DISK_BEVEL)
        assert m0["bow_def"] == "edge"
        assert m0["bow_um"] == pytest.approx(SimLaser.DISK_DOME_UM * rs * rs, abs=3)
        assert m0["radial"]["mean_um"][0] > 5
        html, summary = report3d.build(sess)                   # the identities hold for a round region too
        assert summary["regions"] == ["Disk"] and "Bow fit, edge" in html
    finally:
        las.stop()


def test_refine_round_needs_a_round_outline(rig):  # noqa: F811
    m, cfg, bus = rig
    las = _setup(m, cfg, bus)
    try:
        with pytest.raises(Refused):
            locate.start_refine_round(m, las, bus, FAST)
        locate.manual_circle(m, bus, list(DC), [[DC[0] + 25.3, DC[1]]], {})
        with pytest.raises(Refused):
            locate.start_refine(m, las, bus, FAST)              # the rectangle refine says to switch shape
    finally:
        las.stop()


def test_circle_path_chord_error():
    pts = locate.circle_path([0, 0], 25.0, 0, 90)
    assert pts[-1] == pytest.approx([0, 25.0])
    seg = math.radians(90 / len(pts))
    assert 25.0 * (1 - math.cos(seg / 2)) <= 0.005 + 1e-9
    assert all(math.hypot(*p) == pytest.approx(25.0) for p in pts)
    assert len(np.unique(np.round(pts, 6), axis=0)) == len(pts)
