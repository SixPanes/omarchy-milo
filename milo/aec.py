"""Runtime PipeWire WebRTC AEC3 node manager with startup crash recovery."""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import glob
import os
import shutil
import signal
import subprocess
import tempfile

AEC_SINK_NAME = "milo_aec_sink"
AEC_SOURCE_NAME = "milo_aec_source"

_AEC_CONF_TEMPLATE = """\
context.properties = {{
    log.level = 1
}}
context.spa-libs = {{
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}}
context.modules = [
    {{ name = libpipewire-module-rt
        args = {{}}
        flags = [ ifexists nofail ]
    }}
    {{ name = libpipewire-module-protocol-native }}
    {{ name = libpipewire-module-client-node }}
    {{ name = libpipewire-module-adapter }}
    {{ name = libpipewire-module-echo-cancel
        args = {{
            library.name = aec/libspa-aec-webrtc
            node.latency = 1024/48000
            aec.args = {{
                webrtc.gain_control = true
                webrtc.extended_filter = true
            }}
            sink.props = {{
                node.name = "{sink_name}"
                node.description = "Milo AEC Playback"
                media.class = Audio/Sink
            }}
            source.props = {{
                node.name = "{source_name}"
                node.description = "Milo AEC Mic"
                media.class = Audio/Source
            }}
        }}
    }}
]
"""


def _cleanup_stale_aec_sync(sink_name: str = AEC_SINK_NAME, source_name: str = AEC_SOURCE_NAME) -> int:
    """Clean up orphaned milo-aec pipewire processes/configs and restore defaults on crash recovery."""
    cleaned = 0
    uid = os.getuid()

    # 1. Terminate any orphaned `pipewire -c .../milo-aec-*.conf` processes owned by us
    for proc_dir in glob.glob("/proc/[0-9]*"):
        try:
            pid = int(os.path.basename(proc_dir))
            if pid == os.getpid():
                continue
            if os.stat(proc_dir).st_uid != uid:
                continue
            cmdline = open(f"{proc_dir}/cmdline", "rb").read().replace(b"\x00", b" ").decode("utf-8", "ignore")
            if "pipewire" in cmdline and "milo-aec-" in cmdline:
                os.kill(pid, signal.SIGTERM)
                cleaned += 1
        except (OSError, ValueError):
            continue

    # 2. Remove stale /tmp/milo-aec-*.conf files owned by us
    for conf_file in glob.glob(os.path.join(tempfile.gettempdir(), "milo-aec-*.conf")):
        try:
            if os.stat(conf_file).st_uid == uid:
                os.unlink(conf_file)
                cleaned += 1
        except OSError:
            pass

    # 3. Unload any stale module-echo-cancel loaded with milo_aec_* and ensure defaults don't point to dead milo_aec_*
    if shutil.which("pactl"):
        with contextlib.suppress(Exception):
            mods = subprocess.check_output(
                ["pactl", "list", "short", "modules"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=1.5,
            )
            for ln in mods.splitlines():
                if sink_name in ln or source_name in ln:
                    mod_id = ln.split()[0]
                    if mod_id.isdigit():
                        subprocess.run(["pactl", "unload-module", mod_id], stderr=subprocess.DEVNULL, timeout=1.5)
                        cleaned += 1
        with contextlib.suppress(Exception):
            def_sink = subprocess.check_output(
                ["pactl", "get-default-sink"], text=True, stderr=subprocess.DEVNULL, timeout=1.0
            ).strip()
            if sink_name in def_sink:
                sinks = subprocess.check_output(
                    ["pactl", "list", "short", "sinks"], text=True, stderr=subprocess.DEVNULL, timeout=1.0
                )
                for ln in sinks.splitlines():
                    parts = ln.split()
                    if len(parts) >= 2 and sink_name not in parts[1]:
                        subprocess.run(["pactl", "set-default-sink", parts[1]], stderr=subprocess.DEVNULL, timeout=1.0)
                        break
        with contextlib.suppress(Exception):
            def_src = subprocess.check_output(
                ["pactl", "get-default-source"], text=True, stderr=subprocess.DEVNULL, timeout=1.0
            ).strip()
            if source_name in def_src:
                sources = subprocess.check_output(
                    ["pactl", "list", "short", "sources"], text=True, stderr=subprocess.DEVNULL, timeout=1.0
                )
                for ln in sources.splitlines():
                    parts = ln.split()
                    if len(parts) >= 2 and source_name not in parts[1] and ".monitor" not in parts[1]:
                        subprocess.run(["pactl", "set-default-source", parts[1]], stderr=subprocess.DEVNULL, timeout=1.0)
                        break
    return cleaned


class PipeWireAEC:
    """Spawns a self-contained PipeWire WebRTC echo-cancel client without altering user configs."""

    def __init__(
        self,
        sink_name: str = AEC_SINK_NAME,
        source_name: str = AEC_SOURCE_NAME,
    ) -> None:
        self.sink_name = sink_name
        self.source_name = source_name
        self.active: bool = False
        self._proc: asyncio.subprocess.Process | None = None
        self._conf_path: str | None = None
        atexit.register(self._cleanup_sync)

    def _cleanup_sync(self) -> None:
        proc = self._proc
        if proc and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
        if self._conf_path:
            with contextlib.suppress(OSError):
                os.unlink(self._conf_path)
            self._conf_path = None

    async def _nodes_ready(self) -> bool:
        if not shutil.which("pactl"):
            return False
        try:
            sinks = await asyncio.to_thread(
                subprocess.check_output,
                ["pactl", "list", "short", "sinks"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=1.5,
            )
            sources = await asyncio.to_thread(
                subprocess.check_output,
                ["pactl", "list", "short", "sources"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=1.5,
            )
            return self.sink_name in sinks and self.source_name in sources
        except Exception:
            return False

    async def start(self) -> bool:
        """Recover from any stale AEC nodes/processes and start fresh PipeWire WebRTC AEC."""
        if self.active and self._proc and self._proc.returncode is None:
            return True
        await self.stop()

        cleaned = await asyncio.to_thread(_cleanup_stale_aec_sync, self.sink_name, self.source_name)
        if cleaned:
            print(f"[milo.aec] cleaned up {cleaned} stale AEC artifact(s) before startup")
            await asyncio.sleep(0.12)

        if not shutil.which("pipewire"):
            print("[milo.aec] pipewire not found (falling back to half-duplex)")
            return False

        fd, conf_path = tempfile.mkstemp(prefix="milo-aec-", suffix=".conf")
        try:
            content = _AEC_CONF_TEMPLATE.format(
                sink_name=self.sink_name,
                source_name=self.source_name,
            )
            os.write(fd, content.encode("utf-8"))
            os.close(fd)
            self._conf_path = conf_path

            self._proc = await asyncio.create_subprocess_exec(
                "pipewire",
                "-c",
                conf_path,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except Exception as exc:
            print(f"[milo.aec] failed to launch pipewire AEC (falling back to half-duplex): {exc}")
            await self.stop()
            return False

        for _ in range(20):
            if self._proc.returncode is not None:
                err = b""
                if self._proc.stderr:
                    with contextlib.suppress(Exception):
                        err = await self._proc.stderr.read()
                print(
                    "[milo.aec] pipewire AEC exited early (falling back to half-duplex): "
                    f"rc={self._proc.returncode} {err.decode('utf-8', 'replace').strip()}"
                )
                await self.stop()
                return False
            if await self._nodes_ready():
                self.active = True
                print(
                    f"[milo.aec] WebRTC AEC active (sink={self.sink_name}, source={self.source_name})"
                )
                return True
            await asyncio.sleep(0.1)

        print("[milo.aec] timed out waiting for AEC nodes (falling back to half-duplex)")
        await self.stop()
        return False

    async def stop(self) -> None:
        """Terminate runtime PipeWire AEC client and remove temporary config."""
        self.active = False
        proc = self._proc
        self._proc = None
        if proc and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.5)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
        if self._conf_path:
            with contextlib.suppress(OSError):
                os.unlink(self._conf_path)
            self._conf_path = None
