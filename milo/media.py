"""MPRIS media control (playerctl or gdbus D-Bus fallback) and smooth audio ducking."""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
from typing import Any, Callable

_MPRIS_BUS_RE = re.compile(r"'(org\.mpris\.MediaPlayer2\.[^']+)'")
_GVAR_STR_RE = re.compile(r"'(.*?)'")
_GVAR_FLOAT_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)")
_META_TITLE_RE = re.compile(r"'xesam:title'\s*:\s*<'([^']*)'>")
_META_ARTIST_RE = re.compile(r"'xesam:artist'\s*:\s*<\[(?:\s*'([^']*)')?")


async def _run_cmd_default(*args: str, timeout: float = 1.5) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return proc.returncode or 0, out_b.decode("utf-8", errors="replace").strip()
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        return 124, "timed out"


async def list_mpris_buses(run_cmd: Callable[..., Any] = _run_cmd_default) -> list[str]:
    if not shutil.which("gdbus"):
        return []
    rc, out = await run_cmd(
        "gdbus",
        "call",
        "--session",
        "--dest",
        "org.freedesktop.DBus",
        "--object-path",
        "/org/freedesktop/DBus",
        "--method",
        "org.freedesktop.DBus.ListNames",
    )
    if rc != 0:
        return []
    return _MPRIS_BUS_RE.findall(out)


async def _gdbus_get_prop(
    bus_name: str,
    prop: str,
    run_cmd: Callable[..., Any] = _run_cmd_default,
) -> tuple[int, str]:
    return await run_cmd(
        "gdbus",
        "call",
        "--session",
        "--dest",
        bus_name,
        "--object-path",
        "/org/mpris/MediaPlayer2",
        "--method",
        "org.freedesktop.DBus.Properties.Get",
        "org.mpris.MediaPlayer2.Player",
        prop,
    )


async def mpris_action(
    verb: str,
    run_cmd: Callable[..., Any] = _run_cmd_default,
) -> tuple[bool, str]:
    """Execute play|pause|play-pause|next|previous|metadata cleanly via playerctl or gdbus."""
    action = verb.strip().lower()
    if shutil.which("playerctl"):
        if action == "metadata":
            rc_st, st = await run_cmd("playerctl", "status")
            rc_m, meta = await run_cmd("playerctl", "metadata", "--format", "{{title}}|||{{artist}}")
            if rc_m == 0 and meta and "|||" in meta:
                title, artist = (p.strip() for p in meta.split("|||", 1))
                if title and artist:
                    return True, f"Currently playing {title} by {artist}."
                if title:
                    return True, f"Currently playing {title}."
            if rc_st == 0 and st:
                return True, f"Media player is {st.lower()} with no track metadata."
            return False, "Nothing is playing right now."
        pctl_map = {
            "play": "play",
            "pause": "pause",
            "play-pause": "play-pause",
            "toggle": "play-pause",
            "next": "next",
            "previous": "previous",
        }
        sub = pctl_map.get(action, action)
        rc, out = await run_cmd("playerctl", sub)
        return rc == 0, out

    # Fallback via native D-Bus MPRIS2 (works without playerctl package)
    buses = await list_mpris_buses(run_cmd)
    if not buses:
        return False, "Nothing is playing right now." if action == "metadata" else "No active media player."

    # Prefer an actively Playing bus first
    selected = buses[0]
    selected_status = "Stopped"
    for bus in buses:
        rc, st_out = await _gdbus_get_prop(bus, "PlaybackStatus", run_cmd)
        if rc == 0:
            m = _GVAR_STR_RE.search(st_out)
            st_val = m.group(1) if m else ""
            if st_val == "Playing":
                selected = bus
                selected_status = st_val
                break
            if selected_status == "Stopped" and st_val:
                selected = bus
                selected_status = st_val

    if action == "metadata":
        rc_m, meta_out = await _gdbus_get_prop(selected, "Metadata", run_cmd)
        if rc_m == 0 and meta_out:
            tm = _META_TITLE_RE.search(meta_out)
            am = _META_ARTIST_RE.search(meta_out)
            title = tm.group(1).strip() if tm else ""
            artist = am.group(1).strip() if (am and am.group(1)) else ""
            if title and artist:
                return True, f"Currently playing {title} by {artist}."
            if title:
                return True, f"Currently playing {title}."
        return True, "Nothing is playing right now."

    method_map = {
        "play": "Play",
        "pause": "Pause",
        "play-pause": "PlayPause",
        "toggle": "PlayPause",
        "next": "Next",
        "previous": "Previous",
    }
    dbus_method = method_map.get(action)
    if not dbus_method:
        return False, f"Unknown media verb: {verb}"

    rc, out = await run_cmd(
        "gdbus",
        "call",
        "--session",
        "--dest",
        selected,
        "--object-path",
        "/org/mpris/MediaPlayer2",
        "--method",
        f"org.mpris.MediaPlayer2.Player.{dbus_method}",
    )
    return rc == 0, out


class MPRISDucker:
    """Smoothly ducks active MPRIS playback ~50% while listening/speaking, restoring 400ms after idle."""

    def __init__(
        self,
        duck_factor: float = 0.5,
        restore_delay_s: float = 0.4,
        run_cmd: Callable[..., Any] = _run_cmd_default,
    ) -> None:
        self._duck_factor = duck_factor
        self._restore_delay_s = restore_delay_s
        self._run_cmd = run_cmd
        self._saved_volumes: dict[str, float] = {}
        self._restore_task: asyncio.Task[None] | None = None
        self._ducked = False
        self._lock = asyncio.Lock()

    async def _set_playerctl_vol(self, player: str, vol: float) -> bool:
        cmd = ["playerctl", f"--player={player}", "volume", f"{vol:.3f}"] if player != "_default" else ["playerctl", "volume", f"{vol:.3f}"]
        rc, _ = await self._run_cmd(*cmd)
        return rc == 0

    async def _set_gdbus_vol(self, bus: str, vol: float) -> bool:
        rc, _ = await self._run_cmd(
            "gdbus",
            "call",
            "--session",
            "--dest",
            bus,
            "--object-path",
            "/org/mpris/MediaPlayer2",
            "--method",
            "org.freedesktop.DBus.Properties.Set",
            "org.mpris.MediaPlayer2.Player",
            "Volume",
            f"<double {vol:.3f}>",
        )
        return rc == 0

    async def duck(self) -> None:
        if self._restore_task and not self._restore_task.done():
            self._restore_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._restore_task
        self._restore_task = None

        async with self._lock:
            if self._ducked:
                return
            if shutil.which("playerctl"):
                rc_l, players_raw = await self._run_cmd("playerctl", "-l")
                players = [p.strip() for p in players_raw.splitlines() if p.strip()] if rc_l == 0 else []
                for pl in players:
                    rc_s, st = await self._run_cmd("playerctl", f"--player={pl}", "status")
                    if rc_s != 0 or st.strip().lower() != "playing":
                        continue
                    rc_v, vol_raw = await self._run_cmd("playerctl", f"--player={pl}", "volume")
                    if rc_v == 0:
                        try:
                            orig = float(vol_raw.strip())
                            if orig > 0.05:
                                self._saved_volumes[f"pctl:{pl}"] = orig
                                await self._set_playerctl_vol(pl, max(0.05, orig * self._duck_factor))
                        except ValueError:
                            pass
            else:
                for bus in await list_mpris_buses(self._run_cmd):
                    rc_s, st_out = await _gdbus_get_prop(bus, "PlaybackStatus", self._run_cmd)
                    if rc_s != 0 or "'Playing'" not in st_out:
                        continue
                    rc_v, v_out = await _gdbus_get_prop(bus, "Volume", self._run_cmd)
                    if rc_v == 0:
                        m = _GVAR_FLOAT_RE.search(v_out)
                        if m:
                            orig = float(m.group(1))
                            if orig > 0.05:
                                self._saved_volumes[f"dbus:{bus}"] = orig
                                await self._set_gdbus_vol(bus, max(0.05, orig * self._duck_factor))
            self._ducked = bool(self._saved_volumes)

    def schedule_restore(self) -> None:
        if self._restore_task and not self._restore_task.done():
            self._restore_task.cancel()
        if not self._saved_volumes and not self._ducked:
            return

        async def _delayed() -> None:
            await asyncio.sleep(self._restore_delay_s)
            await self.restore_now()

        self._restore_task = asyncio.create_task(_delayed())

    async def restore_now(self) -> None:
        if self._restore_task and not self._restore_task.done() and asyncio.current_task() is not self._restore_task:
            self._restore_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._restore_task
        self._restore_task = None

        async with self._lock:
            saved = dict(self._saved_volumes)
            self._saved_volumes.clear()
            self._ducked = False
            for key, orig in saved.items():
                if key.startswith("pctl:"):
                    await self._set_playerctl_vol(key[5:], orig)
                elif key.startswith("dbus:"):
                    await self._set_gdbus_vol(key[5:], orig)
