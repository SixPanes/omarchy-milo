"""Self-contained SKILL.md emitter for `milo --skill` (SixPanes universal flag)."""

SKILL_MD = """\
---
name: milo
description: >
  Control Milo — the local full-duplex voice-desktop copilot and transparent
  Wayland HUD for Hyprland/Omarchy. Use to start/stop Milo, toggle the voice
  pill, switch local VLM models, control Computer-Use / Audio / Wake Word, and
  pin or clear structured cards, HTML snippets, clickable links, and bounding
  box highlights on the transparent Wayland overlay HUD.
---

# Milo — Local Voice-Desktop Copilot & Transparent Wayland HUD

Milo runs an offline, zero-cloud voice + vision desktop copilot powered by
managed `llama-server` (Vulkan Iris Xe / GPU), PipeWire WebRTC AEC3 full-duplex
barge-in, warm local Whisper STT, Phonon35M TTS, and `hypruse` Desktop Control.

## Supervisor & Core CLI

```bash
milo up [--auto-download]      # Start milo.daemon (owns llama-server + AEC3) + MiloPill + MiloHud
milo down                     # Cleanly stop all Milo processes
milo uninstall                # Stop Milo, restore PipeWire defaults, remove user units & plugin
milo status                   # Print live JSON status + capabilities + tts_config
milo doctor [--json]          # Check Vulkan/CPU, <12GB RAM, PipeWire, hypruse, AT-SPI, Whisper, TTS, Hyprland
milo setup model|tts|cu       # Staged onboarding: download VLM (`setup model [id]`), TTS, or CU
milo toggle                   # Toggle the voice pill on the focused Hyprland monitor
milo ask "What is 14 * 5?"    # Send a typed prompt to Milo
milo interrupt                # Two-stage Esc: interrupt speaking -> listening; listening -> hide
milo abort [--hide]           # Immediately cancel active speech/actions (optionally hide pill)
milo confirm yes|no           # Approve or reject a pending destructive-action safety prompt
milo models                   # List configured VLM models and local cache availability
milo model <id>               # Hot-swap active VLM (qwen3.5-0.8b, lfm3-omni-2b, qwen3.5-4b, qwen3-vl-8b, qwen3.5-9b)
milo wake on|off              # Toggle persisted local 'Milo' wake-word gate (supports same-breath commands)
milo audio on|off|toggle      # Toggle persisted TTS audio output
milo volume <0.2-1.5>         # Get or set persisted TTS volume scaling
milo tts test [TEXT]          # Speak test phrase using configured OpenAI/Piper/espeak backend
milo cu on|off|toggle         # Toggle persisted Computer-Use desktop control
milo --skill                  # Print this SKILL.md to stdout (exit 0, no ANSI)
```

## Transparent Wayland HUD CLI (`milo hud`)

By default the HUD overlay (`MiloHud.qml`) is 100% click-through (`mask: Region {}`).
Enable interactive mode when you want to click `file:///` or `https://` links or dismiss cards.

```bash
milo hud card --title "Build Status" --body "All 20 tests passing" [--id ID] [--x X] [--y Y] [--ttl 30]
milo hud html --title "Metrics" --html "<b>PP:</b> 330 t/s<br/><b>TG:</b> 45 t/s" [--id ID]
milo hud link --title "Spec" --url "https://github.com/SixPanes/milo" [--desc "Repo"]
milo hud highlight --x 100 --y 100 --w 400 --h 300 [--label "Target"]
milo hud interactive on|off   # Toggle click-through vs clickable HUD mode
milo hud list                 # List active HUD cards
milo hud dismiss <id>         # Dismiss one card by ID
milo hud clear                # Clear all HUD cards and highlights
```

## Desktop Capability Layer

When Computer-Use (`CU`) is armed:
- Runs deterministic Tier-0 router (`wpctl`, `brightnessctl`, MPRIS media, `hyprctl` workspaces, Omarchy themes/screenshots, `wttr.in` weather, single-app launch) in `<20 ms` before invoking the VLM.
- Auto-injects compact active-window AT-SPI controls (`hypruse ui`, wrapped in `<untrusted_screen_data>`) + top-5 installed apps/shortcuts from `catalog.py`.
- Supports semantic verbs: `weather`, `web_search`, `launch`, `open_url`, `focus`,
  `workspace`, `click_ui`, `keyboard_type`, `keyboard_key`, `wait_ms`, `use_bind`,
  `hud_card`, `hud_clear`.
- Enforces Focus Hygiene, Tiered Policy Engine (`green`/`yellow`/`red` — terminal typing, auth dialogs, and destructive binds require confirmation), and Privacy Screenshot Blocklist (`1password`, `bitwarden`, `keepassxc`, `polkit`, banking tabs).
- Runs closed-loop Observe -> Act -> Verify capped at 3 steps.

## HTTP & Unix Socket API Contract (`127.0.0.1:41110` & `$XDG_RUNTIME_DIR/milo/events.sock`)

- Mutating `POST` routes require `Authorization: Bearer <token>` from `$XDG_RUNTIME_DIR/milo/token` (`0600`) and reject foreign `Origin` headers (`403`). Loopback read endpoints (`GET /status`, `GET /events`, `GET /ws`) bind to `127.0.0.1` by default and never expose stored API keys.
- `GET /status` -> `{state, pill_visible, audio_enabled, tts_volume, computer_use, cu_max_steps, cu_crop_max_px, confirm_yellow, wake_enabled, wake_name, wake_aliases, vad_sensitivity, vad_silence_ms, hud_interactive, hud_default_ttl, hud_cards_count, aec_active, vad_backend, current_model, local_model_id, model_backend, model_backend_label, model_api_url, model_api_name, model_has_api_key, models, llm_ok, tts_ok, capabilities, tts_config, pending_confirm, pending_choice}`
- `POST /toggle`
- `POST /help` -> pins `milo-help` HTML command guide card; returns `{ok, reply, hud_cards_count, cards}`
- `POST /choice` -> `{index}` (1-based) or `{cancel: true}` for pending disambiguation choices
- `POST /prefs` -> accepts `{audio_enabled?, tts_volume?, tts_backend?, tts_url?, tts_model?, tts_voice?, tts_api_key?, computer_use?, cu_max_steps?, cu_crop_max_px?, confirm_yellow?, wake_enabled?, wake_name?, wake_aliases?, vad_sensitivity?, vad_silence_ms?, hud_interactive?, hud_default_ttl?}`; returns redacted `snapshot()` (`tts_config` omits `api_key`, persisted in `0600` `prefs.json`)
- `POST /tts/test` -> accepts `{text?, tts_backend?/backend?, tts_url?/url?, tts_model?/model?, tts_voice?/voice?, tts_api_key?/api_key?, tts_volume?/volume?}`; returns `{ok, backend, error, tts_config}` (keys redacted)
- `POST /model` -> `{model_id}` or external `{backend: "external", api_url, model_name, api_key?, clear_api_key?}`; returns redacted `snapshot()`
- `POST /model/test` -> `{api_url, model_name?, api_key?}` probes OpenAI `/v1/models`; returns `{ok, status, models, error}`
- `POST /hud/clear`
- `POST /restart`
- `$XDG_RUNTIME_DIR/milo/events.sock` (`0600`) -> newline-delimited JSON pushing full `state` and `hud_state` snapshots on connect and every change.
"""
