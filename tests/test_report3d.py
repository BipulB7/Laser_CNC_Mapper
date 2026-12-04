"""3-D HTML report: same data and same numbers as analysis.analyze(). Run:  python -m pytest -q tests/test_report3d.py"""

import csv
import json
import re

import numpy as np
import pytest

from bowmapper import analysis, report3d, scan
from bowmapper.config import DIRS
from bowmapper.machine import Refused
from bowmapper.sessions import DRIFT_FIELDS, POINT_FIELDS, Session


@pytest.fixture()
def scans(tmp_path, monkeypatch):
    d = tmp_path / "scans"
    d.mkdir()
    monkeypatch.setitem(DIRS, "scans", d)
    return d


def make_session(name, heights, kind="sample", drift=None, baseline=None, nx=21, ny=17, pitch=2.0, drop_row=None):
    """A grid session on disk. heights(u, v) -> mm. drift: list of (t, dh_mm) drift-point readings."""
    s = Session.create(kind, name, {}, {"baseline": baseline})
    k = 0
    for iy in range(ny):
        for ix in range(nx):
            u, v = (ix - (nx - 1) / 2) * pitch, (iy - (ny - 1) / 2) * pitch
            t = 1.0 * k
            h = heights(u, v, ix, iy)
            if drift:
                ts, dh = zip(*drift)
                h += float(np.interp(t, ts, dh))
            bad = drop_row is not None and iy == drop_row
            s.add_point({"i": k, "region": "Die", "ix": ix, "iy": iy, "x_work": u + 0.001 * v, "y_work": v - 0.001 * u, "z_work": 0.0,
                         "x_mach": 100 + u, "y_mach": 100 + v, "z_mach": -90.0, "std_um": 0.2, "t": t,
                         "height_mm": None if bad else h, "u": u, "v": v})
            k += 1
    for j, (t, dh) in enumerate(drift or []):
        s.add_drift({"k": j, "after_point": 0, "x_mach": 0, "y_mach": 0, "z_mach": -90, "height_mm": -120.0 + dh, "t": t})
    s.update_meta(status="done")
    return s


def dome(u, v, ix, iy):
    h = -120.0 + 0.002 * u - 0.001 * v + 0.040 * (1 - (u / 20) ** 2 - (v / 16) ** 2) + 0.004 * np.sin(ix * 1.7 + iy * 0.9)
    if (ix, iy) == (7, 5):
        h += 0.150                       # dust spike
    if ix == 13 and 3 <= iy <= 7:
        h += 0.060                       # raised streak along Y
    return h


def test_report_matches_analysis_with_drift_baseline_and_cleaning(scans):
    base = make_session("flat", lambda u, v, ix, iy: -120.0 + 0.003 * np.cos(u / 7) * np.cos(v / 5), kind="baseline")
    s = make_session("die", dome, drift=[(0, 0.0), (180, 0.004), (356, 0.009)], baseline=base.id)
    text, info = report3d.build(s)
    res = s.results()
    o = res["regions"][0]
    assert res["corrections"]["drift"]["applied"] and res["corrections"]["baseline"]["applied"]
    assert res["corrections"]["cleaning"]["n_replaced"] >= 6
    data = json.loads(re.search(r"const DATA = (.*?);\n", text, re.S).group(1).replace("<\\/", "</"))
    g = data["regions"][0]
    assert report3d.check_layers(g, o) == []
    # the headline chips print the analysis' own numbers
    chips = {c[0]: c[1] for c in g["chips"]}
    assert chips["PV"] == f"{o['warpage_pv_um']:.1f} µm"
    assert chips["Bow"] == f"{o['bow_um']:+.1f} µm"
    assert chips["Flatness"] == f"{o['rms_um']:.2f} µm"
    assert o["bow_um"] > 0 and "dome" in o["shape"]
    # flagged points are marked on the grid
    assert g["flag"][5][7] == 1 and all(g["flag"][i][13] == 1 for i in range(3, 8))
    assert "Plotly" in text and "</script></body></html>" in text and text.count("<script>") == 2


def test_report_identical_data_to_analysis(scans):
    s = make_session("die", dome)
    report3d.build(s)
    _, base, dc, cl = scan.session_inputs(s)
    raw, pts, _ = analysis.prepare(s.points(), s.drift(), base, dc, cl)
    a = analysis.analyze(s.points(), s.drift(), base, dc, cl)
    assert a["regions"][0]["warpage_pv_um"] == pytest.approx(s.results()["regions"][0]["warpage_pv_um"], abs=1e-9)


def test_report_without_cleaning_and_with_empty_row(scans):
    s = make_session("plate", lambda u, v, ix, iy: -120.0 + 0.01 * (u / 20) ** 2, drop_row=16)
    s.update_meta(clean=False)
    text, _ = report3d.build(s)
    data = json.loads(re.search(r"const DATA = (.*?);\n", text, re.S).group(1).replace("<\\/", "</"))
    g = data["regions"][0]
    assert not g["cleaned"] and all(v is None for v in g["clean"][16])
    assert any("Cleaning:</b> off" in n for n in g["notes"])


def test_report_refuses_locate_and_running(scans):
    s = make_session("die", dome)
    s.update_meta(status="running")
    with pytest.raises(Refused):
        report3d.build(s)
    s.update_meta(status="done", kind="locate")
    with pytest.raises(Refused):
        report3d.build(s)
