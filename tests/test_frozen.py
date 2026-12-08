"""Pistas congeladas: detección en todo el proyecto, aviso al escribir y descongelado con confirmación en pantalla."""
import json

import pytest

from neocp import server as S
from neocp.bridge import CubaseBridge, CubaseTimeout


class _Link:
    def __getattr__(self, name):
        return lambda *a, **k: None


class FrozenFake(CubaseBridge):
    """Mezclador con pistas congeladas. `confirm_after` = peticiones de lectura que tardan en ver el cambio
    (Cubase esperando el cuadro de confirmación); None = no se confirma nunca."""
    ROWS = [("VEU INTRO", "AudioChannel", 1, True), ("VEU ESTROFA 2", "AudioChannel", 2, False),
            ("G - VEU", "GroupChannel", 3, None), ("VEU FINAL", "AudioChannel", 4, True)]

    def __init__(self, confirm_after=0):
        super().__init__(_Link())
        self.connected = True
        self.state = {i: fz for _, _, i, fz in self.ROWS}
        self.confirm_after = confirm_after
        self.pending_zero = None
        self.reads_since = 0
        self.writes = []

    def ensure(self):
        return None

    def value(self, key):
        return 0.0

    def request(self, op, timeout=None, **p):
        if op == "da_channels":
            ch = []
            for name, typ, i, fz in self.ROWS:
                params = [] if fz is None else [{"tag": 4113, "value": 1.0 if self.state[i] else 0.0}]
                ch.append({"id": i, "title": name, "type": typ, "uid": f"u{i}", "params": params})
            return {"channels": ch, "more": False}
        if op == "da_get":
            if self.pending_zero is not None:
                self.reads_since += 1
                if self.confirm_after is not None and self.reads_since > self.confirm_after:
                    self.state[self.pending_zero] = False
                    self.pending_zero = None
                else:
                    raise CubaseTimeout("timeout waiting for Cubase (da_get)")
            return {"value": 1.0 if self.state[p["object_id"]] else 0.0}
        if op == "da_set":
            self.writes.append(p)
            if p["tag"] == 4113 and p["value"] == 0.0:
                self.pending_zero = p["object_id"]
                self.reads_since = 0
                raise CubaseTimeout("timeout waiting for Cubase (da_set)")
            return {"value": p["value"], "display": str(p["value"])}
        if op == "da_find":
            return {"found": []}
        raise AssertionError(f"unexpected op {op}")


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    S.set_bridge(None)

    def make(**kw):
        b = FrozenFake(**kw)
        monkeypatch.setattr(S.R, "resolve_object",
                            lambda bb, ref, root="selected": ("mixconsole", {"VEU INTRO": 1, "VEU ESTROFA 2": 2}.get(ref, ref),
                                                              {"channel": ref, "channel_id": {"VEU INTRO": 1, "VEU ESTROFA 2": 2}.get(ref, ref)}))
        S.set_bridge(b)
        return b
    yield make
    S.set_bridge(None)


def test_frozen_tracks_lists_only_frozen_channels(fake):
    fake()
    r = json.loads(S.frozen_tracks())
    assert r["frozen"] == ["VEU INTRO", "VEU FINAL"] and r["frozen_count"] == 2
    assert r["checked"] == 3  # the group has no freeze parameter and is not counted


def test_frozen_tracks_can_filter_by_name(fake):
    fake()
    r = json.loads(S.frozen_tracks(names=["estrofa"]))
    assert r["frozen"] == [] and r["checked"] == 1


def test_unfreeze_waits_for_the_confirmation_and_reports_success(fake):
    b = fake(confirm_after=2)
    r = json.loads(S.unfreeze_track("VEU INTRO", wait_s=30))
    assert r["status"] == "unfrozen" and r["frozen"] is False
    assert len([w for w in b.writes if w["tag"] == 4113]) == 1  # asked ONCE: a repeat would freeze it again


def test_unfreeze_that_nobody_confirms_says_so_and_does_not_repeat(fake):
    b = fake(confirm_after=None)
    r = json.loads(S.unfreeze_track("VEU INTRO", wait_s=6))
    assert r["status"] == "waiting_for_confirmation" and r["frozen"] is True
    assert len(b.writes) == 1 and "did not repeat" in r["note"]


def test_unfreeze_of_a_track_that_is_not_frozen_writes_nothing(fake):
    b = fake()
    r = json.loads(S.unfreeze_track("VEU ESTROFA 2"))
    assert r["status"] == "already_unfrozen" and b.writes == []


def test_writing_into_a_frozen_channel_warns(fake):
    fake()
    r = json.loads(S.set_object_parameter("VEU INTRO", tag=1025, value=0.5, root="mixconsole"))
    assert any("FROZEN" in w for w in r.get("warnings", []))
    r2 = json.loads(S.set_object_parameter("VEU ESTROFA 2", tag=1025, value=0.5, root="mixconsole"))
    assert not any("FROZEN" in w for w in r2.get("warnings", []))


def test_review_and_state_check_mention_frozen_tracks(monkeypatch):
    from neocp import server as S
    monkeypatch.setattr(S, "_frozen_channels", lambda b, names=None: ([{"name": "Compressor", "id": 1, "type": "AudioChannel"},
                                                                       {"name": "Fuera", "id": 2, "type": "AudioChannel"}], 2))
    note = S._frozen_note(None, ["Compressor", "Otra"])
    assert note["frozen"] == ["Compressor"] and "unfrozen" in note["issue"]
    assert S._frozen_note(None, ["Otra"]) is None

    def boom(b, names=None):
        raise S.CubaseError("timeout")
    monkeypatch.setattr(S, "_frozen_channels", boom)
    assert S._frozen_note(None, ["Compressor"]) is None


def test_the_reviews_include_the_frozen_finding(mock_bridge, monkeypatch):
    import json
    from neocp import server as S
    chans = mock_bridge.request("da_channels", root="mixconsole", offset=0, limit=60, timeout=10).get("channels", [])
    names = [c.get("title") for c in chans][:1] + [c["name"] for c in mock_bridge.bank_channels()][:1]
    monkeypatch.setattr(S, "_frozen_channels", lambda b, names_=None: ([{"name": n, "id": 1, "type": "x"} for n in names], len(names)))
    r = json.loads(S.review_project())
    assert any("frozen" in f["finding"] for f in r["findings"])
    st = json.loads(S.project_state_check())
    assert st.get("frozen") and any("frozen" in i for i in st["issues"])
