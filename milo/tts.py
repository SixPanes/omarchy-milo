"""Pluggable clause-streaming TTS (OpenAI-compatible / Piper / espeak-ng / spd-say) + earcons."""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import re
import shutil
import struct
import tempfile
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import aiohttp
import numpy as np

TTS_BACKENDS = ("auto", "openai", "piper", "espeak", "off")
DEFAULT_TTS_BACKEND = os.environ.get("MILO_TTS_BACKEND", "auto")
DEFAULT_TTS_URL = os.environ.get("MILO_TTS_URL", "http://127.0.0.1:8888/v1")
DEFAULT_TTS_MODEL = os.environ.get("MILO_TTS_MODEL", "phonon35m")
DEFAULT_TTS_VOICE = os.environ.get("MILO_TTS_VOICE", "alloy")
DEFAULT_TTS_API_KEY = os.environ.get("MILO_TTS_API_KEY", "")
LLAMA_URL = os.environ.get("MILO_LLAMA_URL", "http://127.0.0.1:41100")

_CLAUSE_RE = re.compile(r"([.!?\n]+|[,;:]\s+)")


class ClauseBuffer:
    """Accumulates streaming text deltas and emits speakable clauses early."""

    def __init__(self, min_soft_chars: int = 36) -> None:
        self._buf = ""
        self._min_soft_chars = min_soft_chars

    def push(self, delta: str) -> list[str]:
        if not delta:
            return []
        self._buf += delta
        clauses: list[str] = []
        while True:
            match = _CLAUSE_RE.search(self._buf)
            if not match:
                break
            sep = match.group(1)
            end = match.end()
            if sep[0] in ",;:" and end < self._min_soft_chars:
                next_match = _CLAUSE_RE.search(self._buf, end)
                if not next_match:
                    break
                end = next_match.end()
            chunk = self._buf[:end].strip()
            self._buf = self._buf[end:]
            if chunk:
                clauses.append(chunk)
        return clauses

    def flush(self) -> str | None:
        tail = self._buf.strip()
        self._buf = ""
        return tail or None

    def clear(self) -> None:
        self._buf = ""


def clean_for_speech(text: str) -> str:
    """Strip markdown/code/JSON wrappers so TTS reads natural prose."""
    text = re.sub(r"```[\s\S]*?```", "", text)
    text = re.sub(r"\{[^{}]*\"action\"[^{}]*\}", "", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def clamp_tts_volume(vol: float) -> float:
    return round(max(0.2, min(1.5, float(vol))), 2)


def normalize_tts_backend(backend: str | None) -> str:
    low = (backend or "auto").strip().lower()
    if low == "phonon":
        return "auto"
    if low == "lfm3":
        return "openai"
    return low if low in TTS_BACKENDS else "auto"


def normalize_tts_urls(base_url: str | None) -> tuple[str, str]:
    """Return (models_url, speech_url) accepting either http://host:port or http://host:port/v1."""
    raw = (base_url or DEFAULT_TTS_URL).strip().rstrip("/")
    if not raw:
        raw = DEFAULT_TTS_URL.rstrip("/")
    if raw.endswith("/audio/speech"):
        return raw[: -len("/audio/speech")] + "/models", raw
    if raw.endswith("/v1"):
        return f"{raw}/models", f"{raw}/audio/speech"
    return f"{raw}/v1/models", f"{raw}/v1/audio/speech"


def find_piper_binary() -> str | None:
    return shutil.which("piper") or shutil.which("piper-tts")


def find_piper_model() -> str | None:
    if env := os.environ.get("MILO_PIPER_MODEL"):
        if os.path.isfile(env):
            return env
    search_dirs = [
        Path.home() / ".local" / "share" / "piper",
        Path.home() / ".local" / "share" / "milo" / "piper",
        Path.home() / ".cache" / "milo" / "piper",
        Path("/usr/share/piper-voices"),
        Path("/usr/share/piper"),
    ]
    for d in search_dirs:
        if d.is_dir():
            matches = sorted(d.rglob("*.onnx"))
            if matches:
                return str(matches[0])
    return None


def find_espeak_binary() -> str | None:
    return shutil.which("espeak-ng") or shutil.which("espeak")


def find_spd_say_binary() -> str | None:
    return shutil.which("spd-say")


def probe_tts_binaries() -> dict[str, Any]:
    return {
        "piper_installed": bool(find_piper_binary()),
        "piper_model": find_piper_model(),
        "espeak_installed": bool(find_espeak_binary()),
        "spd_say_installed": bool(find_spd_say_binary()),
    }


def synthesize_earcon_pcm(kind: str = "wake", sample_rate: int = 24000, volume: float = 1.0) -> bytes:
    """Synthesize a crisp 40 ms warm PCM16 earcon (rising chime on wake/listen, soft tick on cancel)."""
    duration_s = 0.040
    n_samples = int(sample_rate * duration_s)
    f0, f1 = (523.25, 698.46) if kind in ("wake", "listen") else (493.88, 329.63)
    gain = 0.16 * clamp_tts_volume(volume)
    phase = 0.0
    frames = bytearray(n_samples * 2)
    for i in range(n_samples):
        t = i / max(1, n_samples - 1)
        freq = f0 + (f1 - f0) * t
        env = math.sin(math.pi * t) ** 1.25
        phase += 2.0 * math.pi * freq / sample_rate
        sample = (0.85 * math.sin(phase) + 0.15 * math.sin(2.0 * phase)) * env * gain
        val = max(-32767, min(32767, int(sample * 32767.0)))
        struct.pack_into("<h", frames, i * 2, val)
    return bytes(frames)


async def play_earcon(kind: str = "wake", device: str | None = None, volume: float = 1.0) -> None:
    """Play a 40 ms warm synthesized earcon via paplay --raw without temp files."""
    pcm = synthesize_earcon_pcm(kind=kind, volume=volume)
    cmd = [
        "paplay",
        "--client-name=milo-earcon",
        "--raw",
        "--rate=24000",
        "--channels=1",
        "--format=s16le",
    ]
    if device:
        cmd.append(f"--device={device}")
    cmd.append("-")
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.communicate(input=pcm), timeout=1.5)
    except Exception:
        pass


def scale_wav_volume(wav_bytes: bytes, volume: float) -> bytes:
    """Scale standard 16-bit PCM WAV amplitude smoothly for tts_volume (0.2..1.5)."""
    vol = clamp_tts_volume(volume)
    if abs(vol - 1.0) < 1e-3 or len(wav_bytes) <= 44 or wav_bytes[:4] != b"RIFF":
        return wav_bytes
    idx = wav_bytes.find(b"data")
    if idx == -1 or idx + 8 > len(wav_bytes):
        return wav_bytes
    header = wav_bytes[: idx + 8]
    pcm_raw = wav_bytes[idx + 8 :]
    even_len = len(pcm_raw) - (len(pcm_raw) % 2)
    if even_len <= 0:
        return wav_bytes
    arr = np.frombuffer(pcm_raw[:even_len], dtype=np.int16).astype(np.float32) * vol
    scaled = np.clip(arr, -32768.0, 32767.0).astype(np.int16).tobytes()
    return header + scaled + pcm_raw[even_len:]


async def check_openai_tts_health(url: str = DEFAULT_TTS_URL, api_key: str = "") -> bool:
    models_url, _ = normalize_tts_urls(url)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                models_url,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=1.5),
            ) as resp:
                return resp.status == 200
    except Exception:
        return False


async def check_tts_health(
    backend: str = DEFAULT_TTS_BACKEND,
    url: str = DEFAULT_TTS_URL,
    api_key: str = "",
) -> bool:
    """Check whether configured (or auto-fallback) TTS backend is ready to speak."""
    mode = normalize_tts_backend(backend)
    if mode == "off":
        return False
    if mode == "openai":
        return await check_openai_tts_health(url, api_key)
    if mode == "piper":
        return bool(find_piper_binary() and find_piper_model())
    if mode == "espeak":
        return bool(find_espeak_binary())
    # auto mode: OpenAI-compatible -> piper -> espeak-ng -> spd-say
    if await check_openai_tts_health(url, api_key):
        return True
    if find_piper_binary() and find_piper_model():
        return True
    if find_espeak_binary() or find_spd_say_binary():
        return True
    return False


class AdaptiveTTS:
    """Pluggable sequential TTS engine: auto | openai | piper | espeak | off."""

    def __init__(
        self,
        backend: str = DEFAULT_TTS_BACKEND,
        url: str = DEFAULT_TTS_URL,
        model: str = DEFAULT_TTS_MODEL,
        voice: str = DEFAULT_TTS_VOICE,
        api_key: str = DEFAULT_TTS_API_KEY,
        device: str | None = None,
        volume: float = 1.0,
        engine: str | None = None,
        on_state: Callable[[bool], Awaitable[None]] | None = None,
    ) -> None:
        self.backend = normalize_tts_backend(engine or backend)
        self.url = (url or DEFAULT_TTS_URL).strip() or DEFAULT_TTS_URL
        self.model = (model or DEFAULT_TTS_MODEL).strip() or DEFAULT_TTS_MODEL
        self.voice = (voice or DEFAULT_TTS_VOICE).strip() or DEFAULT_TTS_VOICE
        self.api_key = (api_key or "").strip()
        self.device = device
        self.volume = clamp_tts_volume(volume)
        self._on_state = on_state
        self._queue: asyncio.Queue[tuple[int, str | None]] = asyncio.Queue()
        self._worker_task: asyncio.Task[None] | None = None
        self._play_proc: asyncio.subprocess.Process | None = None
        self._synth_task: asyncio.Task[tuple[str, bytes | None]] | None = None
        self._gen = 0
        self._speaking = False
        self._openai_down_until = 0.0
        self.last_used_backend: str = ""

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def configure(
        self,
        *,
        backend: str | None = None,
        url: str | None = None,
        model: str | None = None,
        voice: str | None = None,
        api_key: str | None = None,
        volume: float | None = None,
    ) -> None:
        if backend is not None:
            self.backend = normalize_tts_backend(backend)
            self._openai_down_until = 0.0
        if url is not None and url.strip():
            self.url = url.strip()
            self._openai_down_until = 0.0
        if model is not None and model.strip():
            self.model = model.strip()
        if voice is not None and voice.strip():
            self.voice = voice.strip()
        if api_key is not None:
            self.api_key = api_key.strip()
        if volume is not None:
            self.volume = clamp_tts_volume(volume)

    def config_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "url": self.url,
            "model": self.model,
            "voice": self.voice,
            "volume": self.volume,
        }

    def start(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            gen = self._gen
            self._worker_task = asyncio.create_task(self._run_worker(gen))

    async def enqueue(self, text: str) -> None:
        if self.backend == "off":
            return
        cleaned = clean_for_speech(text)
        if not cleaned:
            return
        self.start()
        await self._queue.put((self._gen, cleaned))

    async def finish(self) -> None:
        if self._worker_task and not self._worker_task.done():
            await self._queue.put((self._gen, None))
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task

    async def abort(self) -> None:
        self._gen += 1
        while not self._queue.empty():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._queue.get_nowait()
        if self._synth_task and not self._synth_task.done():
            self._synth_task.cancel()
        if self._play_proc and self._play_proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._play_proc.kill()
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task
        self._worker_task = None
        await self._set_speaking(False)

    async def _set_speaking(self, active: bool) -> None:
        if self._speaking != active:
            self._speaking = active
            if self._on_state:
                await self._on_state(active)

    async def _synthesize(self, session: aiohttp.ClientSession, text: str) -> bytes:
        """Synthesize via OpenAI-compatible HTTP endpoint (kept patch-compatible for unit tests)."""
        _, speech_url = normalize_tts_urls(self.url)
        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        async def _post(voice_name: str) -> tuple[int, bytes, str]:
            payload = {
                "model": self.model,
                "voice": voice_name,
                "input": text,
                "response_format": "wav",
            }
            async with session.post(
                speech_url,
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                raw = await resp.read()
                err_txt = raw.decode("utf-8", errors="replace") if resp.status >= 400 else ""
                return resp.status, raw, err_txt

        status, raw, err_txt = await _post(self.voice)
        # Phonon35M without --openai-voices rejects 'alloy'; transparently retry 'default'
        if status == 400 and self.voice == "alloy" and "unknown voice" in err_txt.lower():
            status, raw, err_txt = await _post("default")
        if status >= 400:
            raise RuntimeError(f"OpenAI TTS HTTP {status}: {err_txt[:160]}")
        return raw

    async def _synthesize_piper(self, text: str) -> bytes:
        piper_bin = find_piper_binary()
        piper_model = find_piper_model()
        if not piper_bin or not piper_model:
            raise RuntimeError("piper binary or voice .onnx model not available")
        fd, out_wav = tempfile.mkstemp(prefix="milo-piper-", suffix=".wav")
        os.close(fd)
        try:
            proc = await asyncio.create_subprocess_exec(
                piper_bin,
                "--model",
                piper_model,
                "--output_file",
                out_wav,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, err = await asyncio.wait_for(proc.communicate(input=text.encode("utf-8")), timeout=15.0)
            if proc.returncode != 0 or not os.path.exists(out_wav):
                raise RuntimeError(f"piper rc={proc.returncode}: {err.decode('utf-8', 'replace').strip()}")
            return Path(out_wav).read_bytes()
        finally:
            with contextlib.suppress(OSError):
                os.unlink(out_wav)

    async def _synthesize_espeak(self, text: str) -> bytes:
        espeak_bin = find_espeak_binary()
        if not espeak_bin:
            raise RuntimeError("espeak-ng/espeak not installed")
        proc = await asyncio.create_subprocess_exec(
            espeak_bin,
            "--stdout",
            text,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout=10.0)
        if proc.returncode != 0 or not out:
            raise RuntimeError(f"espeak rc={proc.returncode}: {err.decode('utf-8', 'replace').strip()}")
        return out

    async def _play_spd_say(self, text: str, gen: int) -> None:
        spd_bin = find_spd_say_binary()
        if not spd_bin or gen != self._gen:
            return
        self._play_proc = await asyncio.create_subprocess_exec(
            spd_bin,
            "--wait",
            text,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await self._play_proc.communicate()
        self._play_proc = None

    async def _resolve_audio(
        self,
        session: aiohttp.ClientSession,
        text: str,
        *,
        cfg: dict[str, Any] | None = None,
    ) -> tuple[str, bytes | None]:
        mode = normalize_tts_backend(cfg.get("backend") if cfg else self.backend)
        if mode == "off":
            return "off", None

        orig = self.config_dict()
        orig_key = self.api_key
        if cfg:
            self.configure(
                backend=cfg.get("backend"),
                url=cfg.get("url"),
                model=cfg.get("model"),
                voice=cfg.get("voice"),
                api_key=cfg.get("api_key"),
                volume=cfg.get("volume"),
            )
        try:
            if mode == "openai":
                wav = await self._synthesize(session, text)
                return "openai", wav
            if mode == "piper":
                wav = await self._synthesize_piper(text)
                return "piper", wav
            if mode == "espeak":
                wav = await self._synthesize_espeak(text)
                return "espeak", wav

            # mode == "auto": OpenAI -> piper -> espeak-ng -> spd-say
            now = time.monotonic()
            if now >= self._openai_down_until:
                try:
                    wav = await self._synthesize(session, text)
                    return "openai", wav
                except Exception as exc:
                    self._openai_down_until = now + 8.0
                    print(f"[milo.tts] OpenAI endpoint unavailable ({exc}); falling back locally")

            if find_piper_binary() and find_piper_model():
                with contextlib.suppress(Exception):
                    return "piper", await self._synthesize_piper(text)
            if find_espeak_binary():
                with contextlib.suppress(Exception):
                    return "espeak", await self._synthesize_espeak(text)
            if find_spd_say_binary():
                return "spd-say", None
            raise RuntimeError("No TTS backend available (OpenAI endpoint down; piper/espeak-ng/spd-say missing)")
        finally:
            if cfg:
                self.configure(
                    backend=orig["backend"],
                    url=orig["url"],
                    model=orig["model"],
                    voice=orig["voice"],
                    api_key=orig_key,
                    volume=orig["volume"],
                )

    async def _play_wav(self, wav_bytes: bytes, gen: int) -> None:
        if gen != self._gen or not wav_bytes:
            return
        scaled = scale_wav_volume(wav_bytes, self.volume)
        fd, path = tempfile.mkstemp(prefix="milo-tts-", suffix=".wav")
        try:
            os.write(fd, scaled)
            os.close(fd)
            cmd = ["paplay", "--client-name=milo"]
            if self.device:
                cmd.append(f"--device={self.device}")
            cmd.append(path)
            self._play_proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, err = await self._play_proc.communicate()
            if self._play_proc.returncode not in (0, None, -9) and gen == self._gen:
                print(
                    f"[milo.tts] paplay rc={self._play_proc.returncode}: "
                    f"{err.decode('utf-8', 'replace').strip()}"
                )
        finally:
            self._play_proc = None
            with contextlib.suppress(OSError):
                os.unlink(path)

    async def speak_test(
        self,
        text: str = "Hi, I am Milo!",
        override_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Play a one-shot test clip via configured/supplied TTS config (used by POST /tts/test)."""
        gen = self._gen
        async with aiohttp.ClientSession() as session:
            try:
                await self._set_speaking(True)
                used, wav = await self._resolve_audio(session, text, cfg=override_config)
                self.last_used_backend = used
                if wav is not None:
                    await self._play_wav(wav, gen)
                elif used == "spd-say":
                    await self._play_spd_say(text, gen)
                return {"ok": used != "off", "backend": used, "error": ""}
            except Exception as exc:
                return {"ok": False, "backend": "", "error": str(exc)}
            finally:
                await self._set_speaking(False)

    async def _run_worker(self, gen: int) -> None:
        async with aiohttp.ClientSession() as session:
            try:
                while gen == self._gen:
                    item_gen, text = await self._queue.get()
                    if item_gen != gen:
                        continue
                    if text is None:
                        break
                    await self._set_speaking(True)
                    self._synth_task = asyncio.create_task(self._resolve_audio(session, text))
                    used_backend, wav_bytes = await self._synth_task
                    self._synth_task = None
                    if gen != self._gen:
                        break
                    self.last_used_backend = used_backend
                    if wav_bytes is not None:
                        await self._play_wav(wav_bytes, gen)
                    elif used_backend == "spd-say":
                        await self._play_spd_say(text, gen)
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                print(f"[milo.tts] error: {exc}")
            finally:
                self._synth_task = None
                await self._set_speaking(False)
