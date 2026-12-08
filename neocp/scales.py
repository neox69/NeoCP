"""Real-unit scales for plug-in parameters (dB, Hz, ms ...), so tools can set "-2 dB" instead of a 0..1 value.

Cubase's DirectAccess exposes every plug-in parameter as a normalized 0..1 value. Where the mapping is known it
is listed here (measured on Cubase 16 / VST3 builds); everything else is solved by `set_object_parameter_units`
with the generic fallbacks (Cubase's own plain-value conversion, then a search on the displayed number).
A table entry is only a fast path: the result is always checked against the display Cubase reports, and a
mismatch makes the tool fall back, so a wrong or outdated entry cannot silently write a wrong value.
"""
from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from dataclasses import dataclass
from typing import Callable, List, Optional

PROQ_BANDS = 24
PROQ_BASE_TAG = 4201  # band n: Used = 4201 + 13(n-1); frequency +2; gain +3; Q +7; shape +8
PROQ_STRIDE = 13


@dataclass(frozen=True)
class Scale:
    name: str
    unit: str                      # canonical unit: db | hz | ms | pct
    to_norm: Callable[[float], float]
    from_norm: Callable[[float], float]
    lo: float                      # lowest value reachable in `unit`
    hi: float
    note: str = ""


def linear(name: str, unit: str, lo: float, hi: float, note: str = "") -> Scale:
    span = hi - lo
    return Scale(name, unit, lambda v: (v - lo) / span, lambda n: lo + n * span, lo, hi, note)


def _freq_scale(name: str) -> Scale:
    return Scale(name, "hz", lambda f: math.log10(max(f, 1e-3) / 10.0) / 3.477,
                 lambda n: 10.0 * 10 ** (3.477 * n), 10.0, 10.0 * 10 ** 3.477, "f = 10 * 10^(3.477 * v)")


def proq_band_tag(tag: int) -> Optional[tuple]:
    """(band, field) for a Pro-Q 3 band parameter tag: field is used | freq | gain | q | shape."""
    off = tag - PROQ_BASE_TAG
    if off < 0 or off >= PROQ_BANDS * PROQ_STRIDE:
        return None
    band, idx = divmod(off, PROQ_STRIDE)
    field = {0: "used", 2: "freq", 3: "gain", 7: "q", 8: "shape"}.get(idx)
    return (band + 1, field) if field else None


# ------------------------------------------------------------------ perfiles de plugins (JSON)
# Datos en neocp/data/plugin_profiles.json (los que vienen con NeoCP) y en la carpeta de perfiles del usuario
# (NEOCP_PROFILES, por defecto Documents/NeoCP/profiles/*.json). Los del usuario se miran primero.
PROFILE_UNITS = ("db", "hz", "ms", "pct")


@dataclass(frozen=True)
class Rule:
    plugin: "re.Pattern[str]"
    param: Optional["re.Pattern[str]"]
    scale: Scale


@dataclass(frozen=True)
class BandRule:
    plugin: "re.Pattern[str]"
    base: int
    stride: int
    count: int
    fields: dict            # field -> (offset, Scale)


def _re(p: str) -> "re.Pattern[str]":
    return re.compile(p, re.I)


def log_scale(name: str, unit: str, lo: float, hi: Optional[float] = None, decades: Optional[float] = None) -> Scale:
    """v = log10(x / lo) / decades; da `hi` o `decades` (hi = lo * 10^decades)."""
    d = decades if decades is not None else math.log10(hi / lo)
    return Scale(name, unit, lambda x: math.log10(max(x, 1e-9) / lo) / d, lambda n: lo * 10 ** (d * n),
                 lo, lo * 10 ** d, f"x = {lo:g} * 10^({d:g} * v)")


def scale_from_json(d: dict) -> Scale:
    t = d.get("type")
    unit = d.get("unit")
    if unit not in PROFILE_UNITS:
        raise ValueError(f"unidad '{unit}' no válida (usa {', '.join(PROFILE_UNITS)})")
    name = str(d.get("name") or "scale")
    if t == "linear":
        lo, hi = float(d["lo"]), float(d["hi"])
        if not lo < hi:
            raise ValueError("linear: lo debe ser menor que hi")
        return linear(name, unit, lo, hi, str(d.get("note") or ""))
    if t == "log":
        lo = float(d["lo"])
        if lo <= 0:
            raise ValueError("log: lo debe ser > 0")
        if "decades" in d:
            dec = float(d["decades"])
        elif "hi" in d and float(d["hi"]) > lo:
            dec = math.log10(float(d["hi"]) / lo)
        else:
            raise ValueError("log: da decades o un hi mayor que lo")
        if dec <= 0:
            raise ValueError("log: decades debe ser > 0")
        return log_scale(name, unit, lo, decades=dec)
    raise ValueError(f"tipo de escala '{t}' no válido (linear o log)")


def profiles_dir() -> Path:
    return Path(os.environ.get("NEOCP_PROFILES", Path.home() / "Documents" / "NeoCP" / "profiles"))


BUILTIN_FILE = Path(__file__).parent / "data" / "plugin_profiles.json"


def _load_file(path: Path, origin: str, rules: list, bands: list, summary: list, errors: list) -> None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        errors.append({"file": str(path), "error": f"no se pudo leer: {e}"})
        return
    for i, pr in enumerate(doc.get("profiles", []) if isinstance(doc, dict) else []):
        pid = str(pr.get("id") or pr.get("name") or f"#{i}") if isinstance(pr, dict) else f"#{i}"
        try:
            plugin = _re(pr["plugin"])
            n = 0
            for prm in pr.get("params", []):
                rules.append(Rule(plugin, _re(prm["title"]), scale_from_json(prm["scale"])))
                n += 1
            tb = pr.get("tag_bands")
            if tb:
                fields = {k: (int(v["offset"]), scale_from_json(v["scale"])) for k, v in tb["fields"].items()}
                bands.append(BandRule(plugin, int(tb["base"]), int(tb["stride"]), int(tb["count"]), fields))
                n += len(fields)
            summary.append({"id": pid, "name": pr.get("name") or pid, "origin": origin, "file": str(path), "scales": n})
        except Exception as e:
            errors.append({"file": str(path), "profile": pid, "error": f"{type(e).__name__}: {e}"})


_STATE: dict = {}


def load_profiles(reload: bool = False) -> dict:
    """{rules, bands, profiles, errors}. Nunca lanza: un perfil roto se anota en `errors` y se salta."""
    if _STATE and not reload:
        return _STATE
    rules: list = []
    bands: list = []
    summary: list = []
    errors: list = []
    d = profiles_dir()
    try:
        files = sorted(d.glob("*.json")) if d.is_dir() else []
    except OSError:
        files = []
    for f in files:                     # primero los del usuario
        _load_file(f, "user", rules, bands, summary, errors)
    _load_file(BUILTIN_FILE, "builtin", rules, bands, summary, errors)
    _STATE.clear()
    _STATE.update({"rules": rules, "bands": bands, "profiles": summary, "errors": errors, "dir": str(d)})
    return _STATE


def find_scale(plugin_title: Optional[str], param_title: Optional[str], tag: Optional[int] = None) -> Optional[Scale]:
    """Scale for a plug-in parameter, or None when it is not in the profiles."""
    plugin = plugin_title or ""
    title = (param_title or "").strip()
    st = load_profiles()
    for r in st["rules"]:
        if r.plugin.search(plugin) and r.param.search(title):
            return r.scale
    # bandas por tag (Pro-Q 3 ...): vale en cualquier idioma de los títulos
    if tag is not None:
        for br in st["bands"]:
            if not br.plugin.search(plugin):
                continue
            off = tag - br.base
            if 0 <= off < br.count * br.stride:
                idx = off % br.stride
                for _field, (o, sc) in br.fields.items():
                    if o == idx:
                        return sc
    return None


_UNIT_ALIASES = {"db": "db", "dB": "db", "hz": "hz", "khz": "khz", "ms": "ms", "s": "s", "sec": "s", "%": "pct",
                 "pct": "pct", "percent": "pct"}


def canonical_unit(value: float, unit: Optional[str]) -> tuple:
    """Normalise a user (value, unit) to canonical units: kHz -> Hz, s -> ms."""
    if unit is None:
        return value, None
    u = _UNIT_ALIASES.get(unit.strip(), _UNIT_ALIASES.get(unit.strip().lower()))
    if u is None:
        raise ValueError(f"unknown unit '{unit}' (use dB, Hz, kHz, ms, s or %)")
    if u == "khz":
        return value * 1000.0, "hz"
    if u == "s":
        return value * 1000.0, "ms"
    return value, u


def tolerance(unit: Optional[str], target: float) -> float:
    """How far (in the same unit) the displayed result may be from the target before it counts as a miss."""
    if unit == "db":
        return 0.15
    if unit == "hz":
        return max(1.0, abs(target) * 0.03)
    if unit == "ms":
        return max(0.05, abs(target) * 0.05)
    if unit == "pct":
        return 0.6
    return max(0.05, abs(target) * 0.02)
