"""get_chain distingue un plugin desactivado (botón de encendido) de uno en bypass; el estado del proyecto lo avisa."""
import json

from neocp import server as S
from neocp.bridge import CubaseBridge


class _Link:
    def __getattr__(self, name):
        return lambda *a, **k: None


SLOTS = [{"slot": 0, "name": "FabFilter Pro-Q 3", "id": 11, "activate": {"tag": 4098, "title": "Activo", "value": 1.0, "display": "Activo"}},
         {"slot": 1, "name": "SSLComp", "id": 12, "activate": {"tag": 4098, "title": "Activo", "value": 0.0, "display": "Desact."}, "bypassed": False},
         {"slot": 2, "name": "Youlean", "id": 13, "activate": {"tag": 4098, "title": "Activo", "display": "Desact."}},
         {"slot": 3, "name": "Limiter", "id": 14, "bypassed": True},
         {"slot": 4, "empty": True, "id": 15}]


class ChainFake(CubaseBridge):
    def __init__(self):
        super().__init__(_Link())
        self.connected = True

    def ensure(self):
        return None

    def request(self, op, timeout=None, **p):
        if op == "da_chain":
            return {"channel": {"title": "G - PRE MASTER"}, "slots": SLOTS}
        raise AssertionError(op)


def test_slot_active_reads_value_then_display():
    assert [S._slot_active(s) for s in SLOTS] == [True, False, False, None, None]


def test_get_chain_reports_active_per_plugin(monkeypatch):
    S.set_bridge(ChainFake())
    monkeypatch.setattr(S.R, "resolve_channel", lambda b, ch: {"id": 5, "title": "G - PRE MASTER"})
    try:
        r = json.loads(S.get_chain("G - PRE MASTER"))
    finally:
        S.set_bridge(None)
    by = {p["plugin"]: p for p in r["plugins"]}
    assert by["FabFilter Pro-Q 3"]["active"] is True
    assert by["SSLComp"]["active"] is False and by["SSLComp"]["bypassed"] is False  # off is not bypass
    assert by["Youlean"]["active"] is False
    assert "active" not in by["Limiter"] and by["Limiter"]["bypassed"] is True


def test_inactive_inserts_on_master_buses_are_listed():
    rows = [{"id": 5, "name": "G - PRE MASTER", "type": "GroupChannel"},
            {"id": 6, "name": "VEU", "type": "AudioChannel"},
            {"id": 7, "name": "Stereo Out", "type": "OutputChannel"}]
    out = S._inactive_master_inserts(ChainFake(), rows)
    assert [o["channel"] for o in out] == ["G - PRE MASTER", "Stereo Out"]  # VEU is not a master bus
    assert out[0]["plugins"] == ["SSLComp", "Youlean"]
