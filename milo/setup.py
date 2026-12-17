"""Staged onboarding (`milo setup model|tts|cu`), capabilities probing, and `milo doctor`."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

from milo.aec import _cleanup_stale_aec_sync
from milo.models import DEFAULT_MODEL_ID, find_llama_server, load_model_registry
from milo.paths import (
    atomic_write_private,
    get_events_sock_path,
    read_bearer_token,
    resolve_whisper_model_path,
)
from milo.tts import (
    DEFAULT_TTS_BACKEND,
    DEFAULT_TTS_MODEL,
    DEFAULT_TTS_URL,
    DEFAULT_TTS_VOICE,
    check_tts_health,
    normalize_tts_backend,
    probe_tts_binaries,
)

STATE_DIR = Path(os.environ.get("MILO_STATE_DIR", str(Path.home() / ".local" / "state" / "milo")))
PREFS_PATH = STATE_DIR / "prefs.json"


def read_system_ram_gb() -> float | None:
    """Read total physical RAM in GiB from /proc/meminfo."""
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                kb = int(line.split()[1])
                return round(kb / (1024.0 * 1024.0), 2)
    except Exception:
        pass
    return None


def probe_gpu_backend(llama_bin: str | None) -> tuple[str, str]:
    """Detect whether llama-server sees a Vulkan/GPU device vs CPU fallback."""
    if llama_bin:
        with contextlib.suppress(Exception):
            out = subprocess.check_output(
                [llama_bin, "--list-devices"],
                text=True,
                stderr=subprocess.STDOUT,
                timeout=3.0,
            )
            devs = [
                ln.strip()
                for ln in out.splitlines()
                if ln.strip() and not ln.lower().startswith("available devices")
            ]
            if devs:
                return "vulkan", "; ".join(devs[:2])
    if shutil.which("vulkaninfo"):
        with contextlib.suppress(Exception):
            out = subprocess.check_output(
                ["vulkaninfo", "--summary"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2.5,
            )
            for ln in out.splitlines():
                if "deviceName" in ln:
                    return "vulkan", ln.split("=", 1)[-1].strip()
    return "cpu", "CPU fallback (no Vulkan GPU detected)"


def probe_atspi_ready() -> bool:
    """Return True if AT-SPI accessibility bus is registered on the session D-Bus."""
    if not shutil.which("gdbus"):
        return False
    with contextlib.suppress(Exception):
        out = subprocess.check_output(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.freedesktop.DBus",
                "--object-path",
                "/org/freedesktop/DBus",
                "--method",
                "org.freedesktop.DBus.ListNames",
            ],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=1.5,
        )
        return "org.a11y.Bus" in out
    return False


def download_model(model_id: str = DEFAULT_MODEL_ID) -> tuple[bool, str]:
    """Download a registered GGUF model (+ mmproj) cleanly via huggingface_hub into HF cache."""
    reg = load_model_registry()
    spec = reg.get(model_id)
    if spec is None:
        return False, f"Unknown model_id: {model_id}"
    if spec.is_available():
        return True, f"{spec.label} ({spec.id}) is already cached."

    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        return False, "huggingface_hub is not installed; run `uv sync` or `pip install huggingface-hub`."

    try:
        print(f"[milo.setup] Downloading {spec.hf_repo}/{spec.model_file} ...")
        hf_hub_download(repo_id=spec.hf_repo, filename=spec.model_file)
        if spec.mmproj_file:
            print(f"[milo.setup] Downloading {spec.hf_repo}/{spec.mmproj_file} ...")
            hf_hub_download(repo_id=spec.hf_repo, filename=spec.mmproj_file)
        ok = spec.is_available()
        return ok, f"{spec.label} ready." if ok else f"Download finished but files could not be verified for {spec.id}."
    except Exception as exc:
        return False, f"Failed to download {spec.id}: {exc}"


def _load_prefs_file(prefs_path: Path | None = None) -> dict[str, Any]:
    path = prefs_path or PREFS_PATH
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_prefs_file(updates: dict[str, Any], prefs_path: Path | None = None) -> None:
    path = prefs_path or PREFS_PATH
    data = _load_prefs_file(path)
    data.update(updates)
    atomic_write_private(path, json.dumps(data, indent=2) + "\n")


def collect_capabilities(
    *,
    llm_ok: bool,
    tts_ok: bool,
    hypruse_path: str | None = None,
    whisper_model_path: str | None = None,
    tts_binaries: dict[str, Any] | None = None,
) -> dict[str, bool]:
    """Compute exact capabilities probe dictionary for GET /status and doctor."""
    hypruse_found = bool(shutil.which("hypruse") if hypruse_path is None else hypruse_path)
    wpath = Path(resolve_whisper_model_path() if whisper_model_path is None else whisper_model_path)
    whisper_ready = wpath.is_file()
    tts_bins = tts_binaries if tts_binaries is not None else probe_tts_binaries()
    return {
        "llm_ready": bool(llm_ok),
        "tts_ready": bool(tts_ok),
        "cu_ready": hypruse_found,
        "wake_ready": whisper_ready and bool(shutil.which("pw-record")),
        "hypruse_installed": hypruse_found,
        "whisper_installed": whisper_ready,
        "piper_installed": bool(tts_bins.get("piper_installed", False)),
        "espeak_installed": bool(tts_bins.get("espeak_installed", False)),
    }


def setup_tts_interactive(base_url: str) -> int:
    """Guided CLI setup for pluggable TTS (auto / openai / piper / espeak / off)."""
    prefs = _load_prefs_file()
    cur_backend = normalize_tts_backend(str(prefs.get("tts_backend", DEFAULT_TTS_BACKEND)))
    cur_url = str(prefs.get("tts_url", DEFAULT_TTS_URL))
    cur_model = str(prefs.get("tts_model", DEFAULT_TTS_MODEL))
    cur_voice = str(prefs.get("tts_voice", DEFAULT_TTS_VOICE))

    bins = probe_tts_binaries()
    print("Milo Pluggable TTS Setup:")
    print(f"  Current backend : {cur_backend} (url={cur_url}, model={cur_model}, voice={cur_voice})")
    print(f"  Local fallback  : piper={'yes' if bins['piper_installed'] else 'no'}, espeak-ng={'yes' if bins['espeak_installed'] else 'no'}, spd-say={'yes' if bins['spd_say_installed'] else 'no'}")

    try:
        choice = input("Choose backend [auto/openai/piper/espeak/off] (Enter keeps current): ").strip().lower()
    except EOFError:
        choice = ""
    backend = normalize_tts_backend(choice or cur_backend)
    updates: dict[str, Any] = {"tts_backend": backend}

    if backend in ("auto", "openai"):
        with contextlib.suppress(EOFError):
            u = input(f"OpenAI-compatible base URL [{cur_url}]: ").strip()
            m = input(f"TTS model [{cur_model}]: ").strip()
            v = input(f"TTS voice [{cur_voice}]: ").strip()
            k = input("API key (Enter to leave unchanged): ").strip()
            if u:
                updates["tts_url"] = u
            if m:
                updates["tts_model"] = m
            if v:
                updates["tts_voice"] = v
            if k:
                updates["tts_api_key"] = k

    _save_prefs_file(updates)
    if tok := read_bearer_token():
        with contextlib.suppress(Exception):
            req = urllib.request.Request(
                f"{base_url}/prefs",
                data=json.dumps(updates).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=3.0).read()
            req_t = urllib.request.Request(
                f"{base_url}/tts/test",
                data=b"{}",
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"},
                method="POST",
            )
            res = json.loads(urllib.request.urlopen(req_t, timeout=8.0).read().decode("utf-8"))
            print(f"Test Voice result: ok={res.get('ok')} backend={res.get('backend')} {res.get('error') or ''}".strip())
    print("TTS preferences saved.")
    return 0


def setup_cu_guided() -> int:
    """Inspect hypruse + AT-SPI + Hyprland and print guided Computer-Use setup instructions."""
    hypruse_bin = shutil.which("hypruse")
    hypr_bin = shutil.which("hyprctl")
    atspi_ok = probe_atspi_ready()
    magick_ok = bool(shutil.which("magick"))

    print("Milo Computer-Use (Stage 3) Setup:")
    print(f"  hypruse  : {hypruse_bin or 'NOT FOUND'}")
    print(f"  hyprctl  : {hypr_bin or 'NOT FOUND'}")
    print(f"  AT-SPI   : {'ready (org.a11y.Bus)' if atspi_ok else 'not detected'}")
    print(f"  magick   : {'ready (<=512px window crop)' if magick_ok else 'missing (install imagemagick for Tier-2 scaling)'}")

    if hypruse_bin:
        print("\n[ok] hypruse is already installed and cu_ready=True!")
        return 0

    print("\nInstall hypruse so Milo can control Hyprland windows and AT-SPI UI elements:")
    print("  1. Install hypruse on PATH (or ~/.local/bin/hypruse) and ensure GTK/Qt accessibility is enabled:")
    print("     export GTK_MODULES=gail:atk-bridge QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1")
    print("  2. Restart Milo (`milo down && milo up`) — capabilities.cu_ready will automatically turn true.")
    return 1


def collect_doctor_report(base_url: str) -> dict[str, Any]:
    """Gather structured diagnostics covering Vulkan/CPU, RAM profile (<12GB warning), PipeWire, CU, STT, TTS, Hyprland."""
    llama_bin = find_llama_server()
    gpu_backend, gpu_detail = probe_gpu_backend(llama_bin)
    ram_gb = read_system_ram_gb()
    low_ram_flag = (ram_gb is not None) and (ram_gb < 12.0)

    whisper_path = resolve_whisper_model_path()
    whisper_ok = Path(whisper_path).is_file()
    hypruse_bin = shutil.which("hypruse")
    atspi_ok = probe_atspi_ready()
    hypr_sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    hyprctl_bin = shutil.which("hyprctl")

    pw_tools = {t: shutil.which(t) for t in ("pipewire", "pw-record", "paplay", "pactl", "wpctl", "brightnessctl", "magick")}
    tts_bins = probe_tts_binaries()
    prefs = _load_prefs_file()
    tts_backend = normalize_tts_backend(str(prefs.get("tts_backend", DEFAULT_TTS_BACKEND)))
    tts_url = str(prefs.get("tts_url", DEFAULT_TTS_URL))
    tts_ok = asyncio.run(check_tts_health(backend=tts_backend, url=tts_url, api_key=str(prefs.get("tts_api_key", ""))))

    reg = load_model_registry()
    default_spec = reg.get(DEFAULT_MODEL_ID)
    default_model_cached = bool(default_spec and default_spec.is_available())

    daemon_status: dict[str, Any] | None = None
    with contextlib.suppress(Exception):
        with urllib.request.urlopen(f"{base_url}/status", timeout=1.5) as r:
            daemon_status = json.loads(r.read().decode("utf-8"))

    caps = collect_capabilities(
        llm_ok=bool((daemon_status or {}).get("llm_ok", default_model_cached and bool(llama_bin))),
        tts_ok=bool((daemon_status or {}).get("tts_ok", tts_ok)),
        hypruse_path=hypruse_bin or "",
        whisper_model_path=whisper_path,
        tts_binaries=tts_bins,
    )

    checks = [
        {"name": "llama-server", "ok": bool(llama_bin), "detail": llama_bin or "missing"},
        {"name": "compute-backend", "ok": True, "detail": f"{gpu_backend} ({gpu_detail})"},
        {
            "name": "ram-profile",
            "ok": not low_ram_flag,
            "detail": (
                f"{ram_gb:.1f} GiB (low-RAM laptop <12 GiB: stick to qwen3.5-0.8b)"
                if low_ram_flag and ram_gb is not None
                else (f"{ram_gb:.1f} GiB" if ram_gb is not None else "unknown")
            ),
        },
        {"name": f"model:{DEFAULT_MODEL_ID}", "ok": default_model_cached, "detail": "cached" if default_model_cached else "missing (run `milo setup model`)"},
        {"name": "pipewire-audio", "ok": all(bool(pw_tools[k]) for k in ("pipewire", "pw-record", "paplay", "pactl")), "detail": ", ".join(k for k, v in pw_tools.items() if v) or "missing"},
        {"name": "whisper-stt", "ok": whisper_ok, "detail": whisper_path if whisper_ok else f"missing ({whisper_path})"},
        {"name": "tts-backend", "ok": tts_ok, "detail": f"mode={tts_backend} url={tts_url} piper={tts_bins['piper_installed']} espeak={tts_bins['espeak_installed']}"},
        {"name": "hyprland", "ok": bool(hyprctl_bin), "detail": f"sig={'active' if hypr_sig else 'none'} hyprctl={hyprctl_bin or 'missing'}"},
        {"name": "hypruse-cu", "ok": bool(hypruse_bin), "detail": hypruse_bin or "missing (Stage 3 disabled; run `milo setup cu`)"},
        {"name": "at-spi-bus", "ok": atspi_ok, "detail": "org.a11y.Bus ready" if atspi_ok else "unavailable"},
        {"name": "events-sock", "ok": get_events_sock_path().exists(), "detail": str(get_events_sock_path())},
        {"name": "milo-daemon", "ok": daemon_status is not None, "detail": (f"state={daemon_status['state']} model={daemon_status['current_model']} aec={daemon_status['aec_active']}" if daemon_status else "offline")},
    ]

    return {
        "ok": bool(llama_bin and pw_tools["pw-record"] and pw_tools["paplay"]),
        "gpu_backend": gpu_backend,
        "ram_gb": ram_gb,
        "low_ram_warning": low_ram_flag,
        "capabilities": caps,
        "checks": checks,
    }


def format_doctor_report(rep: dict[str, Any]) -> str:
    lines: list[str] = []
    for c in rep["checks"]:
        tag = "[ok]  " if c["ok"] else "[warn]"
        lines.append(f"{tag} {c['name']:<20} {c['detail']}")
    return "\n".join(lines)


def uninstall_milo(
    *,
    stop_fn: Any = None,
    systemd_user_dir: Path | None = None,
    plugin_dir: Path | None = None,
    runtime_dir: Path | None = None,
) -> list[str]:
    """Cleanly stop Milo, restore PipeWire defaults, remove user systemd units & bar plugin."""
    actions: list[str] = []

    if stop_fn is not None:
        stop_fn()
        actions.append("Stopped running Milo processes")

    cleaned_aec = _cleanup_stale_aec_sync()
    actions.append(f"Restored PipeWire defaults & cleaned {cleaned_aec} AEC artifact(s)")

    if shutil.which("systemctl"):
        for unit in ("milo.target", "milo.service"):
            with contextlib.suppress(Exception):
                subprocess.run(
                    ["systemctl", "--user", "disable", "--now", unit],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3.0,
                )

    sys_dir = systemd_user_dir or (Path.home() / ".config" / "systemd" / "user")
    removed_units: list[str] = []
    for unit in ("milo.target", "milo.service"):
        p = sys_dir / unit
        if p.exists() or p.is_symlink():
            with contextlib.suppress(OSError):
                p.unlink()
                removed_units.append(unit)
    if removed_units:
        if shutil.which("systemctl"):
            with contextlib.suppress(Exception):
                subprocess.run(
                    ["systemctl", "--user", "daemon-reload"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3.0,
                )
        actions.append(f"Removed systemd user unit(s): {', '.join(removed_units)}")

    pdir = plugin_dir or (Path.home() / ".config" / "omarchy" / "plugins" / "sixpanes.milo")
    if pdir.exists() or pdir.is_symlink():
        shutil.rmtree(pdir, ignore_errors=True)
        actions.append(f"Removed Omarchy bar plugin: {pdir}")

    rdir = runtime_dir or get_events_sock_path().parent
    for fname in ("events.sock", "token"):
        p = rdir / fname
        if p.exists():
            with contextlib.suppress(OSError):
                p.unlink()
    if rdir.is_dir():
        with contextlib.suppress(OSError):
            rdir.rmdir()

    return actions

