"""Perfiles de plugins en JSON: los de serie, los del usuario, errores sin romper nada."""
import json

import pytest

from neocp import scales as SC
from neocp import server as S


@pytest.fixture
def user_dir(tmp_path, monkeypatch):
    d = tmp_path / "profiles"
    monkeypatch.setenv("NEOCP_PROFILES", str(d))
    SC.load_profiles(reload=True)
    yield d
    monkeypatch.delenv("NEOCP_PROFILES", raising=False)
    SC.load_profiles(reload=True)


def test_builtin_profiles_load_without_errors_and_keep_the_old_scales(user_dir):
    st = SC.load_profiles(reload=True)
    assert st["errors"] == []
    assert {p["id"] for p in st["profiles"]} >= {"fabfilter-pro-q-3", "fabfilter-pro-l-2", "fabfilter-pro-c-2", "blue-cat-gain"}
    g = SC.find_scale("FabFilter Pro-Q 3", "Band 1 Gain")
    assert g.to_norm(0) == pytest.approx(0.5) and g.to_norm(-30) == pytest.approx(0.0)
    f = SC.find_scale("FabFilter Pro-Q 3", "Band 2 Frequency")
    assert f.to_norm(1000) == pytest.approx(0.5752, abs=1e-3) and f.from_norm(f.to_norm(250)) == pytest.approx(250)
    assert SC.find_scale("FabFilter Pro-Q 3", "x", 4204).unit == "db"   # por tag, sea cual sea el idioma
    assert SC.find_scale("FabFilter Pro-Q 3", "x", 4203).unit == "hz"
    assert SC.find_scale("FabFilter Pro-C 2", "Threshold").to_norm(-60) == 0
    assert SC.find_scale("Blue Cat's Gain 3 (Mono)", "Gain").hi == 60
    assert SC.find_scale("Unknown Plugin", "Gain") is None


def test_a_user_profile_adds_a_plugin_and_wins_over_the_builtin(user_dir):
    user_dir.mkdir()
    (user_dir / "mine.json").write_text(json.dumps({"schema": 1, "profiles": [
        {"id": "my-comp", "plugin": "my ?comp", "params": [
            {"title": "^ratio$", "scale": {"name": "ratio", "type": "linear", "unit": "pct", "lo": 0, "hi": 100}}]},
        {"id": "proc-override", "plugin": "pro[- ]?c", "params": [
            {"title": "^threshold$", "scale": {"name": "t", "type": "linear", "unit": "db", "lo": -80, "hi": 0}}]}]}),
        encoding="utf-8")
    SC.load_profiles(reload=True)
    assert SC.find_scale("My Comp", "Ratio").to_norm(50) == pytest.approx(0.5)
    assert SC.find_scale("FabFilter Pro-C 2", "Threshold").lo == -80      # el del usuario manda


def test_a_broken_profile_is_reported_and_skipped(user_dir):
    user_dir.mkdir()
    (user_dir / "bad.json").write_text("{ no es json", encoding="utf-8")
    (user_dir / "half.json").write_text(json.dumps({"profiles": [
        {"id": "ok", "plugin": "fine", "params": [{"title": "^g$", "scale": {"type": "linear", "unit": "db", "lo": 0, "hi": 1}}]},
        {"id": "bad-unit", "plugin": "x", "params": [{"title": "^g$", "scale": {"type": "linear", "unit": "volts", "lo": 0, "hi": 1}}]},
        {"id": "bad-regex", "plugin": "(", "params": []},
        {"id": "bad-range", "plugin": "y", "params": [{"title": "^g$", "scale": {"type": "linear", "unit": "db", "lo": 5, "hi": 1}}]}]}),
        encoding="utf-8")
    st = SC.load_profiles(reload=True)
    assert len(st["errors"]) == 4
    assert SC.find_scale("fine", "g") is not None and SC.find_scale("FabFilter Pro-L 2", "Gain") is not None


def test_log_scale_accepts_hi_or_decades():
    a = SC.scale_from_json({"type": "log", "unit": "hz", "lo": 20, "hi": 20000})
    assert a.to_norm(20) == pytest.approx(0) and a.to_norm(20000) == pytest.approx(1) and a.to_norm(632.455) == pytest.approx(0.5, abs=1e-3)
    b = SC.scale_from_json({"type": "log", "unit": "ms", "lo": 1, "decades": 3})
    assert b.from_norm(1) == pytest.approx(1000)


def test_tool_lists_profiles_and_errors(user_dir):
    r = json.loads(S.plugin_profiles(reload=True))
    assert r["errors"] == [] and any(p["origin"] == "builtin" for p in r["profiles"]) and "format" in r


def test_doctor_reports_profile_errors(user_dir):
    from neocp import doctor as D
    user_dir.mkdir()
    (user_dir / "bad.json").write_text("nope", encoding="utf-8")
    res = D.check_profiles()
    assert any(r["id"] == "profiles" and r["status"] == D.WARN for r in res)
