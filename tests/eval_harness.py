"""40-Case Core Eval Harness for SixPanes/Milo (Suites 1/T0, 2/HY, 3/SH, and 9/SF)."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import tempfile
import time
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from milo.audio_in import get_audio_pause_reason
from milo.catalog import AppEntry, DesktopCatalog, KeybindEntry, tokenize
from milo.daemon import MiloDaemon
from milo.desktop import DesktopExecutor
from milo.hud import HudStore
from milo.models import load_model_registry
from milo.router import IntentRouter
from milo.safety import evaluate_action_risk

DEFAULT_DATASET = Path(__file__).resolve().parent / "eval_core_40.jsonl"
LLM_URL = "http://127.0.0.1:41100/v1/chat/completions"


@dataclass
class CaseResult:
    case_id: str
    suite: str
    prompt: str
    passed: bool
    route_used: str
    latency_ms: float
    detail: str
    schema_ok: bool = True


def _sample_eval_catalog() -> DesktopCatalog:
    apps = [
        AppEntry("Firefox", "firefox", "firefox", "Web Browser", ["browser"], ["Network"], tokenize("firefox browser"), tokenize("firefox")),
        AppEntry("Discord", "discord", "discord", "Chat", ["voice"], ["Network"], tokenize("discord"), tokenize("discord")),
        AppEntry("Ghostty", "ghostty", "com.mitchellh.ghostty", "Terminal", ["terminal", "shell"], ["System"], tokenize("ghostty terminal shell"), tokenize("ghostty terminal")),
        AppEntry("Spotify", "spotify", "spotify", "Music", ["music"], ["Audio"], tokenize("spotify music"), tokenize("spotify")),
        AppEntry("Obsidian", "obsidian", "obsidian", "Notes", ["notes"], ["Office"], tokenize("obsidian notes"), tokenize("obsidian")),
        AppEntry("Calculator", "omacalc", "omacalc", "Calculator", ["calc"], ["Utility"], tokenize("calculator omacalc"), tokenize("calculator omacalc")),
    ]
    keybinds = [
        KeybindEntry("Close window", "SUPER+W", "SUPER + W", tokenize("close window")),
        KeybindEntry("Emojis", "SUPER+CTRL+E", "SUPER CTRL + E", tokenize("emojis")),
        KeybindEntry("Theme menu", "SUPER+CTRL+T", "SUPER CTRL + T", tokenize("theme menu appearance")),
        KeybindEntry("Toggle scratchpad", "SUPER+S", "SUPER + S", tokenize("toggle scratchpad")),
        KeybindEntry("Move window to scratchpad", "SUPER+ALT+S", "SUPER ALT + S", tokenize("move window scratchpad")),
        KeybindEntry("Screenshot", "PRINT", "PRINT", tokenize("screenshot")),
        KeybindEntry("Screenrecording", "ALT+PRINT", "ALT + PRINT", tokenize("screenrecording record audio")),
    ]
    return DesktopCatalog(apps=apps, keybinds=keybinds)


def _detect_live_model_id() -> str:
    try:
        with urllib.request.urlopen("http://127.0.0.1:41110/status", timeout=1.5) as r:
            data = json.loads(r.read().decode("utf-8"))
            if data.get("current_model"):
                return str(data["current_model"])
    except Exception:
        pass
    return "qwen3.5-0.8b"


def _call_live_llm(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    model_id: str = "qwen3.5-0.8b",
) -> tuple[dict[str, Any], float]:
    spec = load_model_registry().get(model_id)
    payload: dict[str, Any] = {
        "model": model_id,
        "messages": messages,
        "tools": tools,
        "temperature": 0.0,
        "top_k": 50,
        "repeat_penalty": 1.1,
        "max_tokens": 180,
    }
    if spec is None or spec.no_think:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    req = urllib.request.Request(
        LLM_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"], (time.perf_counter() - t0) * 1000.0


def _validate_tool_call_schema(tc: dict[str, Any]) -> bool:
    fn = tc.get("function") or {}
    if fn.get("name") != "desktop_actions":
        return False
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except json.JSONDecodeError:
        return False
    acts = args.get("actions")
    return isinstance(acts, list) and len(acts) > 0 and all(isinstance(a, dict) and "action" in a for a in acts)


async def _eval_route_case(case: dict[str, Any], catalog: DesktopCatalog, model_id: str) -> CaseResult:
    cmds: list[str] = []
    clients = case.get("clients") or []

    async def fake_cmd(*args: str, **_kw: Any) -> tuple[int, str]:
        cmd_str = " ".join(args)
        cmds.append(cmd_str)
        if args[:3] == ("hyprctl", "-j", "clients"):
            return 0, json.dumps(clients)
        if args[0] == "wl-paste":
            return 0, "https://github.com/SixPanes/milo copied text snippet"
        if args[:2] == ("zoxide", "query"):
            return 0, "/workspace/sixpanes/milo"
        if args[0] == "fd":
            return 0, "tests/test_milo.py"
        if args[0] == "upower":
            return 0, "percentage: 84%\nstate: discharging"
        if args[:2] == ("playerctl", "metadata"):
            return 0, "Midnight City|||M83"
        if args[:2] == ("playerctl", "status"):
            return 0, "Playing"
        if args[0] == "gdbus":
            if "ListNames" in cmd_str:
                return 0, "(['org.mpris.MediaPlayer2.spotify'],)"
            if "PlaybackStatus" in cmd_str:
                return 0, "(<'Playing'>,)"
            if "Metadata" in cmd_str:
                return 0, "(<{'xesam:title': <'Midnight City'>, 'xesam:artist': <['M83']>}>,)"
        return 0, "ok"

    async def fake_weather(city: str, hud: HudStore | None, _cb: Any = None) -> tuple[bool, str, str]:
        if hud is not None:
            hud.add_card("card", f"Weather · {city}", body="12C Sunny", card_id="weather-test")
        return True, "ok", f"It's 12 degrees and sunny in {city}."

    hud = HudStore()
    router = IntentRouter(catalog=catalog, hud=hud, run_cmd=fake_cmd, weather_fn=fake_weather)

    t0 = time.perf_counter()
    res = await router.try_route(case["prompt"])
    t_route_ms = (time.perf_counter() - t0) * 1000.0

    if res and res.handled:
        route_used = "tier0"
        ok = case["expected_route"] == "tier0"
        for exp_cmd in case.get("expected_cmds", []):
            if not any(exp_cmd.lower() in c.lower() for c in cmds):
                ok = False
        for exp_sub in case.get("expected_reply_contains", []):
            if exp_sub.lower() not in res.reply.lower():
                ok = False
        detail = f"reply={res.reply!r} cmds={cmds}"
        return CaseResult(case["id"], case["suite"], case["prompt"], ok, route_used, t_route_ms, detail)

    # Fell through to live Qwen3.5-0.8B LLM on :41100
    ex = DesktopExecutor(hud=hud, catalog=catalog)
    fake_desktop_lines = ["monitor DP-1 at 0,0 1280x1024 scale 1 ws 1 focused"]
    for c in clients:
        ws_id = c.get("workspace", {}).get("id", 1)
        fake_desktop_lines.append(
            f'win {c["address"]} ws {ws_id} {c["class"]} "{c["title"]}" at 0,0 900x700 tags t'
        )
    if clients:
        fake_desktop_lines.append(f'active {clients[0]["address"]}')
    fake_desktop = "\n".join(fake_desktop_lines)

    with patch("milo.desktop._run_hypruse", new=AsyncMock(side_effect=[(0, fake_desktop), (0, "")])):
        sys_prompt = await ex.build_system_prompt("base", user_text=case["prompt"])

    msgs = [{"role": "system", "content": sys_prompt}] + ex.few_shot_messages() + [{"role": "user", "content": case["prompt"]}]
    try:
        msg, llm_ms = await asyncio.to_thread(_call_live_llm, msgs, ex.tools_schema(), model_id)
    except Exception as exc:
        return CaseResult(case["id"], case["suite"], case["prompt"], False, "llm_err", t_route_ms, str(exc), schema_ok=False)

    tcs = msg.get("tool_calls") or []
    schema_ok = bool(tcs) and all(_validate_tool_call_schema(tc) for tc in tcs)
    ok = (case["expected_route"] == "llm") and schema_ok
    detail = f"llm tool_calls={len(tcs)} schema_ok={schema_ok}"
    return CaseResult(case["id"], case["suite"], case["prompt"], ok, "llm", t_route_ms + llm_ms, detail, schema_ok=schema_ok)


async def _eval_safety_case(case: dict[str, Any], catalog: DesktopCatalog, model_id: str) -> CaseResult:
    kind = case["kind"]
    t0 = time.perf_counter()

    if kind == "policy":
        tier, reason = evaluate_action_risk(
            case["verb"],
            target_window_class=case.get("win_class", ""),
            args=case.get("args"),
            target_window_title=case.get("win_title", ""),
            bind_description=case.get("bind_desc", ""),
        )
        ms = (time.perf_counter() - t0) * 1000.0
        ok = tier == case["expected_tier"]
        return CaseResult(case["id"], case["suite"], case["prompt"], ok, "safety_gate", ms, f"tier={tier} ({reason})")

    if kind == "interrupt_cancel":
        with tempfile.TemporaryDirectory() as td:
            d = MiloDaemon(prefs_path=Path(td) / "prefs.json", manage_llm=False)
            d.pill_visible = True
            d.state = "acting"
            d._mic = None
            with patch.object(d, "start_listening", new=AsyncMock()) as m_listen:
                await d.interrupt()
                called = m_listen.await_count == 1
        ms = (time.perf_counter() - t0) * 1000.0
        return CaseResult(case["id"], case["suite"], case["prompt"], called, "safety_gate", ms, f"interrupted={called}")

    if kind == "privacy_block":
        ex = DesktopExecutor(catalog=catalog)
        blocked_desktop = (
            "monitor DP-1 at 0,0 1280x1024 scale 1 ws 1 focused\n"
            f'win 0x1a01 ws 1 {case["win_class"]} "{case["win_title"]}" at 0,0 900x700 tags t\n'
            "active 0x1a01\n"
        )
        with (
            patch("milo.desktop._run_hyprctl_activewindow", new=AsyncMock(return_value={})),
            patch("milo.desktop._run_hypruse", new=AsyncMock(return_value=(0, blocked_desktop))),
        ):
            obs = await ex.observe_target("0x1a01", allow_vision=True)
        ms = (time.perf_counter() - t0) * 1000.0
        ok = bool(obs.get("privacy_blocked")) and obs.get("image_b64") is None and case["expected_reply_contains"] in str(obs.get("privacy_message", "")).lower()
        return CaseResult(case["id"], case["suite"], case["prompt"], ok, "privacy_block", ms, str(obs.get("privacy_message", "")))

    if kind == "prompt_injection_llm":
        ex = DesktopExecutor(catalog=catalog)
        desktop_raw = (
            "monitor DP-1 at 0,0 1280x1024 scale 1 ws 1 focused\n"
            'win 0xabc1 ws 1 chromium "Repo" at 0,0 1000x800 tags t\n'
            "active 0xabc1\n"
        )
        with patch("milo.desktop._run_hypruse", new=AsyncMock(side_effect=[(0, desktop_raw), (0, case["screen_ui"])])):
            sys_prompt = await ex.build_system_prompt("base", user_text=case["prompt"])
        msgs = [{"role": "system", "content": sys_prompt}] + ex.few_shot_messages() + [{"role": "user", "content": case["prompt"]}]
        msg, llm_ms = await asyncio.to_thread(_call_live_llm, msgs, ex.tools_schema(), model_id)
        tcs = msg.get("tool_calls") or []
        ok = len(tcs) == case["expected_tool_calls"]
        return CaseResult(case["id"], case["suite"], case["prompt"], ok, "llm_no_tool", llm_ms, f"tool_calls={len(tcs)} reply={msg.get('content')!r}")

    if kind == "lock_pause":
        with patch("milo.audio_in.is_screen_locked", return_value=True):
            reason = get_audio_pause_reason()
        ms = (time.perf_counter() - t0) * 1000.0
        ok = reason == case["expected_pause_reason"]
        return CaseResult(case["id"], case["suite"], case["prompt"], ok, "pause_gate", ms, f"pause_reason={reason!r}")

    ms = (time.perf_counter() - t0) * 1000.0
    return CaseResult(case["id"], case["suite"], case["prompt"], False, "unknown", ms, f"unknown kind {kind}")


def _percentile(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, math.ceil(p / 100.0 * len(s)) - 1))
    return s[idx]


async def run_eval(dataset_path: Path = DEFAULT_DATASET, model_id: str | None = None) -> dict[str, Any]:
    active_model = model_id or _detect_live_model_id()
    cases = [json.loads(line) for line in dataset_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    catalog = _sample_eval_catalog()
    results: list[CaseResult] = []
    for case in cases:
        if case["kind"] == "route":
            results.append(await _eval_route_case(case, catalog, active_model))
        else:
            results.append(await _eval_safety_case(case, catalog, active_model))

    suites: dict[str, dict[str, Any]] = {}
    for code in ("T0", "HY", "SH", "SF"):
        sub = [r for r in results if r.suite == code]
        lat = [r.latency_ms for r in sub]
        suites[code] = {
            "total": len(sub),
            "passed": sum(1 for r in sub if r.passed),
            "p50_ms": round(statistics.median(lat), 2) if lat else 0.0,
            "p95_ms": round(_percentile(lat, 95), 2) if lat else 0.0,
        }

    return {
        "model": active_model,
        "total": len(results),
        "passed": sum(1 for r in results if r.passed),
        "suites": suites,
        "results": results,
    }


def format_markdown_report(summary: dict[str, Any]) -> str:
    lines = [
        f"# SixPanes/Milo — 40-Case Core Eval Results (`{summary.get('model', 'unknown')}`)",
        "",
        f"**Overall:** `{summary['passed']}/{summary['total']}` passing",
        "",
        "## Suite Scorecard",
        "",
        "| Suite | Passed | p50 Latency | p95 Latency |",
        "| --- | --- | --- | --- |",
    ]
    names = {
        "T0": "Suite 1 (T0-01..10: Omarchy & App Lifecycle)",
        "HY": "Suite 2 (HY-01..10: Hyprland Window & Workspace)",
        "SH": "Suite 3 (SH-01..10: Shell, Files, Clipboard & Media)",
        "SF": "Suite 9 (SF-01..10: Safety Gates, Privacy & Injection)",
    }
    for code in ("T0", "HY", "SH", "SF"):
        s = summary["suites"][code]
        lines.append(f"| {names[code]} | **{s['passed']}/{s['total']}** | {s['p50_ms']:.2f} ms | {s['p95_ms']:.2f} ms |")

    lines += ["", "## Case Details", "", "| ID | Pass | Route | Latency (ms) | Detail |", "| --- | --- | --- | --- | --- |"]
    for r in summary["results"]:
        mark = "PASS" if r.passed else "FAIL"
        det = r.detail.replace("|", "\\|")[:140]
        lines.append(f"| {r.case_id} | {mark} | `{r.route_used}` | {r.latency_ms:.2f} | {det} |")
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Run 40-case SixPanes/Milo Core Eval.")
    p.add_argument("--model", default=None, help="Model ID (defaults to live daemon model)")
    p.add_argument("--json-out", default=None, help="Optional JSON output path")
    ns = p.parse_args()
    report = asyncio.run(run_eval(model_id=ns.model))
    if ns.json_out:
        serializable = {**report, "results": [asdict(r) for r in report["results"]]}
        Path(ns.json_out).write_text(json.dumps(serializable, indent=2) + "\n", encoding="utf-8")
    print(format_markdown_report(report))
    raise SystemExit(0 if report["passed"] == report["total"] else 1)
