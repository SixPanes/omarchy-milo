# Milo (`omarchy-milo`)

**Local, full-duplex voice-desktop copilot and transparent Wayland HUD for Hyprland & Omarchy Linux.**

> **Pre-1.0 Alpha (`v0.1.0`):** CLI flags, local socket paths, and HTTP JSON schemas are actively evolving and may change before `v1.0.0`.

![Milo — Local. Loyal. Mine.](docs/assets/milo-hero.jpg)

<sub>Low-poly terrier artwork · app icon: [`milo-icon.png`](docs/assets/milo-icon.png) · top-bar glyph: [`milo-puppy-mono.svg`](docs/assets/milo-puppy-mono.svg)</sub>

Milo is built in the spirit of Tintin's **Milou** (*Snowy*) — a loyal, quick-footed companion who stays right by your side on the desktop:

- **Always ready the second you speak:** Warm in-process Whisper STT + Silero VAD v5 ONNX, zero cloud lag, and deterministic `< 20 ms` Tier-0 routing for volume, brightness, media, workspaces, weather, clipboard, and app launching before touching the VLM.
- **Fiercely loyal:** Runs 100% locally on your laptop. Your voice, window titles, AT-SPI trees, and screenshots never leave your machine.
- **Zero ego when interrupted:** Cut in mid-sentence using full-duplex PipeWire WebRTC AEC3 voice barge-in or hit `Esc` (1st `Esc` interrupts speech → listening; 2nd `Esc` closes the pill) and Milo pivots immediately.
- **Knows when to ask first:** Tiered `Green / Yellow / Red` policy engine pauses for explicit confirmation before typing into terminals, touching auth dialogs, clicking destructive UI buttons (`Delete Repository`), or running shell commands — plus a strict privacy blocklist that refuses screenshots of password managers and banking tabs.

![Milo Four Pillars — Instant Wake, Local Privacy, Zero-Ego Barge-In, Safety Gate](docs/assets/milo-pillars.jpg)

---

## Staged 3-Step Setup

Milo degrades gracefully across three progressive capability stages so you can start talking immediately on a fresh laptop and opt into voice output and desktop control when ready.

### Stage 1 — Local Text Assistant (Zero Extra Dependencies)

```bash
git clone https://github.com/SixPanes/omarchy-milo.git
cd omarchy-milo
uv sync

# Download default Qwen3.5-0.8B GGUF (~0.6 GB) and verify environment
milo setup model
milo doctor
milo up          # or: milo up --auto-download
milo toggle      # open the bottom floating pill (recommended bind: ALT+SPACE)
```

> **Tip:** Press `ALT+SPACE` or say `"Milo help"` anytime for the on-screen command guide (`milo help` or the `?` button also pins it cleanly).

### Stage 2 — Full-Duplex Voice & Pluggable TTS

Configure OpenAI-compatible TTS (e.g. local Phonon35M on `:8888/v1`), offline `piper`, or `espeak-ng` fallback:

```bash
milo setup tts
milo tts test "Hi, I am Milo!"
milo wake on     # optional bare "Milo ..." wake word + same-breath commands
```

In default `auto` mode, Milo tries the configured OpenAI `/v1/audio/speech` endpoint first and seamlessly falls back locally to `piper` → `espeak-ng` → `spd-say`.

### Stage 3 — Hyprland & AT-SPI Computer Use (`hypruse`)

Desktop automation (`CU`) automatically enables when `hypruse` is available on `PATH` (when absent, `capabilities.cu_ready=false` and Milo safely stays in text/voice assistant mode):

```bash
milo setup cu
milo cu on
```

---

## Supported Hardware

| Hardware Profile | Backend | Default Model | Throughput | Notes |
| --- | --- | --- | --- | --- |
| **16 GB Laptop (Intel Iris Xe / AMD iGPU)** | Vulkan (`-ngl 99 -fa on`) | `qwen3.5-0.8b` (Q4_K_M) | **~45 t/s** | Default target; optional `lfm3-omni-2b` (`~23 t/s`) or `qwen3.5-4b` |
| **Discrete GPU (8+ GB VRAM)** | Vulkan / CUDA | `qwen3-vl-8b` / `qwen3.5-9b` / `qwen3.5-4b` | Desktop GPU | Download with `milo setup model <id>` and hot-swap via `milo model <id>` |
| **8 GB Constrained Laptop / No iGPU** | CPU fallback | `qwen3.5-0.8b` (Q4_K_M) | ~12–18 t/s | Flagged by `milo doctor`; keep `0.8B` (avoid `2B+`) |

*Audio & Vision runtime footprint stays ultra-light: Silero VAD v5 ONNX runs on CPU with zero PyTorch (`~0.09 ms` per 32 ms frame), and Whisper shares `~/.local/share/voxtype/models/ggml-base.en.bin` if already present.*

---

## Transparent Click-Through Wayland HUD

`MiloHud.qml` renders on a transparent Wayland overlay (`WlrLayer.Overlay`) with an empty input mask by default — **100% click-through** so it never blocks games, terminals, or editors. Enable interactive mode when you want to click links or dismiss cards:

```bash
# Pin plain card, sanitized RichText HTML card, clickable link, or target bounding box
milo hud card --title "Build Status" --body "All 23 unit tests passing" --ttl 30
milo hud html --title "Benchmarks" --html "<b>Tier-0 p50:</b> 0.02 ms<br/><b>Model:</b> 45 t/s"
milo hud link --title "Milo Spec" --url "https://github.com/SixPanes/omarchy-milo" --desc "Repository"
milo hud highlight --x 100 --y 100 --w 400 --h 300 --label "Target Window"

# Toggle clickability or manage cards
milo hud interactive on
milo hud list
milo hud dismiss <card-id>
milo hud clear
```

---

## Omarchy Top-Bar Plugin & Keybinding

A bundled Quickshell top-bar widget lives in `omarchy-plugin/` (`sixpanes.milo`):

```bash
# Copy-based sync into ~/.config/omarchy/plugins/sixpanes.milo & restart shell
./omarchy-plugin/sync-local.sh
```

- **Left-click:** Toggle voice pill | **Middle-click:** Cancel / mute | **Scroll wheel:** Adjust Milo `tts_volume` (`0.2`–`1.5`)
- **Suggested Hyprland bind** (`~/.config/hypr/bindings.conf`):
  ```ini
  bindd = ALT, SPACE, Toggle Milo Voice Copilot, exec, milo toggle
  ```
- Optional Omarchy menu actions template: [`omarchy-plugin/omarchy-menu.jsonc`](omarchy-plugin/omarchy-menu.jsonc).

---

## Systemd Auto-Start & Clean Uninstall

```bash
mkdir -p ~/.config/systemd/user
cp packaging/systemd/milo.target packaging/systemd/milo.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now milo.target
```

To remove Milo cleanly (stops processes, restores PipeWire defaults, removes user systemd units and the bar plugin):

```bash
milo uninstall
```

---

## Security & Privacy Model

- **Locked Runtime Transport & Secret Hygiene:** Unix event socket (`events.sock`, `0600`), per-session bearer token (`token`, `0600`) inside `$XDG_RUNTIME_DIR/milo` (`0700`), and saved preferences/API keys (`~/.local/state/milo/prefs.json`, `0600`) stay user-private (`GET /status` & `/events` bind to `127.0.0.1` by default and never echo stored API keys). Every mutating `POST` on `127.0.0.1:41110` requires `Authorization: Bearer <token>` (`401`), and cross-origin browser requests (`Origin` header) are rejected with `403`.
- **HTML Card Sanitizer:** `milo hud html` strips `<script>`, `<iframe>`, `<object>`, `on*=` handlers, `javascript:` URIs, and remote `http(s)://` image/source fetches.
- **Tiered Desktop Policy (`Green` / `Yellow` / `Red`):**
  - `Green`: workspace switching, app launch, focus, volume/brightness/media, weather, HUD notes, GUI calculation typing.
  - `Yellow`: closing non-browser windows, Omarchy theme switches, `Send`/`Submit` UI clicks (spoken announcement).
  - `Red` (explicit voice `"yes"` or UI Confirm): typing into terminals (`ghostty`, `kitty`, `alacritty`, `foot`, `wezterm`, `konsole`), auth/polkit dialogs, destructive UI buttons (`Delete Repository`), `rm`/`sudo`/`mkfs`/`dd`/`kill -9`, power/logout binds.
- **Privacy Screenshot Blocklist:** Automatically refuses Tier-2 window screenshots when focused on `1Password`, `Bitwarden`, `KeePassXC`, `polkit`, `pinentry`, `gpg`, or banking/login windows (*"I don't look at password managers."*).
- **Prompt-Injection Defense:** All AT-SPI UI controls and verification data are isolated inside `<untrusted_screen_data>...</untrusted_screen_data>`, autonomous CU loops are capped at 3 iterations, and live capture automatically pauses when the screen is locked, `voxtype` is dictating, or an external call holds the mic.

---

## Agent Integration (`--skill`)

Like all SixPanes CLI tools, Milo exports a self-contained agent manual with zero ANSI escape sequences:

```bash
milo --skill         # or: omarchy-milo --skill
```

---

## Known Limitations (v0.1 Alpha)

- **Wayland Layer-Shell & Hyprland Focus:** Desktop control (`Stage 3`) targets Hyprland/Omarchy via `hypruse`; non-Hyprland compositors fall back cleanly to Stage 1/2 voice + text assistant.
- **Small VLM Reasoning Budget:** The default `0.8B` model intentionally targets `< 150 ms` TTFT and `~45 t/s` for short voice/UI commands rather than long open-ended reasoning. Hot-swap to `lfm3-omni-2b` (`milo model lfm3-omni-2b`) when higher visual nuance is needed.
- **Pre-1.0 API Stability:** `GET /status`, `POST /prefs`, `capabilities`, and `events.sock` payloads may evolve ahead of `v1.0.0`.

## License

[MIT](LICENSE)
