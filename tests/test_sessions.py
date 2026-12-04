"""Session renaming. Run:  python -m pytest -q tests/test_sessions.py"""

import pytest

from bowmapper.config import DIRS
from bowmapper.sessions import Session, list_sessions


@pytest.fixture()
def scans(tmp_path, monkeypatch):
    d = tmp_path / "scans"
    d.mkdir()
    monkeypatch.setitem(DIRS, "scans", d)
    return d


def test_rename_keeps_id_and_remembers_original(scans):
    s = Session.create("sample", "Die map", {}, {})
    s.update_meta(status="done")
    sid = s.id
    m = Session.open(sid).rename("  Diamond   coupon #3  ")
    assert m["name"] == "Diamond coupon #3" and m["original_name"] == "Die map" and m["renamed"]
    assert Session.open(sid).id == sid and (scans / sid / "points.csv").exists()     # folder untouched
    assert [x["name"] for x in list_sessions()] == ["Diamond coupon #3"]
    assert Session.open(sid).download_stem() == f"{sid[:15]}_Diamond_coupon_3"
    Session.open(sid).rename("Coupon B")                                          # original stays the first name
    assert Session.open(sid).meta()["original_name"] == "Die map"
    Session.open(sid).rename("Die map")                                           # back to the first name: old file names
    assert Session.open(sid).download_stem() == sid


def test_renamed_name_shows_in_3d_report(scans):
    import json
    import re

    from bowmapper import report3d
    from tests.test_report3d import dome, make_session
    s = make_session("Die_map_2026-12-04", dome)
    s.rename("Diamond coupon <B> & co")
    text, _ = report3d.build(s)
    assert "<title>Diamond coupon &lt;B&gt; &amp; co · 3-D height map</title>" in text          # tab title, escaped
    assert "<h1>Diamond coupon &lt;B&gt; &amp; co · height map" in text                          # on-page heading
    info = json.loads(re.search(r"const DATA = (.*?);\n", text, re.S).group(1).replace("<\\/", "</"))["info"]
    assert info["title"] == "Diamond coupon <B> & co" and info["original"] == "Die_map_2026-12-04"
    assert "Renamed from" in text


def test_rename_refuses_empty_long_and_running(scans):
    s = Session.create("sample", "x", {}, {})
    with pytest.raises(ValueError):
        s.rename("y")                     # still running
    s.update_meta(status="done")
    for bad in ("", "   ", "z" * 121):
        with pytest.raises(ValueError):
            s.rename(bad)
    assert s.meta()["name"] == "x" and "original_name" not in s.meta()
