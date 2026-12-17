"""Runtime XDG directory, Unix socket paths, and per-session bearer token helpers."""

from __future__ import annotations

import os
import secrets
from pathlib import Path


def get_runtime_dir() -> Path:
    """Return user-private runtime directory ($XDG_RUNTIME_DIR/milo or /tmp/milo-<uid>/milo)."""
    if override := os.environ.get("MILO_RUNTIME_DIR"):
        return Path(override)
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/milo-{os.getuid()}"
    return Path(base) / "milo"


def ensure_runtime_dir() -> Path:
    """Ensure runtime directory exists with strict 0700 permissions."""
    rdir = get_runtime_dir()
    rdir.mkdir(parents=True, exist_ok=True)
    os.chmod(rdir, 0o700)
    return rdir


def get_events_sock_path() -> Path:
    """Return Unix event socket path (<runtime_dir>/events.sock unless MILO_SOCK is set)."""
    if override := os.environ.get("MILO_SOCK"):
        return Path(override)
    return get_runtime_dir() / "events.sock"


def get_token_path() -> Path:
    """Return bearer token file path (<runtime_dir>/token unless MILO_TOKEN_FILE is set)."""
    if override := os.environ.get("MILO_TOKEN_FILE"):
        return Path(override)
    return get_runtime_dir() / "token"


def atomic_write_private(path: Path, text: str) -> None:
    """Atomically write text to a user-private file with 0700 parent dir and 0600 permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    os.chmod(path, 0o600)


def write_session_token(token: str | None = None, token_path: Path | None = None) -> str:
    """Generate and persist a per-session bearer token with strict 0600 permissions."""
    path = token_path or get_token_path()
    value = token or secrets.token_urlsafe(32)
    atomic_write_private(path, value + "\n")
    return value


def read_bearer_token(token_path: Path | None = None) -> str:
    """Read the per-session bearer token from runtime dir (or MILO_TOKEN env)."""
    if env_tok := os.environ.get("MILO_TOKEN"):
        return env_tok.strip()
    path = token_path or get_token_path()
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    return ""


def resolve_whisper_model_path() -> str:
    """Prefer shared ~/.local/share/voxtype ggml-base.en.bin before ~/.cache fallbacks."""
    if env_path := os.environ.get("MILO_WHISPER_MODEL"):
        if os.path.isfile(env_path):
            return env_path
    home = Path.home()
    candidates = [
        home / ".local" / "share" / "voxtype" / "models" / "ggml-base.en.bin",
        home / ".local" / "share" / "voxtype" / "ggml-base.en.bin",
        home / ".cache" / "whisper" / "ggml-base.en.bin",
        home / ".cache" / "milo" / "ggml-base.en.bin",
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    vox_dir = home / ".local" / "share" / "voxtype"
    if vox_dir.is_dir():
        for found in sorted(vox_dir.rglob("ggml-*.bin")):
            if found.is_file():
                return str(found)
    return str(candidates[0])

