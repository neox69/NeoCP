"""Tempo map: bars <-> seconds when the project has tempo changes.

Cubase's MIDI Remote API gives only the tempo AT THE CURSOR and lets us move the cursor by a time string in
the display format of the primary/secondary time display. Converting bar -> time with one BPM is wrong as soon
as the song has a tempo track (100 -> 150 BPM, for instance). This module:

* parses the time strings Cubase reports (bars.beats.16th.ticks, h:mm:ss.mmm, timecode h:mm:ss:ff);
* holds a piecewise-constant tempo map (ramps are approximated by dense sampling) and converts both ways;
* builds that map by probing the tempo at several cursor positions (``build_by_seconds`` when the display is
  a time/timecode format, ``build_by_beats`` when a musical display can be addressed), bisecting around every
  change. The probing functions are passed in, so the algorithm is testable without Cubase.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from typing import Any, Callable, Dict, List, Optional, Tuple

TEMPO_EPS = 0.05  # BPM difference that counts as a tempo change


# --------------------------------------------------------------------------- parsing
_TIME_WORDS = ("fps", "timecode", "código", "codigo", "second", "segund", "sekund", "sample", "muestra", "time",
               "tiempo real", "feet", "pies", "user", "usuario")
_MUSICAL_WORDS = ("bar", "beat", "musical", "compás", "compas", "takt", "mesure", "battut")


def is_time_format(fmt: Any) -> bool:
    """True when Cubase's display format is a time format (timecode with frames, seconds, samples, feet...).
    Cubase writes timecode with DOTS in some setups ('0.04.16.54' at '60 fps (Usuario)'), which looks like a
    bars.beats position: the format name is what tells them apart."""
    f = str(fmt or "").lower()
    if not f:
        return False
    if any(w in f for w in _MUSICAL_WORDS):
        return False
    return any(w in f for w in _TIME_WORDS) or bool(re.search(r"\d+\s*fps", f))


def parse_bars(text: Any, beats_per_bar: int = 4, fmt: Any = None) -> Optional[Tuple[float, float]]:
    """'109.1.1.0' -> (bar, beat) as floats (bar 1-based, beat 1-based, fractional beat from 16ths/ticks).
    None when fmt says the string is a time (timecode written with dots)."""
    if is_time_format(fmt):
        return None
    m = re.match(r"^\s*(\d+)\.(\d+)(?:\.(\d+))?(?:\.(\d+))?\s*$", str(text or ""))
    if not m:
        return None
    bar, beat = int(m.group(1)), int(m.group(2))
    six = int(m.group(3) or 1) - 1
    ticks = int(m.group(4) or 0)
    frac = six / 4.0 + ticks / 480.0 / 4.0
    return float(bar), float(beat) + frac


def parse_fps(fmt: Any) -> Optional[float]:
    m = re.search(r"(\d+(?:\.\d+)?)\s*fps", str(fmt or ""), re.I)
    return float(m.group(1)) if m else None


def parse_seconds(text: Any, fmt: Any = None, default_fps: float = 30.0) -> Optional[float]:
    """Seconds from '0:03:23.456', '00:03:23:12' (timecode, frames), '3:23.4' or '203.4', and from timecode
    written with dots ('0.04.16.54') when fmt is a time format. None if it is a musical position."""
    s = str(text or "").strip()
    if not s:
        return None
    if ":" not in s and re.match(r"^\d+\.\d+\.\d+", s):
        if not is_time_format(fmt):  # a musical position
            return None
        parts = s.split(".")
        try:
            vals = [float(p) for p in parts]
        except ValueError:
            return None
        fps = parse_fps(fmt) or default_fps
        if len(vals) == 4:  # h.mm.ss.ff
            return vals[0] * 3600 + vals[1] * 60 + vals[2] + vals[3] / fps
        if len(vals) == 3:  # h.mm.ss or m.ss.ms
            return vals[0] * 3600 + vals[1] * 60 + vals[2] if vals[2] < 60 else vals[0] * 60 + vals[1] + vals[2] / 1000
        return None
    try:
        if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
            return float(s)
        parts = re.split(r"[:;]", s)
        if len(parts) == 4:  # h:mm:ss:ff -> frames
            fps = parse_fps(fmt) or default_fps
            h, m, sec, ff = (float(p) for p in parts)
            return h * 3600 + m * 60 + sec + ff / fps
        if len(parts) == 3:
            h, m, sec = (float(p) for p in parts)
            return h * 3600 + m * 60 + sec
        if len(parts) == 2:
            m, sec = (float(p) for p in parts)
            return m * 60 + sec
    except ValueError:
        return None
    return None


def format_seconds(secs: float) -> str:
    secs = max(0.0, float(secs))
    h, rem = divmod(secs, 3600)
    m, s_ = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s_:06.3f}"


def format_like(secs: float, sample: Any, fmt: Any = None, default_fps: float = 30.0) -> str:
    """A time in the SAME shape as the display shows it. Cubase only accepts a locator string in the display's
    own format: with '60 fps (Usuario)' it takes '0.02.30.00' but turns '0:02:30.000' into garbage. The sample
    (the cursor string Cubase reported) gives the separators and the number of fields."""
    smp = str(sample or "").strip()
    fields = re.split(r"[.:;]", smp)
    seps = re.findall(r"[.:;]", smp)
    if not smp or not all(f.isdigit() for f in fields) or len(fields) not in (3, 4):
        return format_seconds(secs)
    secs = max(0.0, float(secs))
    h, rem = divmod(secs, 3600)
    m, s_ = divmod(rem, 60)
    whole = int(s_)
    frac = s_ - whole
    if len(fields) == 4:
        if len(fields[3]) == 3:  # milliseconds
            last = f"{int(round(frac * 1000)) % 1000:03d}"
        else:
            fps = parse_fps(fmt) or default_fps
            ff = int(round(frac * fps))
            if ff >= fps:
                ff = int(fps) - 1
            last = f"{ff:0{max(2, len(fields[3]))}d}"
        vals = [str(int(h)), f"{int(m):02d}", f"{whole:02d}", last]
    else:
        vals = [str(int(h)), f"{int(m):02d}", f"{whole:02d}"]
    out = vals[0]
    for sep, v in zip(seps, vals[1:]):
        out += sep + v
    return out


def format_bars(bar: float, beat: float = 1.0, beats_per_bar: int = 4) -> str:
    total16 = max(0, int(round(((bar - 1) * beats_per_bar + (beat - 1)) * 4)))
    bars_, rem = divmod(total16, beats_per_bar * 4)
    beats_, six = divmod(rem, 4)
    return f"{bars_ + 1}.{beats_ + 1}.{six + 1}.0"


# --------------------------------------------------------------------------- the map
class TempoMap:
    """Piecewise-constant tempo: points[i] = (start_second, bpm) holds until points[i+1]."""

    def __init__(self, points: List[Tuple[float, float]]):
        pts: List[Tuple[float, float]] = []
        for t, bpm in sorted(points):
            if bpm and bpm > 0:
                if pts and abs(pts[-1][1] - bpm) < TEMPO_EPS:
                    continue
                pts.append((float(t), float(bpm)))
        if not pts:
            raise ValueError("empty tempo map")
        if pts[0][0] > 0:
            pts.insert(0, (0.0, pts[0][1]))
        else:
            pts[0] = (0.0, pts[0][1])
        self.points = pts
        self._beats = [0.0]  # beats at the start of each segment
        for i in range(1, len(pts)):
            self._beats.append(self._beats[-1] + (pts[i][0] - pts[i - 1][0]) * pts[i - 1][1] / 60.0)

    @property
    def constant(self) -> bool:
        return len(self.points) == 1

    def bpm_at(self, t: float) -> float:
        i = max(0, bisect_right([p[0] for p in self.points], t) - 1)
        return self.points[i][1]

    def beats_at(self, t: float) -> float:
        i = max(0, bisect_right([p[0] for p in self.points], t) - 1)
        return self._beats[i] + (t - self.points[i][0]) * self.points[i][1] / 60.0

    def seconds_at_beats(self, beats: float) -> float:
        i = max(0, bisect_right(self._beats, beats) - 1)
        return self.points[i][0] + (beats - self._beats[i]) * 60.0 / self.points[i][1]

    def bar_to_seconds(self, bar: float, beat: float = 1.0, beats_per_bar: int = 4) -> float:
        return self.seconds_at_beats((bar - 1) * beats_per_bar + (beat - 1))

    def seconds_to_bar(self, t: float, beats_per_bar: int = 4) -> float:
        return 1.0 + self.beats_at(t) / beats_per_bar

    def seconds_between_bars(self, start_bar: float, end_bar: float, beats_per_bar: int = 4) -> float:
        return self.bar_to_seconds(end_bar, 1.0, beats_per_bar) - self.bar_to_seconds(start_bar, 1.0, beats_per_bar)

    def bar_after(self, start_bar: float, elapsed_s: float, beats_per_bar: int = 4) -> float:
        """Bar reached `elapsed_s` seconds after start_bar (what the chord/loudness timelines need)."""
        t0 = self.bar_to_seconds(start_bar, 1.0, beats_per_bar)
        return self.seconds_to_bar(t0 + elapsed_s, beats_per_bar)

    def segments(self, end_s: Optional[float] = None) -> List[Dict[str, Any]]:
        out = []
        for i, (t, bpm) in enumerate(self.points):
            nxt = self.points[i + 1][0] if i + 1 < len(self.points) else end_s
            out.append({"from_s": round(t, 3), "to_s": None if nxt is None else round(nxt, 3), "bpm": round(bpm, 3),
                        "from_bar": round(self.seconds_to_bar(t), 3)})
        return out

    def summary(self) -> Dict[str, Any]:
        bpms = [p[1] for p in self.points]
        return {"changes": len(self.points) - 1, "bpm_min": round(min(bpms), 3), "bpm_max": round(max(bpms), 3),
                "segments": self.segments()}


# --------------------------------------------------------------------------- building
def build_by_seconds(seek: Callable[[float], None], read: Callable[[], Tuple[Optional[float], Optional[float]]],
                     end_s: float, step_s: float = 20.0, resolution_s: float = 0.1,
                     until_beats: Optional[float] = None, max_probes: int = 400) -> TempoMap:
    """Probe the tempo along the TIME axis. seek(t) moves the cursor to t seconds; read() returns
    (tempo, cursor_seconds) after the state has settled. Stops early once the integrated beats reach
    `until_beats` (so a section ending at bar N needs no scan of the rest of the song)."""
    probes = 0

    def tempo_at(t: float) -> Optional[float]:
        nonlocal probes
        probes += 1
        seek(t)
        bpm, _ = read()
        return bpm

    samples: List[Tuple[float, float]] = []
    t = 0.0
    prev: Optional[Tuple[float, float]] = None
    while t <= end_s + 1e-9 and probes < max_probes:
        bpm = tempo_at(t)
        if bpm is None:
            t += step_s
            continue
        if prev is not None and abs(bpm - prev[1]) > TEMPO_EPS:
            lo, hi, bpm_lo = prev[0], t, prev[1]
            while hi - lo > resolution_s and probes < max_probes:  # bisect the change point
                mid = (lo + hi) / 2
                bm = tempo_at(mid)
                if bm is None:
                    break
                if abs(bm - bpm_lo) <= TEMPO_EPS:
                    lo = mid
                else:
                    hi = mid
                    if abs(bm - bpm) > TEMPO_EPS:  # a ramp: keep the intermediate value as its own step
                        samples.append((mid, bm))
            samples.append((hi, bpm))
        elif prev is None:
            samples.append((t, bpm))
        prev = (t, bpm)
        if until_beats is not None and TempoMap(samples).beats_at(t) >= until_beats:
            break
        t += step_s
    if not samples:
        raise ValueError("could not read the tempo")
    return TempoMap(samples)


def build_by_beats(seek: Callable[[float], None], read: Callable[[], Optional[float]], end_beat: float,
                   step_beats: float = 32.0, resolution_beats: float = 0.25, max_probes: int = 400) -> TempoMap:
    """Probe the tempo along the MUSICAL axis (the display can be addressed in bars). seek(beat) moves the
    cursor to that beat (0-based), read() returns the tempo there. The beat->seconds integral gives the map."""
    probes = 0

    def tempo_at(beat: float) -> Optional[float]:
        nonlocal probes
        probes += 1
        seek(beat)
        return read()

    pts: List[Tuple[float, float]] = []  # (beat, bpm)
    beat = 0.0
    prev: Optional[Tuple[float, float]] = None
    while beat <= end_beat + 1e-9 and probes < max_probes:
        bpm = tempo_at(beat)
        if bpm is None:
            beat += step_beats
            continue
        if prev is not None and abs(bpm - prev[1]) > TEMPO_EPS:
            lo, hi, bpm_lo = prev[0], beat, prev[1]
            while hi - lo > resolution_beats and probes < max_probes:
                mid = (lo + hi) / 2
                bm = tempo_at(mid)
                if bm is None:
                    break
                if abs(bm - bpm_lo) <= TEMPO_EPS:
                    lo = mid
                else:
                    hi = mid
                    if abs(bm - bpm) > TEMPO_EPS:
                        pts.append((mid, bm))
            pts.append((hi, bpm))
        elif prev is None:
            pts.append((beat, bpm))
        prev = (beat, bpm)
        beat += step_beats
    if not pts:
        raise ValueError("could not read the tempo")
    pts.sort()
    out: List[Tuple[float, float]] = []
    t_acc = 0.0
    for i, (b_, bpm_) in enumerate(pts):
        if i > 0:
            t_acc += (b_ - pts[i - 1][0]) * 60.0 / pts[i - 1][1]
        out.append((t_acc, bpm_))
    return TempoMap(out)
