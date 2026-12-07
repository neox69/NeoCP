"""Address Cubase host objects by name or uid instead of by their volatile numeric id.

DirectAccess object ids change when the project is reopened or edited in Cubase, so scripts that hard-code
them break. A *reference* can be:

* an int: used as the host object id (same as before);
* ``"Lead Vocal"``: a mixer channel by title (exact match first, then substring; ``"Lead Vocal#2"`` picks the
  second of several with that name);
* ``"uid:<uid>"``: a mixer channel by its unique id string;
* ``"Lead Vocal/Pro-Q 3"``: an insert plug-in of that channel by name (``/Pro-Q 3#2`` for the second one).

The channel list is cached per script session and every cached id is checked against Cubase before use, so a
stale id is detected and the list is rebuilt automatically.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional, Tuple, Union

from .bridge import CubaseBridge, CubaseError

Ref = Union[int, str]
INDEX_TTL_S = 60.0
PAGE = 40


def channel_index(b: CubaseBridge, root: str = "mixconsole", refresh: bool = False) -> List[Dict[str, Any]]:
    """All channels of a DirectAccess root: [{id, title, type, uid}], cached."""
    ent = b.object_cache.get(root)
    if ent and not refresh and ent["epoch"] == b.epoch and time.time() - ent["t"] < INDEX_TTL_S:
        return ent["rows"]
    rows: List[Dict[str, Any]] = []
    off = 0
    while True:
        r = b.request("da_channels", root=root, offset=off, limit=PAGE, timeout=15)
        rows += [{"id": c["id"], "title": c.get("title") or "", "type": c.get("type") or "", "uid": c.get("uid") or ""}
                 for c in r.get("channels", [])]
        if not r.get("more") or not r.get("channels"):
            break
        off = r["next_offset"]
    b.object_cache[root] = {"rows": rows, "t": time.time(), "epoch": b.epoch}
    return rows


def _still_valid(b: CubaseBridge, root: str, row: Dict[str, Any]) -> bool:
    try:
        nodes = b.request("da_nodes", root=root, ids=[row["id"]], timeout=5).get("nodes", [])
    except CubaseError:
        return False
    if not nodes or "error" in nodes[0]:
        return False
    n = nodes[0]
    return (n.get("title") or "") == row["title"] and (not row["uid"] or (n.get("uid") or "") == row["uid"])


def _split_nth(text: str) -> Tuple[str, Optional[int]]:
    m = re.fullmatch(r"(.*?)#(\d+)", text.strip())
    return (m.group(1).strip(), int(m.group(2))) if m else (text.strip(), None)


def _pick(rows: List[Dict[str, Any]], text: str, nth: Optional[int], what: str, key: str = "title") -> Dict[str, Any]:
    low = text.casefold()
    exact = [r for r in rows if (r.get(key) or "").casefold() == low]
    cands = exact or [r for r in rows if low in (r.get(key) or "").casefold()]
    if not cands:
        names = ", ".join(sorted({(r.get(key) or "?") for r in rows})[:25])
        raise CubaseError(f"no {what} named '{text}'. Available: {names}")
    if nth is not None:
        if not 1 <= nth <= len(cands):
            raise CubaseError(f"'{text}#{nth}': only {len(cands)} {what}(s) match")
        return cands[nth - 1]
    if len(cands) > 1:
        listing = "; ".join(f"#{i + 1} {c.get(key)} (id {c['id']}, {c.get('type')})" for i, c in enumerate(cands[:12]))
        raise CubaseError(f"'{text}' matches {len(cands)} {what}s: {listing}. Be more specific or add #n.")
    return cands[0]


def resolve_channel(b: CubaseBridge, ref: Ref, root: str = "mixconsole") -> Dict[str, Any]:
    """Channel row {id, title, type, uid} for a name / uid / object id."""
    if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().lstrip("-").isdigit()):
        oid = int(ref)
        return {"id": oid, "title": None, "type": None, "uid": None}
    text = str(ref).strip()
    for attempt in (0, 1):
        rows = channel_index(b, root, refresh=bool(attempt))
        if text.lower().startswith("uid:"):
            want = text[4:].strip()
            hit = next((r for r in rows if r["uid"] == want), None)
            if not hit:
                if attempt == 0:
                    continue
                raise CubaseError(f"no channel with uid '{want}'")
        else:
            name, nth = _split_nth(text)
            hit = _pick(rows, name, nth, "channel")
        if _still_valid(b, root, hit):
            return hit
    raise CubaseError(f"could not resolve '{ref}': Cubase keeps changing the object ids; try again")


def resolve_object(b: CubaseBridge, ref: Ref, root: str = "selected") -> Tuple[str, int, Dict[str, Any]]:
    """Resolve any reference to (root, object_id, info). Names always live in the 'mixconsole' root."""
    if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().lstrip("-").isdigit()):
        return root, int(ref), {}
    text = str(ref).strip()
    chan_text, sep, plug_text = text.partition("/")
    ch = resolve_channel(b, chan_text)
    if not sep or not plug_text.strip():
        return "mixconsole", ch["id"], {"channel": ch["title"], "uid": ch["uid"], "channel_id": ch["id"]}
    name, nth = _split_nth(plug_text)
    chain = b.request("da_chain", root="mixconsole", object_id=ch["id"], include_params=False, timeout=15)
    slots = [{**s, "slot_id": s.get("slot_id") or s.get("id"), "id": s.get("plugin_id") or s.get("id"), "type": "plug-in"}
             for s in chain.get("slots", []) if not s.get("empty") and s.get("name")]
    slot = _pick(slots, name, nth, "plug-in", key="name")
    obj = slot["id"]  # Cubase 16: the plug-in object is the child of the slot object
    return "mixconsole", obj, {"channel": ch["title"], "plugin": slot["name"], "slot": slot.get("slot"),
                               "slot_object_id": slot.get("slot_id") or slot["id"], "channel_id": ch["id"]}
