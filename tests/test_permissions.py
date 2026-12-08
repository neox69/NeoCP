"""Cada herramienta MCP está clasificada (solo lectura / escritura / destructiva) y llega así al cliente."""
import asyncio

from neocp import permissions as P
from neocp import server as S


def _tools():
    return {t.name: t for t in asyncio.run(S.mcp.list_tools())}


def _ann(t):
    return t.annotations.model_dump(by_alias=True, exclude_none=False)


def test_every_tool_is_classified_exactly_once():
    names = set(_tools())
    classified = P.READ_ONLY | P.WRITES | P.DESTRUCTIVE
    assert names - classified == set(), f"herramientas sin clasificar (añádelas a permissions.py): {names - classified}"
    assert classified - names == set(), f"clasificadas pero no existen: {classified - names}"
    assert not (P.READ_ONLY & P.WRITES or P.READ_ONLY & P.DESTRUCTIVE or P.WRITES & P.DESTRUCTIVE)


def test_annotations_reach_the_client():
    tools = _tools()
    for name, t in tools.items():
        assert t.annotations is not None, name
        a = _ann(t)  # claves tal como van por el cable (camelCase), igual en mcp 1.x y 2.x
        kind = P.classify(name)
        assert bool(a['readOnlyHint']) == (kind == "read_only"), name
        assert a['openWorldHint'] is False, name
        if kind != "read_only":
            # sin esto el cliente supone que es destructiva (valor por defecto de MCP)
            assert a['destructiveHint'] is (kind == "destructive"), name


def test_read_only_tools_never_change_cubase():
    """Las de solo lectura no pueden ser ninguna de las que escriben, reproducen o ponen en solo."""
    for n in ("set_track_volume", "set_object_parameter", "write_automation", "transport", "undo", "ab_prepare",
              "listen_to_channel", "analyze_vocal_consistency", "activity_map", "meter_window", "mix_snapshot",
              "execute_command", "select_track", "set_position"):
        assert n not in P.READ_ONLY, n
    for n in ("get_object_parameters", "find_host_objects", "get_chain", "project_state_check", "journal_history"):
        assert n in P.READ_ONLY, n


def test_destructive_ones_are_the_risky_ones():
    assert {"undo", "clear_automation", "write_automation", "remove_plugin", "track_operation",
            "execute_command", "project_action"} == set(P.DESTRUCTIVE)
