# Changelog

All notable changes to `omarchy-milo` (`milo`) will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-16 (Alpha)

### Added
- **Local Voice-Desktop Copilot (`milo` / `omarchy-milo`):** Offline-first Hyprland/Omarchy copilot powered by managed `llama-server` (`Qwen3.5-0.8B` ~45 t/s default + `LFM3-Omni-2B` hot-swap), Silero VAD v5 ONNX (with RMS fallback), PipeWire WebRTC AEC3 full-duplex barge-in, and warm `pywhispercpp` live transcription sharing `~/.local/share/voxtype` models.
- **Deterministic Tier-0 Intent Router (`milo/router.py`):** Sub-20 ms zero-LLM execution for volume (`wpctl`), brightness (`brightnessctl`), MPRIS media (`playerctl` + `gdbus` fallback), Hyprland workspaces/float/swap/scratchpad, Omarchy themes/screenshots/screenrecording/DND, battery + `wttr.in` weather, clipboard (`wl-paste`), `zoxide`, `fd`, and catalog-resolved app launch/focus.
- **Dynamic App & Omarchy Keybind Catalog (`milo/catalog.py`):** Startup scan of freedesktop `.desktop` entries and `omarchy menu keybindings --print` with `<2 ms` top-5 injection and layer-shell foreground typing.
- **Pluggable TTS & Audio Delight (`milo/tts.py`, `milo/media.py`):** Supports `auto` (OpenAI-compatible `/v1/audio/speech` → `piper` → `espeak-ng` → `spd-say`), explicit backend modes, `POST /tts/test`, persisted `tts_volume` (`0.2`–`1.5`), 40 ms synthesized PCM earcons, MPRIS 50% audio ducking, and auto-pause guards on screen lock, `voxtype` dictation, or external mic calls.
- **Transparent Wayland Overlays (`milo/ui/MiloPill.qml`, `milo/ui/MiloHud.qml`):** Click-through-by-default Wayland overlay HUD (`milo hud card|html|link|highlight|interactive|list|dismiss|clear`) and two-stage `Esc` input pill with live Omarchy `colors.toml` theme sync.
- **Security & Policy Engine (`milo/safety.py`, `milo/paths.py`, `milo/hud.py`):** `$XDG_RUNTIME_DIR/milo/events.sock` (`0600`), per-session bearer token (`0600`) + foreign `Origin` `403` rejection, HTML RichText sanitization, Green/Yellow/Red desktop policy tiers, password-manager screenshot blocklist, and `<untrusted_screen_data>` prompt-injection isolation.
- **Staged Onboarding, Top-Bar Plugin & Packaging:** `milo setup model|tts|cu`, `milo doctor [--json]`, `milo uninstall`, `milo --skill`, bundled `omarchy-plugin/sixpanes.milo` (with per-toggle `⚙` settings drill-downs, external OpenAI/Ollama model endpoints, and integrated `up`/`down`/`doctor`), `packaging/systemd/`, `packaging/PKGBUILD`, and 40-case automated evaluation harness (`40/40`).
- **Phonetic App Disambiguation, Pre-Turn UI Context & Help HUD (`milo/catalog.py`, `milo/desktop.py`, `milo/router.py`):** Added `run`/`open`/`launch`/`start` filler normalization, Metaphone-style `"Did you mean?"` (`Yes/No` & `1/2/3` choices), pre-Turn-1 `hypruse ui` control injection on interactive verbs, and deterministic `"Milo help"` / `?` cheat-sheet HUD card.
