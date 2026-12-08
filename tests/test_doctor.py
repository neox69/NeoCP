"""neocp doctor: configuración de Claude Desktop, procesos, script de Cubase y estado vivo."""
import json
import sys

from neocp import doctor as D
from neocp import server as S


def _cfg(path, servers):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return path


def test_finds_the_config_in_the_claude_data_folder(tmp_path):
    std = _cfg(tmp_path / "Roaming" / "Claude" / "claude_desktop_config.json", {})
    store = _cfg(tmp_path / "Local" / "Claude-Data" / "claude_abc123" / "claude_desktop_config.json", {})
    env = {"APPDATA": str(tmp_path / "Roaming"), "LOCALAPPDATA": str(tmp_path / "Local")}
    found = D.claude_config_candidates(env=env, home=tmp_path)
    assert std in found and store in found


def test_neocp_entries_only_returns_neocp_servers(tmp_path):
    exe = tmp_path / "neocp.exe"
    exe.write_text("x")
    cfg = _cfg(tmp_path / "c.json", {"neocp": {"command": str(exe), "args": [], "env": {"NEOCP_LISTEN_DEVICE": "B2"}},
                                     "other": {"command": "node", "args": ["x.js"]}})
    es = D.neocp_entries(cfg)
    assert [e["name"] for e in es] == ["neocp"] and es[0]["exists"] is True and es[0]["env"] == ["NEOCP_LISTEN_DEVICE"]


def test_config_with_a_command_that_does_not_exist_is_a_failure(tmp_path):
    cfg = _cfg(tmp_path / "c.json", {"neocp": {"command": str(tmp_path / "gone" / "neocp.exe")}})
    res = D.check_claude_config([cfg], running_exe="whatever")
    assert any(r["status"] == D.FAIL and "NO existe" in r["detail"] for r in res)


def test_two_configs_launching_different_neocp_warn(tmp_path):
    a, b = tmp_path / "a" / "neocp.exe", tmp_path / "b" / "neocp.exe"
    for p in (a, b):
        p.parent.mkdir()
        p.write_text("x")
    c1 = _cfg(tmp_path / "1.json", {"neocp": {"command": str(a)}})
    c2 = _cfg(tmp_path / "2.json", {"neocp": {"command": str(b)}})
    res = D.check_claude_config([c1, c2], running_exe=str(a))
    assert any(r["id"] == "claude_config_duplicates" for r in res)
    only = D.check_claude_config([c1], running_exe=str(a))
    assert not any(r["id"] == "claude_config_duplicates" for r in only)
    assert any(r["status"] == D.OK and "está corriendo" in r["detail"] for r in only)


def _p(pid, ppid, cmd, name="python.exe", started=1.0):
    return {"pid": pid, "ppid": ppid, "name": name, "cmdline": cmd, "started": started}


def test_another_neocp_server_alive_is_reported():
    procs = [_p(10, 1, r"C:\x\neocp.exe", "neocp.exe"), _p(11, 10, r"python -m neocp.server"),
             _p(20, 2, r"C:\x\neocp.exe", "neocp.exe"), _p(21, 20, r"python -m neocp.server")]
    res = D.check_processes(procs, own_pid=11)
    msg = next(r for r in res if r["id"] == "proc_neocp")
    assert msg["status"] == D.WARN and "PID 20" in msg["detail"] and "PID 10" not in msg["detail"]


def test_launcher_plus_child_of_this_server_is_not_a_duplicate():
    procs = [_p(10, 1, r"C:\x\neocp.exe", "neocp.exe"), _p(11, 10, r"python -m neocp.server")]
    msg = next(r for r in D.check_processes(procs, own_pid=11) if r["id"] == "proc_neocp")
    assert msg["status"] == D.OK


def test_the_doctor_process_itself_is_not_a_neocp_server():
    procs = [_p(30, 1, r"neocp doctor", "neocp.exe")]
    msg = next(r for r in D.check_processes(procs, own_pid=30) if r["id"] == "proc_neocp")
    assert msg["status"] == D.OK


def test_live_state_reports_script_version_mismatch_and_a_busy_cubase():
    info = {"script_version": "1.3.0", "slots": 10, "features": {"app": "Cubase", "app_version": "16.0.5"}}
    health = {"total_timeouts": 3, "automatic_retries": 1, "breaker_open": True, "consecutive_timeouts": 4}
    res = D.check_live(info, health)
    assert any(r["id"] == "script_version" and r["status"] == D.WARN for r in res)
    assert any(r["id"] == "health" and r["status"] == D.WARN for r in res)
    assert D.check_live(None, None)[0]["status"] == D.FAIL


def test_report_and_exit_code(capsys, monkeypatch):
    monkeypatch.setattr(D, "run", lambda **k: {"summary": "hay problemas que arreglar",
                                              "counts": {"fail": 1, "warn": 0, "ok": 1, "info": 0},
                                              "results": [{"id": "a", "status": "fail", "detail": "roto", "fix": "arregla"},
                                                          {"id": "b", "status": "ok", "detail": "bien"}]})
    assert D.main([]) == 1
    out = capsys.readouterr().out
    assert "roto" in out and "arreglo: arregla" in out and "bien" in out


def test_one_check_that_crashes_does_not_break_the_report(monkeypatch):
    def boom():
        raise RuntimeError("x")
    monkeypatch.setattr(D, "check_audio", boom)
    rep = D.run(running_exe="x")
    assert any(r["status"] == D.WARN and "no se pudo comprobar" in r["detail"] for r in rep["results"])
    assert rep["results"]


def test_the_mcp_tool_works_without_cubase():
    S.set_bridge(None)
    r = json.loads(S.doctor())
    assert r["summary"] and any(x["id"] == "cubase" and x["status"] == "fail" for x in r["results"])


def test_neocp_doctor_runs_the_report_instead_of_the_server(monkeypatch):
    called = {}
    monkeypatch.setattr(sys, "argv", ["neocp", "doctor"])
    import neocp.doctor as dm
    monkeypatch.setattr(dm, "main", lambda argv: called.setdefault("rc", 0))
    monkeypatch.setattr(S.mcp, "run", lambda *a, **k: called.setdefault("served", True))
    try:
        S.main()
    except SystemExit as e:
        assert e.code == 0
    assert "served" not in called and called.get("rc") == 0


def test_exe_with_and_without_dot_exe_is_the_same():
    assert D._same_exe(r"C:\Users\x\.local\bin\neocp.EXE", r"C:\Users\x\.local\bin\neocp")
    assert D._same_exe(r"C:\A\neocp.exe", r"c:\a\NEOCP.exe")
    assert not D._same_exe(r"C:\A\neocp.exe", r"C:\B\neocp.exe")


def test_other_server_warning_says_what_that_process_is():
    procs = [_p(10, 1, r"C:\x\neocp.exe", "neocp.exe", started=1000.0), _p(11, 10, r"python -m neocp.server"),
             _p(20, 5, r"C:\y\python.exe C:\y\neocp.exe", "python.exe", started=2000.0), _p(5, 1, "claude", "claude.exe")]
    msg = next(r for r in D.check_processes(procs, own_pid=11) if r["id"] == "proc_neocp")
    assert "PID 20" in msg["detail"] and "python.exe" in msg["detail"] and "claude.exe" in msg["detail"]


def test_doctor_tool_connects_the_bridge_when_not_yet_used(monkeypatch):
    class B:
        connected = True
        info = {"script_version": S.__version__, "slots": 3, "features": {"app": "Cubase", "app_version": "16"}}
        def health(self, probe=False):
            return {"total_timeouts": 0, "breaker_open": False}
    S.set_bridge(None)
    monkeypatch.setattr(S, "bridge", lambda connect=True: B())
    r = json.loads(S.doctor())
    assert any(x["id"] == "cubase" and x["status"] == "ok" for x in r["results"])


def test_launcher_above_this_server_is_not_another_server_even_if_the_child_command_has_no_neocp():
    procs = [_p(5, 1, "claude", "claude.exe"), _p(10, 5, r"C:\x\neocp.exe", "neocp.exe"),
             _p(11, 10, r"C:\x\python.exe -c main()", "python.exe")]
    msg = next(r for r in D.check_processes(procs, own_pid=11) if r["id"] == "proc_neocp")
    assert msg["status"] == D.OK


def test_two_copies_started_by_the_same_parent_are_reported_as_info_not_as_an_old_server():
    # el caso real de Claude Desktop: dos cadenas lanzador -> python lanzadas por el mismo claude.exe
    procs = [_p(5, 1, "claude", "claude.exe"),
             _p(18, 5, r"C:\x\neocp.exe", "neocp.exe", started=1000.0), _p(27, 18, r"C:\x\python.exe C:\x\neocp.exe", started=1000.0),
             _p(28, 27, r"C:\py\python.exe C:\x\neocp.exe", started=1000.0),
             _p(17, 5, r"C:\x\neocp.exe", "neocp.exe", started=1004.0), _p(44, 17, r"C:\x\python.exe C:\x\neocp.exe", started=1004.0),
             _p(45, 44, r"C:\py\python.exe C:\x\neocp.exe", started=1004.0)]
    res = D.check_processes(procs, own_pid=45)
    twin = next(r for r in res if r["id"] == "proc_neocp_twin")
    assert twin["status"] == D.INFO and "PID 18" in twin["detail"] and "2 copias" in twin["detail"]
    assert not any(r["id"] == "proc_neocp" for r in res)


def test_a_server_from_another_parent_is_still_a_warning():
    procs = [_p(5, 1, "claude", "claude.exe"), _p(6, 1, "explorer", "explorer.exe"),
             _p(17, 5, r"C:\x\neocp.exe", "neocp.exe"), _p(45, 17, r"C:\py\python.exe C:\x\neocp.exe"),
             _p(60, 6, r"C:\x\neocp.exe", "neocp.exe")]
    res = D.check_processes(procs, own_pid=45)
    assert next(r for r in res if r["id"] == "proc_neocp")["status"] == D.WARN


def test_storage_check_counts_snapshots(tmp_path, monkeypatch):
    monkeypatch.setenv("NEOCP_EXPORT_DIR", str(tmp_path))
    (tmp_path / "snapshots").mkdir()
    (tmp_path / "snapshots" / "a.json").write_text("{}", encoding="utf-8")
    r = D.check_storage()
    assert r[0]["status"] == D.OK and "1 fotos" in r[0]["detail"]
