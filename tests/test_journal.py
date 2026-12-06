"""Change journal, undo and mix snapshots."""
import json

import pytest

from neocp import journal as JR
from neocp import server as S


def call(fn, *a, **kw):
    return json.loads(fn(*a, **kw))


@pytest.fixture
def jb(mock_bridge, tmp_path, monkeypatch):
    monkeypatch.setenv("NEOCP_EXPORT_DIR", str(tmp_path))
    mock_bridge.journal = JR.Journal(tmp_path / "journal")
    yield mock_bridge
    mock_bridge.journal = None


def test_journal_unit_merges_writes_of_one_step(tmp_path):
    j = JR.Journal(tmp_path)
    with j.group("set_object_parameter_units"):
        j.set_context(channel="veu 2", plugin="Pro-C 2")
        j.record("da", {"object_id": 5, "tag": 1}, {"value": 0.2, "display": "-48"}, {"value": 0.5, "display": "-30"})
        j.record("da", {"object_id": 5, "tag": 1}, {"value": 0.5, "display": "-30"}, {"value": 0.6, "display": "-24"})
    st = j.steps()
    assert len(st) == 1 and len(st[0]["writes"]) == 1
    w = st[0]["writes"][0]
    assert w["before"]["value"] == 0.2 and w["after"]["value"] == 0.6  # first before, last after
    assert JR.describe(w) == "veu 2 / Pro-C 2: -48 -> -24"
    with j.suspended():
        assert j.record("da", {"object_id": 9, "tag": 1}, {}, {}) is None
    j2 = JR.Journal(tmp_path)  # history survives a restart
    assert j2.steps()[0]["writes"][0]["after"]["value"] == 0.6
    j2.mark_undone([w["id"]])
    assert JR.Journal(tmp_path).steps() == []


def test_tracks_key_filters_mix_controls():
    assert JR.tracks_key("ch3.volume") and JR.tracks_key("sel.send2.level") and JR.tracks_key("ch0.mute")
    assert not JR.tracks_key("transport.play") and not JR.tracks_key("transport.metronome")


def test_plugin_write_is_journaled_and_undone(jb):
    before = call(S.get_object_parameters, 7, root="mixconsole")["params"]
    gain0 = next(p for p in before if p["tag"] == 4300)["value"]
    call(S.set_object_parameter, "Vocal/Blue Cat Gain", 4300, 0.62)
    h = call(S.journal_history)
    assert h["steps"][0]["tool"] == "set_object_parameter"
    assert "Vocal / Blue Cat Gain / Gain" in h["steps"][0]["changes"][0]
    r = call(S.undo)
    assert r["undone"] and not r.get("failed")
    now = next(p for p in call(S.get_object_parameters, 7, root="mixconsole")["params"] if p["tag"] == 4300)["value"]
    assert now == pytest.approx(gain0, abs=1e-3)
    # the undo is a step itself: undoing it again redoes the change
    call(S.undo)
    again = next(p for p in call(S.get_object_parameters, 7, root="mixconsole")["params"] if p["tag"] == 4300)["value"]
    assert again == pytest.approx(0.62, abs=1e-3)


def test_units_search_is_one_step(jb):
    call(S.set_object_parameter_units, "Bus 16/Pro-C 2", 4400, -30, "dB")
    st = call(S.journal_history)["steps"][0]
    assert st["tool"] == "set_object_parameter_units" and st["writes"] == 1


def test_fader_write_undo(jb):
    call(S.set_track_volume, "Bass", normalized=0.6)  # a known starting value (the mock starts with none)
    t0 = call(S.get_track_info, "Bass")["volume"]["value"]
    assert t0 == pytest.approx(0.6, abs=0.01)
    call(S.set_track_volume, "Bass", normalized=0.33)
    st = call(S.journal_history)["steps"][0]
    assert st["tool"] == "set_track_volume" and "Bass" in st["changes"][0]
    r = call(S.undo)
    assert not r.get("failed"), r
    assert call(S.get_track_info, "Bass")["volume"]["value"] == pytest.approx(t0, abs=0.01)


def test_selftest_is_not_journaled(jb):
    call(S.run_selftest)
    assert call(S.journal_history)["steps"] == []


def test_snapshot_and_compare(jb):
    s = call(S.mix_snapshot, "antes", chains_for=[20])  # by id: the name must still be found
    assert s["plugins"] == 1 and s["plugin_parameters"] >= 1
    call(S.set_object_parameter, "Bus 16/Pro-C 2", 4400, 0.5)
    d = call(S.compare_mix_snapshots, "antes")
    assert d["b"] == "now" and any(p["parameter"] == "Threshold" for p in d["plugins"])
    assert "antes" in [x["name"] for x in call(S.list_mix_snapshots)["snapshots"]]
    call(S.undo)
    assert call(S.compare_mix_snapshots, "antes")["differences"] == 0
    assert all(p["channel"] == "Bus 16" for p in d["plugins"] if "parameter" in p)
