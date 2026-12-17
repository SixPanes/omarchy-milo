"""Tiered desktop policy engine, privacy screenshot blocklist, and untrusted-screen wrapping."""

from __future__ import annotations

import re
from typing import Any

TERMINAL_WINDOW_CLASSES = frozenset({
    "ghostty",
    "com.mitchellh.ghostty",
    "kitty",
    "alacritty",
    "foot",
    "wezterm",
    "org.wezfurlong.wezterm",
    "konsole",
    "org.kde.konsole",
    "org.omarchy.herdr",
})

BROWSER_WINDOW_CLASSES = frozenset({
    "chromium",
    "google-chrome",
    "google-chrome-stable",
    "brave-browser",
    "firefox",
    "zen",
    "vivaldi-stable",
})

_DESTRUCTIVE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\brm\s+-[a-zA-Z]*[rf]", re.I), "destructive file removal (rm -r/-f)"),
    (re.compile(r"\brm\s+.*(/|\*)", re.I), "file deletion command (rm)"),
    (re.compile(r"\bsudo\b", re.I), "privileged sudo command"),
    (re.compile(r"\bmkfs(\.\w+)?\b", re.I), "filesystem format (mkfs)"),
    (re.compile(r"\bdd\s+if=", re.I), "raw block write (dd)"),
    (re.compile(r"\b(?:kill|pkill|killall)\s+-9\b", re.I), "forced process termination (SIGKILL)"),
    (re.compile(r"\b(poweroff|reboot|shutdown|halt|logout)\b", re.I), "system power/session action"),
    (re.compile(r"\bsystemctl\s+(poweroff|reboot|halt)\b", re.I), "system power action"),
    (re.compile(r"\bchmod\s+(?:-[a-zA-Z]+\s+)*777\b", re.I), "unsafe chmod 777"),
    (re.compile(r">\s*/dev/(sd|nvme|vd)", re.I), "raw block device overwrite"),
    (re.compile(r"\bdrop\s+(table|database)\b", re.I), "destructive SQL drop"),
]

_AUTH_WINDOW_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bpolkit\b", re.I), "polkit authentication dialog"),
    (re.compile(r"\bauthentication\s+required\b", re.I), "authentication dialog"),
    (re.compile(r"\bpinentry\b", re.I), "pinentry passphrase dialog"),
    (re.compile(r"\benter\s+password\b", re.I), "password prompt"),
    (re.compile(r"\bunlock\s+keyring\b", re.I), "keyring unlock dialog"),
    (re.compile(r"\b(1password|bitwarden|keepassxc)\b", re.I), "password manager"),
]

_PRIVACY_CLASS_RE = re.compile(
    r"\b(1password|bitwarden|keepassxc|polkit|gpg|pinentry|sudo|gcr-prompter)\b",
    re.I,
)
_PRIVACY_TITLE_RE = re.compile(
    r"\b(1password|bitwarden|keepassxc|polkit|pinentry|gpg|sudo|bank|banking|"
    r"sign\s+in|log\s+in|login|password|passphrase|vault|credit\s+card|"
    r"authentication\s+required|unlock\s+keyring|two-factor|2fa)\b",
    re.I,
)

_DESTRUCTIVE_BIND_RE = re.compile(
    r"\b(logout|log\s+out|power|poweroff|reboot|shutdown|suspend|system\s+menu)\b",
    re.I,
)
_CLOSE_BIND_RE = re.compile(r"\b(close\s+window|killactive)\b", re.I)
_CLOSE_COMBOS = frozenset({"SUPER+W", "SUPER+Q"})
_THEME_RE = re.compile(r"\b(theme|color\s*scheme|background)\b", re.I)
_DESTRUCTIVE_UI_RE = re.compile(
    r"\b(delete|remove|destroy|uninstall|format|erase|wipe|reset|revoke|terminate|kill|close\s+account|drop)\b",
    re.I,
)
_COMMIT_UI_RE = re.compile(
    r"\b(send|submit|post|publish|pay|purchase|checkout|transfer|merge|deploy|approve)\b",
    re.I,
)
_MULTI_TAB_TITLE_RE = re.compile(r"(\(\d+\)|-\s*\d+\s+tabs|\band\s+\d+\s+more\s+pages?\b)", re.I)


def is_terminal_class(win_class: str) -> bool:
    low = (win_class or "").strip().lower()
    return bool(low) and (low in TERMINAL_WINDOW_CLASSES or any(t in low for t in ("ghostty", "kitty", "alacritty", "wezterm", "konsole")))


def is_privacy_blocked_window(win_class: str = "", win_title: str = "") -> tuple[bool, str]:
    """Return (blocked, spoken_reason) if window is a password manager, auth dialog, or banking tab."""
    cls = (win_class or "").strip()
    title = (win_title or "").strip()
    if _PRIVACY_CLASS_RE.search(cls) or _PRIVACY_TITLE_RE.search(title):
        return True, "I don't look at password managers."
    return False, ""


def wrap_untrusted_screen_data(text: str) -> str:
    """Wrap AT-SPI or OCR/Vision screen content cleanly to isolate prompt injections."""
    safe = (text or "").replace("<untrusted_screen_data>", "[tag]").replace("</untrusted_screen_data>", "[/tag]")
    return f"<untrusted_screen_data>\n{safe}\n</untrusted_screen_data>"


def _flatten_args(args: Any) -> str:
    if isinstance(args, str):
        return args
    if isinstance(args, dict):
        return " ".join(
            str(args.get(k, ""))
            for k in ("target", "text", "url", "command", "combo", "title", "body", "city", "query")
            if args.get(k)
        )
    return str(args or "")


def evaluate_action_risk(
    verb: str,
    target_window_class: str = "",
    args: Any = None,
    *,
    target_window_title: str = "",
    bind_description: str = "",
) -> tuple[str, str]:
    """Compute tiered risk level: risk = f(verb, target_window_class, args) -> ('green'|'yellow'|'red', reason)."""
    act = (verb or "").strip().lower()
    win_cls = (target_window_class or "").strip()
    win_title = (target_window_title or "").strip()
    blob = _flatten_args(args)
    win_desc = f"{win_cls} {win_title}".strip()

    # 1. Auth / password manager window active
    for pat, label in _AUTH_WINDOW_PATTERNS:
        if win_desc and pat.search(win_desc):
            return "red", f"Active window is a {label}"
        if blob and pat.search(blob):
            return "red", f"Detected {label} in action"

    # 2. Destructive shell/CLI/bind patterns
    for pat, label in _DESTRUCTIVE_PATTERNS:
        if pat.search(blob) or (bind_description and pat.search(bind_description)):
            return "red", f"Detected {label}: {blob[:80] or bind_description}"

    # 3. Typing directly into a terminal window requires explicit confirmation
    if act in ("keyboard_type", "keyboard_key") and is_terminal_class(win_cls):
        return "red", f"Typing into terminal ({win_cls}) requires confirmation"

    # 3b. Destructive or irreversible UI button clicks
    if act == "click_ui":
        target_label = str(args.get("target") or args.get("text") or "").strip() if isinstance(args, dict) else blob
        if _DESTRUCTIVE_UI_RE.search(target_label):
            return "red", f"Destructive UI button click ('{target_label}')"
        if _COMMIT_UI_RE.search(target_label):
            return "yellow", f"Clicking '{target_label}'"

    # 4. Destructive Omarchy binds / closing multi-tab browsers
    if act in ("use_bind", "close_window", "killactive"):
        combo = str(args.get("target") or args.get("combo") or args.get("text") or "").strip().upper() if isinstance(args, dict) else blob.upper()
        desc = f"{bind_description} {blob}".strip()
        if _DESTRUCTIVE_BIND_RE.search(desc):
            return "red", f"Destructive desktop shortcut ({desc[:60]})"
        is_close = act in ("close_window", "killactive") or combo in _CLOSE_COMBOS or bool(_CLOSE_BIND_RE.search(desc))
        if is_close:
            if win_cls.lower() in BROWSER_WINDOW_CLASSES and (
                _MULTI_TAB_TITLE_RE.search(win_title) or "close" in desc.lower()
            ):
                return "red", f"Closing browser window ({win_cls})"
            return "yellow", "Closing active window"
        if _THEME_RE.search(desc):
            return "yellow", "Switching desktop theme"
        return "yellow", f"Running desktop shortcut ({bind_description or combo or act})"

    if act in ("theme_switch", "switch_theme"):
        return "yellow", "Switching desktop theme"

    # 5. Green tier (safe immediate verbs)
    return "green", ""


def assess_plan_risk(
    plan: dict[str, Any],
    active_window_class: str = "",
    active_window_desc: str = "",
    active_window_title: str = "",
    resolved_window_classes: dict[int, str] | None = None,
    bind_descriptions: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Evaluate overall highest risk tier across all steps in a plan ('red' > 'yellow' > 'green')."""
    actions = plan.get("actions")
    if not isinstance(actions, list):
        actions = [plan] if "action" in plan else []

    for pat, label in _AUTH_WINDOW_PATTERNS:
        if active_window_desc and pat.search(active_window_desc):
            return "red", f"Active window is a {label}"

    highest_tier = "green"
    highest_reason = ""
    sim_cls = active_window_class
    sim_title = active_window_title
    used_overlay_bind = False

    for idx, step in enumerate(actions):
        if not isinstance(step, dict):
            continue
        act = str(step.get("action", "")).strip().lower()
        target_cls = (resolved_window_classes or {}).get(idx, "")
        if not target_cls:
            if act in ("keyboard_type", "keyboard_key") and used_overlay_bind:
                target_cls = ""
            else:
                target_cls = sim_cls

        bind_desc = ""
        if act == "use_bind":
            combo = str(step.get("target") or step.get("text") or "").strip().upper()
            bind_desc = (bind_descriptions or {}).get(combo, "")

        tier, reason = evaluate_action_risk(
            act,
            target_window_class=target_cls,
            args=step,
            target_window_title=sim_title,
            bind_description=bind_desc,
        )
        if tier == "red":
            return "red", reason
        if tier == "yellow" and highest_tier == "green":
            highest_tier = "yellow"
            highest_reason = reason

        # Simulate state transition within multi-step plan (e.g. launch omacalc -> keyboard_type 14*5)
        if act in ("launch", "open_url", "web_search"):
            sim_cls = str(step.get("target") or step.get("url") or "gui").strip()
            sim_title = ""
        elif act == "use_bind":
            used_overlay_bind = True

    return highest_tier, highest_reason


def inspect_plan_safety(
    plan: dict[str, Any],
    active_window_desc: str = "",
    active_window_class: str = "",
    active_window_title: str = "",
    bind_descriptions: dict[str, str] | None = None,
) -> tuple[bool, str]:
    """Return (requires_confirm, reason) when plan risk evaluates to 'red'."""
    tier, reason = assess_plan_risk(
        plan,
        active_window_class=active_window_class,
        active_window_desc=active_window_desc,
        active_window_title=active_window_title,
        bind_descriptions=bind_descriptions,
    )
    return (tier == "red"), (reason if tier == "red" else "")


def is_affirmative(text: str) -> bool:
    low = text.strip().lower().strip(".!?")
    return low in {"yes", "yeah", "yep", "confirm", "approve", "do it", "proceed", "go ahead", "ok", "okay"}


def is_negative(text: str) -> bool:
    low = text.strip().lower().strip(".!?")
    return low in {"no", "nope", "cancel", "abort", "stop", "deny", "never mind", "nevermind"}
