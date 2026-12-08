"""Consistencia vocal: mide una toma de voz frase a frase y propone correcciones de volumen.

Solo funciones puras (numpy), sin Cubase: reciben audio y devuelven datos. La herramienta MCP
`analyze_vocal_consistency` (server.py) se encarga de conseguir el audio (archivo o grabación en directo)
y de pasar la función que convierte segundos en compases.

Qué mide por frase (nada se da por supuesto: son medidas, no veredictos):
* nivel: LUFS integrado, RMS, pico, factor de cresta;
* graves-medios frente a medios ("proximidad"): energía 150-400 Hz menos energía 1-3 kHz, en dB;
* sibilancia: energía 5-10 kHz frente a 200 Hz-4 kHz, media y ráfagas (percentil 95 por tramos de ~10 ms).

Cada frase se compara con una referencia: la mediana de las frases de su misma sección (por nombre, p. ej.
todas las ESTROFA) o la mediana global. Solo el nivel se corrige con volumen; proximidad y sibilancia se
señalan con una sugerencia de texto, porque no se arreglan con el fader.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import audio as A

# bandas de análisis (Hz)
LOW_MID = (150.0, 400.0)
MID = (1000.0, 3000.0)
SIB = (5000.0, 10000.0)
SIB_REF = (200.0, 4000.0)


def _mono(audio: np.ndarray) -> np.ndarray:
    return A.to_float(audio).mean(axis=1)


def _frame_rms_db(x: np.ndarray, sr: int, frame_s: float, hop_s: float) -> Tuple[np.ndarray, int]:
    n = max(8, int(frame_s * sr))
    hop = max(1, int(hop_s * sr))
    if len(x) < n:
        x = np.pad(x, (0, n - len(x)))
    c = np.concatenate([[0.0], np.cumsum(x.astype(np.float64) ** 2)])
    starts = np.arange(0, len(x) - n + 1, hop)
    ms = (c[starts + n] - c[starts]) / n
    return 10.0 * np.log10(np.maximum(ms, 1e-14)), hop


def segment_phrases(audio: np.ndarray, sr: int, frame_s: float = 0.05, hop_s: float = 0.025,
                    rel_gate_db: float = -24.0, abs_floor_db: float = -80.0, min_gap_s: float = 0.35,
                    min_phrase_s: float = 0.4, pad_s: float = 0.05,
                    max_phrase_s: float = 4.0) -> List[Tuple[float, float]]:
    """Frases = tramos con voz separados por silencio. El umbral es relativo (24 dB por debajo del
    percentil 95 de la propia toma), así funciona igual con una voz baja que con una fuerte.

    Una voz continua casi no tiene pausas, y un tramo de 15 s no sirve para comparar: los tramos más largos
    que `max_phrase_s` se parten en trozos iguales, cortando en cada caso por el punto más flojo cercano
    (+-0,6 s) para no cortar por medio de una sílaba."""
    x = _mono(audio)
    if len(x) == 0:
        return []
    rms_db, hop = _frame_rms_db(x, sr, frame_s, hop_s)
    thr = max(float(np.percentile(rms_db, 95)) + rel_gate_db, abs_floor_db)
    active = rms_db > thr
    if not active.any():
        return []
    dt = hop / sr
    runs: List[List[float]] = []
    i, n = 0, len(active)
    while i < n:
        if active[i]:
            j = i
            while j + 1 < n and active[j + 1]:
                j += 1
            runs.append([i * dt, j * dt + frame_s])
            i = j + 1
        else:
            i += 1
    merged: List[List[float]] = []
    for r in runs:
        if merged and r[0] - merged[-1][1] < min_gap_s:
            merged[-1][1] = r[1]
        else:
            merged.append(r)
    total = len(x) / sr
    out = []
    for a, b in merged:
        if b - a < min_phrase_s:
            continue
        cuts = [a]
        if max_phrase_s and b - a > max_phrase_s:
            n_pieces = int(math.ceil((b - a) / max_phrase_s))
            for k in range(1, n_pieces):
                ideal = a + (b - a) * k / n_pieces
                lo = max(0, int((ideal - 0.6) / dt))
                hi = min(len(rms_db) - 1, int((ideal + 0.6) / dt))
                cuts.append(round((lo + int(np.argmin(rms_db[lo:hi + 1]))) * dt, 3))
        cuts.append(b)
        for u, v in zip(cuts, cuts[1:]):
            if v - u >= min(min_phrase_s, 0.4):
                out.append((round(max(0.0, u - (pad_s if u == a else 0.0)), 3),
                            round(min(total, v + (pad_s if v == b else 0.0)), 3)))
    return out


def _band_power(power: np.ndarray, freqs: np.ndarray, lo: float, hi: float) -> float:
    return float(power[(freqs >= lo) & (freqs < hi)].sum())


def phrase_metrics(audio: np.ndarray, sr: int, start_s: float, end_s: float) -> Dict[str, Any]:
    """Medidas de una frase [start_s, end_s]."""
    a = A.to_float(audio)
    seg = a[int(start_s * sr): int(end_s * sr)]
    if len(seg) < int(0.1 * sr):
        raise ValueError("frase demasiado corta para medirla")
    mono = seg.mean(axis=1)
    rms = float(np.sqrt(np.mean(mono.astype(np.float64) ** 2)))
    peak = float(np.max(np.abs(seg)))
    rms_db = A.db(rms)
    peak_db = A.db(peak)
    lufs = float("-inf")
    try:
        lufs = float(A.loudness(seg, sr)["integrated_lufs"])
    except Exception:
        pass
    if not math.isfinite(lufs):
        lufs = rms_db - 0.691  # sin ventanas válidas: aproximación por RMS
    S = A.stft_mag(mono, 2048, 512).astype(np.float64) ** 2
    freqs = np.fft.rfftfreq(2048, 1 / sr)
    avg = S.mean(axis=0)
    lm, md = _band_power(avg, freqs, *LOW_MID), _band_power(avg, freqs, *MID)
    sb, sr_ref = _band_power(avg, freqs, *SIB), _band_power(avg, freqs, *SIB_REF)
    fr_sib = S[:, (freqs >= SIB[0]) & (freqs < SIB[1])].sum(axis=1)
    fr_ref = S[:, (freqs >= SIB_REF[0]) & (freqs < SIB_REF[1])].sum(axis=1)
    burst = 10.0 * np.log10(np.maximum(fr_sib, 1e-20) / np.maximum(fr_ref, 1e-20))
    # solo los tramos con energía de verdad (si no, los silencios entre sílabas dominan el percentil)
    live = fr_ref > fr_ref.max() * 0.01
    burst_p95 = float(np.percentile(burst[live], 95)) if live.any() else float("nan")
    return {
        "lufs": round(lufs, 2), "rms_db": round(rms_db, 2), "peak_db": round(peak_db, 2),
        "crest_db": round(peak_db - rms_db, 2),
        "proximity_db": round(10.0 * math.log10(max(lm, 1e-20) / max(md, 1e-20)), 2),
        "sibilance_db": round(10.0 * math.log10(max(sb, 1e-20) / max(sr_ref, 1e-20)), 2),
        "sibilance_burst_db": round(burst_p95, 2),
    }


def _median(vals: Sequence[float]) -> float:
    v = [x for x in vals if x is not None and math.isfinite(x)]
    return float(np.median(v)) if v else float("nan")


def _section_of(sections: Optional[Sequence[Dict[str, Any]]], bar: float) -> Optional[str]:
    for s in sections or []:
        if float(s["start_bar"]) <= bar < float(s["end_bar"]):
            return str(s["name"])
    return None


METRICS = ("lufs", "proximity_db", "sibilance_db", "sibilance_burst_db")
# por debajo de este nivel relativo no hay sibilancia que valga: son diferencias del suelo de ruido, no de la voz
SIB_FLOOR_DB = -35.0


def _sib(r: Dict[str, Any]) -> float:
    return max(float(r["sibilance_db"]), SIB_FLOOR_DB)


def analyze(audio: np.ndarray, sr: int, bar_at: Optional[Callable[[float], float]] = None,
            sections: Optional[Sequence[Dict[str, Any]]] = None, reference: str = "section",
            level_tol_db: float = 1.0, proximity_tol_db: float = 3.0, sibilance_tol_db: float = 3.0,
            phrases: Optional[Sequence[Tuple[float, float]]] = None) -> Dict[str, Any]:
    """Informe por frase y por sección. `bar_at(segundos)` convierte tiempo de la toma en compás."""
    if reference not in ("section", "global"):
        raise ValueError("reference debe ser 'section' o 'global'")
    ph = list(phrases) if phrases is not None else segment_phrases(audio, sr)
    rows: List[Dict[str, Any]] = []
    for a, b in ph:
        try:
            m = phrase_metrics(audio, sr, a, b)
        except ValueError:
            continue
        row: Dict[str, Any] = {"start_s": a, "end_s": b, "duration_s": round(b - a, 2)}
        if bar_at is not None:
            row["bar_start"] = round(float(bar_at(a)), 2)
            row["bar_end"] = round(float(bar_at(b)), 2)
            row["section"] = _section_of(sections, (row["bar_start"] + row["bar_end"]) / 2.0)
        row.update(m)
        rows.append(row)
    if not rows:
        return {"phrases": [], "sections": {}, "reference": reference, "notes": ["no se encontró voz en el audio"]}

    glob = {k: _median([r[k] for r in rows]) for k in METRICS}
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(r.get("section") or "(sin sección)", []).append(r)
    notes: List[str] = []
    refs: Dict[str, Dict[str, float]] = {}
    for name, g in groups.items():
        if reference == "section" and name != "(sin sección)":
            if len(g) >= 2:
                refs[name] = {k: _median([r[k] for r in g]) for k in METRICS}
            else:  # una frase sola no tiene con qué compararse dentro de su sección: no se toca
                refs[name] = {k: g[0][k] for k in METRICS}
                notes.append(f"'{name}': una sola frase, sin referencia dentro de su sección: no se compara")
        else:
            refs[name] = glob
    for r in rows:
        ref = refs[r.get("section") or "(sin sección)"]
        r["level_dev_db"] = round(r["lufs"] - ref["lufs"], 2)
        r["proximity_dev_db"] = round(r["proximity_db"] - ref["proximity_db"], 2)
        r["sibilance_dev_db"] = round(_sib(r) - max(ref["sibilance_db"], SIB_FLOOR_DB), 2)
        flags = []
        if abs(r["level_dev_db"]) >= level_tol_db:
            flags.append("nivel_alto" if r["level_dev_db"] > 0 else "nivel_bajo")
        if r["proximity_dev_db"] >= proximity_tol_db:
            flags.append("graves_medios_altos")
        elif r["proximity_dev_db"] <= -proximity_tol_db:
            flags.append("graves_medios_bajos")
        if r["sibilance_dev_db"] >= sibilance_tol_db:
            flags.append("sibilancia_alta")
        r["flags"] = flags

    sec_report: Dict[str, Any] = {}
    for name, g in groups.items():
        sec_report[name] = {
            "frases": len(g),
            "lufs_mediana": round(_median([r["lufs"] for r in g]), 2),
            "lufs_dispersion": round(float(np.std([r["lufs"] for r in g])), 2) if len(g) > 1 else 0.0,
            "proximidad_mediana_db": round(_median([r["proximity_db"] for r in g]), 2),
            "sibilancia_mediana_db": round(_median([r["sibilance_db"] for r in g]), 2),
            "compases": [min(r["bar_start"] for r in g), max(r["bar_end"] for r in g)] if bar_at else None,
        }
        if len(g) >= 2:
            # rango entre frases de la misma sección: con pocas frases la mediana queda a medio camino de
            # todas y la desviación individual se queda en la mitad de la diferencia real
            rng = {k: round(max(r[k] for r in g) - min(r[k] for r in g), 2) for k in ("lufs", "proximity_db")}
            rng["sibilance_db"] = round(max(_sib(r) for r in g) - min(_sib(r) for r in g), 2)
            sec_report[name]["rango_db"] = {"nivel": rng["lufs"], "proximidad": rng["proximity_db"],
                                            "sibilancia": rng["sibilance_db"]}
            tol = {"nivel": level_tol_db, "proximidad": proximity_tol_db, "sibilancia": sibilance_tol_db}
            sec_report[name]["variacion_alta"] = [k for k, v in sec_report[name]["rango_db"].items() if v >= tol[k]]
    return {"phrases": rows, "sections": sec_report, "reference": reference,
            "global": {k: round(v, 2) for k, v in glob.items()},
            "tolerances": {"level_db": level_tol_db, "proximity_db": proximity_tol_db, "sibilance_db": sibilance_tol_db},
            "notes": notes}


def suggestions(report: Dict[str, Any]) -> List[str]:
    """Frases de texto para lo que el volumen no arregla."""
    out: List[str] = []
    labels = {"nivel": "nivel", "proximidad": "graves-medios (150-400 Hz)", "sibilancia": "sibilancia (5-10 kHz)"}
    for name, sec in report.get("sections", {}).items():
        for k in sec.get("variacion_alta", []):
            where = f" (compases {sec['compases'][0]}-{sec['compases'][1]})" if sec.get("compases") else ""
            out.append(f"{name}{where}: {sec['rango_db'][k]:.1f} dB de diferencia en {labels[k]} entre su frase "
                       "más baja y la más alta: mira las frases una a una.")
    for r in report.get("phrases", []):
        where = f"compases {r['bar_start']}-{r['bar_end']}" if "bar_start" in r else f"{r['start_s']}-{r['end_s']} s"
        sec = f" ({r['section']})" if r.get("section") else ""
        if "graves_medios_altos" in r["flags"]:
            out.append(f"{where}{sec}: más graves-medios (150-400 Hz) que el resto de su sección "
                       f"({r['proximity_dev_db']:+.1f} dB): revisar con EQ dinámico o un corte suave en esa zona.")
        if "graves_medios_bajos" in r["flags"]:
            out.append(f"{where}{sec}: menos graves-medios (150-400 Hz) que el resto de su sección "
                       f"({r['proximity_dev_db']:+.1f} dB): la voz suena más fina en esa frase; compara de oído.")
        if "sibilancia_alta" in r["flags"]:
            out.append(f"{where}{sec}: más sibilancia (5-10 kHz) que el resto de su sección "
                       f"({r['sibilance_dev_db']:+.1f} dB): revisar el de-esser en ese tramo.")
    if any("sibilancia" in t for t in out):
        out.append("Aviso sobre la sibilancia: depende de la letra (una frase con más 's' tendrá más aunque esté bien "
                   "tratada). Úsala para localizar sibilantes fuertes que escuchar, no como prueba de inconsistencia.")
    return out


def propose_gain(report: Dict[str, Any], max_gain_db: float = 3.0, min_change_db: float = 0.8,
                 ramp_s: float = 0.15, bar_at: Optional[Callable[[float], float]] = None,
                 base_db: float = 0.0) -> Dict[str, Any]:
    """Propuesta de volumen: cada frase se lleva hacia la referencia de su sección.

    offset = -desviación de nivel, limitado a ±max_gain_db y descartado si es menor que min_change_db. Las
    rampas entran antes del inicio de la frase y salen después del final; entre frases el fader vuelve a
    `base_db`. Devuelve los puntos listos para write_automation (compás absoluto, valor en dB) y NO escribe
    nada.
    """
    if max_gain_db <= 0:
        raise ValueError("max_gain_db debe ser positivo")
    steps: List[Dict[str, Any]] = []
    for r in report.get("phrases", []):
        dev = r.get("level_dev_db")
        if dev is None:
            continue
        off = max(-max_gain_db, min(max_gain_db, -dev))
        if abs(off) < min_change_db:
            continue
        steps.append({"start_s": r["start_s"], "end_s": r["end_s"], "offset_db": round(off, 2),
                      "clamped": abs(-dev) > max_gain_db + 1e-9,
                      "bar_start": r.get("bar_start"), "bar_end": r.get("bar_end"), "section": r.get("section")})
    # plataformas (inicio, fin, offset) con los extremos ya desplazados para que entre frases pegadas haya
    # una rampa centrada en la frontera y nunca dos valores en el mismo instante
    ramp = max(ramp_s, 0.02)
    a_eff = [s_["start_s"] for s_ in steps]
    b_eff = [s_["end_s"] for s_ in steps]
    for k in range(1, len(steps)):
        gap = steps[k]["start_s"] - steps[k - 1]["end_s"]
        if gap < ramp:
            mid = (steps[k - 1]["end_s"] + steps[k]["start_s"]) / 2.0
            b_eff[k - 1] = mid - ramp / 2.0
            a_eff[k] = mid + ramp / 2.0
    pts: List[Tuple[float, float]] = []  # (segundos, offset)
    for k, st in enumerate(steps):
        o = st["offset_db"]
        if k == 0:
            if a_eff[0] - ramp > 0:
                pts.append((a_eff[0] - ramp, 0.0))
        else:
            gap = a_eff[k] - b_eff[k - 1]
            if gap > 2 * ramp:  # hueco largo: el fader vuelve a su sitio entre las dos
                pts.append((b_eff[k - 1] + ramp, 0.0))
                pts.append((a_eff[k] - ramp, 0.0))
        pts.append((a_eff[k], o))
        pts.append((b_eff[k], o))
    if steps:
        pts.append((b_eff[-1] + ramp, 0.0))
    fixed: List[Tuple[float, float]] = []
    for t, o in pts:  # nunca dos puntos en el mismo instante
        if fixed and t <= fixed[-1][0]:
            t = fixed[-1][0] + 0.02
        fixed.append((t, o))
    pts = fixed
    points = None
    if bar_at is not None:
        points = [{"bar": round(float(bar_at(t)), 3), "value": round(base_db + o, 2)} for t, o in pts]
    return {"steps": steps, "points": points, "base_db": base_db,
            "note": "Propuesta: no se ha escrito nada. Pasa 'points' a write_automation(target='volume') si la aceptas."}
