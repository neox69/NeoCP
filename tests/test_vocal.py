"""Consistencia vocal: segmentación, medidas, comparación por sección y propuesta de volumen."""
import numpy as np
import pytest

from neocp import vocal as V

SR = 44100


def _voice(dur, level_db=-20.0, low=0.0, sib=0.0, seed=0):
    """Frase sintética: armónicos de 200 Hz con envolvente suave. `low` suma energía a 150-400 Hz, `sib` a 5-10 kHz."""
    t = np.arange(int(dur * SR)) / SR
    rng = np.random.default_rng(seed)
    x = sum(np.sin(2 * np.pi * 200 * k * t) / k for k in range(1, 9))
    x = x + low * np.sin(2 * np.pi * 300 * t)
    if sib:
        x = x + sib * rng.standard_normal(len(t)) * (np.sin(2 * np.pi * 7000 * t) * 0 + 1)
    env = np.minimum(1.0, np.minimum(t / 0.05, (dur - t) / 0.05))
    x = x * env
    x = x / (np.sqrt(np.mean(x ** 2)) + 1e-12) * 10 ** (level_db / 20)
    return x.astype(np.float32)


def _song(parts, gap=1.0):
    """Une frases con silencio entre ellas. Devuelve audio estéreo y los inicios reales (s)."""
    out, starts, t = [], [], 0.0
    sil = np.zeros(int(gap * SR), dtype=np.float32)
    out.append(sil)
    t += gap
    for p in parts:
        starts.append(t)
        out.append(p)
        out.append(sil)
        t += len(p) / SR + gap
    mono = np.concatenate(out)
    return np.stack([mono, mono], axis=1), starts


def bar_at(seconds):  # 150 BPM, 4/4: 1,6 s por compás, empieza en el compás 59
    return 59 + seconds / 1.6


def test_segments_phrases_and_ignores_silence():
    audio, starts = _song([_voice(1.5), _voice(2.0), _voice(1.0)])
    ph = V.segment_phrases(audio, SR)
    assert len(ph) == 3
    for (a, b), s in zip(ph, starts):
        assert a == pytest.approx(s, abs=0.15)


def test_gap_shorter_than_min_gap_merges_into_one_phrase():
    audio, _ = _song([_voice(1.0), _voice(1.0)], gap=0.2)
    assert len(V.segment_phrases(audio, SR)) == 1


def test_gate_is_relative_a_quiet_take_is_still_found():
    audio, _ = _song([_voice(1.5, level_db=-55.0), _voice(1.5, level_db=-55.0)])
    assert len(V.segment_phrases(audio, SR)) == 2


def test_silence_gives_no_phrases():
    assert V.segment_phrases(np.zeros((SR, 2), dtype=np.float32), SR) == []
    rep = V.analyze(np.zeros((SR, 2), dtype=np.float32), SR)
    assert rep["phrases"] == [] and rep["notes"]


def test_level_metric_follows_the_signal():
    a = V.phrase_metrics(_song([_voice(2.0, -20.0)])[0], SR, 1.0, 3.0)
    b = V.phrase_metrics(_song([_voice(2.0, -26.0)])[0], SR, 1.0, 3.0)
    assert a["lufs"] - b["lufs"] == pytest.approx(6.0, abs=0.7)
    assert a["peak_db"] > b["peak_db"]


def test_proximity_and_sibilance_react_to_their_bands():
    base = V.phrase_metrics(_song([_voice(2.0)])[0], SR, 1.0, 3.0)
    low = V.phrase_metrics(_song([_voice(2.0, low=6.0)])[0], SR, 1.0, 3.0)
    sib = V.phrase_metrics(_song([_voice(2.0, sib=0.5)])[0], SR, 1.0, 3.0)
    assert low["proximity_db"] > base["proximity_db"] + 3
    assert sib["sibilance_db"] > base["sibilance_db"] + 3


def test_compares_each_phrase_with_its_own_section():
    # dos estrofas parecidas (una 4 dB más baja) y un estribillo mucho más fuerte: el estribillo no debe contaminar
    audio, starts = _song([_voice(2.0, -20), _voice(2.0, -20), _voice(2.0, -24), _voice(2.0, -8)], gap=1.0)
    ends = [s + 2.0 for s in starts]
    mid = [bar_at((s + e) / 2) for s, e in zip(starts, ends)]
    sections = [{"name": "ESTROFA", "start_bar": 59, "end_bar": (mid[2] + mid[3]) / 2},
                {"name": "ESTRIBILLO", "start_bar": (mid[2] + mid[3]) / 2, "end_bar": 200}]
    rep = V.analyze(audio, SR, bar_at=bar_at, sections=sections)
    secs = {r["section"] for r in rep["phrases"]}
    assert secs == {"ESTROFA", "ESTRIBILLO"}
    low = rep["phrases"][2]
    assert low["section"] == "ESTROFA" and low["level_dev_db"] < -1.0 and "nivel_bajo" in low["flags"]
    assert rep["phrases"][3]["flags"] == []  # sola en su sección: no se compara con las estrofas
    assert any("una sola frase" in n for n in rep["notes"])


def test_global_reference_ignores_sections():
    audio, _ = _song([_voice(2.0, -20), _voice(2.0, -20), _voice(2.0, -26)])
    rep = V.analyze(audio, SR, bar_at=bar_at, reference="global")
    assert rep["phrases"][2]["level_dev_db"] < -3.0
    with pytest.raises(ValueError):
        V.analyze(audio, SR, reference="otra")


def test_suggestions_only_for_what_volume_cannot_fix():
    audio, _ = _song([_voice(2.0), _voice(2.0), _voice(2.0, low=8.0), _voice(2.0, sib=0.6)])
    rep = V.analyze(audio, SR, bar_at=bar_at, reference="global")
    text = " ".join(V.suggestions(rep))
    assert "graves-medios" in text and "sibilancia" in text
    assert "depende de la letra" in text  # la sibilancia no se presenta como un defecto seguro


def test_gain_proposal_pulls_phrase_to_reference_and_clamps():
    audio, _ = _song([_voice(2.0, -20), _voice(2.0, -20), _voice(2.0, -20), _voice(2.0, -29)])
    rep = V.analyze(audio, SR, bar_at=bar_at, reference="global")
    prop = V.propose_gain(rep, max_gain_db=3.0, bar_at=bar_at, base_db=-2.0)
    assert len(prop["steps"]) == 1
    s = prop["steps"][0]
    assert s["offset_db"] == 3.0 and s["clamped"] is True  # faltaban ~9 dB, solo se propone el máximo
    vals = [p["value"] for p in prop["points"]]
    assert max(vals) == pytest.approx(1.0) and min(vals) == pytest.approx(-2.0)
    bars = [p["bar"] for p in prop["points"]]
    assert bars == sorted(bars)
    assert "no se ha escrito" in prop["note"]


def test_small_deviations_are_not_touched():
    audio, _ = _song([_voice(2.0, -20), _voice(2.0, -20.4), _voice(2.0, -19.7)])
    rep = V.analyze(audio, SR, bar_at=bar_at, reference="global")
    assert V.propose_gain(rep)["steps"] == []


def test_touching_phrases_ramp_directly_between_offsets():
    audio, _ = _song([_voice(1.5, -20), _voice(1.5, -20), _voice(1.5, -26), _voice(1.5, -14)], gap=0.5)
    rep = V.analyze(audio, SR, bar_at=bar_at, reference="global")
    prop = V.propose_gain(rep, max_gain_db=4.0, ramp_s=0.3, bar_at=bar_at, base_db=0.0)
    offs = [s["offset_db"] for s in prop["steps"]]
    assert offs and offs[0] > 0 > offs[-1]
    # con 0,5 s de hueco y rampas de 0,3 s no vuelve a 0 entre las dos frases: nunca hay un salto sin rampa
    vals = [p["value"] for p in prop["points"]]
    assert all(abs(b - a) <= 8.0 for a, b in zip(vals, vals[1:]))


def test_without_bar_function_everything_is_in_seconds():
    audio, _ = _song([_voice(2.0), _voice(2.0, -26)])
    rep = V.analyze(audio, SR, reference="global")
    assert "bar_start" not in rep["phrases"][0]
    assert V.propose_gain(rep)["points"] is None


def test_long_continuous_voice_is_split_at_its_quietest_points():
    audio, _ = _song([_voice(10.0)])
    ph = V.segment_phrases(audio, SR, max_phrase_s=4.0)
    assert len(ph) == 3
    assert all(b - a <= 4.8 for a, b in ph)
    assert all(ph[i][1] <= ph[i + 1][0] + 1e-6 for i in range(len(ph) - 1))  # sin solaparse
    assert len(V.segment_phrases(audio, SR, max_phrase_s=0)) == 1  # 0 = no partir


# ---------------------------------------------------------------- la herramienta MCP
import json  # noqa: E402

from neocp import server as S  # noqa: E402


def _call(**kw):
    return json.loads(S.analyze_vocal_consistency(**kw))


def _wav(tmp_path, parts, name="voz.wav", gap=1.0):
    from neocp import audio as A
    audio, _ = _song(parts, gap=gap)
    p = tmp_path / name
    A.save_wav(str(p), audio, SR)
    return str(p)


def test_tool_needs_exactly_one_source(mock_bridge):
    assert "error" in _call()
    assert "error" in _call(channel="x", path="y")


def test_tool_analyses_a_bounce_and_proposes_gain(mock_bridge, tmp_path):
    p = _wav(tmp_path, [_voice(2.0, -20), _voice(2.0, -20), _voice(2.0, -20), _voice(2.0, -26)])
    r = _call(path=p, start_bar=59, bpm=150, reference="global", base_db=-3.0)
    assert len(r["phrases"]) == 4
    assert r["phrases"][3]["flags"] == ["nivel_bajo"]
    steps = r["gain_proposal"]["steps"]
    assert len(steps) == 1 and steps[0]["offset_db"] > 0
    assert max(pt["value"] for pt in r["gain_proposal"]["points"]) > -3.0
    assert r["phrases"][0]["bar_start"] >= 59
    assert "write_automation" in r["gain_proposal"]["note"]


def test_tool_without_start_bar_works_in_seconds(mock_bridge, tmp_path):
    p = _wav(tmp_path, [_voice(2.0, -20), _voice(2.0, -26)])
    r = _call(path=p, reference="global", base_db=0.0)
    assert "bar_start" not in r["phrases"][0]
    assert r["gain_proposal"]["points"] is None


def test_tool_channel_mode_records_the_channel_and_reads_the_fader(mock_bridge, tmp_path, monkeypatch):
    audio, _ = _song([_voice(2.0, -20), _voice(2.0, -20), _voice(2.0, -27)])
    monkeypatch.setattr(S, "_record_solo_channel",
                        lambda b, ch, secs, start, dev, bpb: (audio, SR, {"channel": "Vocal", "channel_id": 7,
                                                                            "device": "fake"}))
    monkeypatch.setenv("NEOCP_EXPORT_DIR", str(tmp_path))
    r = _call(channel="Vocal", start_bar=59, seconds=12, reference="global", bpm=150)
    assert r["source"].startswith("channel 'Vocal'")
    assert r["saved_wav"].endswith(".wav") and len(r["phrases"]) == 3
    assert r["gain_proposal"]["steps"]


def test_tool_refuses_more_than_100_seconds(mock_bridge):
    assert "100 s" in _call(channel="Vocal", start_bar=1, seconds=150)["error"]


def test_tool_reports_silence_instead_of_numbers(mock_bridge, tmp_path, monkeypatch):
    monkeypatch.setattr(S, "_record_solo_channel",
                        lambda *a: (np.zeros((SR * 3, 2), dtype=np.float32), SR,
                                    {"channel": "Vocal", "channel_id": 7, "device": "fake"}))
    assert "silence" in _call(channel="Vocal", start_bar=1, seconds=3)["error"]


def test_section_with_two_phrases_reports_the_full_range():
    # con dos frases la mediana queda a medio camino: ninguna se marca sola, pero el rango sí debe salir
    audio, starts = _song([_voice(2.0, low=0.0), _voice(2.0, low=9.0)])
    sections = [{"name": "ESTROFA", "start_bar": 0, "end_bar": 999}]
    rep = V.analyze(audio, SR, bar_at=bar_at, sections=sections)
    sec = rep["sections"]["ESTROFA"]
    assert sec["rango_db"]["proximidad"] > 3.0
    assert "proximidad" in sec["variacion_alta"]
    assert any("de diferencia en graves-medios" in t for t in V.suggestions(rep))


def test_consistent_section_has_no_variation_flags():
    audio, _ = _song([_voice(2.0, -20), _voice(2.0, -20.2)])
    rep = V.analyze(audio, SR, bar_at=bar_at, sections=[{"name": "S", "start_bar": 0, "end_bar": 999}])
    assert rep["sections"]["S"]["variacion_alta"] == []
    assert V.suggestions(rep) == []


def test_points_never_repeat_an_instant_and_always_ramp_between_offsets():
    # frases pegadas (sin hueco) y la primera al principio de la toma: antes salían dos valores en el mismo compás
    rep = {"phrases": [
        {"start_s": 0.0, "end_s": 3.0, "level_dev_db": -1.1, "bar_start": 59.0, "bar_end": 60.9, "section": "E"},
        {"start_s": 3.0, "end_s": 6.0, "level_dev_db": 1.1, "bar_start": 60.9, "bar_end": 62.8, "section": "E"},
        {"start_s": 10.0, "end_s": 12.0, "level_dev_db": -2.0, "bar_start": 65.2, "bar_end": 66.5, "section": "E"},
    ]}
    prop = V.propose_gain(rep, ramp_s=0.2, bar_at=lambda t: 59 + t / 1.6, base_db=-7.0)
    bars = [p["bar"] for p in prop["points"]]
    assert all(b2 > b1 for b1, b2 in zip(bars, bars[1:])), bars  # estrictamente creciente
    vals = {round(p["bar"], 2): p["value"] for p in prop["points"]}
    assert prop["points"][0]["value"] == pytest.approx(-5.9)  # empieza ya en la primera frase, sin rampa de entrada
    assert prop["points"][-1]["value"] == pytest.approx(-7.0)  # termina en el nivel base
    # entre la primera y la segunda frase hay rampa: el valor intermedio no existe en dos sitios a la vez
    assert -5.9 in [p["value"] for p in prop["points"]] and -8.1 in [p["value"] for p in prop["points"]]
    t_a = next(p["bar"] for p in prop["points"] if p["value"] == pytest.approx(-5.9) and p["bar"] > 60)
    t_b = next(p["bar"] for p in prop["points"] if p["value"] == pytest.approx(-8.1))
    assert 0 < t_b - t_a < 0.2


def test_no_sibilance_caveat_when_nothing_about_sibilance_is_reported():
    audio, _ = _song([_voice(2.0), _voice(2.0, low=8.0), _voice(2.0)])
    text = " ".join(V.suggestions(V.analyze(audio, SR, bar_at=bar_at, reference="global")))
    assert "graves-medios" in text and "letra" not in text


def test_flags_a_phrase_with_less_low_mids_too():
    audio, _ = _song([_voice(2.0, low=6.0), _voice(2.0, low=6.0), _voice(2.0, low=6.0), _voice(2.0, low=0.0)])
    rep = V.analyze(audio, SR, bar_at=bar_at, reference="global")
    assert "graves_medios_bajos" in rep["phrases"][3]["flags"]
    assert any("menos graves-medios" in t for t in V.suggestions(rep))
    assert V.propose_gain(rep)["steps"] == [] or all(abs(x["offset_db"]) <= 3.0 for x in V.propose_gain(rep)["steps"])
