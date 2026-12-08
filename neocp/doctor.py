"""neocp doctor: ¿qué NeoCP está corriendo, quién lo lanza y está todo conectado?

    neocp doctor            (o: neocp-doctor)     informe en la consola
    herramienta MCP `doctor`                       el mismo informe desde la conversación, con el estado vivo de Cubase

Cada comprobación devuelve {id, status, detail, fix}: status = ok | warn | fail | info. Ninguna escribe nada ni
abre puertos MIDI (en la consola no se abre ninguno: el servidor que lanza Claude Desktop los tiene ocupados).

Lo que más tiempo hace perder y aquí se mira primero:
* qué `neocp` ejecuta Claude Desktop (puede haber varios archivos de configuración, p. ej. la versión de la Tienda
  de Windows guarda el suyo en %LOCALAPPDATA%\\Claude-Data\\...) y si es el mismo que el que estás editando;
* si hay más de un servidor NeoCP vivo (se quedan con los puertos MIDI y el nuevo no conecta);
* si el script de Cubase instalado es el que trae esta versión.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import __version__

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"


def _r(id: str, status: str, detail: str, fix: Optional[str] = None) -> Dict[str, Any]:
    out = {"id": id, "status": status, "detail": detail}
    if fix:
        out["fix"] = fix
    return out


def _safe(fn: Callable[[], List[Dict[str, Any]]], id: str) -> List[Dict[str, Any]]:
    """Una comprobación que falla por sorpresa no tumba el informe."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        return [_r(id, WARN, f"no se pudo comprobar ({type(e).__name__}: {e})")]


# ------------------------------------------------------------------ qué código está corriendo
def _repo_of(path: Path) -> Optional[Path]:
    for p in [path, *list(path.parents)[:4]]:
        if (p / ".git").exists():
            return p
    return None


def _branch_of(repo: Path) -> Optional[str]:
    try:
        head = (repo / ".git" / "HEAD").read_text(encoding="utf-8").strip()
        return head.split("/", 2)[-1] if head.startswith("ref:") else head[:10]
    except Exception:
        return None


def check_running(module_dir: Optional[Path] = None, argv0: Optional[str] = None) -> List[Dict[str, Any]]:
    d = (module_dir or Path(__file__).resolve().parent)
    repo = _repo_of(d) if "site-packages" not in d.parts else None
    exe = argv0 if argv0 is not None else sys.argv[0]
    try:
        import mcp  # noqa: F401
        from importlib.metadata import version as _v
        mcp_v = _v("mcp")
    except Exception:
        mcp_v = "desconocida"
    if repo is not None:
        br = _branch_of(repo)
        where = f"código fuente editable en {repo}" + (f", rama {br}" if br else "")
        extra = "Los cambios del código no se ven hasta reiniciar Claude Desktop (taskkill /f /im claude.exe)."
    else:
        where = f"instalado en {d}"
        extra = ""
    res = _r("running", INFO, f"NeoCP {__version__}, mcp {mcp_v}, Python {sys.version.split()[0]}: {where}. "
             f"Lanzado como: {exe}" + (f". {extra}" if extra else ""))
    return [res]


# ------------------------------------------------------------------ configuración de Claude Desktop
def claude_config_candidates(env: Optional[Dict[str, str]] = None, home: Optional[Path] = None) -> List[Path]:
    """Todos los claude_desktop_config.json que existen (la app puede usar uno distinto del estándar)."""
    env = dict(os.environ if env is None else env)
    home = home or Path.home()
    cands: List[str] = []
    if sys.platform == "darwin" or (sys.platform != "win32" and not env.get("APPDATA")):
        cands += [str(home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"),
                  str(home / ".config" / "Claude" / "claude_desktop_config.json")]
    appdata = env.get("APPDATA") or str(home / "AppData" / "Roaming")
    local = env.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
    if sys.platform == "win32" or env.get("APPDATA"):
        cands.append(str(Path(appdata) / "Claude" / "claude_desktop_config.json"))
        cands += glob.glob(str(Path(local) / "Claude-Data" / "*" / "claude_desktop_config.json"))
        cands += glob.glob(str(Path(local) / "Packages" / "Claude_*" / "LocalCache" / "Roaming" / "Claude" /
                               "claude_desktop_config.json"))
    seen, out = set(), []
    for c in cands:
        p = Path(c)
        key = str(p).lower()
        if key not in seen and p.exists():
            seen.add(key)
            out.append(p)
    return out


def neocp_entries(cfg: Path) -> List[Dict[str, Any]]:
    data = json.loads(cfg.read_text(encoding="utf-8") or "{}")
    out = []
    for name, e in (data.get("mcpServers") or {}).items():
        args = [str(a) for a in (e.get("args") or [])]
        blob = " ".join([name, str(e.get("command", "")), *args]).lower()
        if "neocp" in blob:
            cmd = str(e.get("command", ""))
            exists = bool(cmd) and (Path(cmd).exists() or shutil.which(cmd) is not None)
            out.append({"name": name, "command": cmd, "args": args, "exists": exists,
                        "env": sorted((e.get("env") or {}).keys())})
    return out


def _norm_exe(x: str) -> str:
    x = str(x).strip().strip('"').replace("\\", "/").lower()
    return x[:-4] if x.endswith(".exe") else x


def _same_exe(a: str, b: str) -> bool:
    """Misma ejecutable aunque uno lleve .exe y el otro no (sys.argv[0] en Windows) o difiera en mayúsculas."""
    if _norm_exe(a) == _norm_exe(b):
        return True
    try:
        return _norm_exe(str(Path(a).resolve())) == _norm_exe(str(Path(b).resolve()))
    except Exception:
        return False


def check_claude_config(candidates: Optional[List[Path]] = None, running_exe: Optional[str] = None) -> List[Dict[str, Any]]:
    cands = claude_config_candidates() if candidates is None else candidates
    out: List[Dict[str, Any]] = []
    if not cands:
        return [_r("claude_config", WARN, "no se encontró ningún claude_desktop_config.json",
                   "ejecuta neocp-install para configurar Claude Desktop")]
    launched: List[str] = []
    for cfg in cands:
        try:
            entries = neocp_entries(cfg)
        except Exception as e:
            out.append(_r("claude_config", WARN, f"{cfg}: no se pudo leer ({type(e).__name__}: {e})"))
            continue
        if not entries:
            out.append(_r("claude_config", INFO, f"{cfg}: no tiene ningún servidor neocp"))
            continue
        for e in entries:
            line = f"{cfg}: servidor '{e['name']}' lanza {e['command']} {' '.join(e['args'])}".rstrip()
            if not e["exists"]:
                out.append(_r("claude_config", FAIL, line + "  (ese comando NO existe)",
                              "vuelve a ejecutar neocp-install o corrige la ruta a mano"))
                continue
            launched.append(e["command"])
            same = running_exe is not None and _same_exe(e["command"], running_exe)
            out.append(_r("claude_config", OK if same or running_exe is None else INFO,
                          line + ("  (es el que está corriendo ahora)" if same else "")))
    if len({str(Path(c).resolve()).lower() for c in launched if Path(c).exists()}) > 1:
        out.append(_r("claude_config_duplicates", WARN,
                      "hay varias configuraciones que lanzan un neocp distinto: Claude Desktop usa solo una "
                      "(la de su propia carpeta de datos) y las demás confunden",
                      "deja una sola entrada neocp apuntando al mismo ejecutable"))
    return out


def check_path(running_exe: Optional[str] = None) -> List[Dict[str, Any]]:
    w = shutil.which("neocp")
    if w is None:
        return [_r("path", INFO, "`neocp` no está en el PATH de esta consola (Claude Desktop usa la ruta absoluta de su "
                   "configuración, así que no pasa nada)")]
    if running_exe and not _same_exe(w, running_exe):
        return [_r("path", WARN, f"el `neocp` del PATH ({w}) no es el que está corriendo ({running_exe})",
                   "hay dos instalaciones: desinstala la que no uses (uv tool uninstall neocp)")]
    return [_r("path", OK, f"`neocp` del PATH: {w}")]


# ------------------------------------------------------------------ procesos
def check_processes(procs: Optional[List[Dict[str, Any]]] = None, own_pid: Optional[int] = None) -> List[Dict[str, Any]]:
    """procs = [{pid, ppid, name, cmdline, started}] (inyectable para tests)."""
    if procs is None:
        import psutil
        procs = []
        for p in psutil.process_iter(["pid", "ppid", "name", "cmdline", "create_time"]):
            i = p.info
            procs.append({"pid": i["pid"], "ppid": i["ppid"], "name": i["name"] or "",
                          "cmdline": " ".join(i["cmdline"] or []), "started": i["create_time"]})
    own = os.getpid() if own_pid is None else own_pid
    out: List[Dict[str, Any]] = []
    names = [p["name"].lower() for p in procs]
    for label, key in (("Cubase", "cubase"), ("Nuendo", "nuendo"), ("Voicemeeter", "voicemeeter"), ("loopMIDI", "loopmidi")):
        n = sum(1 for x in names if key in x)
        if label in ("Cubase", "Nuendo") and not n:
            continue
        out.append(_r(f"proc_{key}", OK if n else WARN, f"{label}: {'en marcha' if n else 'no está en marcha'}",
                      None if n or label == "Voicemeeter" else f"abre {label}"))
    mine = [p for p in procs if "neocp" in (p["cmdline"] or "").lower() and "doctor" not in (p["cmdline"] or "").lower()]
    pids = {p["pid"] for p in mine}
    by_pid = {p["pid"]: p for p in procs}

    def root_of(p: Dict[str, Any]) -> int:
        seen = set()
        while p["ppid"] in pids and p["pid"] not in seen:
            seen.add(p["pid"])
            p = by_pid[p["ppid"]]
        return p["pid"]
    own_root = root_of(by_pid[own]) if own in by_pid and own in pids else None
    # los ancestros de este servidor (el lanzador neocp.exe que arranca Claude Desktop) son este mismo servidor
    mine_ids = set()
    cur, seen = by_pid.get(own), set()
    while cur is not None and cur["pid"] not in seen:
        seen.add(cur["pid"])
        mine_ids.add(cur["pid"])
        cur = by_pid.get(cur["ppid"])
    mine = [p for p in mine if p["pid"] not in mine_ids]
    pids = {p["pid"] for p in mine}
    own_root = None
    roots = sorted({root_of(p) for p in mine})
    # quién lanzó este servidor: el lanzador neocp.exe más alto de nuestra cadena y su padre (p. ej. claude.exe)
    chain = [by_pid[i] for i in mine_ids if "neocp" in (by_pid[i]["cmdline"] or "").lower()]
    own_launcher = min(chain, key=lambda p: p.get("started") or 0) if chain else None
    own_parent = own_launcher["ppid"] if own_launcher else None

    def _d(r: int) -> str:
        p = by_pid[r]
        t = f" desde {time.strftime('%H:%M', time.localtime(p['started']))}" if p.get("started") else ""
        par = by_pid.get(p.get("ppid"))
        pn = f", lanzado por {par['name']} (PID {par['pid']})" if par else ""
        return f"PID {r} ({p.get('name') or '?'}{t}{pn}): {(p.get('cmdline') or '')[:110]}"
    twins = [r for r in roots if own_parent is not None and by_pid[r]["ppid"] == own_parent]
    strangers = [r for r in roots if r not in twins]
    if strangers:
        out.append(_r("proc_neocp", WARN, f"hay otro servidor NeoCP vivo además de este: "
                      f"{'; '.join(_d(r) for r in strangers)}. Un servidor viejo se queda con los puertos MIDI y el "
                      "nuevo no conecta.",
                      "cierra Claude Desktop del todo (taskkill /f /im claude.exe) y, si sigue ahí, termina ese proceso"))
    if twins:
        par = by_pid.get(own_parent)
        out.append(_r("proc_neocp_twin", INFO, f"{par['name'] if par else 'el mismo programa'} (PID {own_parent}) ha "
                      f"lanzado {len(twins) + 1} copias de NeoCP a la vez: {'; '.join(_d(r) for r in twins)}. No es un "
                      "servidor viejo. Si Cubase responde bien (mira el estado de conexión y los timeouts), no hace falta "
                      "hacer nada; si hubiera timeouts, deja NeoCP en un solo archivo de configuración de Claude Desktop."))
    if not strangers and not twins:
        out.append(_r("proc_neocp", OK, "no hay otros servidores NeoCP vivos"))
    return out


# ------------------------------------------------------------------ script de Cubase, puertos y audio
def check_script() -> List[Dict[str, Any]]:
    from . import install as I
    out = []
    try:
        want = I.render_script()
    except Exception as e:
        return [_r("script", WARN, f"no se pudo leer el script que trae esta versión ({e})")]
    found = False
    for app in I.APPS:
        f = I.script_dir(app) / I.SCRIPT.name
        if not f.exists():
            continue
        found = True
        same = f.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n") == want.replace("\r\n", "\n")
        out.append(_r("script", OK if same else WARN,
                      f"script de {app}: {f}" + ("" if same else "  (distinto del que trae esta versión)"),
                      None if same else "ejecuta neocp-install y pulsa 'Reload Scripts' en la pestaña MIDI Remote de Cubase"))
    if not found:
        out.append(_r("script", FAIL, "el script de Cubase no está instalado", "ejecuta neocp-install"))
    return out


def check_ports(live: bool = False) -> List[Dict[str, Any]]:
    from . import install as I
    if live:
        return []  # el servidor vivo ya los tiene abiertos: se ve en el estado de Cubase
    import mido
    names = [n.lower() for n in mido.get_output_names() + mido.get_input_names()]
    out = []
    for p in I.PORTS:
        present = any(p.lower() in n for n in names)
        out.append(_r("port", OK if present else (FAIL if sys.platform == "win32" else INFO),
                      f"puerto MIDI '{p}': {'presente' if present else 'no está'}",
                      None if present else ("créalo en loopMIDI" if sys.platform == "win32" else None)))
    return out


def check_audio() -> List[Dict[str, Any]]:
    from . import capture
    devs = capture.list_input_devices()
    loop = [d["name"] for d in devs if d.get("looks_like_loopback")]
    want = os.environ.get("NEOCP_LISTEN_DEVICE")
    out = []
    try:
        _, name = capture.resolve_device()
        out.append(_r("audio", OK, f"entrada para escuchar: {name}" + (f" (NEOCP_LISTEN_DEVICE={want})" if want else "")))
    except Exception as e:
        out.append(_r("audio", FAIL, f"la entrada de escucha configurada no existe: {e}",
                      "corrige NEOCP_LISTEN_DEVICE o ejecuta neocp-install --listen-device '<nombre>'"))
    if not loop:
        out.append(_r("audio_loopback", WARN, "no hay ninguna entrada tipo loopback (Voicemeeter, VB-Cable, BlackHole)",
                      "sin ella no se puede escuchar la salida de Cubase: docs/CONFIGURAR_CUBASE.md apartado 6"))
    return out


def check_profiles() -> List[Dict[str, Any]]:
    from . import scales as SC
    st = SC.load_profiles(reload=True)
    out = []
    if st["errors"]:
        e = st["errors"][0]
        out.append(_r("profiles", WARN, f"{len(st['errors'])} perfil(es) de plugin con errores: {e['file']}: {e['error']}",
                      "corrige o borra ese archivo .json y usa la herramienta plugin_profiles con reload=True"))
    mine = [p for p in st["profiles"] if p["origin"] == "user"]
    out.append(_r("profiles_loaded", OK if not st["errors"] else INFO,
                  f"{len(st['profiles'])} perfiles de plugin cargados ({len(mine)} tuyos, carpeta: {st['dir']})"))
    return out


def check_export_dir() -> List[Dict[str, Any]]:
    d = Path(os.environ.get("NEOCP_EXPORT_DIR", Path.home() / "Documents" / "NeoCP"))
    try:
        d.mkdir(parents=True, exist_ok=True)
        t = d / ".doctor_write_test"
        t.write_text("ok", encoding="utf-8")
        t.unlink()
        return [_r("export_dir", OK, f"carpeta de resultados escribible: {d}")]
    except Exception as e:
        return [_r("export_dir", FAIL, f"no se puede escribir en {d} ({e})", "define NEOCP_EXPORT_DIR con otra carpeta")]


def check_storage() -> List[Dict[str, Any]]:
    """Fotos de la mezcla y diario de cambios: carpeta escribible y cuánto ocupan."""
    base = Path(os.environ.get("NEOCP_EXPORT_DIR", Path.home() / "Documents" / "NeoCP"))
    out: List[Dict[str, Any]] = []
    snaps = base / "snapshots"
    try:
        files = list(snaps.glob("*.json")) if snaps.is_dir() else []
        mb = sum(f.stat().st_size for f in files) / 1e6
        if mb > 200:
            out.append(_r("snapshots", WARN, f"{len(files)} fotos de la mezcla ocupan {mb:.0f} MB en {snaps}",
                          "borra las que ya no uses (list_mix_snapshots las enumera)"))
        else:
            out.append(_r("snapshots", OK, f"{len(files)} fotos de la mezcla guardadas ({mb:.1f} MB)"))
    except OSError as e:
        out.append(_r("snapshots", WARN, f"no se puede leer {snaps} ({e})"))
    return out


# ------------------------------------------------------------------ estado vivo (solo dentro del servidor)
def check_live(info: Optional[Dict[str, Any]], health: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not info:
        return [_r("cubase", FAIL, "este servidor no está conectado a Cubase",
                   "abre un proyecto en Cubase, comprueba el controlador 'NeoCP - Bridge' en MIDI Remote Manager y "
                   "pulsa Reload Scripts; luego usa reconnect")]
    out = []
    feat = info.get("features") or {}
    sv = info.get("script_version")
    out.append(_r("cubase", OK, f"conectado a {feat.get('app', 'Cubase')} {feat.get('app_version', '?')}, "
                  f"script {sv}, {info.get('slots')} controles"))
    if sv and str(sv) != __version__:
        out.append(_r("script_version", WARN, f"el script cargado en Cubase es {sv} y el servidor es {__version__}",
                      "ejecuta neocp-install, pulsa Reload Scripts en Cubase y usa reconnect"))
    if health:
        bad = health.get("breaker_open") or (health.get("consecutive_timeouts") or 0) > 0
        out.append(_r("health", WARN if bad else OK,
                      f"tiempos de espera acumulados: {health.get('total_timeouts', 0)}, reintentos automáticos: "
                      f"{health.get('automatic_retries', 0)}" + (", cortacircuitos ABIERTO" if health.get('breaker_open') else ""),
                      "Cubase puede estar ocupado o con un cuadro de diálogo abierto: mira su pantalla" if bad else None))
    return out


# ------------------------------------------------------------------ todo junto
def run(info: Optional[Dict[str, Any]] = None, health: Optional[Dict[str, Any]] = None, live: bool = False,
        running_exe: Optional[str] = None) -> Dict[str, Any]:
    exe = running_exe if running_exe is not None else sys.argv[0]
    res: List[Dict[str, Any]] = []
    res += _safe(lambda: check_running(argv0=exe), "running")
    res += _safe(lambda: check_claude_config(running_exe=exe), "claude_config")
    res += _safe(lambda: check_path(exe), "path")
    res += _safe(check_processes, "processes")
    res += _safe(check_script, "script")
    res += _safe(lambda: check_ports(live), "ports")
    res += _safe(check_audio, "audio")
    res += _safe(check_export_dir, "export_dir")
    res += _safe(check_profiles, "profiles")
    res += _safe(check_storage, "storage")
    if live:
        res += _safe(lambda: check_live(info, health), "cubase")
    counts = {s: sum(1 for r in res if r["status"] == s) for s in (FAIL, WARN, OK, INFO)}
    verdict = ("hay problemas que arreglar" if counts[FAIL] else "hay avisos que mirar" if counts[WARN]
               else "todo en orden")
    return {"summary": verdict, "counts": counts, "results": res}


def format_report(rep: Dict[str, Any]) -> str:
    mark = {OK: "✓", WARN: "!", FAIL: "✗", INFO: "·"}
    lines = [f"neocp doctor — {rep['summary']}  ({rep['counts'][FAIL]} fallos, {rep['counts'][WARN]} avisos)\n"]
    for r in rep["results"]:
        lines.append(f" {mark[r['status']]} {r['detail']}")
        if r.get("fix"):
            lines.append(f"     arreglo: {r['fix']}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    rep = run()
    try:
        print(format_report(rep))
    except UnicodeEncodeError:  # consola de Windows sin UTF-8
        print(format_report(rep).encode("ascii", "replace").decode("ascii"))
    return 1 if rep["counts"][FAIL] else 0
