"""meter_window: elige solo el medidor que da señal (4009 frente a 4012) y avisa si todo sale a cero."""
import json

from neocp import server as S
from neocp.bridge import CubaseBridge


class _Link:
    def __getattr__(self, name):
        return lambda *a, **k: None


class MeterFake(CubaseBridge):
    def __init__(self, v4009, v4012):
        super().__init__(_Link())
        self.connected = True
        self.vals = {4009: v4009, 4012: v4012}
        self.asked = []

    def ensure(self):
        return None

    def value(self, key):
        return 0.0

    def is_playing(self, age=0.1):
        return {"playing": True}

    def request(self, op, timeout=None, **p):
        if op == "da_channels":
            self.asked.append(list(p["tags"]))
            return {"channels": [{"id": 1, "title": "VEU", "type": "AudioChannel", "uid": "u1",
                                  "params": [{"tag": t, "value": self.vals[t]} for t in p["tags"]]}], "more": False}
        raise AssertionError(op)


def _run(monkeypatch, v4009, v4012, **kw):
    monkeypatch.setattr("time.sleep", lambda s: None)
    b = MeterFake(v4009, v4012)
    S.set_bridge(b)
    try:
        return b, json.loads(S.meter_window(seconds=0.02, interval=0.0, **kw))
    finally:
        S.set_bridge(None)


def test_uses_4009_when_4012_reads_zero(monkeypatch):
    b, r = _run(monkeypatch, 0.4, 0.0)
    assert r["tag"] == 4009 and r["channels"][0]["has_signal"] and "warning" not in r
    assert b.asked[0] == [4009, 4012]


def test_uses_4012_when_only_it_has_signal(monkeypatch):
    _, r = _run(monkeypatch, 0.0, 0.3)
    assert r["tag"] == 4012 and "4009" in r["note"]


def test_everything_zero_warns(monkeypatch):
    _, r = _run(monkeypatch, 0.0, 0.0)
    assert "warning" in r and r["silent"] == ["VEU"]


def test_explicit_tag_is_respected(monkeypatch):
    b, r = _run(monkeypatch, 0.4, 0.0, tag=4012)
    assert b.asked[0] == [4012] and r["tag"] == 4012 and "warning" in r
