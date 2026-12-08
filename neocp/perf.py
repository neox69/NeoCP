"""Diagnóstico de rendimiento (fase pasiva): qué hebras de Cubase están al límite y qué pistas llevan más carga.

Todo aquí es lógica pura y probable sin Cubase: pesos aproximados por plugin, reparto de CPU por hebra y veredicto.
Los pesos son una ESTIMACIÓN para ordenar candidatos; la medida de verdad es la CPU de las hebras de Cubase."""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

# (subcadenas en minúsculas, peso, por qué). El peso por defecto de un plugin es 1.
HEAVY: List[Tuple[Tuple[str, ...], float, str]] = [
    (("kontakt", "spitfire", "bbc symphony", "opus", "halion", "sampletank", "omnisphere", "serum", "diva", "pigments"),
     8.0, "instrumento/sampler"),
    (("altiverb", "reverence", "spaces", "convolution", "revelation"), 7.0, "reverb de convolución"),
    (("melodyne", "autotune", "auto-tune"), 5.0, "afinación"),
    (("soothe", "gullfoss", "ozone", "neutron"), 5.0, "procesador espectral pesado"),
    (("amp", "guitar rig", "helix", "bias"), 4.0, "simulador de amplificador"),
    (("pro-l 2", "pro-l2", "l3 ", "l2 ", "maximizer", "limiter"), 3.0, "limitador (sobremuestreo)"),
    (("pro-mb", "multiband", "multimaximizer", "c6", "linear phase"), 3.0, "multibanda / fase lineal"),
    (("valhalla", "reverb", "rverb", "r-verb", "hall", "plate", "room"), 3.0, "reverb"),
    (("pro-q", "pro-c", "pro-ds", "pro-r", "pro-g"), 1.5, "FabFilter"),
]


def plugin_weight(name: Optional[str]) -> Tuple[float, Optional[str]]:
    n = (name or "").lower()
    for kws, w, why in HEAVY:
        if any(k in n for k in kws):
            return w, why
    return 1.0, None


def channel_load(plugins: List[Dict[str, Any]]) -> Dict[str, Any]:
    """plugins = [{slot, plugin, bypassed?}] de un canal -> peso total estimado y los más pesados.
    Un plugin en bypass cuenta igual: bypass no libera CPU en muchos plugins."""
    total, rows = 0.0, []
    for p in plugins:
        w, why = plugin_weight(p.get("plugin"))
        total += w
        rows.append({"slot": p.get("slot"), "plugin": p.get("plugin"), "weight": w, "kind": why,
                     "bypassed": bool(p.get("bypassed"))})
    rows.sort(key=lambda r: -r["weight"])
    return {"plugins": len(plugins), "weight": round(total, 1), "heaviest": rows[:3]}


def rank_channels(inv: List[Dict[str, Any]], top: int = 10) -> List[Dict[str, Any]]:
    """inv = [{name, type, frozen, plugins: [...]}]. Los congelados no cargan CPU (su cadena no procesa)."""
    out = []
    for c in inv:
        if c.get("frozen"):
            continue
        cl = channel_load(c.get("plugins") or [])
        if not cl["plugins"]:
            continue
        out.append({"name": c.get("name"), "type": c.get("type"), **cl})
    out.sort(key=lambda r: (-r["weight"], -r["plugins"]))
    return out[:max(1, top)]


# ------------------------------------------------------------------ hebras
def find_cubase(psutil_mod: Any) -> Optional[Any]:
    best = None
    for p in psutil_mod.process_iter(["name", "memory_info"]):
        n = (p.info.get("name") or "").lower()
        if "cubase" in n or "nuendo" in n:
            rss = (p.info.get("memory_info").rss if p.info.get("memory_info") else 0)
            if best is None or rss > best[0]:
                best = (rss, p)
    return best[1] if best else None


def _times(proc: Any) -> Dict[int, float]:
    return {t.id: t.user_time + t.system_time for t in proc.threads()}


def sample_threads(proc: Any, seconds: float, steps: int = 4, sleep=time.sleep, clock=time.monotonic) -> Dict[str, Any]:
    """Reparte la CPU de Cubase por hebra durante `seconds`. Devuelve %, de un núcleo, de cada hebra (media y pico
    entre `steps` tramos)."""
    steps = max(1, int(steps))
    seg = max(0.2, float(seconds) / steps)
    prev, t0 = _times(proc), clock()
    per: Dict[int, List[float]] = {}
    for _ in range(steps):
        sleep(seg)
        cur, t1 = _times(proc), clock()
        dt = max(1e-3, t1 - t0)
        for tid, v in cur.items():
            per.setdefault(tid, []).append(max(0.0, (v - prev.get(tid, v)) / dt * 100.0))
        prev, t0 = cur, t1
    rows = [{"thread": tid, "mean": round(sum(v) / len(v), 1), "peak": round(max(v), 1)} for tid, v in per.items()]
    rows.sort(key=lambda r: -r["mean"])
    return {"seconds": round(seg * steps, 1), "threads": len(rows), "busiest": rows[:8],
            "total_one_core": round(sum(r["mean"] for r in rows), 1)}


def verdict(stats: Dict[str, Any], logical_cpus: int, playing: bool) -> List[str]:
    out: List[str] = []
    b = stats.get("busiest") or []
    if not b:
        return ["No se pudo leer la CPU por hebra."]
    top = b[0]["mean"]
    heavy = [r for r in b if r["mean"] >= 50]
    tot = stats.get("total_one_core", 0.0)
    pct = tot / max(1, logical_cpus)
    if not playing:
        out.append("Mediste con el transporte parado: la carga de reproducción real puede ser distinta. "
                   "Repite con play=True o con el proyecto sonando.")
    if top >= 85:
        out.append(f"Una sola hebra de Cubase está al {top:.0f} % de un núcleo: es un camino serie (una pista, un grupo "
                   "o la cadena del master) que no se puede repartir entre núcleos; es lo que provoca cortes aunque "
                   "la CPU total parezca baja.")
    elif len(heavy) >= max(2, logical_cpus // 2):
        out.append(f"{len(heavy)} hebras por encima del 50 %: Cubase está repartiendo bien pero se acerca al techo "
                   "de la máquina.")
    else:
        out.append(f"La hebra más ocupada está al {top:.0f} % de un núcleo; Cubase usa en total ≈ {pct:.0f} % de la "
                   "máquina. No hay un cuello de botella claro en este momento.")
    return out
