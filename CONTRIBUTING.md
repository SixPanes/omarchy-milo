# Contributing to `omarchy-milo`

Thank you for contributing to **SixPanes** (`omarchy-milo`)! Contributions of **any kind** are welcome—bug reports, Wayland/Hyprland edge cases, Tier-0 router intents, pluggable TTS backends, tests, or documentation improvements.

## Ground Rules

1. **Privacy & safety invariants first:** Never weaken loopback bearer auth, foreign-`Origin` rejection, HTML sanitization, password-manager screenshot blocklists, or `<untrusted_screen_data>` prompt-injection boundaries.
2. **Constrained-laptop friendly ("Fast on Integrated Graphics = Fast Everywhere"):** Keep defaults lightweight (`Qwen3.5-0.8B` Q4_K_M on Vulkan or CPU fallback) and avoid heavy runtime frameworks (no PyTorch dependency for VAD).
3. **Clean, documented, tested code:** Every bug fix or feature must include unit tests in `tests/test_milo.py` (with OS commands mocked so tests pass cleanly on machines without `hypruse`, `omarchy`, or GPU drivers) and keep `README.md`, `--help`, and `--skill` in sync.
4. **No secrets or local environment leakage:** Never commit personal paths, local hostnames, private/Tailscale IPs, API keys, or bearer tokens.

## Local Development Setup

```bash
git clone https://github.com/SixPanes/omarchy-milo.git
cd omarchy-milo
uv sync
```

## Running Tests & Checks

Run the full unit test suite:

```bash
uv run python -m unittest discover -s tests -v
```

Run lint checks:

```bash
uvx ruff check --select F,E9 milo tests
```

Run the 40-case evaluation suite (mocks OS commands; probes live local `llama-server` on `:41100` for LLM fallback/injection cases):

```bash
uv run python tests/eval_harness.py
```

Verify CLI and universal `--skill` output:

```bash
milo --help
omarchy-milo --skill
milo doctor --json
```
