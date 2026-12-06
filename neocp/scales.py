"""Real-unit scales for plug-in parameters (dB, Hz, ms ...), so tools can set "-2 dB" instead of a 0..1 value.

Cubase's DirectAccess exposes every plug-in parameter as a normalized 0..1 value. Where the mapping is known it
is listed here (measured on Cubase 16 / VST3 builds); everything else is solved by `set_object_parameter_units`
with the generic fallbacks (Cubase's own plain-value conversion, then a search on the displayed number).
A table entry is only a fast path: the result is always checked against the display Cubase reports, and a
mismatch makes the tool fall back, so a wrong or outdated entry cannot silently write a wrong value.
"""
from __future__ import annotations

import math
import re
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


@dataclass(frozen=True)
class Rule:
    plugin: "re.Pattern[str]"
    param: Optional["re.Pattern[str]"]
    scale: Scale
    tags: Optional[range] = None   # alternative way of matching: the parameter tag
    tag_field: Optional[str] = None


def _re(p: str) -> "re.Pattern[str]":
    return re.compile(p, re.I)


RULES: List[Rule] = [
    # FabFilter Pro-Q 3: gain 60 dB per unit (0.5 = 0 dB), frequency logarithmic, output 72 dB per unit (0.5 = 0)
    Rule(_re(r"pro[- ]?q"), _re(r"^band \d+ gain$"), linear("Pro-Q band gain", "db", -30, 30)),
    Rule(_re(r"pro[- ]?q"), _re(r"^band \d+ freq"), _freq_scale("Pro-Q band frequency")),
    Rule(_re(r"pro[- ]?q"), _re(r"^output (level|gain)$|^output$|^salida$"), linear("Pro-Q output", "db", -36, 36)),
    # FabFilter Pro-L 2: gain 30 dB per unit (0 .. +30 dB)
    Rule(_re(r"pro[- ]?l"), _re(r"^gain$"), linear("Pro-L 2 gain", "db", 0, 30)),
    # FabFilter Pro-C 2: threshold -60 + 60 v dB
    Rule(_re(r"pro[- ]?c"), _re(r"^threshold$"), linear("Pro-C 2 threshold", "db", -60, 0)),
    # Blue Cat's Gain: 120 dB per unit (0.5 = 0 dB). Easy to clamp to -60 dB by mistake: always verified.
    Rule(_re(r"blue ?cat'?s? gain"), _re(r"^gain$"), linear("Blue Cat Gain", "db", -60, 60)),
]


def find_scale(plugin_title: Optional[str], param_title: Optional[str], tag: Optional[int] = None) -> Optional[Scale]:
    """Scale for a plug-in parameter, or None when it is not in the table."""
    plugin = plugin_title or ""
    title = (param_title or "").strip()
    for r in RULES:
        if not r.plugin.search(plugin):
            continue
        if r.param is not None and r.param.search(title):
            return r.scale
    # Pro-Q 3 bands are also recognised by tag, whatever language the titles are in
    if tag is not None and re.search(r"pro[- ]?q", plugin, re.I):
        bt = proq_band_tag(tag)
        if bt and bt[1] == "gain":
            return linear("Pro-Q band gain", "db", -30, 30)
        if bt and bt[1] == "freq":
            return _freq_scale("Pro-Q band frequency")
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
