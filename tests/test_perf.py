"""Diagnóstico de rendimiento (fase pasiva): pesos, reparto por hebra y la herramienta con un Cubase simulado."""
import json

from neocp import perf as P
from neocp import server as S


def test_known_heavy_plugins_weigh_more_than_a_plain_eq():
    assert P.plugin_weight("Kontakt 7")[0] > P.plugin_weight("FabFilter Pro-Q 3")[0] > 0
    assert P.plugin_weight("Blue Cat's Gain 3 (Mono)")[0] == 1.0
    assert P.plugin_weight(None)[0] == 1.0


def test_frozen_and_empty_channels_do_not_rank():
    inv = [{"name": "Voz", "frozen": True, "plugins": [{"plugin": "Kontakt"}]},
           {"name": "Vacia", "frozen": False, "plugins": []},
           {"name": "Orquesta", "frozen": False, "plugins": [{"slot": 0, "plugin": "Kontakt 7"}, {"slot": 1, "plugin": "Pro-L 2"}]},
           {"name": "Bajo", "frozen": False, "plugins": [{"slot": 0, "plugin": "Pro-Q 3"}]}]
    r = P.rank_channels(inv, 5)
    assert [c["name"] for c in r] == ["Orquesta", "Bajo"] and r[0]["heaviest"][0]["plugin"] == "Kontakt 7"


class _T:
    def __init__(self, i, u, s=0.0):
        self.id, self.user_time, self.system_time = i, u, s


class _Proc:
    """Dos tramos: la hebra 1 consume 0.9 s por s; la 2, 0.1 s por s."""
    def __init__(self):
        self.n = 0

    def threads(self):
        self.n += 1
        return [_T(1, 0.9 * self.n), _T(2, 0.1 * self.n)]


def test_thread_split_finds_the_saturated_thread():
    now = {"t": 0.0}

    def clock():
        return now["t"]

    def sleep(d):
        now["t"] += 1.0
    proc = _Proc()
    proc.threads()  # lectura inicial: n=1
    proc.n = 0
    st = P.sample_threads(proc, 4.0, steps=4, sleep=sleep, clock=clock)
    assert st["busiest"][0]["thread"] == 1 and 85 <= st["busiest"][0]["mean"] <= 95
    v = P.verdict(st, 20, playing=True)
    assert "Una sola hebra" in v[0]


def test_verdict_warns_when_not_playing():
    st = {"busiest": [{"thread": 1, "mean": 10.0, "peak": 12.0}], "total_one_core": 30.0}
    assert any("parado" in x for x in P.verdict(st, 8, playing=False))


def test_tool_runs_against_the_mock_project(mock_bridge, monkeypatch):
    class Boom:
        def process_iter(self, *a, **k):
            return []
    monkeypatch.setattr(P, "find_cubase", lambda m: None)
    r = json.loads(S.diagnose_performance(measure_s=2, max_inventory_s=10))
    assert "error" in r["cpu"] and "inventory" in r
    assert r["inventory"]["channels_total"] >= 1 and "heaviest_channels" in r["inventory"]
