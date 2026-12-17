"""Deterministic Tier-0 Intent Router (<20 ms) running before LLM + shared weather helper."""

from __future__ import annotations

import asyncio
import contextlib
import html as _html
import json
import re
import shlex
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

import aiohttp

from milo.catalog import DesktopCatalog, normalize_keybind_combo
from milo.hud import HudStore
from milo.media import mpris_action
from milo.safety import evaluate_action_risk

# --- Volume / Brightness / Media ---
_VOL_SET_RE = re.compile(
    r"^(?:please\s+)?(?:(?:set|turn|put|change|make)\s+(?:the\s+)?(?:volume(?:\s+to)?|it(?:\s+to)?)|volume)\s*(\d{1,3})\s*%?(?:\s+percent)?$",
    re.I,
)
_VOL_UP_RE = re.compile(
    r"^(?:please\s+)?(?:(?:turn|raise|increase)\s+up\s+(?:the\s+)?volume|(?:turn|volume|raise|increase)\s+(?:the\s+)?volume\s+up|volume\s+up|increase\s+(?:the\s+)?volume|louder)$",
    re.I,
)
_VOL_DOWN_RE = re.compile(
    r"^(?:please\s+)?(?:(?:turn|lower|decrease)\s+down\s+(?:the\s+)?volume|(?:turn|volume|lower|decrease)\s+(?:the\s+)?volume\s+down|volume\s+down|decrease\s+(?:the\s+)?volume|lower\s+(?:the\s+)?volume|quieter)$",
    re.I,
)
_MUTE_RE = re.compile(r"^(?:please\s+)?mute(?:\s+(?:the\s+)?(?:volume|audio|sound))?$", re.I)
_UNMUTE_RE = re.compile(r"^(?:please\s+)?unmute(?:\s+(?:the\s+)?(?:volume|audio|sound))?$", re.I)

_BRIGHT_SET_RE = re.compile(
    r"^(?:please\s+)?(?:set\s+(?:the\s+)?)?(?:screen\s+)?brightness(?:\s+to)?\s+(\d{1,3})\s*%?(?:\s+percent)?$",
    re.I,
)
_BRIGHT_UP_RE = re.compile(
    r"^(?:please\s+)?(?:(?:turn\s+up|increase|raise)\s+(?:the\s+)?(?:screen\s+)?brightness|(?:screen\s+)?brightness\s+up|brighter)$",
    re.I,
)
_BRIGHT_DOWN_RE = re.compile(
    r"^(?:please\s+)?(?:(?:turn\s+down|decrease|lower)\s+(?:the\s+)?(?:screen\s+)?brightness|(?:screen\s+)?brightness\s+down|dimmer|dim\s+(?:the\s+)?screen)$",
    re.I,
)

_MEDIA_PLAY_RE = re.compile(r"^(?:please\s+)?(?:play|resume)(?:\s+(?:the\s+)?(?:music|audio|media|playback|song))?$", re.I)
_MEDIA_PAUSE_RE = re.compile(r"^(?:please\s+)?(?:pause|stop)(?:\s+(?:the\s+)?(?:music|audio|media|playback|video|song))?$", re.I)
_MEDIA_TOGGLE_RE = re.compile(r"^(?:please\s+)?(?:toggle\s+playback|play\s*/?\s*pause)$", re.I)
_MEDIA_NEXT_RE = re.compile(r"^(?:please\s+)?(?:next\s+(?:track|song)|skip(?:\s+(?:this\s+)?(?:song|track))?)$", re.I)
_MEDIA_PREV_RE = re.compile(r"^(?:please\s+)?(?:(?:prev|previous)\s+(?:track|song)|go\s+back\s+a\s+song)$", re.I)
_MEDIA_WHAT_RE = re.compile(
    r"^(?:what(?:\s+is|'s)\s+(?:currently\s+)?playing|what\s+(?:song|track|music)\s+is\s+playing|current\s+(?:song|track))$",
    re.I,
)

# --- Hyprland Windows & Workspaces ---
_WS_MOVE_RE = re.compile(
    r"^(?:please\s+)?(?:move|send|put)\s+(?:this\s+|the\s+|active\s+)?(?:window\s+)?to\s+workspace\s+(\d{1,2})$",
    re.I,
)
_WS_SWITCH_RE = re.compile(
    r"^(?:please\s+)?(?:(?:switch|go|jump)\s+to\s+)?workspace\s+(\d{1,2})$",
    re.I,
)
_FULLSCREEN_RE = re.compile(r"^(?:please\s+)?(?:toggle\s+)?full\s*screen$", re.I)
_FLOAT_CENTER_RE = re.compile(
    r"^(?:please\s+)?float\s+(?:and|&)\s+center(?:\s+(?:this|the|active)?\s*window)?$",
    re.I,
)
_FLOAT_RE = re.compile(r"^(?:please\s+)?(?:toggle\s+float(?:ing)?|float\s+(?:this\s+)?window|make\s+window\s+floating)$", re.I)
_SWAP_WIN_RE = re.compile(
    r"^(?:please\s+)?swap\s+(?:this\s+|two\s+|the\s+)?windows?(?:\s+(?:to\s+the\s+)?(left|right|up|down))?$",
    re.I,
)
_FOCUS_DIR_RE = re.compile(
    r"^(?:please\s+)?focus(?:\s+window)?(?:\s+to\s+the)?\s+(left|right|up|down)$",
    re.I,
)
_SCRATCH_MOVE_RE = re.compile(
    r"^(?:please\s+)?(?:stash|move|send|hide)\s+(?:this\s+|the\s+|active\s+)?(?:window\s+)?(?:in|to)\s+(?:the\s+)?scratchpad$",
    re.I,
)
_SCRATCH_TOGGLE_RE = re.compile(
    r"^(?:please\s+)?(?:bring\s+back|show|toggle|open)\s+(?:the\s+)?scratchpad$",
    re.I,
)
_LIST_WINDOWS_RE = re.compile(
    r"^(?:what\s+windows\s+are\s+open|list\s+(?:the\s+)?open\s+windows|show\s+open\s+windows)$",
    re.I,
)

# --- Omarchy System Actions ---
_THEME_RE = re.compile(
    r"^(?:please\s+)?(?:switch|change|set)(?:\s+the)?\s+theme(?:\s+to)?\s+([a-zA-Z0-9._\s-]+)$",
    re.I,
)
_LIGHT_DARK_RE = re.compile(
    r"^(?:please\s+)?(?:toggle|switch(?:\s+to)?|enable)\s+(light|dark)\s+mode$",
    re.I,
)
_SCREENSHOT_RE = re.compile(
    r"^(?:please\s+)?(?:take\s+a\s+|capture\s+)?screenshot(?:\s+(?:of\s+)?(?:the\s+)?(active\s+window|window|windows|region|screen|fullscreen))?$",
    re.I,
)
_RECORDING_RE = re.compile(
    r"^(?:please\s+)?(?:start|toggle|take)?\s*(?:a\s+)?screen\s*record(?:ing)?(?:\s+(with|without|no)\s+audio)?$",
    re.I,
)
_APPEARANCE_RE = re.compile(
    r"^(?:please\s+)?(?:open|show)\s+(?:the\s+)?omarchy\s+(?:appearance|style|look|theme)\s+menu$",
    re.I,
)
_DND_RE = re.compile(
    r"^(?:please\s+)?(?:turn\s+(?:on|off)|enable|disable|toggle)\s+(?:do\s+not\s+disturb|dnd|notifications?)$",
    re.I,
)
_BATTERY_WEATHER_RE = re.compile(
    r"^(?:what(?:'s|\s+is)\s+my\s+|check\s+)?battery(?:\s+(?:and|\+)\s+(?:the\s+)?weather(?:\s+(?:in|for|at)\s+(.+))?)?$",
    re.I,
)

# --- Shell / Clipboard / Files ---
_CLIPBOARD_RE = re.compile(
    r"^(?:please\s+)?(?:(?:read|summarize|show)\s+)?(?:what(?:'s|\s+is)\s+in\s+)?(?:my\s+|the\s+)?clipboard$",
    re.I,
)
_ZOXIDE_RE = re.compile(
    r"^(?:please\s+)?(?:find|jump\s+to|go\s+to|open)\s+(?:my\s+)?(?:project(?:\s+folder)?|repo|directory)\s+([a-zA-Z0-9._-]+)$",
    re.I,
)
_FD_RE = re.compile(
    r"^(?:please\s+)?(?:find|search(?:\s+for)?)\s+files?\s+(?:named\s+|called\s+)?([^\s]+)(?:\s+in\s+(.+))?$",
    re.I,
)

_CLEAR_HUD_RE = re.compile(
    r"^(?:please\s+)?(?:clear|dismiss)\s+(?:the\s+)?(?:all\s+)?(?:hud|overlay|cards)(?:\s+cards)?$",
    re.I,
)
_HELP_RE = re.compile(
    r"^(?:(?:show|open|display)\s+)?(?:(?:me|my|the)\s+)?(?:milo\s+help|help|commands?|what\s+can\s+i\s+say|what\s+can\s+you\s+do|cheat\s*sheet|man)(?:\s+(?:menu|card|guide))?$",
    re.I,
)
HELP_CARD_ID = "milo-help"
HELP_SPOKEN_REPLY = "Showing your Milo command guide on screen. Say clear HUD when you are done."
_WEATHER_RE = re.compile(
    r"^(?:please\s+)?(?:check\s+|what(?:'s|\s+is)\s+|how(?:'s|\s+is)\s+)?(?:the\s+)?weather(?:\s+(?:in|for|at)\s+(.+))?$",
    re.I,
)
_OPEN_APP_RE = re.compile(
    r"^(?:(?:can|could|would)\s+you\s+)?(?:open|launch|start|run)\s+(?:a\s+|an\s+|the\s+|my\s+)?(.+)$",
    re.I,
)
_NEW_INSTANCE_PREFIX_RE = re.compile(r"^(?:second|new|another|fresh)\s+", re.I)
_CORRECTION_SPLIT_RE = re.compile(r"(?:,?\s*(?:actually|wait|never\s*mind|no|instead)\b[,:\s]*)+", re.I)
_LEADING_FILLER_RE = re.compile(r"^(?:(?:please|thanks|thank\s+you)[,\s]+)+", re.I)
_TRAILING_FILLER_RE = re.compile(r"(?:[,\s]+\b(?:please|thanks|thank\s+you|for\s+me|now)\b)+$", re.I)
_NON_SINGLE_APP_RE = re.compile(
    r"(?:\b(?:and|then|with|to|for|from|in|into|on|search|find|compute|calculate|about|command|script|tests?)\b|(://|/|~|\.[a-z0-9]{1,5}\b))",
    re.I,
)

_DIR_MAP = {"left": "l", "right": "r", "up": "u", "down": "d"}
_OPEN_APP_ALIASES: dict[str, str] = {
    "calculator": "omacalc",
    "calc": "omacalc",
    "chrome": "google-chrome-stable",
    "google chrome": "google-chrome-stable",
    "browser": "chromium",
    "terminal": "ghostty",
    "files": "nautilus",
    "file manager": "nautilus",
}


async def run_os_command(*args: str, timeout: float = 3.0) -> tuple[int, str]:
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


async def fetch_weather(
    city: str,
    hud: HudStore | None = None,
    on_hud_change: Callable[[], Awaitable[None]] | None = None,
) -> tuple[bool, str, str]:
    """Shared wttr.in JSON weather lookup + transparent HUD card pinning."""
    place = (city or "").strip().rstrip("?.!") or "here"
    url = f"https://wttr.in/{urllib.parse.quote(place)}?format=j1"
    async with aiohttp.ClientSession() as session:
        async with session.get(
            url,
            headers={"User-Agent": "milo-copilot/0.1"},
            timeout=aiohttp.ClientTimeout(total=3.0),
        ) as resp:
            resp.raise_for_status()
            data = await resp.json(content_type=None)
    cc = data["current_condition"][0]
    w0 = data["weather"][0]
    temp_c = str(cc.get("temp_C", "")).strip()
    feels_c = str(cc.get("FeelsLikeC", "")).strip()
    desc = str((cc.get("weatherDesc") or [{}])[0].get("value", "")).strip()
    humidity = str(cc.get("humidity", "")).strip()
    wind = str(cc.get("windspeedKmph", "")).strip()
    low_c = str(w0.get("mintempC", "")).strip()
    high_c = str(w0.get("maxtempC", "")).strip()
    city_label = place.title() if place.lower() != "here" else "Local"
    spoken = (
        f"It's currently {temp_c} degrees and {desc.lower()} in {city_label}, "
        f"with a high of {high_c} and a low of {low_c}."
    )
    if hud is not None:
        slug = re.sub(r"[^a-z0-9]+", "-", city_label.lower()).strip("-") or "local"
        body = (
            f"{temp_c}°C · {desc} (feels {feels_c}°C)\n"
            f"High {high_c}°C / Low {low_c}°C · Humidity {humidity}% · Wind {wind} km/h"
        )
        hud.add_card(
            kind="card",
            title=f"Weather · {city_label}",
            body=body,
            card_id=f"weather-{slug}",
            ttl=120,
        )
        if on_hud_change:
            await on_hud_change()
    return True, f"wttr.in {city_label}: {temp_c}C {desc}", spoken


def build_help_html(wake_name: str = "Milo") -> str:
    """Build sanitized Qt RichText onboarding command guide HTML for the HUD overlay."""
    safe_wake = _html.escape((wake_name or "Milo").strip() or "Milo")
    sections = [
        (
            "Wake &amp; Controls",
            f"<code>ALT+SPACE</code> pill · <code>{safe_wake}, ...</code> · "
            "<code>Esc</code> (1st interrupt, 2nd close) · voice barge-in",
        ),
        (
            "Apps &amp; Phonetic Picks",
            "<code>Open / Run &lt;app&gt;</code> · <code>Open a second &lt;app&gt;</code> · "
            "<code>Yes / No</code> &amp; <code>1 / 2 / 3</code> picks",
        ),
        (
            "Hyprland Windows",
            "<code>Workspace &lt;N&gt;</code> · <code>Send to workspace &lt;N&gt;</code> · "
            "<code>Float &amp; center</code> · <code>Fullscreen</code> · "
            "<code>Swap windows</code> · <code>Scratchpad</code> · <code>Open windows?</code>",
        ),
        (
            "Audio, Theme &amp; Capture",
            "<code>Volume &lt;N&gt;%</code> · <code>Pause / Next</code> · <code>What song?</code> · "
            "<code>Switch to &lt;theme&gt;</code> · <code>Screenshot</code> · <code>Clear HUD</code>",
        ),
        (
            "Files, Web &amp; CU",
            "<code>Weather in &lt;city&gt;</code> · <code>Read clipboard</code> · "
            "<code>Find project &lt;name&gt;</code> · <code>Click &lt;control&gt;</code> · "
            "<code>Scroll down</code>",
        ),
    ]
    blocks = [f"<p><b>{title}</b><br/>{items}</p>" for title, items in sections]
    blocks.append("<hr/><p><small><i>Say &quot;clear HUD&quot; or click ✕ when you are done.</i></small></p>")
    return "".join(blocks)


@dataclass
class RouteResult:
    handled: bool
    reply: str = ""
    ok: bool = True
    tier: str = "green"
    intent: str = ""
    announce: str = ""
    requires_cu: bool = True
    choices: list[dict[str, Any]] | None = None
    choice_prompt: str = ""


class IntentRouter:
    """Deterministic Tier-0 intent router (<20 ms) intercepting common OS/desktop requests."""

    def __init__(
        self,
        catalog: DesktopCatalog | None = None,
        hud: HudStore | None = None,
        run_cmd: Callable[..., Any] = run_os_command,
        weather_fn: Callable[..., Awaitable[tuple[bool, str, str]]] = fetch_weather,
        wake_name: str = "Milo",
    ) -> None:
        self.catalog = catalog if catalog is not None else DesktopCatalog()
        self.hud = hud
        self._run_cmd = run_cmd
        self._weather_fn = weather_fn
        self.wake_name = wake_name

    async def show_help(
        self,
        *,
        wake_name: str | None = None,
        on_hud_change: Callable[[], Awaitable[None]] | None = None,
    ) -> RouteResult:
        """Pin or replace the structured 'milo-help' HTML guide card and return short spoken reply."""
        name = wake_name or self.wake_name or "Milo"
        if self.hud is not None:
            self.hud.add_card(
                kind="html",
                title=f"{name} Command Guide",
                html=build_help_html(name),
                card_id=HELP_CARD_ID,
            )
            if on_hud_change:
                await on_hud_change()
        return RouteResult(
            handled=True,
            ok=True,
            reply=HELP_SPOKEN_REPLY,
            intent="help",
            requires_cu=False,
        )

    def _clean_text(self, user_text: str) -> str:
        s = re.sub(r"\s+", " ", (user_text or "").strip()).rstrip(".!?")
        while True:
            nxt = _LEADING_FILLER_RE.sub("", s).strip()
            nxt = _TRAILING_FILLER_RE.sub("", nxt).strip().rstrip(",;:")
            if nxt == s:
                break
            s = nxt
        return s

    def _normalize_mid_correction(self, cleaned: str) -> str:
        """Apply trailing self-correction clause (e.g. 'set volume to 80, actually wait make it 35%')."""
        if not _CORRECTION_SPLIT_RE.search(cleaned):
            return cleaned
        parts = [p.strip() for p in _CORRECTION_SPLIT_RE.split(cleaned) if p.strip()]
        if len(parts) < 2:
            return cleaned
        head, tail = parts[0], parts[-1]
        if m := re.match(r"^(?:make\s+it|change\s+it\s+to|set\s+(?:it\s+)?to)\s+(.+)$", tail, re.I):
            val = m.group(1).strip()
            low_head = head.lower()
            if "volume" in low_head:
                return f"set volume to {val}"
            if "brightness" in low_head:
                return f"set brightness to {val}"
            if "workspace" in low_head:
                return f"workspace {val}"
        return tail

    async def _find_existing_window(self, hint: str, binary: str = "") -> str | None:
        rc, raw = await self._run_cmd("hyprctl", "-j", "clients")
        if rc != 0 or not raw:
            return None
        try:
            clients = json.loads(raw)
        except Exception:
            return None
        if not isinstance(clients, list):
            return None
        low_hint = hint.lower()
        low_bin = binary.lower()
        for c in clients:
            if not isinstance(c, dict):
                continue
            cls = str(c.get("class") or c.get("initialClass") or "").lower()
            title = str(c.get("title") or c.get("initialTitle") or "").lower()
            addr = str(c.get("address") or "").strip()
            if not addr:
                continue
            if (low_bin and (low_bin in cls or low_bin in title)) or (low_hint and (low_hint in cls or low_hint in title)):
                return addr
            if low_bin == "omacalc" and "calc" in cls:
                return addr
            if low_bin == "google-chrome-stable" and "chrome" in cls:
                return addr
        return None

    async def _read_battery_status(self) -> str:
        for bat in sorted(Path("/sys/class/power_supply").glob("BAT*")):
            cap_f = bat / "capacity"
            st_f = bat / "status"
            if cap_f.is_file():
                cap = cap_f.read_text(encoding="utf-8").strip()
                st = st_f.read_text(encoding="utf-8").strip().lower() if st_f.is_file() else ""
                return f"Battery is at {cap}%" + (f" ({st})" if st else "")
        rc, out = await self._run_cmd("upower", "-i", "/org/freedesktop/UPower/devices/battery_BAT0")
        if rc == 0 and (m := re.search(r"percentage:\s*(\d+%)", out)):
            return f"Battery is at {m.group(1)}"
        return "Power source is AC"

    async def execute_catalog_hit(
        self,
        hit: dict[str, Any],
        *,
        force_new: bool = False,
        on_announce: Callable[[str], Awaitable[None]] | None = None,
    ) -> RouteResult:
        """Execute a resolved catalog app/keybind hit (never fakes success when launch fails)."""
        if hit.get("kind") == "keybind":
            combo = normalize_keybind_combo(str(hit.get("combo") or ""))
            tier, _ = evaluate_action_risk("use_bind", args={"target": combo}, bind_description=str(hit.get("name") or ""))
            if tier == "red":
                return RouteResult(handled=False, ok=False, intent="open_keybind_blocked")
            if on_announce:
                await on_announce(f"Opening {hit['name']}.")
            rc, _ = await self._run_cmd("hypruse", "use_bind", combo)
            return RouteResult(
                handled=True,
                ok=(rc == 0),
                reply=(f"Opened {hit['name']}." if rc == 0 else f"Couldn't open {hit['name']}."),
                tier=tier,
                intent="open_keybind",
            )

        binary = str(hit.get("binary") or "").strip()
        name = str(hit.get("name") or binary).strip()
        if not binary:
            return RouteResult(handled=False, ok=False, intent="launch_invalid")

        if not force_new:
            existing_addr = await self._find_existing_window(name, binary)
            if existing_addr:
                rc, _ = await self._run_cmd("hyprctl", "dispatch", "focuswindow", f"address:{existing_addr}")
                return RouteResult(
                    handled=True,
                    ok=(rc == 0),
                    reply=(f"Here you go — focused {name}." if rc == 0 else f"Couldn't focus {name}."),
                    intent="focus_app",
                )

        exec_str = str(hit.get("exec") or binary)
        try:
            argv = shlex.split(exec_str)
        except ValueError:
            argv = [binary]
        rc, _ = await self._run_cmd("hypruse", "launch", "--", *argv, timeout=8.0)
        return RouteResult(
            handled=True,
            ok=(rc == 0),
            reply=(f"Opened a new {name}." if (force_new and rc == 0) else f"Opened {name}." if rc == 0 else f"Couldn't open {name}."),
            intent="launch_app",
        )

    @staticmethod
    def format_choice_prompt(candidates: list[dict[str, Any]], label_prefix: str = "Did you mean") -> str:
        if len(candidates) == 1:
            return f"{label_prefix} {candidates[0]['name']}? Say yes or no."
        opts_str = ", ".join(f"{i} {c['name']}" for i, c in enumerate(candidates, 1))
        nums = ", ".join(str(i) for i in range(1, len(candidates) + 1))
        return f"{label_prefix}: {opts_str}? Say {nums}, or no."

    async def try_route(
        self,
        user_text: str,
        *,
        on_hud_change: Callable[[], Awaitable[None]] | None = None,
        on_announce: Callable[[str], Awaitable[None]] | None = None,
    ) -> RouteResult | None:
        """Attempt fast deterministic handling before invoking the LLM; returns None if not matched."""
        cleaned = self._normalize_mid_correction(self._clean_text(user_text))
        if not cleaned:
            return None

        # 0. Onboarding Command Guide / Help (must run before _OPEN_APP_RE for 'open help')
        if _HELP_RE.match(cleaned):
            return await self.show_help(on_hud_change=on_hud_change)

        # 1. Clear HUD / overlay
        if _CLEAR_HUD_RE.match(cleaned):
            if self.hud is not None:
                self.hud.clear()
                if on_hud_change:
                    await on_hud_change()
            return RouteResult(handled=True, reply="Cleared the overlay.", intent="clear_hud", requires_cu=False)

        # 2. Volume (wpctl)
        if m := _VOL_SET_RE.match(cleaned):
            pct = max(0, min(150, int(m.group(1))))
            rc, _ = await self._run_cmd("wpctl", "set-volume", "-l", "1.5", "@DEFAULT_AUDIO_SINK@", f"{pct}%")
            return RouteResult(handled=True, ok=(rc == 0), reply=(f"Volume set to {pct}%." if rc == 0 else "Couldn't change volume."), intent="volume")
        if _VOL_UP_RE.match(cleaned):
            rc, _ = await self._run_cmd("wpctl", "set-volume", "-l", "1.5", "@DEFAULT_AUDIO_SINK@", "5%+")
            return RouteResult(handled=True, ok=(rc == 0), reply=("Volume up." if rc == 0 else "Couldn't raise volume."), intent="volume")
        if _VOL_DOWN_RE.match(cleaned):
            rc, _ = await self._run_cmd("wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "5%-")
            return RouteResult(handled=True, ok=(rc == 0), reply=("Volume down." if rc == 0 else "Couldn't lower volume."), intent="volume")
        if _MUTE_RE.match(cleaned):
            rc, _ = await self._run_cmd("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1")
            return RouteResult(handled=True, ok=(rc == 0), reply=("Muted." if rc == 0 else "Couldn't mute audio."), intent="volume")
        if _UNMUTE_RE.match(cleaned):
            rc, _ = await self._run_cmd("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0")
            return RouteResult(handled=True, ok=(rc == 0), reply=("Unmuted." if rc == 0 else "Couldn't unmute audio."), intent="volume")

        # 3. Brightness (brightnessctl)
        if m := _BRIGHT_SET_RE.match(cleaned):
            pct = max(1, min(100, int(m.group(1))))
            rc, _ = await self._run_cmd("brightnessctl", "set", f"{pct}%")
            return RouteResult(handled=True, ok=(rc == 0), reply=(f"Brightness set to {pct}%." if rc == 0 else "Couldn't adjust brightness."), intent="brightness")
        if _BRIGHT_UP_RE.match(cleaned):
            rc, _ = await self._run_cmd("brightnessctl", "set", "+10%")
            return RouteResult(handled=True, ok=(rc == 0), reply=("Brightness up." if rc == 0 else "Couldn't increase brightness."), intent="brightness")
        if _BRIGHT_DOWN_RE.match(cleaned):
            rc, _ = await self._run_cmd("brightnessctl", "set", "10%-")
            return RouteResult(handled=True, ok=(rc == 0), reply=("Brightness down." if rc == 0 else "Couldn't lower brightness."), intent="brightness")

        # 4. Media (playerctl or gdbus MPRIS fallback)
        if _MEDIA_WHAT_RE.match(cleaned):
            ok, msg = await mpris_action("metadata", self._run_cmd)
            return RouteResult(handled=True, ok=ok, reply=msg, intent="media", requires_cu=False)
        if _MEDIA_PLAY_RE.match(cleaned):
            ok, _ = await mpris_action("play", self._run_cmd)
            return RouteResult(handled=True, ok=ok, reply=("Playing." if ok else "No active media player."), intent="media")
        if _MEDIA_PAUSE_RE.match(cleaned):
            ok, _ = await mpris_action("pause", self._run_cmd)
            return RouteResult(handled=True, ok=ok, reply=("Paused." if ok else "No active media player."), intent="media")
        if _MEDIA_TOGGLE_RE.match(cleaned):
            ok, _ = await mpris_action("play-pause", self._run_cmd)
            return RouteResult(handled=True, ok=ok, reply=("Toggled playback." if ok else "No active media player."), intent="media")
        if _MEDIA_NEXT_RE.match(cleaned):
            ok, _ = await mpris_action("next", self._run_cmd)
            return RouteResult(handled=True, ok=ok, reply=("Skipped to next track." if ok else "No active media player."), intent="media")
        if _MEDIA_PREV_RE.match(cleaned):
            ok, _ = await mpris_action("previous", self._run_cmd)
            return RouteResult(handled=True, ok=ok, reply=("Previous track." if ok else "No active media player."), intent="media")

        # 5. Hyprland workspaces & window controls
        if m := _WS_MOVE_RE.match(cleaned):
            ws = m.group(1)
            rc, _ = await self._run_cmd("hyprctl", "dispatch", "movetoworkspace", ws)
            return RouteResult(handled=True, ok=(rc == 0), reply=(f"Moved window to workspace {ws}." if rc == 0 else "Couldn't move window."), intent="workspace")
        if m := _WS_SWITCH_RE.match(cleaned):
            ws = m.group(1)
            rc, _ = await self._run_cmd("hyprctl", "dispatch", "workspace", ws)
            return RouteResult(handled=True, ok=(rc == 0), reply=(f"Switched to workspace {ws}." if rc == 0 else "Couldn't switch workspace."), intent="workspace")
        if _FULLSCREEN_RE.match(cleaned):
            rc, _ = await self._run_cmd("hyprctl", "dispatch", "fullscreen", "0")
            return RouteResult(handled=True, ok=(rc == 0), reply=("Toggled fullscreen." if rc == 0 else "Couldn't toggle fullscreen."), intent="fullscreen")
        if _FLOAT_CENTER_RE.match(cleaned):
            rc1, _ = await self._run_cmd("hyprctl", "dispatch", "togglefloating")
            rc2, _ = await self._run_cmd("hyprctl", "dispatch", "centerwindow")
            ok = rc1 == 0 and rc2 == 0
            return RouteResult(handled=True, ok=ok, reply=("Floated and centered the window." if ok else "Couldn't float window."), intent="float_center")
        if _FLOAT_RE.match(cleaned):
            rc, _ = await self._run_cmd("hyprctl", "dispatch", "togglefloating")
            return RouteResult(handled=True, ok=(rc == 0), reply=("Toggled floating." if rc == 0 else "Couldn't toggle floating."), intent="float")
        if m := _SWAP_WIN_RE.match(cleaned):
            d = _DIR_MAP.get((m.group(1) or "right").lower(), "r")
            rc, _ = await self._run_cmd("hyprctl", "dispatch", "swapwindow", d)
            return RouteResult(handled=True, ok=(rc == 0), reply=("Swapped windows." if rc == 0 else "Couldn't swap windows."), intent="swap_window")
        if m := _FOCUS_DIR_RE.match(cleaned):
            d = _DIR_MAP.get(m.group(1).lower(), "l")
            rc, _ = await self._run_cmd("hyprctl", "dispatch", "movefocus", d)
            return RouteResult(handled=True, ok=(rc == 0), reply=(f"Focused window to the {m.group(1).lower()}." if rc == 0 else "Couldn't move focus."), intent="focus_dir")
        if _SCRATCH_MOVE_RE.match(cleaned):
            rc, _ = await self._run_cmd("hyprctl", "dispatch", "movetoworkspacesilent", "special:magic")
            return RouteResult(handled=True, ok=(rc == 0), reply=("Moved window to scratchpad." if rc == 0 else "Couldn't move to scratchpad."), intent="scratchpad_move")
        if _SCRATCH_TOGGLE_RE.match(cleaned):
            rc, _ = await self._run_cmd("hyprctl", "dispatch", "togglespecialworkspace", "magic")
            return RouteResult(handled=True, ok=(rc == 0), reply=("Toggled scratchpad." if rc == 0 else "Couldn't toggle scratchpad."), intent="scratchpad_toggle")
        if _LIST_WINDOWS_RE.match(cleaned):
            rc, raw = await self._run_cmd("hyprctl", "-j", "clients")
            if rc == 0 and raw:
                try:
                    clients = json.loads(raw)
                    names = [
                        f"{c.get('class') or c.get('title')} (WS {(c.get('workspace') or {}).get('id', '?')})"
                        for c in clients[:6]
                        if isinstance(c, dict)
                    ]
                    reply = ("Open windows: " + ", ".join(names) + ".") if names else "No windows are currently open."
                    return RouteResult(handled=True, ok=True, reply=reply, intent="list_windows", requires_cu=False)
                except Exception:
                    pass

        # 6. Omarchy system & capture actions
        if m := _THEME_RE.match(cleaned):
            theme_name = m.group(1).strip().lower().replace(" ", "-")
            tier, _ = evaluate_action_risk("theme_switch", args={"target": theme_name})
            if on_announce:
                await on_announce(f"Switching theme to {theme_name}.")
            rc, _ = await self._run_cmd("omarchy", "theme", "set", theme_name, timeout=8.0)
            reply = f"Switched theme to {theme_name}." if rc == 0 else f"Couldn't switch theme to {theme_name}."
            return RouteResult(handled=True, ok=(rc == 0), reply=reply, tier=tier, intent="theme", announce=f"Switching theme to {theme_name}.")

        if m := _LIGHT_DARK_RE.match(cleaned):
            mode = m.group(1).lower()
            target_theme = "catppuccin-latte" if mode == "light" else "nord"
            if on_announce:
                await on_announce(f"Switching to {mode} mode.")
            rc, _ = await self._run_cmd("omarchy", "theme", "set", target_theme, timeout=8.0)
            return RouteResult(handled=True, ok=(rc == 0), reply=(f"Switched to {mode} mode." if rc == 0 else f"Couldn't switch to {mode} mode."), tier="yellow", intent="theme_mode", announce=f"Switching to {mode} mode.")

        if _APPEARANCE_RE.match(cleaned):
            rc, _ = await self._run_cmd("omarchy", "menu", "toggle", "appearance", timeout=4.0)
            return RouteResult(handled=True, ok=(rc == 0), reply=("Opened appearance menu." if rc == 0 else "Couldn't open appearance menu."), tier="yellow", intent="appearance_menu")

        if _DND_RE.match(cleaned):
            rc, _ = await self._run_cmd("omarchy-toggle-notification-silencing", timeout=4.0)
            return RouteResult(handled=True, ok=(rc == 0), reply=("Toggled Do Not Disturb." if rc == 0 else "Couldn't toggle Do Not Disturb."), intent="dnd")

        if m := _SCREENSHOT_RE.match(cleaned):
            scope = (m.group(1) or "").lower()
            mode_arg = "windows" if "window" in scope else "smart"
            rc, _ = await self._run_cmd("omarchy", "capture", "screenshot", mode_arg, timeout=4.0)
            return RouteResult(handled=True, ok=(rc == 0), reply=("Screenshot started." if rc == 0 else "Couldn't take screenshot."), tier="yellow", intent="screenshot")

        if m := _RECORDING_RE.match(cleaned):
            no_audio = (m.group(1) or "").lower() in ("without", "no")
            cmd = ["omarchy", "capture", "screenrecording"] + ([] if no_audio else ["--with-desktop-audio"])
            rc, _ = await self._run_cmd(*cmd, timeout=4.0)
            return RouteResult(handled=True, ok=(rc == 0), reply=("Screen recording toggled." if rc == 0 else "Couldn't start screen recording."), tier="yellow", intent="screenrecording")

        # 7. Battery + Weather (single or combined)
        if m := _BATTERY_WEATHER_RE.match(cleaned):
            bat_str = await self._read_battery_status()
            city = (m.group(1) or "").strip()
            if city or "weather" in cleaned.lower():
                try:
                    _, _, weather_str = await self._weather_fn(city or "here", self.hud, on_hud_change)
                    return RouteResult(handled=True, ok=True, reply=f"{bat_str}. {weather_str}", intent="battery_weather", requires_cu=False)
                except Exception:
                    return RouteResult(handled=True, ok=True, reply=f"{bat_str}.", intent="battery", requires_cu=False)
            return RouteResult(handled=True, ok=True, reply=f"{bat_str}.", intent="battery", requires_cu=False)

        if m := _WEATHER_RE.match(cleaned):
            city = (m.group(1) or "here").strip()
            try:
                ok, _, spoken = await self._weather_fn(city, self.hud, on_hud_change)
                return RouteResult(handled=True, ok=ok, reply=spoken, intent="weather", requires_cu=False)
            except Exception:
                return None

        # 8. Clipboard read, zoxide directory lookup, fd file search
        if _CLIPBOARD_RE.match(cleaned):
            rc, clip = await self._run_cmd("wl-paste", "--no-newline")
            if rc != 0:
                rc, clip = await self._run_cmd("wl-paste")
            if rc == 0 and clip.strip():
                preview = re.sub(r"\s+", " ", clip.strip())[:180]
                return RouteResult(handled=True, ok=True, reply=f"Clipboard says: {preview}", intent="clipboard_read", requires_cu=False)
            return RouteResult(handled=True, ok=False, reply="Your clipboard is empty.", intent="clipboard_read", requires_cu=False)

        if m := _ZOXIDE_RE.match(cleaned):
            q = m.group(1).strip()
            rc, path_out = await self._run_cmd("zoxide", "query", q)
            if rc == 0 and path_out.strip():
                return RouteResult(handled=True, ok=True, reply=f"Found project at {path_out.strip()}.", intent="zoxide", requires_cu=False)
            return RouteResult(handled=True, ok=False, reply=f"No recent project matching {q}.", intent="zoxide", requires_cu=False)

        if m := _FD_RE.match(cleaned):
            pattern = m.group(1).strip()
            search_dir = (m.group(2) or ".").strip()
            rc, out = await self._run_cmd("fd", "--max-results", "5", pattern, search_dir)
            if rc == 0 and out.strip():
                hits = [ln.strip() for ln in out.splitlines()[:3]]
                return RouteResult(handled=True, ok=True, reply="Found: " + ", ".join(hits) + ".", intent="fd_find", requires_cu=False)
            return RouteResult(handled=True, ok=False, reply=f"No files matching {pattern}.", intent="fd_find", requires_cu=False)

        # 9. 3-band single-app funnel: "open | launch | start | run <app>"
        if m := _OPEN_APP_RE.match(cleaned):
            target_raw = m.group(1).strip()
            if _NON_SINGLE_APP_RE.search(target_raw):
                return None

            force_new = bool(_NEW_INSTANCE_PREFIX_RE.match(target_raw))
            target_clean = _NEW_INSTANCE_PREFIX_RE.sub("", target_raw).strip()
            target_clean = re.sub(r"\s+app(?:lication)?$", "", target_clean, flags=re.I).strip()
            if not target_clean:
                return None

            alias_bin = _OPEN_APP_ALIASES.get(target_clean.lower())
            if alias_bin:
                hit = {
                    "kind": "app",
                    "name": target_clean.title(),
                    "binary": alias_bin,
                    "exec": alias_bin,
                    "band": "exact",
                }
                return await self.execute_catalog_hit(hit, force_new=force_new, on_announce=on_announce)

            candidates = self.catalog.find_candidates(target_clean, limit=3)
            if candidates and candidates[0].get("band") == "exact":
                res = await self.execute_catalog_hit(candidates[0], force_new=force_new, on_announce=on_announce)
                if res.handled:
                    return res
                return None

            if candidates:
                prompt = self.format_choice_prompt(candidates)
                return RouteResult(
                    handled=True,
                    ok=True,
                    reply=prompt,
                    intent="app_choice",
                    choices=[{**c, "force_new": force_new} for c in candidates],
                    choice_prompt=prompt,
                    requires_cu=True,
                )

            return RouteResult(
                handled=True,
                ok=False,
                reply=f"I couldn't find an installed app called {target_clean}.",
                intent="app_not_found",
                requires_cu=False,
            )

        return None
