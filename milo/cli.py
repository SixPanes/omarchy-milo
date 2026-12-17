"""Milo CLI & process supervisor (`milo up|down|status|doctor|toggle|models|model|wake|hud|--skill`)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from milo.models import DEFAULT_MODEL_ID, load_model_registry
from milo.paths import read_bearer_token
from milo.setup import (
    collect_doctor_report,
    download_model,
    format_doctor_report,
    setup_cu_guided,
    setup_tts_interactive,
    uninstall_milo,
)
from milo.skill import SKILL_MD

BASE_URL = os.environ.get("MILO_URL", "http://127.0.0.1:41110")
STATE_DIR = Path(os.environ.get("MILO_STATE_DIR", str(Path.home() / ".local" / "state" / "milo")))
PIDS_FILE = STATE_DIR / "pids.json"
PACKAGE_DIR = Path(__file__).resolve().parent
UI_DIR = PACKAGE_DIR / "ui"


def _http(method: str, path: str, payload: dict[str, Any] | None = None, timeout: float = 10.0) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers: dict[str, str] = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token := read_bearer_token():
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{BASE_URL}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _load_pids() -> dict[str, int]:
    if not PIDS_FILE.is_file():
        return {}
    try:
        raw = json.loads(PIDS_FILE.read_text(encoding="utf-8"))
        return {k: int(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _save_pids(pids: dict[str, int]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    PIDS_FILE.write_text(json.dumps(pids, indent=2) + "\n", encoding="utf-8")


def _stop_pid(pid: int) -> None:
    if not _pid_alive(pid):
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return
    for _ in range(25):
        if not _pid_alive(pid):
            return
        time.sleep(0.1)
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def cmd_down() -> int:
    pids = _load_pids()
    for name in ("pill", "hud", "daemon"):
        pid = pids.get(name)
        if pid:
            _stop_pid(pid)
    if PIDS_FILE.exists():
        PIDS_FILE.unlink()
    print("Milo stopped.")
    return 0


def cmd_up(auto_download: bool = False) -> int:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    reg = load_model_registry()
    default_spec = reg.get(DEFAULT_MODEL_ID)
    if default_spec and not default_spec.is_available():
        if auto_download:
            ok, msg = download_model(DEFAULT_MODEL_ID)
            if not ok:
                print(msg, file=sys.stderr)
                return 1
        elif sys.stdin.isatty():
            ans = input(f"Default model '{DEFAULT_MODEL_ID}' is not cached. Download now (~0.6 GB)? [y/N]: ").strip().lower()
            if ans in ("y", "yes"):
                ok, msg = download_model(DEFAULT_MODEL_ID)
                if not ok:
                    print(msg, file=sys.stderr)
                    return 1
        else:
            print(
                f"Warning: default model '{DEFAULT_MODEL_ID}' not cached; run `milo setup model` or `milo up --auto-download`.",
                file=sys.stderr,
            )

    existing = _load_pids()
    if existing and any(_pid_alive(p) for p in existing.values()):
        cmd_down()

    daemon_log = open(STATE_DIR / "daemon.log", "wb")
    pill_log = open(STATE_DIR / "pill.log", "wb")
    hud_log = open(STATE_DIR / "hud.log", "wb")

    try:
        daemon_proc = subprocess.Popen(
            [sys.executable, "-m", "milo.daemon"],
            stdout=daemon_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        pids: dict[str, int] = {"daemon": daemon_proc.pid}

        qs_bin = shutil.which("qs") or shutil.which("quickshell")
        if qs_bin:
            pill_proc = subprocess.Popen(
                [qs_bin, "-p", str(UI_DIR / "MiloPill.qml")],
                stdout=pill_log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            hud_proc = subprocess.Popen(
                [qs_bin, "-p", str(UI_DIR / "MiloHud.qml")],
                stdout=hud_log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            pids["pill"] = pill_proc.pid
            pids["hud"] = hud_proc.pid
        else:
            print("Warning: qs/quickshell not found; starting daemon headless.", file=sys.stderr)

        _save_pids(pids)
    finally:
        daemon_log.close()
        pill_log.close()
        hud_log.close()

    # Wait for daemon HTTP + managed llama-server readiness
    for _ in range(120):
        if not _pid_alive(pids["daemon"]):
            print(f"Milo daemon exited early; check {STATE_DIR / 'daemon.log'}", file=sys.stderr)
            return 1
        try:
            st = _http("GET", "/status", timeout=2.0)
            print(
                f"Milo is up (model={st['current_model']} llm_ok={st['llm_ok']} "
                f"tts_ok={st['tts_ok']} aec_active={st['aec_active']})."
            )
            print('Press ALT+SPACE or say "Milo help" anytime for the on-screen command guide.')
            return 0
        except Exception:
            time.sleep(0.25)

    print(f"Timed out waiting for Milo daemon; check {STATE_DIR / 'daemon.log'}", file=sys.stderr)
    return 1


def cmd_doctor(as_json: bool = False) -> int:
    rep = collect_doctor_report(BASE_URL)
    if as_json:
        print(json.dumps(rep, indent=2))
    else:
        print(format_doctor_report(rep))
    return 0 if rep["ok"] else 1


def cmd_uninstall() -> int:
    actions = uninstall_milo(stop_fn=cmd_down)
    for item in actions:
        print(f"[ok] {item}")
    print(
        "\nIf you added a global Hyprland shortcut (e.g. `bind = ALT, SPACE, exec, milo toggle`) "
        "in ~/.config/hypr/bindings.conf, remove that line and run `hyprctl reload`."
    )
    return 0


def cmd_setup(args: list[str]) -> int:
    sub = args[0] if args else "model"
    if sub == "model":
        target = args[1] if len(args) > 1 else DEFAULT_MODEL_ID
        ok, msg = download_model(target)
        print(msg, file=(sys.stdout if ok else sys.stderr))
        if ok:
            print('Press ALT+SPACE or say "Milo help" anytime for the on-screen command guide.')
        return 0 if ok else 1
    if sub == "tts":
        return setup_tts_interactive(BASE_URL)
    if sub == "cu":
        return setup_cu_guided()
    print("Usage: milo setup [model [id] | tts | cu]", file=sys.stderr)
    return 2


def _parse_bool_arg(val: str, current: bool) -> bool:
    low = val.lower()
    if low in ("on", "true", "1", "yes"):
        return True
    if low in ("off", "false", "0", "no"):
        return False
    return not current


def _handle_hud(args: list[str]) -> int:
    if not args:
        print("Usage: milo hud [card|html|link|highlight|list|dismiss|clear|interactive]", file=sys.stderr)
        return 2
    sub = args[0]
    rest = args[1:]

    if sub == "list":
        res = _http("GET", "/hud/cards")
    elif sub == "clear":
        res = _http("POST", "/hud/clear", {})
    elif sub == "dismiss":
        if not rest:
            print("Usage: milo hud dismiss <id>", file=sys.stderr)
            return 2
        res = _http("POST", "/hud/dismiss", {"id": rest[0]})
    elif sub == "interactive":
        st = _http("GET", "/status")
        val = _parse_bool_arg(rest[0] if rest else "toggle", bool(st.get("hud_interactive", False)))
        res = _http("POST", "/prefs", {"hud_interactive": val})
    elif sub == "card":
        p = argparse.ArgumentParser(prog="milo hud card")
        p.add_argument("--title", required=True)
        p.add_argument("--body", default="")
        p.add_argument("--id", dest="card_id", default=None)
        p.add_argument("--x", type=int, default=None)
        p.add_argument("--y", type=int, default=None)
        p.add_argument("--ttl", type=float, default=None)
        ns = p.parse_args(rest)
        res = _http("POST", "/hud/card", {
            "kind": "card",
            "title": ns.title,
            "body": ns.body,
            "id": ns.card_id,
            "x": ns.x,
            "y": ns.y,
            "ttl": ns.ttl,
        })
    elif sub == "html":
        p = argparse.ArgumentParser(prog="milo hud html")
        p.add_argument("--title", required=True)
        p.add_argument("--html", required=True)
        p.add_argument("--id", dest="card_id", default=None)
        p.add_argument("--x", type=int, default=None)
        p.add_argument("--y", type=int, default=None)
        p.add_argument("--ttl", type=float, default=None)
        ns = p.parse_args(rest)
        res = _http("POST", "/hud/card", {
            "kind": "html",
            "title": ns.title,
            "html": ns.html,
            "id": ns.card_id,
            "x": ns.x,
            "y": ns.y,
            "ttl": ns.ttl,
        })
    elif sub == "link":
        p = argparse.ArgumentParser(prog="milo hud link")
        p.add_argument("--title", required=True)
        p.add_argument("--url", required=True)
        p.add_argument("--desc", default="")
        p.add_argument("--id", dest="card_id", default=None)
        p.add_argument("--x", type=int, default=None)
        p.add_argument("--y", type=int, default=None)
        p.add_argument("--ttl", type=float, default=None)
        ns = p.parse_args(rest)
        res = _http("POST", "/hud/card", {
            "kind": "link",
            "title": ns.title,
            "url": ns.url,
            "desc": ns.desc,
            "id": ns.card_id,
            "x": ns.x,
            "y": ns.y,
            "ttl": ns.ttl,
        })
    elif sub == "highlight":
        p = argparse.ArgumentParser(prog="milo hud highlight")
        p.add_argument("--x", type=int, required=True)
        p.add_argument("--y", type=int, required=True)
        p.add_argument("--w", type=int, required=True)
        p.add_argument("--h", type=int, required=True)
        p.add_argument("--label", default="")
        ns = p.parse_args(rest)
        res = _http("POST", "/hud/highlight", {
            "x": ns.x, "y": ns.y, "w": ns.w, "h": ns.h, "label": ns.label
        })
    else:
        print(f"Unknown hud subcommand: {sub}", file=sys.stderr)
        return 2

    print(json.dumps(res, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(
            "Usage: milo [--skill | up [--auto-download] | down | uninstall | status | doctor [--json] | "
            "setup model|tts|cu | toggle | help | ask TEXT | interrupt | abort [--hide] | confirm yes|no | "
            "models | model <id> | wake on|off | audio on|off|toggle | volume <0.2-1.5> | "
            "tts test [TEXT] | cu on|off|toggle | hud ...]"
        )
        return 0

    if args[0] == "--skill":
        sys.stdout.write(SKILL_MD)
        return 0

    cmd = args[0]
    if cmd == "up":
        return cmd_up(auto_download="--auto-download" in args[1:])
    if cmd == "down":
        return cmd_down()
    if cmd == "uninstall":
        return cmd_uninstall()
    if cmd == "doctor":
        return cmd_doctor(as_json="--json" in args[1:])
    if cmd == "setup":
        return cmd_setup(args[1:])

    try:
        if cmd == "status":
            res = _http("GET", "/status")
        elif cmd == "toggle":
            res = _http("POST", "/toggle", {})
        elif cmd == "help":
            res = _http("POST", "/help", {})
        elif cmd == "restart":
            res = _http("POST", "/restart", {}, timeout=60.0)
        elif cmd == "listen":
            res = _http("POST", "/listen", {})
        elif cmd == "commit":
            res = _http("POST", "/commit", {})
        elif cmd == "interrupt":
            res = _http("POST", "/interrupt", {})
        elif cmd == "abort":
            res = _http("POST", "/abort", {"hide": "--hide" in args, "keep_open": "--keep-open" in args})
        elif cmd == "ask":
            text = " ".join(args[1:]).strip()
            if not text:
                print("Usage: milo ask <message>", file=sys.stderr)
                return 2
            res = _http("POST", "/ask", {"text": text})
        elif cmd == "confirm":
            ans = (args[1] if len(args) > 1 else "").lower()
            res = _http("POST", "/confirm", {"approved": ans in ("yes", "y", "true", "1", "ok")})
        elif cmd == "models":
            st = _http("GET", "/status")
            res = {"current_model": st["current_model"], "models": st["models"]}
        elif cmd == "model":
            if len(args) < 2:
                print("Usage: milo model <id>", file=sys.stderr)
                return 2
            res = _http("POST", "/model", {"model_id": args[1]}, timeout=60.0)
        elif cmd == "wake":
            st = _http("GET", "/status")
            val = _parse_bool_arg(args[1] if len(args) > 1 else "toggle", bool(st.get("wake_enabled", False)))
            res = _http("POST", "/prefs", {"wake_enabled": val})
        elif cmd == "audio":
            st = _http("GET", "/status")
            val = _parse_bool_arg(args[1] if len(args) > 1 else "toggle", bool(st.get("audio_enabled", True)))
            res = _http("POST", "/prefs", {"audio_enabled": val})
        elif cmd == "volume":
            if len(args) < 2:
                st = _http("GET", "/status")
                res = {"tts_volume": st.get("tts_volume", 1.0)}
            else:
                res = _http("POST", "/prefs", {"tts_volume": float(args[1])})
        elif cmd == "tts":
            sub = args[1] if len(args) > 1 else "test"
            if sub == "test":
                txt = " ".join(args[2:]).strip() or "Hi, I am Milo!"
                res = _http("POST", "/tts/test", {"text": txt}, timeout=20.0)
            else:
                st = _http("GET", "/status")
                res = st.get("tts_config", {})
        elif cmd in ("cu", "computer-use"):
            st = _http("GET", "/status")
            val = _parse_bool_arg(args[1] if len(args) > 1 else "toggle", bool(st.get("computer_use", False)))
            res = _http("POST", "/prefs", {"computer_use": val})
        elif cmd == "hud":
            return _handle_hud(args[1:])
        else:
            print(f"Unknown command: {cmd} (try `milo --help`)", file=sys.stderr)
            return 2
    except urllib.error.URLError as exc:
        print(f"Milo daemon unreachable at {BASE_URL}: {exc}", file=sys.stderr)
        return 1
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"Milo API error ({exc.code}): {body}", file=sys.stderr)
        return 1

    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
