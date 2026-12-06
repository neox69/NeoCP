"""Change journal: every value NeoCP writes to Cubase is recorded with the value it had before, so any step can
be undone (and the history read back) without relying on Cubase's own Ctrl+Z.

* One tool call = one step: the MCP tool wrapper opens a group, and every write made during that call goes into
  it. When a call writes the same parameter many times (a units search, a sweep), the step keeps the FIRST
  "before" and the LAST "after", so undoing it puts back exactly what was there before the call.
* Two kinds of writes are recorded: DirectAccess parameters (any plug-in / channel parameter, by object id +
  tag, with the channel and plug-in names to find it again if ids change) and mirrored mixer controls (volume,
  pan, mute, solo, sends... of a track, by track name).
* The journal is kept in memory and appended to a JSON-lines file per day (Documents/NeoCP/journal), so the
  history survives a restart of the server. Undo marks steps as undone; an undo is itself recorded, so it can be
  undone too.
"""
from __future__ import annotations

import contextlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

# mirrored mixer controls worth journaling (transport, metronome, bank navigation... are not mix changes)
_BANK_KEY = re.compile(r"^(ch\d+|sel)\.(volume|pan|mute|solo|send\d+\.(level|on|prepost)|eq\d+\.\w+|pre\.\w+|"
                       r"ins\d+\.(on|bypass)|strip\.\w+\.\w+|qc\d+|inst\.p\d+)$")


def tracks_key(key: str) -> bool:
    return bool(_BANK_KEY.match(key))


class Journal:
    def __init__(self, folder: Optional[Path] = None, max_entries: int = 2000):
        self.folder = folder
        self.max_entries = max_entries
        self.entries: List[Dict[str, Any]] = []
        self._lock = threading.RLock()
        self._group: Optional[Dict[str, Any]] = None
        self._suspended = 0
        self._next = 1
        self._loaded = False
        self.enabled = True

    # ------------------------------------------------------------ state
    def active(self) -> bool:
        return self.enabled and self._suspended == 0

    @contextlib.contextmanager
    def suspended(self) -> Iterator[None]:
        """Writes made inside are not recorded (self-tests that restore what they touch, undo itself...)."""
        with self._lock:
            self._suspended += 1
        try:
            yield
        finally:
            with self._lock:
                self._suspended -= 1

    @contextlib.contextmanager
    def group(self, label: str, **info: Any) -> Iterator[Dict[str, Any]]:
        """One undo step. Nested groups join the outer one."""
        with self._lock:
            outer = self._group
            if outer is None:
                self._group = {"step": self._new_step_id(), "label": label, "context": dict(info), "t": time.time()}
            g = self._group
        try:
            yield g
        finally:
            if outer is None:
                with self._lock:
                    self._group = None

    def set_context(self, **info: Any) -> None:
        """Names for the writes of the current step (channel, plug-in...), used to describe and to find again."""
        with self._lock:
            if self._group is not None:
                self._group["context"].update({k: v for k, v in info.items() if v is not None})

    def _new_step_id(self) -> int:
        self._load()
        sid = max([e.get("step", 0) for e in self.entries] + [0]) + 1
        return sid

    # ------------------------------------------------------------ recording
    def record(self, kind: str, key: Dict[str, Any], before: Dict[str, Any], after: Dict[str, Any],
               meta: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        if not self.active():
            return None
        with self._lock:
            self._load()
            g = self._group
            standalone = g is None
            if standalone:
                g = {"step": self._new_step_id(), "label": (meta or {}).get("tool") or kind, "context": {},
                     "t": time.time()}
            ident = json.dumps({"kind": kind, **key}, sort_keys=True)
            for e in reversed(self.entries):  # same parameter written again in this step: keep the first "before"
                if e["step"] != g["step"]:
                    break
                if e["ident"] == ident:
                    e["after"] = after
                    e["t"] = time.time()
                    self._append_file({"event": "update", "id": e["id"], "after": after})
                    return e
            e = {"id": self._next, "step": g["step"], "label": g["label"], "t": time.time(), "kind": kind,
                 "ident": ident, "key": key, "before": before, "after": after,
                 "context": {**g.get("context", {}), **(meta or {})}, "undone": False}
            self._next += 1
            self.entries.append(e)
            if len(self.entries) > self.max_entries:
                del self.entries[: len(self.entries) - self.max_entries]
            self._append_file({"event": "write", **e})
            return e

    # ------------------------------------------------------------ reading / undo bookkeeping
    def steps(self, include_undone: bool = False) -> List[Dict[str, Any]]:
        """Steps newest first: {step, label, t, undone, writes: [...]}"""
        with self._lock:
            self._load()
            by: Dict[int, Dict[str, Any]] = {}
            order: List[int] = []
            for e in self.entries:
                s = by.get(e["step"])
                if s is None:
                    s = by[e["step"]] = {"step": e["step"], "label": e["label"], "t": e["t"], "writes": []}
                    order.append(e["step"])
                s["writes"].append(e)
            out = []
            for sid in reversed(order):
                s = by[sid]
                s["undone"] = all(w["undone"] for w in s["writes"])
                if include_undone or not s["undone"]:
                    out.append(s)
            return out

    def mark_undone(self, ids: List[int], by_step: Optional[int] = None) -> None:
        with self._lock:
            for e in self.entries:
                if e["id"] in ids:
                    e["undone"] = True
                    e["undone_by"] = by_step
            self._append_file({"event": "undone", "ids": ids, "by_step": by_step})

    def clear(self) -> int:
        with self._lock:
            n = len(self.entries)
            self.entries.clear()
            self._append_file({"event": "clear"})
            return n

    # ------------------------------------------------------------ persistence
    def _file(self) -> Optional[Path]:
        if self.folder is None:
            return None
        return self.folder / f"journal_{time.strftime('%Y%m%d')}.jsonl"

    def _append_file(self, rec: Dict[str, Any]) -> None:
        f = self._file()
        if f is None:
            return
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            with f.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass  # the journal must never break a write

    def _load(self) -> None:
        """Load today's file once (history of an earlier server run)."""
        if self._loaded:
            return
        self._loaded = True
        f = self._file()
        if f is None or not f.exists():
            return
        loaded: Dict[int, Dict[str, Any]] = {}
        try:
            for line in f.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                ev = r.pop("event", None)
                if ev == "write":
                    loaded[r["id"]] = r
                elif ev == "update" and r.get("id") in loaded:
                    loaded[r["id"]]["after"] = r.get("after")
                elif ev == "undone":
                    for i in r.get("ids", []):
                        if i in loaded:
                            loaded[i]["undone"] = True
                elif ev == "clear":
                    loaded.clear()
        except OSError:
            return
        self.entries = sorted(loaded.values(), key=lambda e: e["id"])[-self.max_entries:]
        self._next = max([e["id"] for e in self.entries] + [0]) + 1


def describe(e: Dict[str, Any]) -> str:
    """'veu 2 / FabFilter Pro-C 2 / Threshold: -8.30 dB -> -12.00 dB'"""
    c = e.get("context", {})
    where = " / ".join(str(x) for x in (c.get("channel"), c.get("plugin") or c.get("object_title"), c.get("parameter")) if x)
    if not where:
        k = e.get("key", {})
        where = f"object {k.get('object_id')} tag {k.get('tag')}" if e.get("kind") == "da" else str(k.get("key"))

    def shown(v: Dict[str, Any]) -> str:
        if not v:
            return "?"
        d = v.get("display")
        if d not in (None, ""):
            return f"{d} {v.get('units') or ''}".strip()
        return str(v.get("value"))
    return f"{where}: {shown(e.get('before'))} -> {shown(e.get('after'))}"
