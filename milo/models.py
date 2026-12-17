"""Model registry and managed llama-server supervisor with hot-swap support."""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import json
import os
import shutil
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp

DEFAULT_MODEL_ID = os.environ.get("MILO_DEFAULT_MODEL", "qwen3.5-0.8b")
LLAMA_HOST = os.environ.get("MILO_LLAMA_HOST", "127.0.0.1")
LLAMA_PORT = int(os.environ.get("MILO_LLAMA_PORT", "41100"))
MODELS_CONFIG_PATH = Path(
    os.environ.get("MILO_MODELS_CONFIG", str(Path.home() / ".config" / "milo" / "models.json"))
)


def hf_hub_dir() -> Path:
    if env := os.environ.get("HF_HUB_CACHE"):
        return Path(env)
    if env := os.environ.get("HF_HOME"):
        return Path(env) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def resolve_hf_file(hf_repo: str, filename: str) -> Path | None:
    """Resolve a GGUF file inside the standard HuggingFace cache without hardcoded hashes."""
    repo_dir = hf_hub_dir() / ("models--" + hf_repo.replace("/", "--")) / "snapshots"
    if not repo_dir.is_dir():
        return None
    matches = sorted(repo_dir.glob(f"*/{filename}"), key=lambda p: p.stat().st_mtime, reverse=True)
    return matches[0] if matches else None


def find_llama_server() -> str | None:
    """Locate a llama-server binary via env var, PATH, or local llamastash cache."""
    if env := os.environ.get("MILO_LLAMA_SERVER"):
        if Path(env).is_file():
            return env
    if found := shutil.which("llama-server"):
        return found
    base = Path.home() / ".local" / "state" / "llamastash" / "llama-cpp"
    if base.is_dir():
        candidates = sorted(base.rglob("llama-server"), key=lambda p: p.stat().st_mtime, reverse=True)
        for c in candidates:
            if c.is_file() and os.access(c, os.X_OK):
                return str(c)
    return None


@dataclass
class ModelSpec:
    id: str
    label: str
    hf_repo: str
    model_file: str
    mmproj_file: str | None
    speed_hint: str
    extra_flags: list[str] = field(default_factory=list)
    no_think: bool = False
    ctx_size: int = 6144

    def model_path(self) -> Path | None:
        return resolve_hf_file(self.hf_repo, self.model_file)

    def mmproj_path(self) -> Path | None:
        if not self.mmproj_file:
            return None
        return resolve_hf_file(self.hf_repo, self.mmproj_file)

    def is_available(self) -> bool:
        if self.model_path() is None:
            return False
        if self.mmproj_file and self.mmproj_path() is None:
            return False
        return True

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "speed_hint": self.speed_hint,
            "available": self.is_available(),
        }


BUILTIN_MODELS: list[ModelSpec] = [
    ModelSpec(
        id="qwen3.5-0.8b",
        label="Qwen3.5 0.8B",
        hf_repo="unsloth/Qwen3.5-0.8B-GGUF",
        model_file="Qwen3.5-0.8B-Q4_K_M.gguf",
        mmproj_file="mmproj-F16.gguf",
        speed_hint="45 t/s",
        extra_flags=[
            "--n-gpu-layers", "99",
            "--threads", "4",
            "--parallel", "3",
            "--flash-attn", "on",
            "--reasoning-budget", "0",
        ],
        no_think=True,
    ),
    ModelSpec(
        id="lfm3-omni-2b",
        label="LFM3-Omni 2B",
        hf_repo="LiquidAI/LFM3-Omni-2B-GGUF",
        model_file="LFM3-Omni-2B-Q4_K_M.gguf",
        mmproj_file="mmproj-LFM3-Omni-2B-Q4_0.gguf",
        speed_hint="23 t/s",
        extra_flags=[
            "--n-gpu-layers", "99",
            "--threads", "4",
            "--parallel", "3",
            "--flash-attn", "on",
        ],
        no_think=False,
    ),
    ModelSpec(
        id="qwen3.5-4b",
        label="Qwen3.5 4B",
        hf_repo="unsloth/Qwen3.5-4B-GGUF",
        model_file="Qwen3.5-4B-Q4_K_M.gguf",
        mmproj_file="mmproj-F16.gguf",
        speed_hint="6GB+ VRAM",
        extra_flags=[
            "--n-gpu-layers", "99",
            "--threads", "4",
            "--parallel", "3",
            "--flash-attn", "on",
            "--reasoning-budget", "0",
        ],
        no_think=True,
    ),
    ModelSpec(
        id="qwen3-vl-8b",
        label="Qwen3-VL 8B Instruct",
        hf_repo="unsloth/Qwen3-VL-8B-Instruct-GGUF",
        model_file="Qwen3-VL-8B-Instruct-Q4_K_M.gguf",
        mmproj_file="mmproj-F16.gguf",
        speed_hint="8GB+ VRAM",
        extra_flags=[
            "--n-gpu-layers", "99",
            "--threads", "4",
            "--parallel", "3",
            "--flash-attn", "on",
        ],
        no_think=False,
    ),
    ModelSpec(
        id="qwen3.5-9b",
        label="Qwen3.5 9B",
        hf_repo="unsloth/Qwen3.5-9B-GGUF",
        model_file="Qwen3.5-9B-Q4_K_M.gguf",
        mmproj_file="mmproj-F16.gguf",
        speed_hint="10GB+ VRAM",
        extra_flags=[
            "--n-gpu-layers", "99",
            "--threads", "4",
            "--parallel", "3",
            "--flash-attn", "on",
            "--reasoning-budget", "0",
        ],
        no_think=True,
    ),
]


def load_model_registry(config_path: Path | None = None) -> dict[str, ModelSpec]:
    """Load built-in models plus any user-defined overrides from ~/.config/milo/models.json."""
    registry: dict[str, ModelSpec] = {m.id: m for m in BUILTIN_MODELS}
    cfg = config_path or MODELS_CONFIG_PATH
    if cfg.is_file():
        try:
            raw = json.loads(cfg.read_text(encoding="utf-8"))
            items = raw.get("models", raw) if isinstance(raw, dict) else raw
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict) or "id" not in item:
                        continue
                    spec = ModelSpec(
                        id=str(item["id"]),
                        label=str(item.get("label", item["id"])),
                        hf_repo=str(item["hf_repo"]),
                        model_file=str(item["model_file"]),
                        mmproj_file=item.get("mmproj_file"),
                        speed_hint=str(item.get("speed_hint", "")),
                        extra_flags=list(item.get("extra_flags", [])),
                        no_think=bool(item.get("no_think", False)),
                        ctx_size=int(item.get("ctx_size", 6144)),
                    )
                    registry[spec.id] = spec
        except Exception as exc:
            print(f"[milo.models] failed to load {cfg}: {exc}")
    return registry


class LlamaServerManager:
    """Starts, health-checks, and hot-swaps a managed llama-server child process."""

    def __init__(
        self,
        registry: dict[str, ModelSpec] | None = None,
        host: str = LLAMA_HOST,
        port: int = LLAMA_PORT,
    ) -> None:
        self.registry = registry or load_model_registry()
        self.host = host
        self.port = port
        self.current_model_id: str = DEFAULT_MODEL_ID
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._log_path = Path.home() / ".local" / "state" / "milo" / "llama-server.log"
        atexit.register(self._cleanup_sync)

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def current_spec(self) -> ModelSpec | None:
        return self.registry.get(self.current_model_id)

    def _cleanup_sync(self) -> None:
        proc = self._proc
        if proc and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()

    def list_public(self) -> list[dict[str, Any]]:
        return [spec.to_public() for spec in self.registry.values()]

    async def check_health(self) -> bool:
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{self.base_url}/health",
                    timeout=aiohttp.ClientTimeout(total=1.5),
                ) as resp:
                    return resp.status == 200
        except Exception:
            return False

    async def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()

    async def start(self, model_id: str | None = None) -> tuple[bool, str]:
        """Start (or hot-swap) llama-server for the given model_id."""
        async with self._lock:
            target_id = model_id or self.current_model_id
            spec = self.registry.get(target_id)
            if spec is None:
                return False, f"Unknown model_id: {target_id}"

            model_path = spec.model_path()
            mmproj_path = spec.mmproj_path()
            if model_path is None:
                return False, f"Model file not cached: {spec.hf_repo}/{spec.model_file}"
            if spec.mmproj_file and mmproj_path is None:
                return False, f"mmproj file not cached: {spec.hf_repo}/{spec.mmproj_file}"

            binary = find_llama_server()
            if not binary:
                return False, "llama-server binary not found on PATH or MILO_LLAMA_SERVER"

            await self.stop()

            cmd = [
                binary,
                "--host", self.host,
                "--port", str(self.port),
                "-m", str(model_path),
            ]
            if mmproj_path is not None:
                cmd += ["--mmproj", str(mmproj_path)]
            cmd += ["--jinja", "-c", str(spec.ctx_size), *spec.extra_flags]

            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            log_file = open(self._log_path, "wb")
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=log_file,
                    stderr=asyncio.subprocess.STDOUT,
                )
            finally:
                log_file.close()

            self.current_model_id = target_id
            for _ in range(120):
                if self._proc.returncode is not None:
                    return False, f"llama-server exited early (rc={self._proc.returncode}); check {self._log_path}"
                if await self.check_health():
                    print(f"[milo.models] llama-server ready ({spec.id} on {self.base_url})")
                    return True, f"Loaded {spec.label}"
                await asyncio.sleep(0.25)

            return False, f"Timed out waiting for llama-server ({spec.id})"


def validate_model_api_url(raw_url: str) -> tuple[bool, str, str]:
    """Validate external model endpoint URL (`http`/`https` only) and strip embedded userinfo."""
    val = (raw_url or "").strip()
    if not val:
        return False, "", "Model API URL cannot be empty."
    parsed = urllib.parse.urlsplit(val)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False, "", f"Unsupported URL scheme '{scheme or 'none'}' (only http:// and https:// are allowed)."
    if not parsed.netloc or not parsed.hostname:
        return False, "", "Invalid model API URL: missing host."
    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port_part = f":{parsed.port}" if parsed.port else ""
    path_part = parsed.path.rstrip("/")
    for suffix in ("/chat/completions", "/completions"):
        if path_part.endswith(suffix):
            path_part = path_part[: -len(suffix)].rstrip("/")
    clean = urllib.parse.urlunsplit((scheme, f"{host}{port_part}", path_part, "", ""))
    return True, clean, ""


def endpoint_v1_base(clean_url: str) -> str:
    """Normalize an OpenAI-compatible base URL so `/models` and `/chat/completions` append cleanly."""
    base = (clean_url or "").rstrip("/")
    if not base:
        return ""
    parsed = urllib.parse.urlsplit(base)
    if not parsed.path or parsed.path == "/":
        return base + "/v1"
    return base


def classify_external_backend(url: str) -> str:
    low = (url or "").lower()
    if ":11434" in low or "ollama" in low:
        return "Ollama"
    if ":8080" in low or ":41100" in low or "llama" in low:
        return "llama-server"
    return "Custom API"


async def check_external_model_health(url: str, api_key: str = "", timeout_s: float = 2.0) -> bool:
    ok, clean_url, _ = validate_model_api_url(url)
    if not ok:
        return False
    v1 = endpoint_v1_base(clean_url)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{v1}/models",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=timeout_s),
            ) as resp:
                return 200 <= resp.status < 300
    except Exception:
        return False


async def test_external_model_connection(
    url: str,
    model: str = "",
    api_key: str = "",
) -> dict[str, Any]:
    """Probe an external OpenAI-compatible `/v1/models` (or minimal `/chat/completions`) endpoint."""
    ok_url, clean_url, err = validate_model_api_url(url)
    if not ok_url:
        return {"ok": False, "message": err, "models": []}

    v1 = endpoint_v1_base(clean_url)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    req_model = (model or "").strip()

    try:
        async with aiohttp.ClientSession() as session:
            try:
                async with session.get(
                    f"{v1}/models",
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=4.0),
                ) as resp:
                    if 200 <= resp.status < 300:
                        data = await resp.json()
                        raw_items = data.get("data") or data.get("models") or []
                        ids: list[str] = []
                        if isinstance(raw_items, list):
                            for item in raw_items[:50]:
                                if isinstance(item, dict):
                                    mid = str(item.get("id") or item.get("name") or "").strip()
                                    if mid:
                                        ids.append(mid)
                        if req_model and ids and req_model not in ids:
                            return {
                                "ok": False,
                                "message": f"Connected to {classify_external_backend(clean_url)}, but model '{req_model}' was not listed ({len(ids)} available).",
                                "models": ids[:12],
                            }
                        summary = f"Connected ({len(ids)} model{'s' if len(ids) != 1 else ''})" if ids else "Connected"
                        if req_model and req_model in ids:
                            summary = f"Connected — '{req_model}' ready"
                        return {"ok": True, "message": summary, "models": ids[:12]}
                    if resp.status in (401, 403):
                        return {"ok": False, "message": f"Authentication failed (HTTP {resp.status}).", "models": []}
            except Exception as exc:
                if not req_model:
                    return {"ok": False, "message": f"Connection failed: {type(exc).__name__}", "models": []}

            if req_model:
                payload = {
                    "model": req_model,
                    "messages": [{"role": "user", "content": "ping"}],
                    "max_tokens": 1,
                    "stream": False,
                }
                async with session.post(
                    f"{v1}/chat/completions",
                    json=payload,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=6.0),
                ) as resp2:
                    if 200 <= resp2.status < 300:
                        return {"ok": True, "message": f"Connected — '{req_model}' responded.", "models": [req_model]}
                    return {"ok": False, "message": f"Endpoint returned HTTP {resp2.status}.", "models": []}
            return {"ok": False, "message": "Endpoint did not expose /models; enter a model name and retry.", "models": []}
    except Exception as exc:
        return {"ok": False, "message": f"Connection error: {type(exc).__name__}", "models": []}
