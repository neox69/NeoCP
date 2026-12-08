"""restore_snapshot, session_summary y learn_parameter_scale con un mezclador simulado."""
import json
import math

import pytest

from neocp import server as S
from neocp.bridge import CubaseBridge


class _Link:
    def __getattr__(self, name):
        return lambda *a, **k: None


class MixFake(CubaseBridge):
    def __init__(self):
        super().__init__(_Link())
        self.connected = True
        self.vol = {1: 0.5, 2: 0.7}
        self.mute = {1: 0.0, 2: 0.0}
        self.freq = 0.5          # parámetro logarítmico 20 Hz .. 20 kHz (3 décadas)
        self.writes = []

    def ensure(self):
        return None

    def value(self, key):
        return 0.0

    def request(self, op, timeout=None, **p):
        if op == "da_channels":
            ch = []
            for i, name in ((1, "VEU"), (2, "BAIX")):
                ch.append({"id": i, "title": name, "type": "AudioChannel", "uid": f"u{i}", "params": [
                    {"tag": 1025, "title": "Volumen", "value": self.vol[i], "display": f"{self.vol[i]:.2f}"},
                    {"tag": 1027, "title": "Enmudecer", "value": self.mute[i], "display": str(self.mute[i])},
                    {"tag": 4102, "title": "Salida", "value": 0.1, "display": "Stereo Out"}]})
            return {"channels": ch, "more": False}
        if op == "da_set":
            self.writes.append(p)
            if p["tag"] == 1025:
                self.vol[p["object_id"]] = p["value"]
            elif p["tag"] == 1027:
                self.mute[p["object_id"]] = p["value"]
            elif p["tag"] == 4300:
                self.freq = p["value"]
            return {"value": p["value"]}
        if op == "da_get":
            hz = 20 * 1000 ** self.freq
            return {"value": self.freq, "display": f"{hz:.0f}", "units": "Hz"}
        if op == "da_params":
            return {"params": [{"tag": 4300, "title": "Frequency"}]}
        raise AssertionError(f"unexpected op {op}")


@pytest.fixture
def mix(monkeypatch, tmp_path):
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setenv("NEOCP_EXPORT_DIR", str(tmp_path))
    monkeypatch.setenv("NEOCP_PROFILES", str(tmp_path / "profiles"))
    S.set_bridge(None)
    b = MixFake()
    S.set_bridge(b)
    yield b
    S.set_bridge(None)


def test_restore_snapshot_shows_the_plan_first_and_writes_nothing(mix):
    S.mix_snapshot(name="antes")
    mix.vol[1] = 0.9
    mix.mute[2] = 1.0
    r = json.loads(S.restore_snapshot("antes"))
    assert r["applied"] is False and r["to_change"] == 2 and mix.writes == []
    assert {c["parameter"] for c in r["changes"]} == {"Volumen", "Enmudecer"}


def test_restore_snapshot_apply_puts_the_values_back_and_ignores_routing(mix):
    S.mix_snapshot(name="antes")
    mix.vol[1] = 0.9
    mix.mute[2] = 1.0
    r = json.loads(S.restore_snapshot("antes", apply=True))
    assert r["applied"] is True and r["restored"] == 2 and r["failed"] == []
    assert mix.vol[1] == 0.5 and mix.mute[2] == 0.0
    assert all(w["tag"] != 4102 for w in mix.writes)  # the output routing is never rewritten


def test_restore_snapshot_only_limits_by_channel_name(mix):
    S.mix_snapshot(name="antes")
    mix.vol[1], mix.vol[2] = 0.9, 0.1
    r = json.loads(S.restore_snapshot("antes", apply=True, only=["baix"]))
    assert r["restored"] == 1 and mix.vol[2] == 0.7 and mix.vol[1] == 0.9


def test_restore_unknown_snapshot_is_a_clear_error(mix):
    assert "not found" in S.restore_snapshot("nope")


def test_learn_scale_detects_a_log_scale_saves_the_profile_and_restores_the_value(mix, tmp_path):
    r = json.loads(S.learn_parameter_scale(object_id=7, tag=4300, unit="hz", save=False))
    assert r["learned"] is True and r["scale"]["type"] == "log"
    assert r["scale"]["lo"] == 20 and abs(r["scale"]["decades"] - 3) < 0.01
    assert mix.freq == 0.5  # the parameter is back where it was


def test_fit_scale_linear():
    sc = S._fit_scale([(0.0, -60.0), (0.5, -30.0), (1.0, 0.0)], "db")
    assert sc == {"type": "linear", "unit": "db", "lo": -60.0, "hi": 0.0}


def test_num_reads_khz_and_comma():
    assert S._first_number("2,5 kHz") == 2500 and S._first_number("-12.5 dB") == -12.5 and S._first_number("Off") is None


def test_session_summary_reports_link_snapshots_and_journal(mix, monkeypatch):
    monkeypatch.setattr(S, "_frozen_channels", lambda b, names=None: ([{"name": "VEU"}], 2))
    S.mix_snapshot(name="uno")
    r = json.loads(S.session_summary())
    assert r["frozen"]["count"] == 1 and r["snapshots"] == ["uno"] and r["ab_in_progress"] is False


def test_learn_scale_saved_profile_is_loaded_by_the_profile_system(mix, monkeypatch, tmp_path):
    from neocp import scales as SC
    monkeypatch.setattr(S.R, "resolve_object", lambda b, ref, root="selected": ("mixconsole", 7, {"plugin": "Mi EQ"}))
    r = json.loads(S.learn_parameter_scale(object_id="VEU/Mi EQ", tag=4300, unit="hz"))
    assert r["saved"].endswith(".json")
    found = SC.load_profiles(reload=True)
    assert any("aprendido" in str(p) for p in found["profiles"]) and not found["errors"]
    assert SC.find_scale("Mi EQ", "Frequency") is not None
