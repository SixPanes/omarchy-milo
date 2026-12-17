"""Milo local voice-desktop copilot daemon (HTTP 127.0.0.1:41110 + $XDG_RUNTIME_DIR/milo/events.sock)."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import os
import re
import secrets
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web

from milo.aec import PipeWireAEC
from milo.audio_in import (
    DEFAULT_VAD_SENSITIVITY,
    DEFAULT_VAD_SILENCE_MS,
    DEFAULT_WAKE_ALIASES,
    DEFAULT_WAKE_NAME,
    SILERO_BARGE_THRESH,
    BargeInWatcher,
    LiveTranscriber,
    MicListener,
    WakeWordListener,
    clamp_vad_sensitivity,
    clamp_vad_silence_ms,
    get_audio_pause_reason,
    parse_wake_utterance,
    vad_backend_name,
)
from milo.desktop import DesktopExecutor, detect_ambiguous_ui_tie
from milo.hud import HudStore
from milo.media import MPRISDucker
from milo.models import (
    DEFAULT_MODEL_ID,
    LlamaServerManager,
    check_external_model_health,
    classify_external_backend,
    endpoint_v1_base,
    find_llama_server,
    test_external_model_connection,
    validate_model_api_url,
)
from milo.paths import (
    atomic_write_private,
    ensure_runtime_dir,
    get_events_sock_path,
    write_session_token,
)
from milo.router import IntentRouter
from milo.safety import assess_plan_risk, is_affirmative, is_negative
from milo.setup import collect_capabilities, probe_gpu_backend
from milo.tts import (
    DEFAULT_TTS_API_KEY,
    DEFAULT_TTS_BACKEND,
    DEFAULT_TTS_MODEL,
    DEFAULT_TTS_URL,
    DEFAULT_TTS_VOICE,
    AdaptiveTTS,
    ClauseBuffer,
    check_tts_health,
    clamp_tts_volume,
    normalize_tts_backend,
    play_earcon,
)

MILO_HOST = os.environ.get("MILO_HOST", "127.0.0.1")
MILO_PORT = int(os.environ.get("MILO_PORT", "41110"))
ECHO_TAIL_GUARD_S = float(os.environ.get("MILO_ECHO_GUARD_S", "0.28"))
STATE_DIR = Path(os.environ.get("MILO_STATE_DIR", str(Path.home() / ".local" / "state" / "milo")))
PREFS_PATH = STATE_DIR / "prefs.json"

BASE_SYSTEM_PROMPT = (
    "You are Milo, a fast, concise local voice-desktop copilot on Omarchy Linux. "
    "Reply in short, natural spoken sentences (1 to 3 sentences) without markdown formatting. "
    "Desktop control is currently OFF. If the user asks you to open an app, navigate, click, or control the computer, "
    "briefly remind them to toggle CU ON first — never say you are ready to proceed."
)

_VERIFY_LINE_RE = re.compile(r"Screen\s+text\s*:\s*(.*?)\s*\|\s*Goal\s+met\s*:\s*(yes|no)", re.I)
_DEBUG_TRACE_RE = re.compile(
    r"(=FAIL\(|=OK\(|Active\s+window\s*:|Target\s+window\s*:|Executed\s*:|"
    r"no\s+new\s+window\s+appeared|Refused\s+blind\s+typing|sendshortcut|\bhypruse\b|0x[0-9a-fA-F]{6,})",
    re.I,
)


def match_choice_selection(text: str, options: list[dict[str, Any]]) -> tuple[str, dict[str, Any] | None]:
    """Resolve user choice ('yes'/'no', '1'/'2'/'3', 'first'/'second'/'third', or candidate name) in <1ms."""
    raw = re.sub(r"\s+", " ", (text or "").strip().lower()).strip(".!?")
    if not raw or not options:
        return "none", None

    if is_negative(raw) or raw in {"neither", "none", "skip", "dismiss"}:
        return "cancel", None

    if len(options) == 1:
        if is_affirmative(raw) or raw in {"sure", "correct", "1", "one", "first", "number 1", "option 1"}:
            return "select", options[0]

    ord_map = {
        "1": 0, "one": 0, "first": 0, "number 1": 0, "option 1": 0, "number one": 0,
        "2": 1, "two": 1, "second": 1, "number 2": 1, "option 2": 1, "number two": 1,
        "3": 2, "three": 2, "third": 2, "number 3": 2, "option 3": 2, "number three": 2,
    }
    if raw in ord_map:
        idx = ord_map[raw]
        if idx < len(options):
            return "select", options[idx]

    # Exact or unique name/binary match
    clean_q = re.sub(r"^(?:open|launch|run|click|pick|choose|the)\s+", "", raw).strip()
    if len(clean_q) >= 2:
        matched_opts = [
            opt
            for opt in options
            if clean_q == str(opt.get("name") or "").lower()
            or clean_q == str(opt.get("node_name") or "").lower()
            or clean_q == str(opt.get("binary") or "").lower()
            or clean_q in str(opt.get("name") or "").lower()
        ]
        if len(matched_opts) == 1:
            return "select", matched_opts[0]

    return "none", None


def sanitize_user_reply(text: str, goal_met: bool = True) -> str:
    """Prevent raw internal debug traces from ever leaking into TTS or pill UI."""
    cleaned = text.strip()
    if not cleaned:
        return "Done." if goal_met else "I had trouble completing that — want me to try searching for it instead?"
    if _DEBUG_TRACE_RE.search(cleaned):
        print(f"[milo.daemon] suppressed debug trace in user reply: {cleaned}")
        if goal_met:
            return "Done."
        return "I had trouble completing that action — want me to search for it instead?"
    return cleaned


def format_verify_reply(raw: str) -> str:
    """Turn 'Screen text: 70 | Goal met: yes' into clean natural spoken English without debug leaks."""
    m = _VERIFY_LINE_RE.search(raw)
    if not m:
        return sanitize_user_reply(raw, goal_met=True)
    screen_text = m.group(1).strip().rstrip(".")
    met = m.group(2).lower() == "yes"
    if _DEBUG_TRACE_RE.search(screen_text):
        print(f"[milo.verify] raw debug screen_text suppressed: {raw}")
        return "Done." if met else "I had trouble opening that — want me to search for it instead?"
    if met and screen_text:
        return f"Done — {screen_text}."
    if met:
        return "Done."
    if screen_text:
        return f"I couldn't finish that yet — the screen shows {screen_text}."
    return "I had trouble completing that action — want me to try another way?"


class MiloDaemon:
    """Coordinates managed llama-server, PipeWire AEC3, Whisper STT, Phonon35M TTS, CU, and HUD."""

    def __init__(
        self,
        prefs_path: Path | None = None,
        manage_llm: bool = True,
        auth_token: str | None = None,
    ) -> None:
        self._prefs_path = prefs_path or PREFS_PATH
        self._manage_llm = manage_llm
        self.auth_token: str = auth_token or secrets.token_urlsafe(32)
        prefs = self._load_prefs()

        self.state: str = "idle"  # idle | listening | thinking | speaking | acting | confirm
        self.pill_visible: bool = False
        self.audio_enabled: bool = bool(prefs.get("audio_enabled", True))
        self.tts_volume: float = clamp_tts_volume(float(prefs.get("tts_volume", 1.0)))
        self.computer_use: bool = bool(prefs.get("computer_use", False))
        self.wake_enabled: bool = bool(prefs.get("wake_enabled", False))
        self.wake_name: str = str(prefs.get("wake_name") or DEFAULT_WAKE_NAME).strip() or DEFAULT_WAKE_NAME
        self.wake_aliases: str = (
            str(prefs.get("wake_aliases", "")).strip()
            if "wake_aliases" in prefs
            else DEFAULT_WAKE_ALIASES
        )
        self.vad_sensitivity: float = clamp_vad_sensitivity(
            float(prefs.get("vad_sensitivity", DEFAULT_VAD_SENSITIVITY))
        )
        self.vad_silence_ms: int = clamp_vad_silence_ms(
            int(prefs.get("vad_silence_ms", DEFAULT_VAD_SILENCE_MS))
        )
        self.cu_max_steps: int = max(1, min(5, int(prefs.get("cu_max_steps", 3))))
        self.cu_crop_max_px: int = max(256, min(1024, int(prefs.get("cu_crop_max_px", 512))))
        self.confirm_yellow: bool = bool(prefs.get("confirm_yellow", False))
        self.hud_interactive: bool = bool(prefs.get("hud_interactive", False))
        self.hud_default_ttl: float = max(0.0, float(prefs.get("hud_default_ttl", 0.0)))

        self.llm_ok: bool = False
        self.tts_ok: bool = False
        self.last_user_text: str = ""
        self.last_reply: str = ""
        self.last_error: str = ""
        self.mic_level: float = 0.0
        self.history: list[dict[str, str]] = []

        self._ws_clients: set[web.WebSocketResponse] = set()
        self._sse_clients: set[asyncio.Queue[str]] = set()
        self._unix_writers: set[asyncio.StreamWriter] = set()
        self._active_task: asyncio.Task[None] | None = None
        self._wake_task: asyncio.Task[None] | None = None
        self._ttl_task: asyncio.Task[None] | None = None
        self._turn_gen: int = 0

        self._llm = LlamaServerManager()
        saved_model = str(prefs.get("current_model") or DEFAULT_MODEL_ID)
        if saved_model in self._llm.registry:
            self._llm.current_model_id = saved_model

        raw_mb = str(prefs.get("model_backend", "local")).strip().lower()
        self.model_backend: str = "external" if raw_mb in ("external", "openai") else "local"
        raw_api_url = str(prefs.get("model_api_url", "")).strip()
        ok_url, clean_api_url, _ = validate_model_api_url(raw_api_url) if raw_api_url else (False, "", "")
        self.model_api_url: str = clean_api_url if ok_url else ""
        self.model_api_name: str = str(prefs.get("model_api_name", "")).strip()
        self.model_api_key: str = str(prefs.get("model_api_key", ""))
        if self.model_backend == "external" and (not self.model_api_url or not self.model_api_name):
            self.model_backend = "local"
        self._local_backend_label: str = "Local Vulkan"

        self._aec = PipeWireAEC()
        self._hud = HudStore(default_ttl=self.hud_default_ttl)
        self._desktop = DesktopExecutor(hud=self._hud, crop_max_px=self.cu_crop_max_px)
        self._router = IntentRouter(catalog=self._desktop.catalog, hud=self._hud, wake_name=self.wake_name)
        self._ducker = MPRISDucker()
        self._transcriber = LiveTranscriber()
        self._tts = AdaptiveTTS(
            backend=normalize_tts_backend(str(prefs.get("tts_backend", DEFAULT_TTS_BACKEND))),
            url=str(prefs.get("tts_url", DEFAULT_TTS_URL)),
            model=str(prefs.get("tts_model", DEFAULT_TTS_MODEL)),
            voice=str(prefs.get("tts_voice", DEFAULT_TTS_VOICE)),
            api_key=str(prefs.get("tts_api_key", DEFAULT_TTS_API_KEY)),
            volume=self.tts_volume,
            on_state=self._on_tts_state,
        )
        self._mic: MicListener | None = None
        self._barge_watcher: BargeInWatcher | None = None
        self._wake_listener: WakeWordListener | None = None
        self._pending_barge_pcm: bytes = b""

        # Destructive-action confirmation & disambiguation choice gate state
        self._pending_confirm: dict[str, Any] | None = None
        self._confirm_event: asyncio.Event | None = None
        self._confirm_approved: bool = False
        self._pending_choice: dict[str, Any] | None = None
        self._choice_event: asyncio.Event | None = None
        self._choice_selection: dict[str, Any] | None = None
        self._choice_raw_options: list[dict[str, Any]] = []

    @property
    def aec_active(self) -> bool:
        return self._aec.active

    @property
    def current_model(self) -> str:
        if self.model_backend == "external" and self.model_api_name:
            return self.model_api_name
        return self._llm.current_model_id

    @property
    def model_backend_label(self) -> str:
        if self.model_backend == "external":
            return classify_external_backend(self.model_api_url)
        return self._local_backend_label

    def _load_prefs(self) -> dict[str, Any]:
        try:
            if self._prefs_path.exists():
                data = json.loads(self._prefs_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception as exc:
            print(f"[milo.daemon] failed to load prefs: {exc}")
        return {}

    def _save_prefs(self) -> None:
        try:
            payload = json.dumps(
                {
                    "audio_enabled": self.audio_enabled,
                    "tts_volume": self.tts_volume,
                    "tts_backend": self._tts.backend,
                    "tts_url": self._tts.url,
                    "tts_model": self._tts.model,
                    "tts_voice": self._tts.voice,
                    "tts_api_key": self._tts.api_key,
                    "computer_use": self.computer_use,
                    "cu_max_steps": self.cu_max_steps,
                    "cu_crop_max_px": self.cu_crop_max_px,
                    "confirm_yellow": self.confirm_yellow,
                    "wake_enabled": self.wake_enabled,
                    "wake_name": self.wake_name,
                    "wake_aliases": self.wake_aliases,
                    "vad_sensitivity": self.vad_sensitivity,
                    "vad_silence_ms": self.vad_silence_ms,
                    "hud_interactive": self.hud_interactive,
                    "hud_default_ttl": self.hud_default_ttl,
                    "current_model": self._llm.current_model_id,
                    "model_backend": self.model_backend,
                    "model_api_url": self.model_api_url,
                    "model_api_name": self.model_api_name,
                    "model_api_key": self.model_api_key,
                },
                indent=2,
            ) + "\n"
            atomic_write_private(self._prefs_path, payload)
        except Exception as exc:
            print(f"[milo.daemon] failed to save prefs: {exc}")

    def snapshot(self) -> dict[str, Any]:
        """LOCKED API CONTRACT status payload for GET /status and <runtime_dir>/events.sock."""
        caps = collect_capabilities(llm_ok=self.llm_ok, tts_ok=self.tts_ok)
        return {
            "state": self.state,
            "pill_visible": self.pill_visible,
            "audio_enabled": self.audio_enabled,
            "tts_volume": self.tts_volume,
            "computer_use": self.computer_use and caps["cu_ready"],
            "cu_max_steps": self.cu_max_steps,
            "cu_crop_max_px": self.cu_crop_max_px,
            "confirm_yellow": self.confirm_yellow,
            "wake_enabled": self.wake_enabled,
            "wake_name": self.wake_name,
            "wake_aliases": self.wake_aliases,
            "vad_sensitivity": self.vad_sensitivity,
            "vad_silence_ms": self.vad_silence_ms,
            "hud_interactive": self.hud_interactive,
            "hud_default_ttl": self.hud_default_ttl,
            "hud_cards_count": self._hud.count(),
            "aec_active": self.aec_active,
            "vad_backend": vad_backend_name(),
            "current_model": self.current_model,
            "local_model_id": self._llm.current_model_id,
            "model_backend": self.model_backend,
            "model_backend_label": self.model_backend_label,
            "model_api_url": self.model_api_url,
            "model_api_name": self.model_api_name,
            "model_has_api_key": bool(self.model_api_key),
            "models": self._llm.list_public(),
            "llm_ok": self.llm_ok,
            "tts_ok": self.tts_ok,
            "capabilities": caps,
            "tts_config": self._tts.config_dict(),
            "last_user_text": self.last_user_text,
            "last_reply": self.last_reply,
            "last_error": self.last_error,
            "mic_level": round(self.mic_level, 4),
            "pending_confirm": self._pending_confirm,
            "pending_choice": self._pending_choice,
        }

    def hud_snapshot(self) -> dict[str, Any]:
        return {
            "cards": self._hud.list_cards(),
            "hud_interactive": self.hud_interactive,
            "highlight": self._hud.highlight,
        }

    async def broadcast(self, event_type: str, **payload: Any) -> None:
        msg = json.dumps({"type": event_type, **payload})
        dead_ws: list[web.WebSocketResponse] = []
        for ws in list(self._ws_clients):
            try:
                await ws.send_str(msg)
            except Exception:
                dead_ws.append(ws)
        for ws in dead_ws:
            self._ws_clients.discard(ws)
        for q in list(self._sse_clients):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(msg)
        line = (msg + "\n").encode("utf-8")
        dead_w: list[asyncio.StreamWriter] = []
        for w in list(self._unix_writers):
            try:
                w.write(line)
            except Exception:
                dead_w.append(w)
        for w in dead_w:
            self._unix_writers.discard(w)

    async def broadcast_hud(self) -> None:
        await self.broadcast("hud_state", **self.hud_snapshot())
        await self.broadcast("state", **self.snapshot())

    async def _set_state(self, new_state: str) -> None:
        self.state = new_state
        if new_state in ("listening", "speaking"):
            asyncio.create_task(self._ducker.duck())
        elif new_state == "idle":
            self._ducker.schedule_restore()
        await self.broadcast("state", **self.snapshot())
        self._sync_wake_loop()

    async def _on_tts_state(self, speaking: bool) -> None:
        if speaking and self.state in ("thinking", "idle"):
            await self._set_state("speaking")
        elif not speaking and self.state == "speaking":
            await self._set_state("idle")

    async def refresh_health(self) -> None:
        if self.model_backend == "external":
            self.llm_ok = await check_external_model_health(self.model_api_url, api_key=self.model_api_key)
        else:
            self.llm_ok = await self._llm.check_health()
        self.tts_ok = await check_tts_health(
            backend=self._tts.backend,
            url=self._tts.url,
            api_key=self._tts.api_key,
        )

    async def start_services(self) -> None:
        gpu_kind, _ = await asyncio.to_thread(probe_gpu_backend, find_llama_server())
        self._local_backend_label = "Local Vulkan" if gpu_kind == "vulkan" else "Local CPU"
        await self._aec.start()
        self._tts.device = self._aec.sink_name if self._aec.active else None
        if self.model_backend == "external":
            if self._manage_llm:
                await self._llm.stop()
            self.llm_ok = await check_external_model_health(self.model_api_url, api_key=self.model_api_key)
        elif self._manage_llm:
            ok, msg = await self._llm.start(self._llm.current_model_id)
            self.llm_ok = ok
            if not ok:
                self.last_error = msg
                print(f"[milo.daemon] LLM start warning: {msg}")
        else:
            self.llm_ok = await self._llm.check_health()
        self.tts_ok = await check_tts_health(
            backend=self._tts.backend,
            url=self._tts.url,
            api_key=self._tts.api_key,
        )
        asyncio.create_task(asyncio.to_thread(self._transcriber.ensure_loaded))
        self._ttl_task = asyncio.create_task(self._hud_ttl_loop())
        self._sync_wake_loop()
        await self.broadcast("state", **self.snapshot())

    async def stop_services(self) -> None:
        if self._ttl_task and not self._ttl_task.done():
            self._ttl_task.cancel()
        await self._stop_wake_loop()
        await self.abort(hide_pill=False)
        await self._ducker.restore_now()
        if self._manage_llm:
            await self._llm.stop()
        self._tts.device = None
        await self._aec.stop()

    async def _hud_ttl_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(1.0)
                if self._hud.prune_expired():
                    await self.broadcast_hud()
        except asyncio.CancelledError:
            pass

    def _sync_wake_loop(self) -> None:
        should_run = self.wake_enabled and (not self.pill_visible) and self.state == "idle"
        if should_run:
            if self._wake_task is None or self._wake_task.done():
                self._wake_task = asyncio.create_task(self._run_wake_loop())
        else:
            if self._wake_task and not self._wake_task.done():
                asyncio.create_task(self._stop_wake_loop())

    async def _stop_wake_loop(self) -> None:
        if self._wake_listener:
            await self._wake_listener.stop()
            self._wake_listener = None
        if self._wake_task and not self._wake_task.done():
            self._wake_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._wake_task
        self._wake_task = None

    async def _run_wake_loop(self) -> None:
        last_pause = ""
        try:
            await asyncio.to_thread(self._transcriber.ensure_loaded)
            while self.wake_enabled and (not self.pill_visible) and self.state == "idle":
                pause_reason = await asyncio.to_thread(get_audio_pause_reason)
                if pause_reason:
                    if pause_reason != last_pause:
                        print(f"[milo.wake] paused ({pause_reason})")
                        last_pause = pause_reason
                    await asyncio.sleep(1.2)
                    continue
                if last_pause:
                    print("[milo.wake] resumed")
                    last_pause = ""

                src = self._aec.source_name if self.aec_active else None
                self._wake_listener = WakeWordListener(
                    self._transcriber,
                    source_target=src,
                    wake_name=self.wake_name,
                    wake_aliases=self.wake_aliases,
                    vad_start_threshold=self.vad_sensitivity,
                )
                heard = await self._wake_listener.wait_for_wake()
                self._wake_listener = None
                if heard and self.wake_enabled and not self.pill_visible:
                    if await asyncio.to_thread(get_audio_pause_reason):
                        continue
                    matched, remainder = parse_wake_utterance(
                        heard,
                        wake_name=self.wake_name,
                        wake_aliases=self.wake_aliases,
                    )
                    if not matched:
                        continue
                    print(f"[milo.wake] wake phrase detected: {heard!r} -> cmd={remainder!r}")
                    if remainder:
                        if self.audio_enabled:
                            asyncio.create_task(play_earcon("wake", device=self._tts.device, volume=self.tts_volume))
                        await self.ask_text(remainder)
                    else:
                        await self.show_pill(auto_listen=True)
                    break
        except asyncio.CancelledError:
            pass
        finally:
            self._wake_listener = None

    async def update_prefs(self, updates: dict[str, Any]) -> dict[str, Any]:
        hud_changed = False
        tts_changed = False
        wake_cfg_changed = False
        model_cfg_changed = False

        if "audio_enabled" in updates:
            self.audio_enabled = bool(updates["audio_enabled"])
            if not self.audio_enabled:
                await self._tts.abort()
        if "tts_volume" in updates:
            with contextlib.suppress(TypeError, ValueError):
                self.tts_volume = clamp_tts_volume(float(updates["tts_volume"]))
                self._tts.configure(volume=self.tts_volume)
        for key, kw in (
            ("tts_backend", "backend"),
            ("tts_url", "url"),
            ("tts_model", "model"),
            ("tts_voice", "voice"),
            ("tts_api_key", "api_key"),
        ):
            if key in updates and updates[key] is not None:
                self._tts.configure(**{kw: str(updates[key])})
                tts_changed = True
        if tts_changed:
            self.tts_ok = await check_tts_health(
                backend=self._tts.backend,
                url=self._tts.url,
                api_key=self._tts.api_key,
            )
        if "computer_use" in updates:
            req_cu = bool(updates["computer_use"])
            caps = collect_capabilities(llm_ok=self.llm_ok, tts_ok=self.tts_ok)
            self.computer_use = req_cu and caps["cu_ready"]
        if "cu_max_steps" in updates:
            with contextlib.suppress(TypeError, ValueError):
                self.cu_max_steps = max(1, min(5, int(updates["cu_max_steps"])))
        if "cu_crop_max_px" in updates:
            with contextlib.suppress(TypeError, ValueError):
                self.cu_crop_max_px = max(256, min(1024, int(updates["cu_crop_max_px"])))
                self._desktop.crop_max_px = self.cu_crop_max_px
        if "confirm_yellow" in updates:
            self.confirm_yellow = bool(updates["confirm_yellow"])
        if "wake_enabled" in updates:
            self.wake_enabled = bool(updates["wake_enabled"])
        if "wake_name" in updates and updates["wake_name"] is not None:
            new_name = str(updates["wake_name"]).strip()
            if new_name:
                self.wake_name = new_name[:40]
                self._router.wake_name = self.wake_name
                wake_cfg_changed = True
        if "wake_aliases" in updates and updates["wake_aliases"] is not None:
            self.wake_aliases = str(updates["wake_aliases"]).strip()[:200]
            wake_cfg_changed = True
        if "vad_sensitivity" in updates:
            with contextlib.suppress(TypeError, ValueError):
                self.vad_sensitivity = clamp_vad_sensitivity(float(updates["vad_sensitivity"]))
                wake_cfg_changed = True
        if "vad_silence_ms" in updates:
            with contextlib.suppress(TypeError, ValueError):
                self.vad_silence_ms = clamp_vad_silence_ms(int(updates["vad_silence_ms"]))
        if "hud_interactive" in updates:
            self.hud_interactive = bool(updates["hud_interactive"])
            hud_changed = True
        if "hud_default_ttl" in updates:
            with contextlib.suppress(TypeError, ValueError):
                self.hud_default_ttl = self._hud.set_default_ttl(float(updates["hud_default_ttl"]))
        if "model_api_url" in updates and updates["model_api_url"] is not None:
            raw_u = str(updates["model_api_url"]).strip()
            if raw_u:
                ok_u, clean_u, err_u = validate_model_api_url(raw_u)
                if not ok_u:
                    raise ValueError(err_u)
                self.model_api_url = clean_u
            else:
                self.model_api_url = ""
            model_cfg_changed = True
        if "model_api_name" in updates and updates["model_api_name"] is not None:
            self.model_api_name = str(updates["model_api_name"]).strip()[:128]
            model_cfg_changed = True
        if updates.get("clear_model_api_key"):
            self.model_api_key = ""
            model_cfg_changed = True
        elif "model_api_key" in updates and updates["model_api_key"] is not None:
            new_k = str(updates["model_api_key"]).strip()
            if new_k:
                self.model_api_key = new_k
                model_cfg_changed = True
        if "model_backend" in updates and updates["model_backend"] is not None:
            req_b = str(updates["model_backend"]).strip().lower()
            self.model_backend = "external" if req_b in ("external", "openai") else "local"
            model_cfg_changed = True
            if self.model_backend == "external":
                if not self.model_api_url or not self.model_api_name:
                    raise ValueError("External backend requires model_api_url and model_api_name.")
                if self._manage_llm:
                    await self._llm.stop()
                self.llm_ok = await check_external_model_health(self.model_api_url, api_key=self.model_api_key)
            else:
                if self._manage_llm:
                    ok, msg = await self._llm.start(self._llm.current_model_id)
                    self.llm_ok = ok
                    if not ok:
                        self.last_error = msg
                else:
                    self.llm_ok = await self._llm.check_health()
        elif model_cfg_changed and self.model_backend == "external":
            self.llm_ok = await check_external_model_health(self.model_api_url, api_key=self.model_api_key)

        self._save_prefs()
        if wake_cfg_changed and self._wake_task and not self._wake_task.done():
            await self._stop_wake_loop()
        self._sync_wake_loop()
        if hud_changed:
            await self.broadcast_hud()
        else:
            await self.broadcast("state", **self.snapshot())
        return self.snapshot()

    async def switch_model(self, model_id: str) -> tuple[bool, str, dict[str, Any]]:
        if model_id not in self._llm.registry:
            return False, f"Unknown model_id: {model_id}", self.snapshot()
        await self.abort(hide_pill=False)
        self.last_error = ""
        self.model_backend = "local"
        await self._set_state("thinking")
        if self._manage_llm:
            ok, msg = await self._llm.start(model_id)
        else:
            self._llm.current_model_id = model_id
            ok, msg = True, f"Selected {self._llm.registry[model_id].label}"
        self.llm_ok = ok
        if ok:
            self.history.clear()
            self._save_prefs()
        else:
            self.last_error = msg
        await self._set_state("idle")
        return ok, msg, self.snapshot()

    async def switch_external_model(
        self,
        url: str,
        model_name: str,
        api_key: str | None = None,
        clear_api_key: bool = False,
    ) -> tuple[bool, str, dict[str, Any]]:
        ok_u, clean_u, err_u = validate_model_api_url(url)
        if not ok_u:
            return False, err_u, self.snapshot()
        clean_name = (model_name or "").strip()[:128]
        if not clean_name:
            return False, "External model name is required.", self.snapshot()

        await self.abort(hide_pill=False)
        self.last_error = ""
        await self._set_state("thinking")
        if self._manage_llm:
            await self._llm.stop()
        self.model_backend = "external"
        self.model_api_url = clean_u
        self.model_api_name = clean_name
        if clear_api_key:
            self.model_api_key = ""
        elif api_key is not None and api_key.strip():
            self.model_api_key = api_key.strip()
        self.llm_ok = await check_external_model_health(self.model_api_url, api_key=self.model_api_key)
        self.history.clear()
        self._save_prefs()
        await self._set_state("idle")
        msg = f"Switched to {self.model_backend_label}: {self.model_api_name}"
        return True, msg, self.snapshot()

    async def restart_runtime(self) -> dict[str, Any]:
        await self.abort(hide_pill=False)
        await self._aec.start()
        self._tts.device = self._aec.sink_name if self._aec.active else None
        if self.model_backend == "external":
            if self._manage_llm:
                await self._llm.stop()
            self.llm_ok = await check_external_model_health(self.model_api_url, api_key=self.model_api_key)
        elif self._manage_llm:
            ok, msg = await self._llm.start(self._llm.current_model_id)
            self.llm_ok = ok
            if not ok:
                self.last_error = msg
        self.tts_ok = await check_tts_health(
            backend=self._tts.backend,
            url=self._tts.url,
            api_key=self._tts.api_key,
        )
        await self.broadcast("state", **self.snapshot())
        return self.snapshot()

    async def resolve_confirm(self, approved: bool) -> dict[str, Any]:
        if self._choice_event is not None:
            return await self.resolve_choice(approved=approved)
        if self._confirm_event is not None:
            self._confirm_approved = approved
            self._confirm_event.set()
        return self.snapshot()

    async def resolve_choice(
        self,
        *,
        index: int | None = None,
        approved: bool | None = None,
        text: str = "",
    ) -> dict[str, Any]:
        if self._choice_event is not None and self._pending_choice is not None:
            opts: list[dict[str, Any]] = self._choice_raw_options or self._pending_choice.get("options") or []
            if approved is False or index == 0:
                self._choice_selection = None
                self._choice_event.set()
            elif index is not None and 1 <= index <= len(opts):
                self._choice_selection = opts[index - 1]
                self._choice_event.set()
            elif text:
                act, opt = match_choice_selection(text, opts)
                if act == "select":
                    self._choice_selection = opt
                    self._choice_event.set()
                elif act == "cancel":
                    self._choice_selection = None
                    self._choice_event.set()
            elif approved is True and opts:
                self._choice_selection = opts[0]
                self._choice_event.set()
        return self.snapshot()

    async def _await_choice_selection(
        self,
        prompt_text: str,
        options: list[dict[str, Any]],
        gen: int,
    ) -> dict[str, Any] | None:
        public_opts = [
            {
                "index": idx,
                "kind": str(o.get("kind") or "app"),
                "name": str(o.get("name") or ""),
                **({"binary": o["binary"]} if o.get("binary") else {}),
                **({"combo": o["combo"]} if o.get("combo") else {}),
            }
            for idx, o in enumerate(options, 1)
        ]
        self._choice_raw_options = list(options)
        public_choice = {"prompt": prompt_text, "options": public_opts}
        self._pending_choice = public_choice
        self._pending_confirm = {
            "reason": prompt_text,
            "say": prompt_text,
            "options": public_opts,
        }
        self._choice_event = asyncio.Event()
        self._choice_selection = None
        self.last_reply = prompt_text
        await self.broadcast("reply_delta", delta=prompt_text, text=self.last_reply)
        await self.broadcast("choice_request", **public_choice)
        await self._set_state("confirm")

        if self.audio_enabled:
            await self._tts.enqueue(prompt_text)
            await self._tts.finish()

        voice_task: asyncio.Task[None] | None = None

        async def _listen_voice_choice() -> None:
            src = self._aec.source_name if self.aec_active else None
            mic = MicListener(
                transcriber=self._transcriber,
                source_target=src,
                vad_start_threshold=self.vad_sensitivity,
                vad_silence_ms=self.vad_silence_ms,
            )
            self._mic = mic
            try:
                async def _noop_level(_: float) -> None:
                    pass

                async def _on_tr(txt: str, _: bool) -> None:
                    act, _ = match_choice_selection(txt, options)
                    if act in ("select", "cancel"):
                        await self.resolve_choice(text=txt)

                async def _noop_err(_: str) -> None:
                    pass

                spoken = await mic.run_turn(_noop_level, _on_tr, _noop_err)
                if self._choice_event is not None and not self._choice_event.is_set() and spoken:
                    await self.resolve_choice(text=spoken)
            except asyncio.CancelledError:
                await mic.abort()
            finally:
                self._mic = None

        voice_task = asyncio.create_task(_listen_voice_choice())
        try:
            await asyncio.wait_for(self._choice_event.wait(), timeout=30.0)
            return self._choice_selection if gen == self._turn_gen else None
        except asyncio.TimeoutError:
            return None
        finally:
            if voice_task and not voice_task.done():
                voice_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await voice_task
            self._pending_choice = None
            self._choice_raw_options = []
            self._choice_event = None
            self._pending_confirm = None
            await self.broadcast("state", **self.snapshot())

    async def _await_destructive_confirm(self, reason: str, plan: dict[str, Any], gen: int) -> bool:
        self._pending_confirm = {
            "reason": reason,
            "say": str(plan.get("say") or ""),
            "actions": plan.get("actions") or [plan],
        }
        self._confirm_event = asyncio.Event()
        self._confirm_approved = False
        prompt_text = f"Confirm action: {reason}. Say yes to proceed or cancel."
        self.last_reply = prompt_text
        await self.broadcast("reply_delta", delta=prompt_text, text=self.last_reply)
        await self.broadcast("confirm_request", **self._pending_confirm)
        await self._set_state("confirm")

        if self.audio_enabled:
            await self._tts.enqueue(prompt_text)
            await self._tts.finish()

        # Also listen briefly via mic for spoken "yes" / "cancel" while button clicks work in parallel
        voice_task: asyncio.Task[None] | None = None

        async def _listen_voice_decision() -> None:
            src = self._aec.source_name if self.aec_active else None
            mic = MicListener(
                transcriber=self._transcriber,
                source_target=src,
                vad_start_threshold=self.vad_sensitivity,
                vad_silence_ms=self.vad_silence_ms,
            )
            self._mic = mic
            try:
                async def _noop_level(_: float) -> None:
                    pass

                async def _on_tr(txt: str, _: bool) -> None:
                    if is_affirmative(txt):
                        await self.resolve_confirm(True)
                    elif is_negative(txt):
                        await self.resolve_confirm(False)

                async def _noop_err(_: str) -> None:
                    pass

                spoken = await mic.run_turn(_noop_level, _on_tr, _noop_err)
                if is_affirmative(spoken):
                    await self.resolve_confirm(True)
                elif is_negative(spoken):
                    await self.resolve_confirm(False)
            except asyncio.CancelledError:
                await mic.abort()
            finally:
                self._mic = None

        voice_task = asyncio.create_task(_listen_voice_decision())
        try:
            await asyncio.wait_for(self._confirm_event.wait(), timeout=30.0)
            return self._confirm_approved and gen == self._turn_gen
        except asyncio.TimeoutError:
            return False
        finally:
            if voice_task and not voice_task.done():
                voice_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await voice_task
            self._pending_confirm = None
            self._confirm_event = None
            await self.broadcast("state", **self.snapshot())

    async def abort(self, hide_pill: bool = False) -> None:
        self._turn_gen += 1
        self._pending_barge_pcm = b""
        if self._confirm_event is not None:
            self._confirm_approved = False
            self._confirm_event.set()
        self._pending_confirm = None
        if self._choice_event is not None:
            self._choice_selection = None
            self._choice_event.set()
        self._pending_choice = None
        self._choice_raw_options = []
        if self._barge_watcher:
            await self._barge_watcher.abort()
            self._barge_watcher = None
        if self._mic:
            await self._mic.abort()
            self._mic = None
        if self._active_task and not self._active_task.done():
            self._active_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._active_task
        self._active_task = None
        await self._tts.abort()
        await self._desktop.abort()
        self.mic_level = 0.0
        if hide_pill:
            self.pill_visible = False
        self._hud.set_highlight(None)
        await self.broadcast("highlight", box=None)
        await self._set_state("idle")

    async def interrupt(self) -> dict[str, Any]:
        """Two-stage Esc: speaking/thinking/acting/confirm -> listening (keep open); else -> hide."""
        if self.state in ("speaking", "thinking", "acting", "confirm"):
            if self.audio_enabled:
                asyncio.create_task(play_earcon("cancel", device=self._tts.device, volume=self.tts_volume))
            await self.start_listening(clear_reply=False)
        else:
            await self.abort(hide_pill=True)
        return self.snapshot()

    async def toggle_pill(self) -> dict[str, Any]:
        if self.pill_visible:
            await self.abort(hide_pill=True)
        else:
            await self.show_pill(auto_listen=True)
        return self.snapshot()

    async def show_help(self) -> dict[str, Any]:
        res = await self._router.show_help(wake_name=self.wake_name, on_hud_change=self.broadcast_hud)
        self.last_reply = res.reply
        await self.broadcast("reply_delta", delta=res.reply, text=self.last_reply)
        if self.audio_enabled:
            async def _speak_short() -> None:
                with contextlib.suppress(Exception):
                    await self._tts.enqueue(res.reply)
                    await self._tts.finish()

            asyncio.create_task(_speak_short())
        return {"ok": True, "reply": res.reply, **self.hud_snapshot(), **self.snapshot()}

    async def show_pill(self, auto_listen: bool = True) -> dict[str, Any]:
        await self._stop_wake_loop()
        self.pill_visible = True
        await self.broadcast("state", **self.snapshot())
        if auto_listen:
            await self.start_listening()
        return self.snapshot()

    async def start_listening(self, clear_reply: bool = True) -> None:
        await self._stop_wake_loop()
        await self.abort(hide_pill=False)
        self.pill_visible = True
        self.last_user_text = ""
        self.last_error = ""
        if clear_reply:
            self.last_reply = ""
        await self.broadcast("state", **self.snapshot())
        gen = self._turn_gen
        self._active_task = asyncio.create_task(self._run_voice_loop(gen))

    async def ask_text(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        if self.state == "confirm" and self._choice_event is not None and self._pending_choice is not None:
            opts = self._choice_raw_options or self._pending_choice.get("options") or []
            act, _ = match_choice_selection(clean, opts)
            if act in ("select", "cancel"):
                await self.resolve_choice(text=clean)
                return
        if self.state == "confirm" and self._confirm_event is not None:
            if is_affirmative(clean):
                await self.resolve_confirm(True)
                return
            if is_negative(clean):
                await self.resolve_confirm(False)
                return
        await self._stop_wake_loop()
        await self.abort(hide_pill=False)
        self.pill_visible = True
        self.last_user_text = clean
        self.last_reply = ""
        self.last_error = ""
        gen = self._turn_gen
        self._active_task = asyncio.create_task(self._run_ask_then_listen(clean, gen))

    async def _system_prompt(self, user_text: str = "", cu_active: bool = False) -> str:
        if cu_active:
            return await self._desktop.build_system_prompt(BASE_SYSTEM_PROMPT, user_text=user_text)
        return BASE_SYSTEM_PROMPT

    async def _run_ask_then_listen(self, clean: str, gen: int) -> None:
        try:
            await self._run_text_turn(clean, gen)
            if self.pill_visible and gen == self._turn_gen:
                if await asyncio.to_thread(get_audio_pause_reason):
                    return
                if not self._pending_barge_pcm:
                    guard_s = 0.12 if self.aec_active else ECHO_TAIL_GUARD_S
                    await asyncio.sleep(guard_s)
                if self.pill_visible and gen == self._turn_gen:
                    await self._run_voice_loop(gen)
        except asyncio.CancelledError:
            raise
        finally:
            if gen == self._turn_gen and self.state != "idle":
                await self._set_state("idle")

    async def _run_voice_loop(self, gen: int) -> None:
        try:
            while self.pill_visible and gen == self._turn_gen:
                if pause_reason := await asyncio.to_thread(get_audio_pause_reason):
                    print(f"[milo.voice] auto-listening paused ({pause_reason})")
                    break
                source_target = self._aec.source_name if self.aec_active else None
                self._mic = MicListener(
                    transcriber=self._transcriber,
                    source_target=source_target,
                    vad_start_threshold=self.vad_sensitivity,
                    vad_silence_ms=self.vad_silence_ms,
                )
                initial_pcm = self._pending_barge_pcm
                self._pending_barge_pcm = b""
                if initial_pcm:
                    self.last_user_text = ""
                elif self.audio_enabled:
                    await play_earcon("listen", device=self._tts.device, volume=self.tts_volume)
                await self._set_state("listening")

                async def on_level(rms: float) -> None:
                    self.mic_level = rms
                    await self.broadcast("level", mic_level=round(rms, 4))

                async def on_transcript(text: str, is_final: bool) -> None:
                    self.last_user_text = text
                    await self.broadcast("transcript", text=text, final=is_final)

                async def on_error(msg: str) -> None:
                    self.last_error = msg
                    await self.broadcast("error", message=msg)

                transcript = await self._mic.run_turn(
                    on_level,
                    on_transcript,
                    on_error,
                    initial_pcm=initial_pcm,
                )
                self._mic = None
                self.mic_level = 0.0
                if not transcript.strip() or not self.pill_visible or gen != self._turn_gen:
                    break

                self.last_user_text = transcript.strip()
                self.last_reply = ""
                self.last_error = ""
                await self._run_text_turn(self.last_user_text, gen)

                if not self.pill_visible or gen != self._turn_gen:
                    break
                if not self._pending_barge_pcm:
                    guard_s = 0.12 if self.aec_active else ECHO_TAIL_GUARD_S
                    await asyncio.sleep(guard_s)
        except asyncio.CancelledError:
            raise
        finally:
            self._mic = None
            if gen == self._turn_gen and self.state != "idle":
                await self._set_state("idle")

    async def _run_text_turn(self, user_text: str, gen: int) -> None:
        cu_active = self.computer_use and collect_capabilities(llm_ok=self.llm_ok, tts_ok=self.tts_ok)["cu_ready"]
        max_iters = self.cu_max_steps if cu_active else 1
        barge_watcher: BargeInWatcher | None = None
        barge_task: asyncio.Task[bytes | None] | None = None
        is_external = self.model_backend == "external"
        spec = None if is_external else self._llm.current_spec
        chat_url = (
            f"{endpoint_v1_base(self.model_api_url)}/chat/completions"
            if is_external
            else f"{self._llm.base_url}/v1/chat/completions"
        )
        chat_headers = (
            {"Authorization": f"Bearer {self.model_api_key}"}
            if (is_external and self.model_api_key)
            else {}
        )

        def ensure_barge_watcher() -> None:
            nonlocal barge_watcher, barge_task
            if self.audio_enabled and self.aec_active and barge_task is None:
                barge_thresh = max(SILERO_BARGE_THRESH, min(0.75, self.vad_sensitivity + 0.10))
                barge_watcher = BargeInWatcher(self._aec.source_name, silero_threshold=barge_thresh)
                self._barge_watcher = barge_watcher
                barge_task = asyncio.create_task(barge_watcher.wait_for_speech())

        async def stop_barge_watcher() -> None:
            nonlocal barge_watcher, barge_task
            if barge_watcher:
                await barge_watcher.abort()
            if barge_task and not barge_task.done():
                barge_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await barge_task
            self._barge_watcher = None
            barge_watcher = None
            barge_task = None

        target_window: str | None = None
        exec_summary: dict[str, Any] | None = None
        obs: dict[str, Any] | None = None

        try:
            # 0. Deterministic Tier-0 Intent Router (<20 ms before 0.8B LLM)
            async def _on_route_announce(msg: str) -> None:
                self.last_reply = msg
                await self.broadcast("reply_delta", delta=msg, text=self.last_reply)
                if self.audio_enabled:
                    await self._tts.enqueue(msg)
                    ensure_barge_watcher()

            routed = await self._router.try_route(
                user_text,
                on_hud_change=self.broadcast_hud,
                on_announce=_on_route_announce,
            )
            if routed and routed.handled and (cu_active or not routed.requires_cu):
                if routed.choices:
                    selected = await self._await_choice_selection(
                        routed.choice_prompt or routed.reply,
                        routed.choices,
                        gen,
                    )
                    if gen != self._turn_gen:
                        return
                    if selected is not None:
                        res2 = await self._router.execute_catalog_hit(
                            selected,
                            force_new=bool(selected.get("force_new")),
                            on_announce=_on_route_announce,
                        )
                        reply_text = sanitize_user_reply(res2.reply, goal_met=res2.ok)
                        self.history.append({"role": "user", "content": user_text})
                        self.history.append({"role": "assistant", "content": reply_text})
                    else:
                        reply_text = "Cancelled."
                    self.last_reply = reply_text
                    await self.broadcast("reply_delta", delta=reply_text, text=self.last_reply)
                    if self.audio_enabled:
                        await self._tts.enqueue(reply_text)
                        ensure_barge_watcher()
                        await self._tts.finish()
                    return

                reply_text = sanitize_user_reply(routed.reply, goal_met=routed.ok)
                self.last_reply = reply_text
                await self.broadcast("reply_delta", delta=reply_text, text=self.last_reply)
                self.history.append({"role": "user", "content": user_text})
                self.history.append({"role": "assistant", "content": reply_text})
                if self.audio_enabled and reply_text != routed.announce:
                    await self._tts.enqueue(reply_text)
                    ensure_barge_watcher()
                if self.audio_enabled:
                    await self._tts.finish()
                return

            async with aiohttp.ClientSession() as session:
                for iteration in range(1, max_iters + 1):
                    if gen != self._turn_gen:
                        return
                    clause_buf = ClauseBuffer()
                    await self._set_state("thinking")

                    if iteration == 1:
                        if cu_active:
                            prompt, ranked_nodes, win_meta = await self._desktop.prepare_turn_context(
                                BASE_SYSTEM_PROMPT, user_text=user_text
                            )
                            tie = detect_ambiguous_ui_tie(
                                user_text,
                                ranked_nodes,
                                active_window=win_meta.get("active", ""),
                                active_window_class=win_meta.get("class", ""),
                            )
                            if tie:
                                reason_prefix, ui_opts = tie
                                choice_prompt = self._router.format_choice_prompt(ui_opts, label_prefix=reason_prefix)
                                selected_ui = await self._await_choice_selection(choice_prompt, ui_opts, gen)
                                if gen != self._turn_gen:
                                    return
                                if selected_ui is not None:
                                    await self._set_state("acting")
                                    ok_u, out_u = await self._desktop.execute_ui_choice(selected_ui)
                                    reply_ui = (
                                        f"Clicked {selected_ui.get('node_name') or 'control'}."
                                        if ok_u
                                        else sanitize_user_reply(out_u, goal_met=False)
                                    )
                                    self.history.append({"role": "user", "content": user_text})
                                    self.history.append({"role": "assistant", "content": reply_ui})
                                else:
                                    reply_ui = "Cancelled."
                                self.last_reply = reply_ui
                                await self.broadcast("reply_delta", delta=reply_ui, text=self.last_reply)
                                if self.audio_enabled:
                                    await self._tts.enqueue(reply_ui)
                                    ensure_barge_watcher()
                                    await self._tts.finish()
                                return
                        else:
                            prompt = BASE_SYSTEM_PROMPT
                        messages: list[dict[str, Any]] = [{"role": "system", "content": prompt}]
                        if cu_active:
                            messages.extend(self._desktop.few_shot_messages())
                            messages.extend(self.history[-4:])
                        else:
                            messages.extend(self.history[-6:])
                        messages.append({"role": "user", "content": user_text})
                    else:
                        assert exec_summary is not None and obs is not None
                        messages = self._desktop.build_verify_messages(user_text, exec_summary, obs)

                    payload: dict[str, Any] = {
                        "model": self.current_model,
                        "messages": messages,
                        "temperature": 0.0 if cu_active else 0.1,
                        "top_k": 50,
                        "repeat_penalty": 1.1,
                        "max_tokens": 256,
                        "stream": True,
                    }
                    if spec and spec.no_think:
                        payload["chat_template_kwargs"] = {"enable_thinking": False}
                    if cu_active and iteration < max_iters:
                        payload["tools"] = self._desktop.tools_schema()

                    iter_reply = ""
                    tool_args_buf = ""
                    self.last_reply = ""
                    stream_tts_live = iteration == 1

                    async with session.post(
                        chat_url,
                        json=payload,
                        headers=chat_headers,
                        timeout=aiohttp.ClientTimeout(total=30),
                    ) as resp:
                        resp.raise_for_status()
                        self.llm_ok = True
                        async for raw_line in resp.content:
                            if gen != self._turn_gen:
                                return
                            if barge_task and barge_task.done():
                                break
                            line = raw_line.decode("utf-8", errors="replace").strip()
                            if not line.startswith("data:"):
                                continue
                            data_str = line[5:].strip()
                            if data_str == "[DONE]":
                                break
                            chunk = json.loads(data_str)
                            delta_obj = chunk["choices"][0].get("delta", {})
                            for tc in delta_obj.get("tool_calls") or []:
                                fn = tc.get("function") or {}
                                if fn.get("arguments"):
                                    tool_args_buf += str(fn["arguments"])
                            delta = delta_obj.get("content") or ""
                            if not delta:
                                continue
                            iter_reply += delta
                            self.last_reply = iter_reply
                            await self.broadcast("reply_delta", delta=delta, text=self.last_reply)
                            if self.audio_enabled and stream_tts_live:
                                for clause in clause_buf.push(delta):
                                    if not (cu_active and clause.lstrip().startswith("{")):
                                        await self._tts.enqueue(clause)
                                        ensure_barge_watcher()

                    if barge_task and barge_task.done():
                        pre_roll = barge_task.result() if not barge_task.cancelled() else None
                        if pre_roll:
                            await self._tts.abort()
                            if self.audio_enabled:
                                asyncio.create_task(play_earcon("cancel", device=self._tts.device, volume=self.tts_volume))
                            self._pending_barge_pcm = pre_roll
                            return

                    plan: dict[str, Any] | None = None
                    if tool_args_buf.strip() and cu_active:
                        with contextlib.suppress(json.JSONDecodeError):
                            parsed_args = json.loads(tool_args_buf)
                            if isinstance(parsed_args, dict):
                                plan = parsed_args

                    if plan is not None:
                        # Tiered Policy Engine (Green / Yellow / Red)
                        win_info = await self._desktop.get_active_window_info()
                        tier, reason = assess_plan_risk(
                            plan,
                            active_window_class=win_info["class"],
                            active_window_desc=win_info["desc"],
                            active_window_title=win_info["title"],
                            bind_descriptions=self._desktop.bind_descriptions(),
                        )
                        if tier == "red" or (tier == "yellow" and self.confirm_yellow):
                            approved = await self._await_destructive_confirm(reason, plan, gen)
                            if not approved:
                                self.last_reply = "Action cancelled."
                                await self.broadcast("reply_delta", delta=self.last_reply, text=self.last_reply)
                                if self.audio_enabled:
                                    await self._tts.enqueue(self.last_reply)
                                break

                        say_text = str(plan.get("say") or "").strip()
                        if tier == "yellow" and not say_text:
                            say_text = f"{reason}."
                        if say_text and not self.last_reply:
                            self.last_reply = say_text
                            await self.broadcast("reply_delta", delta=say_text, text=self.last_reply)
                        if tier == "yellow" and say_text and self.audio_enabled:
                            await self._tts.enqueue(say_text)
                            ensure_barge_watcher()
                        await self._set_state("acting")
                        await asyncio.sleep(0.06)
                        if gen != self._turn_gen:
                            return
                        exec_summary = await self._desktop.execute_plan(
                            plan,
                            self.broadcast,
                            None,
                            user_text=user_text,
                            initial_window=target_window,
                            on_hud_change=self.broadcast_hud,
                        )
                        target_window = exec_summary.get("target_window") or target_window
                        if gen != self._turn_gen:
                            return
                        # Fast Tier-0 verbs (weather, web_search, open_url, HUD) and overlay keybinds
                        # complete directly without a slow background-window vision round-trip.
                        acts = [r["action"] for r in exec_summary.get("results", [])]
                        direct_reply = str(exec_summary.get("direct_reply") or "").strip()
                        tier0_only = bool(acts) and all(
                            a in ("weather", "web_search", "open_url", "hud_card", "hud_clear", "launch")
                            for a in acts
                        ) and any(a in ("weather", "web_search", "open_url", "hud_card", "hud_clear") for a in acts)
                        fast_complete = tier0_only or bool(exec_summary.get("used_bind"))
                        if fast_complete and not exec_summary.get("any_failed", False):
                            final_msg = sanitize_user_reply(direct_reply or say_text or "Done.", goal_met=True)
                            self.last_reply = final_msg
                            await self.broadcast("reply_delta", delta=final_msg, text=self.last_reply)
                            self.history.append({"role": "user", "content": user_text})
                            self.history.append({"role": "assistant", "content": final_msg})
                            if self.audio_enabled and tier != "yellow":
                                await self._tts.enqueue(final_msg)
                                ensure_barge_watcher()
                            break

                        await asyncio.sleep(0.18)
                        if gen != self._turn_gen:
                            return
                        obs = await self._desktop.observe_target(
                            target_window,
                            allow_vision=not exec_summary.get("any_failed", False),
                            crop_max_px=self.cu_crop_max_px,
                        )
                        if obs.get("privacy_blocked"):
                            priv_msg = str(obs.get("privacy_message") or "I don't look at password managers.")
                            self.last_reply = priv_msg
                            await self.broadcast("reply_delta", delta=priv_msg, text=self.last_reply)
                            self.history.append({"role": "user", "content": user_text})
                            self.history.append({"role": "assistant", "content": priv_msg})
                            if self.audio_enabled:
                                await self._tts.enqueue(priv_msg)
                                ensure_barge_watcher()
                            break

                        # Deterministic hyprctl window confirmation: if only launch/focus/workspace ran cleanly
                        # without typing or click_ui, skip Vision Verify!
                        window_only = bool(acts) and all(a in ("launch", "focus", "workspace", "wait_ms") for a in acts)
                        if window_only and not exec_summary.get("any_failed", False) and obs.get("target_class"):
                            final_msg = sanitize_user_reply(say_text or "Done.", goal_met=True)
                            self.last_reply = final_msg
                            await self.broadcast("reply_delta", delta=final_msg, text=self.last_reply)
                            self.history.append({"role": "user", "content": user_text})
                            self.history.append({"role": "assistant", "content": final_msg})
                            if self.audio_enabled and tier != "yellow":
                                await self._tts.enqueue(final_msg)
                                ensure_barge_watcher()
                            break

                        await self.broadcast(
                            "cu_verify",
                            iteration=iteration,
                            tier=obs["tier"],
                            obs_ms=obs["obs_ms"],
                            any_failed=exec_summary.get("any_failed", False),
                            target=obs["target_desc"],
                        )
                        continue

                    # No tool call -> final spoken answer
                    if iteration > 1 and self.last_reply:
                        formatted = format_verify_reply(self.last_reply)
                        self.last_reply = formatted
                        await self.broadcast("reply_delta", delta=formatted, text=self.last_reply)
                        if self.audio_enabled:
                            await self._tts.enqueue(formatted)
                            ensure_barge_watcher()
                    else:
                        tail = clause_buf.flush()
                        if self.audio_enabled and tail and not (cu_active and tail.lstrip().startswith("{")):
                            await self._tts.enqueue(tail)
                            ensure_barge_watcher()

                    if self.last_reply:
                        self.history.append({"role": "user", "content": user_text})
                        self.history.append({"role": "assistant", "content": self.last_reply})
                    break

            if self.audio_enabled:
                if barge_task is not None:
                    finish_task = asyncio.create_task(self._tts.finish())
                    done, pending = await asyncio.wait(
                        {finish_task, barge_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if barge_task in done and not barge_task.cancelled():
                        pre_roll = barge_task.result()
                        if pre_roll:
                            finish_task.cancel()
                            with contextlib.suppress(asyncio.CancelledError):
                                await finish_task
                            await self._tts.abort()
                            if self.audio_enabled:
                                asyncio.create_task(play_earcon("cancel", device=self._tts.device, volume=self.tts_volume))
                            self._pending_barge_pcm = pre_roll
                            return
                    if finish_task in pending:
                        await finish_task
                else:
                    await self._tts.finish()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = str(exc)
            await self.broadcast("error", message=str(exc))
        finally:
            await stop_barge_watcher()


def create_app(daemon: MiloDaemon, auth_token: str | None = None) -> web.Application:
    expected_token = auth_token or daemon.auth_token
    allowed_origins = {f"http://{MILO_HOST}:{MILO_PORT}", f"http://localhost:{MILO_PORT}"}

    @web.middleware
    async def security_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
        origin = request.headers.get("Origin")
        if origin and origin not in allowed_origins:
            return web.json_response({"error": "forbidden origin"}, status=403)
        if request.method == "POST":
            auth_header = request.headers.get("Authorization", "")
            if not hmac.compare_digest(auth_header, f"Bearer {expected_token}"):
                return web.json_response({"error": "unauthorized"}, status=401)
        return await handler(request)

    app = web.Application(middlewares=[security_middleware])

    async def get_status(_: web.Request) -> web.Response:
        await daemon.refresh_health()
        return web.json_response(daemon.snapshot())

    async def post_toggle(_: web.Request) -> web.Response:
        return web.json_response(await daemon.toggle_pill())

    async def post_prefs(request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        try:
            return web.json_response(await daemon.update_prefs(body if isinstance(body, dict) else {}))
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def post_model(request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        req_backend = str(body.get("model_backend") or body.get("backend") or "").strip().lower()
        if req_backend in ("external", "openai"):
            url = str(body.get("model_api_url") or body.get("url") or "").strip()
            name = str(body.get("model_api_name") or body.get("model") or "").strip()
            raw_key = body.get("model_api_key") if "model_api_key" in body else body.get("api_key")
            api_key = str(raw_key) if raw_key is not None else None
            clear_key = bool(body.get("clear_model_api_key", False))
            ok, msg, snap = await daemon.switch_external_model(
                url, name, api_key=api_key, clear_api_key=clear_key
            )
            return web.json_response({"ok": ok, "message": msg, **snap}, status=(200 if ok else 400))

        model_id = str(body.get("model_id", "")).strip()
        ok, msg, snap = await daemon.switch_model(model_id)
        return web.json_response({"ok": ok, "message": msg, **snap}, status=(200 if ok else 400))

    async def post_model_test(request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        url = str(body.get("model_api_url") or body.get("url") or daemon.model_api_url or "").strip()
        name = str(body.get("model_api_name") or body.get("model") or daemon.model_api_name or "").strip()
        raw_key = body.get("model_api_key") if "model_api_key" in body else body.get("api_key")
        api_key = str(raw_key).strip() if raw_key is not None else ""
        if not api_key and daemon.model_api_key:
            _, clean_u, _ = validate_model_api_url(url)
            if clean_u and clean_u == daemon.model_api_url:
                api_key = daemon.model_api_key
        ok_u, _, err_u = validate_model_api_url(url)
        if not ok_u:
            return web.json_response({"ok": False, "message": err_u, "models": []}, status=400)
        res = await test_external_model_connection(url, model=name, api_key=api_key)
        return web.json_response(res, status=200)

    async def post_restart(_: web.Request) -> web.Response:
        return web.json_response(await daemon.restart_runtime())

    async def post_hud_clear(_: web.Request) -> web.Response:
        cleared = daemon._hud.clear()
        await daemon.broadcast_hud()
        return web.json_response({"cleared": cleared, **daemon.hud_snapshot()})

    async def post_help(_: web.Request) -> web.Response:
        return web.json_response(await daemon.show_help())

    async def get_hud_cards(_: web.Request) -> web.Response:
        return web.json_response(daemon.hud_snapshot())

    async def post_hud_card(request: web.Request) -> web.Response:
        body = await request.json()
        card = daemon._hud.add_card(
            kind=str(body.get("kind", "card")),
            title=str(body.get("title", "")),
            body=str(body.get("body", "")),
            html=str(body.get("html", "")),
            url=str(body.get("url", "")),
            desc=str(body.get("desc", "")),
            card_id=body.get("id"),
            x=body.get("x"),
            y=body.get("y"),
            ttl=body.get("ttl"),
        )
        await daemon.broadcast_hud()
        return web.json_response({"card": card, **daemon.hud_snapshot()})

    async def post_hud_dismiss(request: web.Request) -> web.Response:
        body = await request.json()
        cid = str(body.get("id", "")).strip()
        ok = daemon._hud.dismiss(cid)
        await daemon.broadcast_hud()
        return web.json_response({"dismissed": ok, "id": cid, **daemon.hud_snapshot()})

    async def post_hud_highlight(request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        box = body.get("box", body) if isinstance(body, dict) else None
        if box and all(k in box for k in ("x", "y", "w", "h")):
            clean_box = {
                "x": int(box["x"]),
                "y": int(box["y"]),
                "w": int(box["w"]),
                "h": int(box["h"]),
                "label": str(box.get("label", "")),
            }
        else:
            clean_box = None
        daemon._hud.set_highlight(clean_box)
        await daemon.broadcast("highlight", box=clean_box)
        return web.json_response({"highlight": clean_box})

    async def post_ask(request: web.Request) -> web.Response:
        body = await request.json()
        await daemon.ask_text(str(body.get("text", "")))
        return web.json_response(daemon.snapshot())

    async def post_listen(_: web.Request) -> web.Response:
        await daemon.start_listening()
        return web.json_response(daemon.snapshot())

    async def post_commit(_: web.Request) -> web.Response:
        if daemon._mic:
            daemon._mic.request_commit()
        return web.json_response(daemon.snapshot())

    async def post_interrupt(_: web.Request) -> web.Response:
        return web.json_response(await daemon.interrupt())

    async def post_abort(request: web.Request) -> web.Response:
        hide = False
        keep_open = False
        if request.can_read_body:
            with contextlib.suppress(Exception):
                body = await request.json()
                hide = bool(body.get("hide", False))
                keep_open = bool(body.get("keep_open", False))
        if keep_open:
            await daemon.start_listening(clear_reply=False)
        else:
            await daemon.abort(hide_pill=hide)
        return web.json_response(daemon.snapshot())

    async def post_confirm(request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        approved = bool(body.get("approved", False))
        return web.json_response(await daemon.resolve_confirm(approved))

    async def post_choice(request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        idx = int(body["index"]) if "index" in body and body["index"] is not None else None
        approved = bool(body["approved"]) if "approved" in body and body["approved"] is not None else None
        text = str(body.get("text") or "").strip()
        return web.json_response(await daemon.resolve_choice(index=idx, approved=approved, text=text))

    async def post_tts_test(request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        text = str(body.get("text") or "Hi, I am Milo!").strip() or "Hi, I am Milo!"
        override: dict[str, Any] | None = None
        cfg_keys = ("backend", "url", "model", "voice", "api_key", "volume")
        if any(k in body for k in cfg_keys):
            override = {k: body[k] for k in cfg_keys if k in body and body[k] is not None}
        elif any(k in body for k in ("tts_backend", "tts_url", "tts_model", "tts_voice", "tts_api_key", "tts_volume")):
            override = {
                k.removeprefix("tts_"): body[k]
                for k in ("tts_backend", "tts_url", "tts_model", "tts_voice", "tts_api_key", "tts_volume")
                if k in body and body[k] is not None
            }
        result = await daemon._tts.speak_test(text=text, override_config=override)
        return web.json_response({**result, "tts_config": daemon._tts.config_dict()})

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        daemon._ws_clients.add(ws)
        await ws.send_str(json.dumps({"type": "state", **daemon.snapshot()}))
        await ws.send_str(json.dumps({"type": "hud_state", **daemon.hud_snapshot()}))
        try:
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    data = json.loads(msg.data)
                    kind = data.get("type")
                    if kind == "ask":
                        await daemon.ask_text(data.get("text", ""))
                    elif kind == "listen":
                        await daemon.start_listening()
                    elif kind == "commit" and daemon._mic:
                        daemon._mic.request_commit()
                    elif kind == "interrupt":
                        await daemon.interrupt()
                    elif kind == "abort":
                        await daemon.abort(hide_pill=bool(data.get("hide", False)))
                    elif kind == "prefs":
                        await daemon.update_prefs(data.get("prefs", data))
                    elif kind == "confirm":
                        await daemon.resolve_confirm(bool(data.get("approved", False)))
                    elif kind == "choice":
                        idx = int(data["index"]) if "index" in data and data["index"] is not None else None
                        app_v = bool(data["approved"]) if "approved" in data and data["approved"] is not None else None
                        await daemon.resolve_choice(index=idx, approved=app_v, text=str(data.get("text") or ""))
        finally:
            daemon._ws_clients.discard(ws)
        return ws

    async def sse_handler(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "text/event-stream",
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
            },
        )
        await resp.prepare(request)
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=128)
        daemon._sse_clients.add(q)
        try:
            await resp.write(f"data: {json.dumps({'type': 'state', **daemon.snapshot()})}\n\n".encode("utf-8"))
            await resp.write(f"data: {json.dumps({'type': 'hud_state', **daemon.hud_snapshot()})}\n\n".encode("utf-8"))
            while True:
                msg = await q.get()
                await resp.write(f"data: {msg}\n\n".encode("utf-8"))
        except (asyncio.CancelledError, ConnectionResetError, aiohttp.ClientConnectionResetError):
            pass
        finally:
            daemon._sse_clients.discard(q)
        return resp

    # LOCKED API CONTRACT routes
    app.router.add_get("/status", get_status)
    app.router.add_post("/toggle", post_toggle)
    app.router.add_post("/prefs", post_prefs)
    app.router.add_post("/model", post_model)
    app.router.add_post("/model/test", post_model_test)
    app.router.add_post("/hud/clear", post_hud_clear)
    app.router.add_post("/restart", post_restart)

    # HUD & interactive endpoints
    app.router.add_get("/hud/cards", get_hud_cards)
    app.router.add_post("/hud/card", post_hud_card)
    app.router.add_post("/hud/dismiss", post_hud_dismiss)
    app.router.add_post("/hud/highlight", post_hud_highlight)
    app.router.add_post("/ask", post_ask)
    app.router.add_post("/listen", post_listen)
    app.router.add_post("/commit", post_commit)
    app.router.add_post("/interrupt", post_interrupt)
    app.router.add_post("/abort", post_abort)
    app.router.add_post("/confirm", post_confirm)
    app.router.add_post("/choice", post_choice)
    app.router.add_post("/help", post_help)
    app.router.add_post("/tts/test", post_tts_test)
    app.router.add_get("/events", sse_handler)
    app.router.add_get("/ws", ws_handler)
    return app


def main() -> None:
    ensure_runtime_dir()
    auth_token = write_session_token()
    daemon = MiloDaemon(auth_token=auth_token)
    sock_path = str(get_events_sock_path())

    async def handle_unix_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        daemon._unix_writers.add(writer)
        try:
            for payload in (
                {"type": "state", **daemon.snapshot()},
                {"type": "hud_state", **daemon.hud_snapshot()},
            ):
                writer.write((json.dumps(payload) + "\n").encode("utf-8"))
            await writer.drain()
            while await reader.read(1024):
                pass
        except Exception:
            pass
        finally:
            daemon._unix_writers.discard(writer)
            with contextlib.suppress(Exception):
                writer.close()

    async def on_startup(_: web.Application) -> None:
        Path(sock_path).parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.unlink(sock_path)
        daemon._unix_server = await asyncio.start_unix_server(handle_unix_client, path=sock_path)
        with contextlib.suppress(OSError):
            os.chmod(sock_path, 0o600)
        await daemon.start_services()

    async def on_cleanup(_: web.Application) -> None:
        await daemon.stop_services()
        srv = getattr(daemon, "_unix_server", None)
        if srv:
            srv.close()
            await srv.wait_closed()
        with contextlib.suppress(OSError):
            os.unlink(sock_path)

    app = create_app(daemon, auth_token=auth_token)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    print(f"Milo daemon listening on http://{MILO_HOST}:{MILO_PORT} and {sock_path}")
    web.run_app(app, host=MILO_HOST, port=MILO_PORT, print=None)


if __name__ == "__main__":
    main()
