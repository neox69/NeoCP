"""Un comando de Cubase se dispara UNA vez (antes, por NRPN, "Locate Next Marker" podía saltar dos marcadores)."""
from neocp.bridge import CubaseBridge


class _Link:
    def __init__(self):
        self.ccs = []

    def send_cc(self, ch, cc, v):
        self.ccs.append((ch, cc, v))

    def __getattr__(self, k):
        return lambda *a, **kw: None


class _B(CubaseBridge):
    def __init__(self):
        self.sent = _Link()
        super().__init__(self.sent, write_mode="nrpn")
        self.connected = True
        self.calls = []
        self.command_ids[("Transport", "Locate Next Marker")] = 7

    def request(self, op, timeout=None, **p):
        self.calls.append((op, p))
        return {}


def test_a_command_is_one_cmd_request_and_no_nrpn_even_in_nrpn_mode():
    b = _B()
    b.command("Transport", "Locate Next Marker")
    assert b.calls == [("cmd", {"category": "Transport", "command": "Locate Next Marker"})]
    assert b.sent.ccs == []


def test_unknown_command_still_explains_itself():
    import pytest
    from neocp.bridge import CubaseError
    with pytest.raises(CubaseError, match="not bound"):
        _B().command("Transport", "Nope")
