"""PipeWire 16 kHz raw PCM16 capture, Silero VAD v5 ONNX (RMS fallback), Whisper STT, barge-in, wake."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import math
import os
import re
import shutil
import struct
import subprocess
import threading
from pathlib import Path
from typing import Any, Awaitable, Callable

import numpy as np

from milo.paths import resolve_whisper_model_path

WHISPER_MODEL_PATH = resolve_whisper_model_path()
SILERO_MODEL_PATH = Path(
    os.environ.get(
        "MILO_SILERO_VAD_MODEL",
        str(Path.home() / ".cache" / "milo" / "silero_vad.onnx"),
    )
)

SAMPLE_RATE = 16000
FRAME_SAMPLES = 512  # 32 ms @ 16 kHz (exact Silero VAD v5 window)
FRAME_MS = 32
FRAME_BYTES = FRAME_SAMPLES * 2  # 1024 bytes s16le

VAD_THRESHOLD = float(os.environ.get("MILO_VAD_THRESHOLD", "0.018"))
DEFAULT_VAD_SENSITIVITY = float(os.environ.get("MILO_SILERO_START", "0.50"))
SILERO_START_THRESH = DEFAULT_VAD_SENSITIVITY
SILERO_END_THRESH = float(os.environ.get("MILO_SILERO_END", "0.35"))
SILERO_BARGE_THRESH = float(os.environ.get("MILO_SILERO_BARGE", "0.60"))

DEFAULT_VAD_SILENCE_MS = int(os.environ.get("MILO_VAD_SILENCE_MS", "850"))
VAD_SILENCE_MS = DEFAULT_VAD_SILENCE_MS
BARGE_IN_THRESHOLD = float(os.environ.get("MILO_BARGE_IN_THRESHOLD", "0.024"))
BARGE_IN_MS = int(os.environ.get("MILO_BARGE_IN_MS", "192"))
MIN_SPEECH_MS = 224
MAX_LISTEN_S = 20.0
PARTIAL_STT_INTERVAL_S = 0.55

DEFAULT_WAKE_NAME = "Milo"
DEFAULT_WAKE_ALIASES = "milo, mylo, milou, my low, meelo"


def clamp_vad_sensitivity(value: float) -> float:
    val = float(value)
    return round(max(0.20, min(0.85, val)), 2)


def clamp_vad_silence_ms(value: int) -> int:
    return max(300, min(3000, int(value)))


def normalize_wake_terms(
    wake_name: str = DEFAULT_WAKE_NAME,
    wake_aliases: str | list[str] | tuple[str, ...] = DEFAULT_WAKE_ALIASES,
) -> tuple[str, ...]:
    """Combine user-chosen dog name and comma-separated aliases, sorted longest-first."""
    raw_items: list[str] = []
    if (wake_name or "").strip():
        raw_items.append(wake_name.strip())
    if isinstance(wake_aliases, str):
        raw_items.extend(part.strip() for part in wake_aliases.split(","))
    elif isinstance(wake_aliases, (list, tuple)):
        raw_items.extend(str(part).strip() for part in wake_aliases)

    seen: dict[str, str] = {}
    for item in raw_items:
        cleaned = re.sub(r"\s+", " ", item).strip()
        if cleaned and cleaned.lower() not in seen:
            seen[cleaned.lower()] = cleaned
    if not seen:
        return (DEFAULT_WAKE_NAME,)
    return tuple(sorted(seen.values(), key=len, reverse=True))


@functools.lru_cache(maxsize=64)
def _compile_wake_patterns(terms: tuple[str, ...]) -> tuple[re.Pattern[str], re.Pattern[str]]:
    alts = "|".join(r"\s+".join(re.escape(p) for p in term.split()) for term in terms)
    leading = re.compile(
        rf"^\s*(?:(?:hey|hi|ok|okay|yo)\s+)?(?:{alts})(?!\w)[\s,.:;!?-]*",
        re.I,
    )
    anywhere = re.compile(
        rf"(?<!\w)(?:(?:hey|hi|ok|okay)\s+)?(?:{alts})(?!\w)",
        re.I,
    )
    return leading, anywhere

_WHISPER_LOCK = threading.Lock()
_WHISPER_MODEL = None
_WHISPER_LOAD_ATTEMPTED = False

_SILERO_LOCK = threading.Lock()
_SILERO_SESSION: Any = None
_SILERO_CHECKED = False


def compute_rms(pcm16: bytes) -> float:
    """Compute normalized RMS amplitude (0.0..1.0) for 16-bit signed LE PCM."""
    count = len(pcm16) // 2
    if count == 0:
        return 0.0
    samples = struct.unpack(f"<{count}h", pcm16[: count * 2])
    mean_sq = sum(s * s for s in samples) / count
    return math.sqrt(mean_sq) / 32768.0


def parse_wake_utterance(
    text: str,
    wake_name: str = DEFAULT_WAKE_NAME,
    wake_aliases: str | list[str] | tuple[str, ...] = DEFAULT_WAKE_ALIASES,
) -> tuple[bool, str]:
    """Match configured companion name/aliases + 'Hey <name>'; return (matched, remainder_cmd)."""
    raw = (text or "").strip()
    if not raw:
        return False, ""
    leading_re, word_re = _compile_wake_patterns(normalize_wake_terms(wake_name, wake_aliases))
    if m := leading_re.match(raw):
        remainder = raw[m.end() :].strip()
        return True, ("" if len(remainder) <= 1 else remainder)
    if m := word_re.search(raw):
        remainder = raw[m.end() :].lstrip(" ,.:;!?-").strip()
        return True, ("" if len(remainder) <= 1 else remainder)
    return False, ""


def matches_wake_phrase(
    text: str,
    wake_name: str = DEFAULT_WAKE_NAME,
    wake_aliases: str | list[str] | tuple[str, ...] = DEFAULT_WAKE_ALIASES,
) -> bool:
    """Return True if transcribed burst matches configured wake name/aliases."""
    matched, _ = parse_wake_utterance(text, wake_name=wake_name, wake_aliases=wake_aliases)
    return matched


def _get_silero_session() -> Any | None:
    """Lazy-load shared single-threaded Silero VAD v5 ONNX session (returns None if unavailable)."""
    global _SILERO_SESSION, _SILERO_CHECKED
    with _SILERO_LOCK:
        if _SILERO_CHECKED:
            return _SILERO_SESSION
        _SILERO_CHECKED = True
        if not SILERO_MODEL_PATH.is_file():
            return None
        try:
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            opts.log_severity_level = 3
            _SILERO_SESSION = ort.InferenceSession(
                str(SILERO_MODEL_PATH),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            return _SILERO_SESSION
        except Exception as exc:
            print(f"[milo.audio_in] Silero ONNX unavailable (falling back to RMS): {exc}")
            _SILERO_SESSION = None
            return None


_IGNORE_CAPTURE_NAMES = frozenset({
    "echo-cancel-capture",
    "pw-record",
    "milo",
    "pipewire",
    "cava",
    "pavucontrol",
    "easyeffects",
    "helvum",
})


def is_screen_locked() -> bool:
    """Return True if hyprlock is running or Hyprland reports ext-session-lock."""
    if shutil.which("pgrep"):
        with contextlib.suppress(Exception):
            res = subprocess.run(["pgrep", "-x", "hyprlock"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.4)
            if res.returncode == 0:
                return True
    if shutil.which("hyprctl"):
        with contextlib.suppress(Exception):
            out = subprocess.check_output(["hyprctl", "-j", "monitors"], text=True, stderr=subprocess.DEVNULL, timeout=0.6)
            monitors = json.loads(out)
            if isinstance(monitors, list):
                for m in monitors:
                    blockers = m.get("solitaryBlockedBy") or []
                    if isinstance(blockers, list) and "LOCK" in blockers:
                        return True
    return False


def is_voxtype_recording() -> bool:
    """Return True if voxtype daemon reports active dictation (recording/transcribing)."""
    if not shutil.which("voxtype"):
        return False
    with contextlib.suppress(Exception):
        out = subprocess.check_output(
            ["voxtype", "status", "--format", "json"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=0.5,
        )
        for ln in out.splitlines():
            ln = ln.strip()
            if ln.startswith("{"):
                data = json.loads(ln)
                alt = str(data.get("alt") or data.get("class") or "idle").lower()
                return alt not in ("", "idle", "ready", "off")
    return False


def has_external_mic_stream() -> str | None:
    """Return app name if another application (e.g. Zoom/Discord/Chromium call) holds a PipeWire mic stream."""
    if not shutil.which("pactl"):
        return None
    with contextlib.suppress(Exception):
        raw = subprocess.check_output(
            ["pactl", "-f", "json", "list", "source-outputs"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=0.7,
        )
        streams = json.loads(raw)
        if not isinstance(streams, list):
            return None
        for st in streams:
            if not isinstance(st, dict) or st.get("corked"):
                continue
            props = st.get("properties") or {}
            app_name = str(props.get("application.name") or "").strip()
            node_name = str(props.get("node.name") or "").strip()
            check_low = f"{app_name} {node_name}".lower()
            if any(ign in check_low for ign in _IGNORE_CAPTURE_NAMES):
                continue
            return app_name or node_name or "external-app"
    return None


def get_audio_pause_reason() -> str:
    """Return pause reason if wake/auto-listen should yield (locked screen, voxtype, or call)."""
    if is_screen_locked():
        return "screen locked"
    if is_voxtype_recording():
        return "voxtype recording"
    if ext := has_external_mic_stream():
        return f"external mic stream ({ext})"
    return ""


def vad_backend_name() -> str:
    """Return active VAD backend identifier: 'silero-onnx' or 'rms'."""
    return "silero-onnx" if _get_silero_session() is not None else "rms"


class SpeechVAD:
    """Per-stream Silero VAD v5 ONNX (32ms/512-sample hysteresis) with clean RMS fallback."""

    def __init__(
        self,
        start_threshold: float = SILERO_START_THRESH,
        end_threshold: float = SILERO_END_THRESH,
        rms_threshold: float = VAD_THRESHOLD,
        force_rms: bool = False,
    ) -> None:
        self._sess = None if force_rms else _get_silero_session()
        self._start_thresh = start_threshold
        self._end_thresh = end_threshold
        self._rms_thresh = rms_threshold
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._ctx = np.zeros((1, 64), dtype=np.float32)
        self._sr = np.array(SAMPLE_RATE, dtype=np.int64)
        self._in_speech = False

    @property
    def backend(self) -> str:
        return "silero-onnx" if self._sess is not None else "rms"

    def reset(self) -> None:
        self._state.fill(0.0)
        self._ctx.fill(0.0)
        self._in_speech = False

    def score_frame(self, pcm16: bytes) -> float:
        """Return speech probability (0..1 for Silero) or normalized RMS amplitude."""
        if self._sess is None:
            return compute_rms(pcm16)
        samples = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
        if len(samples) < FRAME_SAMPLES:
            samples = np.pad(samples, (0, FRAME_SAMPLES - len(samples)))
        elif len(samples) > FRAME_SAMPLES:
            samples = samples[:FRAME_SAMPLES]
        chunk = samples.reshape(1, FRAME_SAMPLES)
        x = np.concatenate([self._ctx, chunk], axis=1)
        out, self._state = self._sess.run(None, {"input": x, "state": self._state, "sr": self._sr})
        self._ctx = chunk[:, -64:]
        return float(out[0][0])

    def is_speech(self, pcm16: bytes) -> tuple[bool, float]:
        """Classify one 512-sample (32ms) frame with hysteresis."""
        score = self.score_frame(pcm16)
        if self._sess is not None:
            thresh = self._end_thresh if self._in_speech else self._start_thresh
            self._in_speech = score >= thresh
            return self._in_speech, score
        thresh = (self._rms_thresh * 0.75) if self._in_speech else self._rms_thresh
        self._in_speech = score >= thresh
        return self._in_speech, score


class LiveTranscriber:
    """Thread-safe singleton whisper.cpp transcriber for live partial & final STT."""

    def __init__(self, model_path: str = WHISPER_MODEL_PATH) -> None:
        self._model_path = model_path

    def ensure_loaded(self) -> bool:
        global _WHISPER_MODEL, _WHISPER_LOAD_ATTEMPTED
        with _WHISPER_LOCK:
            if _WHISPER_MODEL is not None:
                return True
            if _WHISPER_LOAD_ATTEMPTED or not os.path.exists(self._model_path):
                return False
            _WHISPER_LOAD_ATTEMPTED = True
            try:
                from pywhispercpp.model import Model

                _WHISPER_MODEL = Model(
                    self._model_path,
                    n_threads=4,
                    print_realtime=False,
                    print_progress=False,
                    redirect_whispercpp_logs_to=None,
                )
                return True
            except Exception as exc:
                print(f"[milo.audio_in] whisper load failed: {exc}")
                return False

    def _run_locked(self, pcm16: bytes) -> str:
        assert _WHISPER_MODEL is not None
        audio_f32 = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
        if len(audio_f32) < SAMPLE_RATE // 4:
            return ""
        segs = _WHISPER_MODEL.transcribe(audio_f32, no_context=True, single_segment=True)
        text = " ".join(s.text.strip() for s in segs).strip()
        if text in ("[BLANK_AUDIO]", "(silence)", "[Silence]", "you", "You"):
            return ""
        return text

    def try_transcribe_pcm16(self, pcm16: bytes) -> str | None:
        if not pcm16 or _WHISPER_MODEL is None:
            return None
        if not _WHISPER_LOCK.acquire(blocking=False):
            return None
        try:
            return self._run_locked(pcm16)
        finally:
            _WHISPER_LOCK.release()

    def transcribe_pcm16(self, pcm16: bytes) -> str:
        if not pcm16 or not self.ensure_loaded():
            return ""
        with _WHISPER_LOCK:
            return self._run_locked(pcm16)


class BargeInDetector:
    """Debounces sustained human speech (>= BARGE_IN_MS) via Silero VAD (or RMS) with pre-roll."""

    def __init__(
        self,
        threshold: float = BARGE_IN_THRESHOLD,
        silero_threshold: float = SILERO_BARGE_THRESH,
        min_speech_ms: int = BARGE_IN_MS,
        frame_ms: int = FRAME_MS,
        pre_roll_frames: int = 10,
        force_rms: bool = False,
    ) -> None:
        self._vad = SpeechVAD(
            start_threshold=silero_threshold,
            end_threshold=max(0.35, silero_threshold - 0.15),
            rms_threshold=threshold,
            force_rms=force_rms,
        )
        self._min_speech_ms = min_speech_ms
        self._frame_ms = frame_ms
        self._pre_roll_frames = pre_roll_frames
        self._ring: list[bytes] = []
        self._speech_ms = 0

    @property
    def backend(self) -> str:
        return self._vad.backend

    def push_frame(self, pcm16: bytes) -> bytes | None:
        speaking, _ = self._vad.is_speech(pcm16)
        self._ring.append(pcm16)
        if len(self._ring) > self._pre_roll_frames:
            self._ring.pop(0)
        if speaking:
            self._speech_ms += self._frame_ms
            if self._speech_ms >= self._min_speech_ms:
                out = b"".join(self._ring)
                self._ring.clear()
                self._speech_ms = 0
                return out
        else:
            self._speech_ms = 0
        return None


class BargeInWatcher:
    """Monitors the PipeWire AEC capture source during TTS to detect human barge-in."""

    def __init__(
        self,
        source_target: str,
        silero_threshold: float = SILERO_BARGE_THRESH,
    ) -> None:
        self._source_target = source_target
        self._silero_threshold = clamp_vad_sensitivity(silero_threshold)
        self._proc: asyncio.subprocess.Process | None = None
        self._cancelled = False

    async def abort(self) -> None:
        self._cancelled = True
        if self._proc and self._proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._proc.kill()

    async def wait_for_speech(self) -> bytes | None:
        self._cancelled = False
        detector = BargeInDetector(silero_threshold=self._silero_threshold)
        try:
            self._proc = await asyncio.create_subprocess_exec(
                "pw-record",
                f"--target={self._source_target}",
                "--raw",
                "--rate", str(SAMPLE_RATE),
                "--channels", "1",
                "--format", "s16",
                "-",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            assert self._proc.stdout is not None
            while not self._cancelled:
                try:
                    chunk = await asyncio.wait_for(
                        self._proc.stdout.readexactly(FRAME_BYTES),
                        timeout=1.5,
                    )
                except (asyncio.IncompleteReadError, asyncio.TimeoutError):
                    if self._cancelled:
                        break
                    continue
                pre_roll = detector.push_frame(chunk)
                if pre_roll is not None:
                    return pre_roll
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._cancelled:
                print(f"[milo.audio_in] barge-in watcher error: {exc}")
        finally:
            if self._proc and self._proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self._proc.kill()
            self._proc = None
        return None


class WakeWordListener:
    """Low-CPU local wake-word gate (configured name + same-breath command): Silero VAD -> Whisper."""

    def __init__(
        self,
        transcriber: LiveTranscriber,
        source_target: str | None = None,
        wake_name: str = DEFAULT_WAKE_NAME,
        wake_aliases: str | list[str] | tuple[str, ...] = DEFAULT_WAKE_ALIASES,
        vad_start_threshold: float = SILERO_START_THRESH,
    ) -> None:
        self._transcriber = transcriber
        self._source_target = source_target
        self._wake_name = wake_name
        self._wake_aliases = wake_aliases
        self._vad_start_threshold = clamp_vad_sensitivity(vad_start_threshold)
        self._proc: asyncio.subprocess.Process | None = None
        self._cancelled = False

    async def stop(self) -> None:
        self._cancelled = True
        if self._proc and self._proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._proc.kill()

    async def wait_for_wake(self) -> str | None:
        self._cancelled = False
        vad = SpeechVAD(
            start_threshold=self._vad_start_threshold,
            end_threshold=max(0.20, self._vad_start_threshold - 0.15),
        )
        rec_cmd = ["pw-record"]
        if self._source_target:
            rec_cmd.append(f"--target={self._source_target}")
        rec_cmd += ["--raw", "--rate", str(SAMPLE_RATE), "--channels", "1", "--format", "s16", "-"]

        try:
            self._proc = await asyncio.create_subprocess_exec(
                *rec_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            assert self._proc.stdout is not None
            pre_roll: list[bytes] = []
            burst = bytearray()
            speaking = False
            speech_ms = 0
            silence_ms = 0

            while not self._cancelled:
                try:
                    chunk = await asyncio.wait_for(
                        self._proc.stdout.readexactly(FRAME_BYTES),
                        timeout=1.5,
                    )
                except (asyncio.IncompleteReadError, asyncio.TimeoutError):
                    if self._cancelled:
                        break
                    continue

                is_speech, _ = vad.is_speech(chunk)
                if is_speech:
                    if not speaking:
                        speaking = True
                        burst.clear()
                        for pre in pre_roll:
                            burst.extend(pre)
                        pre_roll.clear()
                    burst.extend(chunk)
                    speech_ms += FRAME_MS
                    silence_ms = 0
                    if speech_ms >= 4800:
                        text = await asyncio.to_thread(
                            self._transcriber.try_transcribe_pcm16, bytes(burst)
                        )
                        speaking = False
                        speech_ms = 0
                        silence_ms = 0
                        burst.clear()
                        vad.reset()
                        if text and matches_wake_phrase(text, self._wake_name, self._wake_aliases):
                            return text
                else:
                    if speaking:
                        burst.extend(chunk)
                        silence_ms += FRAME_MS
                        if silence_ms >= 512:
                            if speech_ms >= 192:
                                text = await asyncio.to_thread(
                                    self._transcriber.try_transcribe_pcm16, bytes(burst)
                                )
                                if text and matches_wake_phrase(text, self._wake_name, self._wake_aliases):
                                    return text
                            speaking = False
                            speech_ms = 0
                            silence_ms = 0
                            burst.clear()
                    else:
                        pre_roll.append(chunk)
                        if len(pre_roll) > 6:
                            pre_roll.pop(0)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._cancelled:
                print(f"[milo.audio_in] wake listener error: {exc}")
        finally:
            if self._proc and self._proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self._proc.kill()
            self._proc = None
        return None


class MicListener:
    """Streams 16 kHz raw mic audio with Silero VAD endpointing and live Whisper preview."""

    def __init__(
        self,
        transcriber: LiveTranscriber | None = None,
        source_target: str | None = None,
        vad_start_threshold: float = SILERO_START_THRESH,
        vad_silence_ms: int = VAD_SILENCE_MS,
    ) -> None:
        self._transcriber = transcriber
        self._source_target = source_target
        self._vad_start_threshold = clamp_vad_sensitivity(vad_start_threshold)
        self._vad_silence_ms = clamp_vad_silence_ms(vad_silence_ms)
        self._proc: asyncio.subprocess.Process | None = None
        self._cancelled = False
        self._manual_commit = asyncio.Event()

    def request_commit(self) -> None:
        self._manual_commit.set()

    async def abort(self) -> None:
        self._cancelled = True
        self._manual_commit.set()
        if self._proc and self._proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._proc.kill()

    async def run_turn(
        self,
        on_level: Callable[[float], Awaitable[None]],
        on_transcript: Callable[[str, bool], Awaitable[None]],
        on_error: Callable[[str], Awaitable[None]],
        initial_pcm: bytes = b"",
    ) -> str:
        self._cancelled = False
        self._manual_commit.clear()
        final_transcript = ""
        vad = SpeechVAD(
            start_threshold=self._vad_start_threshold,
            end_threshold=max(0.20, self._vad_start_threshold - 0.15),
        )

        try:
            rec_cmd = ["pw-record"]
            if self._source_target:
                rec_cmd.append(f"--target={self._source_target}")
            rec_cmd += [
                "--raw",
                "--rate", str(SAMPLE_RATE),
                "--channels", "1",
                "--format", "s16",
                "-",
            ]
            self._proc = await asyncio.create_subprocess_exec(
                *rec_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )

            speech_started = bool(initial_pcm)
            speech_ms = len(initial_pcm) // (SAMPLE_RATE * 2 // 1000) if initial_pcm else 0
            silence_ms = 0
            elapsed_ms = 0
            frame_idx = 0
            pre_roll: list[bytes] = []
            speech_pcm = bytearray(initial_pcm)
            last_stt_time = 0.0
            last_stt_len = 0
            stt_task: asyncio.Task[str | None] | None = None

            async def maybe_emit_partial(force: bool = False) -> None:
                nonlocal last_stt_time, last_stt_len, stt_task, final_transcript
                if not self._transcriber or not speech_pcm:
                    return
                now = asyncio.get_running_loop().time()
                if not force:
                    if stt_task and not stt_task.done():
                        return
                    if now - last_stt_time < PARTIAL_STT_INTERVAL_S:
                        return
                    if len(speech_pcm) - last_stt_len < SAMPLE_RATE // 2:
                        return
                last_stt_time = now
                last_stt_len = len(speech_pcm)
                snapshot = bytes(speech_pcm[-(SAMPLE_RATE * 2 * 12) :])

                if force:
                    if stt_task and not stt_task.done():
                        with contextlib.suppress(Exception):
                            await stt_task
                    assert self._transcriber is not None
                    text = await asyncio.to_thread(self._transcriber.transcribe_pcm16, snapshot)
                    if text and not self._cancelled:
                        final_transcript = text
                        await on_transcript(text, True)
                else:
                    async def _run_partial() -> str | None:
                        assert self._transcriber is not None
                        return await asyncio.to_thread(self._transcriber.try_transcribe_pcm16, snapshot)

                    stt_task = asyncio.create_task(_run_partial())

                    def _on_done(t: asyncio.Task[str | None]) -> None:
                        nonlocal final_transcript
                        if not t.cancelled() and not self._cancelled:
                            with contextlib.suppress(Exception):
                                txt = t.result()
                                if txt:
                                    final_transcript = txt
                                    asyncio.create_task(on_transcript(txt, False))

                    stt_task.add_done_callback(_on_done)

            assert self._proc.stdout is not None
            while not self._cancelled:
                if self._manual_commit.is_set():
                    break
                try:
                    chunk = await asyncio.wait_for(
                        self._proc.stdout.readexactly(FRAME_BYTES),
                        timeout=1.5,
                    )
                except (asyncio.IncompleteReadError, asyncio.TimeoutError):
                    break

                elapsed_ms += FRAME_MS
                frame_idx += 1
                is_speech, _ = vad.is_speech(chunk)
                if frame_idx % 3 == 0:
                    await on_level(compute_rms(chunk))

                if is_speech:
                    if not speech_started:
                        speech_started = True
                        for pre in pre_roll:
                            speech_pcm.extend(pre)
                        pre_roll.clear()
                    speech_ms += FRAME_MS
                    silence_ms = 0
                    speech_pcm.extend(chunk)
                    await maybe_emit_partial(force=False)
                else:
                    if speech_started:
                        silence_ms += FRAME_MS
                        speech_pcm.extend(chunk)
                        await maybe_emit_partial(force=False)
                        if silence_ms >= self._vad_silence_ms and speech_ms >= MIN_SPEECH_MS:
                            break
                    else:
                        pre_roll.append(chunk)
                        if len(pre_roll) > 8:  # ~256 ms pre-roll
                            pre_roll.pop(0)

                if elapsed_ms >= int(MAX_LISTEN_S * 1000):
                    break

            if self._proc and self._proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self._proc.kill()
            self._proc = None

            if self._cancelled or (not speech_started and not self._manual_commit.is_set()):
                if stt_task and not stt_task.done():
                    stt_task.cancel()
                return ""

            await maybe_emit_partial(force=True)

        except asyncio.CancelledError:
            pass
        except Exception as exc:
            if not self._cancelled:
                await on_error(str(exc))
        finally:
            if self._proc and self._proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self._proc.kill()
            self._proc = None

        return final_transcript
