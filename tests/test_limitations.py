"""Fixes for the limitations found while mixing a real project (tempo changes, timecode displays, stale
transport state, dropout detection, load probes)."""
import json
import re
import math
import time

import numpy as np
import pytest

from neocp import audio as A
from neocp import server as S
from neocp import tempo as T
from neocp.bridge import CubaseBridge


# ---------------------------------------------------------------- pure tempo module
def test_parse_time_strings():
    assert T.parse_seconds("0:03:23.456") == pytest.approx(203.456)
    assert T.parse_seconds("00:03:23:30", "Timecode 60 fps") == pytest.approx(203.5)
    assert T.parse_seconds("3:23.5") == pytest.approx(203.5)
    assert T.parse_seconds("109.1.1.0") is None  # musical
    assert T.parse_bars("109.3.2.0") == (109.0, 3.25)
    assert T.parse_bars("5:00:00") is None
    assert T.format_bars(109, 1) == "109.1.1.0"
    assert T.format_seconds(203.4) == "0:03:23.400"


def test_tempo_map_follows_changes():
    # 100 BPM for 40 bars (96 s) then 150 BPM: bar 109 must be at 204.8 s, not 259.2 s (100) or 172.8 s (150)
    m = T.TempoMap([(0.0, 100.0), (96.0, 150.0)])
    assert m.bar_to_seconds(41) == pytest.approx(96.0)
    assert m.bar_to_seconds(109) == pytest.approx(204.8)
    assert m.seconds_to_bar(204.8) == pytest.approx(109.0)
    assert m.seconds_between_bars(1, 109) == pytest.approx(204.8)
    assert m.bar_after(41, 6.4 * 1) == pytest.approx(41 + 6.4 * 150 / 60 / 4)
    assert not m.constant and m.summary()["changes"] == 1
    assert T.TempoMap([(0, 120.0)]).constant


def _schedule(t):
    return 100.0 if t < 96.0 else 150.0


def test_build_by_seconds_finds_change_point():
    cur = [0.0]
    m = T.build_by_seconds(lambda t: cur.__setitem__(0, t), lambda: (_schedule(cur[0]), cur[0]), 400, 20)
    assert len(m.points) == 2 and m.points[1][0] == pytest.approx(96.0, abs=0.2)
    assert m.bar_to_seconds(109) == pytest.approx(204.8, abs=0.5)


def test_build_by_seconds_stops_early():
    calls = []
    cur = [0.0]
    T.build_by_seconds(lambda t: (cur.__setitem__(0, t), calls.append(t)), lambda: (100.0, cur[0]), 3600, 20,
                       until_beats=40)  # 40 beats at 100 BPM = 24 s
    assert max(calls) <= 60


def test_build_by_beats():
    def tempo_at_beat(beat):
        return 100.0 if beat < 160 else 150.0
    cur = [0.0]
    m = T.build_by_beats(lambda bt: cur.__setitem__(0, bt), lambda: tempo_at_beat(cur[0]), 600, 32)
    assert m.bar_to_seconds(109) == pytest.approx(204.8, abs=0.3)


# ---------------------------------------------------------------- a fake Cubase with a tempo track + timecode
class _DummyLink:
    def __getattr__(self, k):
        return lambda *a, **kw: None


class FakeCubase(CubaseBridge):
    """Primary display = timecode 60 fps, secondary = time; tempo 100 -> 150 at 96 s."""

    def __init__(self, secondary_musical=False):
        super().__init__(_DummyLink())
        self.connected = True
        self.secondary_musical = secondary_musical
        self.log = []
        self.cur_s = 0.0
        self.transport = {"cursor": "0:00:00.000", "cursor_format": "Timecode 60 fps", "tempo": 100.0,
                          "cursor2": "0:00:00.000", "cursor2_format": "Bars+Beats" if secondary_musical else "Seconds",
                          "left": "0:00:00.000", "right": "0:06:00.000"}

    def ensure(self):
        return None

    def value(self, key):
        return 0.0

    def request(self, op, timeout=None, **p):
        self.log.append((op, p))
        if op == "time":
            v = p["value"]
            if p.get("display") == "secondary" and self.secondary_musical:
                bar, beat = T.parse_bars(v)
                self.cur_s = T.TempoMap([(0.0, 100.0), (96.0, 150.0)]).bar_to_seconds(bar, beat)
            elif T.parse_bars(v) is not None and "." in v and v.count(".") == 3:
                self.cur_s = 300.0  # what the user saw: a bars string in a timecode display lands at 5:00
            else:
                self.cur_s = T.parse_seconds(v, self.transport["cursor_format"])
            self.transport["cursor"] = T.format_seconds(self.cur_s)
            self.transport["tempo"] = _schedule(self.cur_s)
            return {}
        if op == "transport":
            return dict(self.transport)
        raise AssertionError(f"unexpected op {op}")


@pytest.fixture
def fake():
    b = FakeCubase()
    S.set_bridge(b)
    yield b
    S.set_bridge(None)


def test_set_position_bar_uses_tempo_map(fake):
    r = json.loads(S.set_position(bar=109))
    assert "error" not in r, r
    assert fake.cur_s == pytest.approx(204.8, abs=0.5)  # not 259.2 (100 BPM) nor 172.8 (150 BPM)
    assert r["converted_with_tempo_map"] is True


def test_set_position_bars_string_in_timecode_display(fake):
    S.set_position(position="109.1.1.0")
    assert fake.cur_s == pytest.approx(204.8, abs=0.5)  # read as bars, not as timecode (5:00)


def test_set_position_secondary_bars_display():
    b = FakeCubase(secondary_musical=True)
    S.set_bridge(b)
    try:
        S.set_position(bar=109)
        assert b.cur_s == pytest.approx(204.8, abs=0.01)
        assert any(op == "time" and p.get("display") == "secondary" for op, p in b.log)
        assert S._musical_display(b) == "secondary"
    finally:
        S.set_bridge(None)


def test_get_tempo_map_tool_and_cursor_restored(fake):
    fake.request("time", value="0:01:10.000")
    r = json.loads(S.get_tempo_map())
    assert r["constant"] is False and r["changes"] == 1 and r["bpm_min"] == 100 and r["bpm_max"] == 150
    assert "note" in r  # neither display is bars
    assert fake.transport["cursor"] == "0:01:10.000"  # put back


def test_transport_state_reports_tempo_track_and_cursor_past_right_locator(fake):
    fake.transport["cursor"] = "0:16:19.000"
    st = json.loads(S.get_transport_state())
    assert st["tempo_track"] is None and "get_tempo_map" in st["tempo_note"]
    assert any("after the right locator" in w for w in st["warnings"])
    S.get_tempo_map()
    st = json.loads(S.get_transport_state())
    assert st["tempo_track"] is True and st["tempo_range"] == [100.0, 150.0]


def test_song_end_bar_from_timecode_right_locator(fake):
    end = S._song_end_bar(fake, None, 4)
    m = T.TempoMap([(0.0, 100.0), (96.0, 150.0)])
    assert end == pytest.approx(m.seconds_to_bar(360.0), abs=0.3)


def test_timing_follows_tempo_changes(fake):
    t = S._Timing(fake, 1.0, 109.0, 4)
    assert t.seconds == pytest.approx(204.8, abs=0.5)
    assert t.bar_at(204.8) == pytest.approx(109.0, abs=0.3)
    assert t.info()["tempo_changes"] == 1


# ---------------------------------------------------------------- dropouts / silence
def _tone(sr=48000, seconds=6.0):
    t = np.arange(int(sr * seconds)) / sr
    x = 0.2 * np.sin(2 * math.pi * 220 * t)
    return np.stack([x, x], axis=1), sr


def test_dropouts_detected_in_the_middle():
    a, sr = _tone()
    a[sr * 2: sr * 2 + int(0.05 * sr)] = 0.0
    a[sr * 4: sr * 4 + int(0.05 * sr)] = 0.0
    a[sr * 5: sr * 5 + int(0.05 * sr)] = 0.0
    d = A.detect_dropouts(a, sr)
    assert d["count"] == 3 and d["silent_s"] == pytest.approx(0.15, abs=0.01)
    rep = {}
    S._audio_health(rep, a, sr, True)
    assert any("overloaded" in w for w in rep["warnings"])


def test_leading_and_trailing_silence_is_not_a_dropout():
    a, sr = _tone()
    a[:sr] = 0.0
    a[-sr:] = 0.0
    assert A.detect_dropouts(a, sr)["count"] == 0


def test_mostly_silent_capture_warns_when_playing():
    a, sr = _tone()
    a[int(sr * 0.5):] = 0.0
    rep = {}
    S._audio_health(rep, a, sr, True)
    assert any("digital silence" in w for w in rep["warnings"])
    rep2 = {}
    S._audio_health(rep2, a, sr, False)  # transport known to be stopped: no such warning
    assert not any("while the transport" in w for w in rep2["warnings"])


# ---------------------------------------------------------------- system load / probes (mock Cubase)
def test_system_load_tool():
    pytest.importorskip("psutil")
    r = json.loads(S.system_load(top=3, sample_s=0.2))
    assert "cpu_percent_total" in r and len(r["top_processes"]) <= 3 and r["verdict"]


def test_performance_probe_with_mock(mock_bridge):
    r = json.loads(S.performance_probe())
    assert "exposed" in r and ("found" in r)


def test_meter_window_and_listen_guard(mock_bridge):
    r = json.loads(S.meter_window(seconds=0.4, interval=0.05, tag=4012))
    assert "channels" in r and r["seconds"] == pytest.approx(0.4)
    for row in r["channels"]:
        assert row["peak_hold"] >= row["avg"] - 1e-9


def test_object_parameters_sorted_by_tag(mock_bridge):
    r = json.loads(S.get_object_parameters(6, root="mixconsole"))
    tags = [p["tag"] for p in r["params"]]
    assert tags == sorted(tags)
    ex = json.loads(S.get_object_parameters(6, root="mixconsole", filter="bypass", exact=True))
    assert all(str(p["title"]).lower() == "bypass" for p in ex["params"])


# ---------------------------------------------------------------- second list: state reading, language, scope
def test_title_filters_cross_language():
    assert "enmudecer" in S._title_filters("mute")
    assert "mute" in S._title_filters("Enmudecer")
    assert "anular solo" in S._title_filters("solo defeat")
    assert S._title_filters(None) is None and S._title_filters("zzz") == ["zzz"]


def test_empty_filter_is_not_off(mock_bridge):
    r = json.loads(S.get_object_parameters(6, root="mixconsole", filter="zzz-no-such"))
    assert r["params"] == [] and "NOT the parameter being off" in r["warning"]
    assert r["available_titles"] and all("title" in t for t in r["available_titles"])
    assert "warning" not in json.loads(S.get_object_parameters(6, root="mixconsole", filter="bypass"))


def test_write_returns_reread_not_echo(mock_bridge):
    r = json.loads(S.set_object_parameter(7, 4300, 0.6, root="mixconsole"))
    assert r["value_source"].startswith("re-read") and r["value"] == pytest.approx(0.6, abs=0.01)


def test_write_echo_is_replaced_by_reread():
    """A host that echoes the written value but holds another: the answer must show what it holds."""
    class Echo(FakeCubase):
        def request(self, op, timeout=None, **p):
            if op == "da_set":
                return {"value": p["value"], "display": "echo"}
            if op == "da_get":
                return {"value": 0.0, "display": "-inf", "units": "dB"}  # what Cubase really holds (e.g. muted)
            return super().request(op, timeout=timeout, **p)
    b = Echo()
    r = {"value": 1.0}
    S._reread(b, "mixconsole", 5, 1027, r, settle=0.0)
    assert r["value"] == 0.0 and r["on"] is False and "re-read" in r["value_source"]


def test_list_tracks_reports_reached_page(mock_bridge):
    r = json.loads(S.list_tracks(0))
    assert r["reached_page"] == 0 and all(t["index"] < r["bank_size"] for t in r["tracks"])
    far = json.loads(S.list_tracks(5))
    assert far["reached_page"] < 5 and "does not exist" in far["warning"]
    names = [t["index"] for t in far["tracks"]]
    assert len(names) == len(set(names))  # no repeated rows
    S.list_tracks(0)


def test_find_host_objects_says_when_incomplete(mock_bridge):
    r = json.loads(S.find_host_objects("zzz-nothing", root="mixconsole", max_nodes=3))
    assert r["complete"] is False and "INCOMPLETE" in r["warning"]
    full = json.loads(S.find_host_objects("Pro-Q", root="mixconsole", max_nodes=2000))
    assert full["complete"] is True and full["found"]


def test_list_plugin_slots_has_plugin_names(mock_bridge):
    r = json.loads(S.list_plugin_slots(track=0))
    assert "slots" in r and "plugins" in r


class StateFake(FakeCubase):
    """A mixer: (name, type, id, mute flag, solo flag, output)."""
    ROWS = [
        ("Kick", "AudioChannel", 1, False, False, "G - BOMBO"),
        ("Snare", "AudioChannel", 2, False, False, "G - BOMBO"),
        ("G - BOMBO", "GroupChannel", 3, False, False, "G - BATERIA"),
        ("G - BATERIA", "GroupChannel", 4, True, False, "Stereo Out"),   # muted bus
        ("Vox", "AudioChannel", 5, False, False, "G - VOCES"),
        ("G - VOCES", "GroupChannel", 6, False, False, "Stereo Out"),
        ("Lonely", "AudioChannel", 7, True, False, "Stereo Out"),        # muted itself
    ]

    def request(self, op, timeout=None, **p):
        if op != "da_channels":
            return super().request(op, timeout=timeout, **p)
        ch = []
        for name, typ, i, mute, solo, out in self.ROWS:
            ch.append({"id": i, "title": name, "type": typ, "uid": f"u{i}", "params": [
                {"tag": 1027, "value": 1.0 if mute else 0.0}, {"tag": 1028, "value": 1.0 if solo else 0.0},
                {"tag": 4014, "value": 0.0}, {"tag": 4102, "value": 0.5, "display": out}]})
        return {"channels": ch, "more": False}


class SoloFake(StateFake):
    """What Cubase 16 really reports with the kick soloed: the kick and every bus above it show solo, and EVERY
    other channel shows its mute ON (the solo's silence looks exactly like a mute)."""
    ROWS = [
        ("Kick", "AudioChannel", 1, False, True, "G - BOMBO"),
        ("Snare", "AudioChannel", 2, True, False, "G - BOMBO"),
        ("G - BOMBO", "GroupChannel", 3, False, True, "G - BATERIA"),
        ("G - BATERIA", "GroupChannel", 4, False, True, "Stereo Out"),
        ("Vox", "AudioChannel", 5, True, False, "G - VOCES"),
        ("G - VOCES", "GroupChannel", 6, True, False, "Stereo Out"),
    ]


def _state(fake_cls, **kw):
    b = fake_cls()
    S.set_bridge(b)
    try:
        return json.loads(S.project_state_check(**kw)), b
    finally:
        S.set_bridge(None)


def test_project_state_without_solo():
    r, _ = _state(StateFake, full=True)
    assert r["solo_active"] is False
    assert set(r["muted"]) == {"G - BATERIA", "Lonely"}
    assert {x["channel"] for x in r["silenced_by_muted_bus"]} == {"Kick", "Snare", "G - BOMBO"}
    kick = next(x for x in r["rows"] if x["name"] == "Kick")
    assert kick["audible"] is False and kick["parents"][:2] == ["G - BOMBO", "G - BATERIA"]
    vox = next(x for x in r["rows"] if x["name"] == "Vox")
    assert vox["audible"] is True


def test_project_state_with_solo_does_not_call_it_mute():
    r, _ = _state(SoloFake, full=True)
    assert r["solo_active"] is True and r["heard"] == ["Kick"]
    assert "muted" not in r  # with a solo on, mutes cannot be read: they are not reported
    assert set(r["silenced_by_solo"]) == {"Snare", "Vox", "G - VOCES"}
    assert "SOLO active" in r["issues"][0] and "Kick" in r["issues"][0]
    assert next(x for x in r["rows"] if x["name"] == "Vox")["mute"] is None


def test_channel_audible_explains_the_solo():
    b = SoloFake()
    ok, why = S._channel_audible(b, 5)
    assert ok is False and "SOLO" in why and "Kick" in why
    assert S._channel_audible(b, 1) == (True, "")
    ok, why = S._channel_audible(StateFake(), 1)
    assert ok is False and "G - BATERIA" in why


def test_project_state_check_with_mock(mock_bridge):
    r = json.loads(S.project_state_check())
    assert "issues" in r and r["requests"] >= 1


# ---------------------------------------------------------------- found on the real Cubase 16.0.5 (Spanish UI)
def test_dotted_timecode_is_time_not_bars():
    fmt = "60 fps (Usuario)"  # what Cubase reported: cursor '0.04.16.54'
    assert T.is_time_format(fmt) and not T.is_time_format("Compases y tiempos") and not T.is_time_format("Bars+Beats")
    assert T.parse_seconds("0.04.16.54", fmt) == pytest.approx(4 * 60 + 16 + 54 / 60)
    assert T.parse_bars("0.04.16.54", fmt=fmt) is None
    assert T.parse_bars("109.1.1.0") == (109.0, 1.0)  # without a time format a dotted string is bars
    assert S._is_musical(fmt) is False and S._is_musical("Compases y tiempos") is True
    assert S._bar_from_position("0.04.27.12", 4, fmt) is None


def test_cursor_warning_with_dotted_timecode(fake):
    fake.transport.update({"cursor_format": "60 fps (Usuario)", "cursor": "0.16.19.00", "right": "0.04.27.12"})
    st = json.loads(S.get_transport_state())
    assert any("after the right locator" in w for w in st["warnings"])


def test_song_end_from_dotted_right_locator(fake):
    fake.transport.update({"cursor_format": "60 fps (Usuario)", "right": "0.06.00.00"})
    end = S._song_end_bar(fake, None, 4)
    assert end == pytest.approx(T.TempoMap([(0.0, 100.0), (96.0, 150.0)]).seconds_to_bar(360.0), abs=0.3)


def test_chain_cubase16_slot_layout(mock_bridge):
    r = json.loads(S.get_chain("Bus 16"))
    assert r["container"]["title"] == "Inserciones"
    assert [p["plugin"] for p in r["plugins"]] == ["FabFilter Pro-C 2 (Mono)"]
    pc = r["plugins"][0]
    assert pc["object_id"] == 23 and pc["slot_object_id"] == 22  # the plug-in object is the slot's child
    assert "Threshold" in pc["params"] and pc["activate"]["tag"] == 4098
    assert r["empty_slots"] == [1]  # 'Ningún efecto'
    # 'Channel/Plugin' addresses the plug-in object, so its parameters are the plug-in's, not the slot's
    p = json.loads(S.get_object_parameters("Bus 16/Pro-C 2", root="mixconsole"))
    assert p["resolved"]["object_id"] == 23 and [x["title"] for x in p["params"]] == ["Threshold"]
    u = json.loads(S.set_object_parameter_units("Bus 16/Pro-C 2", 4400, -24, "dB"))
    assert u["method"] in ("table", "search", "plain") and abs(u["deviation"]) < 0.3


def test_time_strings_in_the_display_own_shape():
    # Cubase 16 at '60 fps (Usuario)' accepts '0.02.30.00' and garbles '0:02:30.000'
    assert T.format_like(150.0, "0.04.16.54", "60 fps (Usuario)") == "0.02.30.00"
    assert T.format_like(256.9, "0.04.16.54", "60 fps (Usuario)") == "0.04.16.54"
    assert T.format_like(203.2, "00:03:23:12", "Timecode 30 fps") == "0:03:23:06"
    assert T.format_like(1.5, "0:00:00.000", "Segundos") == "0:00:01.500"
    assert T.format_like(1.5, "", None) == "0:00:01.500"


def test_locate_writes_native_timecode(fake):
    fake.transport.update({"cursor_format": "60 fps (Usuario)", "cursor": "0.04.16.54"})
    sent = []
    orig = fake.request

    def spy(op, timeout=None, **p):
        if op == "time":
            sent.append(p["value"])
            fake.cur_s = T.parse_seconds(p["value"], "60 fps (Usuario)")
            fake.transport["cursor"] = p["value"]
            fake.transport["tempo"] = _schedule(fake.cur_s)
            return {}
        return orig(op, timeout=timeout, **p)
    fake.request = spy
    S._locate(fake, "cursor", None, position="0:02:30.000")
    assert sent[-1] == "0.02.30.00"
    S._locate(fake, "cursor", 109)
    assert re.match(r"^0\.03\.2[34]\.\d\d$", sent[-1]), sent[-1]  # bar 109 = 204.8 s with the tempo map
