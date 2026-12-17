"""Dynamic Installed Apps (.desktop) & Omarchy Keybindings Catalog (cached in-memory)."""

from __future__ import annotations

import difflib
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_FIELD_CODE_RE = re.compile(r"\s+%[a-zA-Z%]")
_TOKEN_RE = re.compile(r"[a-z0-9]+")

_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "to", "in", "on", "of", "for", "with", "at", "by",
    "please", "can", "could", "would", "you", "me", "my", "we", "i", "is", "are", "it",
    "open", "launch", "start", "run", "show", "find", "up", "go", "do", "make", "get",
    "use", "app", "application", "program", "window", "picker", "menu", "tool", "check",
})


def _stem(word: str) -> str:
    w = word.lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith("ings"):
        return w[:-4]
    if len(w) > 4 and w.endswith("ing"):
        return w[:-3]
    if len(w) > 4 and w.endswith("es") and not w.endswith(("ses", "xes", "zes")):
        return w[:-1]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def tokenize(text: str, drop_stopwords: bool = True) -> set[str]:
    tokens: set[str] = set()
    for raw in _TOKEN_RE.findall((text or "").lower()):
        if len(raw) < 2:
            continue
        if drop_stopwords and raw in _STOPWORDS:
            continue
        tokens.add(raw)
        stemmed = _stem(raw)
        if len(stemmed) >= 2 and not (drop_stopwords and stemmed in _STOPWORDS):
            tokens.add(stemmed)
    return tokens


def phonetic_key(word: str) -> str:
    """Metaphone-style phonetic key catching homophones (right/write, calender/calendar, spotifi/spotify)."""
    w = re.sub(r"[^a-z]", "", (word or "").lower())
    if not w:
        return ""
    if w.startswith(("wr", "kn", "gn", "pn", "ps")):
        w = w[1:]
    elif w.startswith("wh"):
        w = "w" + w[2:]
    w = w.replace("igh", "i").replace("gh", "")
    w = w.replace("ph", "f").replace("ck", "k").replace("qu", "k").replace("ch", "k").replace("sh", "s")
    w = w.replace("x", "ks").replace("z", "s")
    w = re.sub(r"c(?=[eiy])", "s", w)
    w = w.replace("c", "k")
    if not w:
        return ""
    collapsed: list[str] = [w[0]]
    for ch in w[1:]:
        if ch != collapsed[-1]:
            collapsed.append(ch)
    head = collapsed[0]
    rest = [c for c in collapsed[1:] if c not in "aeiouy"]
    return head + "".join(rest)


def score_phrase_match(
    query: str,
    phrases: list[str],
    *,
    allow_substring: bool = True,
) -> tuple[float, str]:
    """Score query against candidate phrases returning (confidence 0..1, 'exact'|'close'|'none')."""
    q_clean = re.sub(r"\s+", " ", (query or "").strip().lower())
    q_compact = re.sub(r"[^a-z0-9]", "", q_clean)
    if not q_compact:
        return 0.0, "none"
    q_phon = phonetic_key(q_clean)
    q_tok = tokenize(q_clean, drop_stopwords=True) or tokenize(q_clean, drop_stopwords=False)

    best_score = 0.0
    best_band = "none"

    def _eval_single(p: str, weight: float = 1.0) -> tuple[float, str]:
        p_low = re.sub(r"\s+", " ", (p or "").strip().lower())
        p_compact = re.sub(r"[^a-z0-9]", "", p_low)
        if not p_compact:
            return 0.0, "none"
        if weight == 1.0:
            if q_clean == p_low:
                return 1.0, "exact"
            if q_compact == p_compact:
                return 0.96, "exact"
            p_tok = tokenize(p_low, drop_stopwords=True) or tokenize(p_low, drop_stopwords=False)
            if q_tok and p_tok and q_tok == p_tok:
                return 0.93, "exact"
        else:
            p_tok = tokenize(p_low, drop_stopwords=True) or tokenize(p_low, drop_stopwords=False)

        str_sim = difflib.SequenceMatcher(None, q_compact, p_compact).ratio()
        p_phon = phonetic_key(p_low)
        phon_exact = bool(q_phon and p_phon and q_phon == p_phon)
        phon_sim = (
            1.0
            if phon_exact
            else (
                difflib.SequenceMatcher(None, q_phon, p_phon).ratio()
                if (len(q_phon) >= 2 and len(p_phon) >= 2)
                else 0.0
            )
        )
        tok_sim = (len(q_tok & p_tok) / len(q_tok | p_tok)) if (q_tok and p_tok) else 0.0

        s = 0.0
        if phon_exact:
            s = max(s, (0.56 + 0.30 * str_sim) * weight)
        if allow_substring and len(q_compact) >= 3 and (q_compact in p_compact or p_compact.startswith(q_compact)):
            len_ratio = min(len(q_compact), len(p_compact)) / max(len(q_compact), len(p_compact))
            s = max(s, (0.58 + 0.28 * len_ratio) * weight)
        if str_sim >= 0.72 or (phon_sim >= 0.78 and str_sim >= 0.50) or tok_sim >= 0.50:
            blended = (0.42 * phon_sim + 0.45 * str_sim + 0.13 * tok_sim) * weight
            s = max(s, min(0.89, blended))

        if s >= 0.58:
            return round(s, 3), "close"
        return round(s, 3), "none"

    for phrase in phrases:
        if not phrase:
            continue
        sc, bd = _eval_single(phrase, weight=1.0)
        if sc > best_score:
            best_score, best_band = sc, bd
        words = [w for w in re.findall(r"[a-z0-9]+", phrase.lower()) if len(w) >= 3]
        if len(words) > 1:
            for w in words:
                wsc, wbd = _eval_single(w, weight=0.92)
                if wsc > best_score:
                    best_score, best_band = wsc, wbd

    return best_score, best_band


def clean_desktop_exec(raw_exec: str) -> str:
    """Strip .desktop field codes (%u, %F, etc.) from an Exec= command string."""
    cleaned = _FIELD_CODE_RE.sub("", raw_exec).strip()
    return cleaned


def normalize_keybind_combo(raw_combo: str) -> str:
    """Normalize 'SUPER CTRL + E' or 'SUPER + W / SUPER + Q' -> 'SUPER+CTRL+E' for hypruse use_bind."""
    first = raw_combo.split("/")[0].strip()
    parts = [p.strip().upper() for p in re.split(r"[\s+]+", first) if p.strip()]
    return "+".join(parts)


@dataclass
class AppEntry:
    name: str
    exec_cmd: str
    binary: str
    generic_name: str = ""
    keywords: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    tokens: set[str] = field(default_factory=set)
    name_tokens: set[str] = field(default_factory=set)


@dataclass
class KeybindEntry:
    description: str
    combo: str
    raw_combo: str = ""
    tokens: set[str] = field(default_factory=set)


def parse_desktop_file(path: Path) -> AppEntry | None:
    """Parse a single freedesktop .desktop file's [Desktop Entry] section."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    in_main = False
    fields: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_main = line == "[Desktop Entry]"
            continue
        if not in_main or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        # Skip localized keys like Name[fr]
        if "[" in k:
            continue
        fields[k] = v.strip()

    if fields.get("Type") != "Application":
        return None
    if fields.get("NoDisplay", "").lower() == "true" or fields.get("Hidden", "").lower() == "true":
        return None

    name = fields.get("Name", "").strip()
    exec_cmd = clean_desktop_exec(fields.get("Exec", ""))
    if not name or not exec_cmd:
        return None

    try:
        argv = shlex.split(exec_cmd)
        binary = Path(argv[0]).name if argv else ""
    except ValueError:
        binary = exec_cmd.split()[0] if exec_cmd.split() else ""
    if not binary:
        return None

    generic_name = fields.get("GenericName", "")
    keywords = [k.strip() for k in fields.get("Keywords", "").split(";") if k.strip()]
    categories = [c.strip() for c in fields.get("Categories", "").split(";") if c.strip()]

    name_tokens = tokenize(f"{name} {binary}", drop_stopwords=False)
    all_tokens = tokenize(
        f"{name} {binary} {generic_name} {' '.join(keywords)} {' '.join(categories)}",
        drop_stopwords=True,
    )
    return AppEntry(
        name=name,
        exec_cmd=exec_cmd,
        binary=binary,
        generic_name=generic_name,
        keywords=keywords,
        categories=categories,
        tokens=all_tokens,
        name_tokens=name_tokens,
    )


def scan_desktop_entries(dirs: list[Path] | None = None) -> list[AppEntry]:
    """Scan standard freedesktop application directories for installed GUI apps."""
    search_dirs = dirs or [
        Path.home() / ".local" / "share" / "applications",
        Path("/usr/share/applications"),
        Path("/var/lib/flatpak/exports/share/applications"),
        Path.home() / ".local" / "share" / "flatpak" / "exports" / "share" / "applications",
    ]
    seen_names: set[str] = set()
    entries: list[AppEntry] = []
    for d in search_dirs:
        if not d.is_dir():
            continue
        for desktop_file in sorted(d.glob("*.desktop")):
            entry = parse_desktop_file(desktop_file)
            if not entry:
                continue
            key = entry.name.lower()
            if key in seen_names:
                continue
            seen_names.add(key)
            entries.append(entry)
    return entries


def parse_omarchy_keybindings_output(raw: str) -> list[KeybindEntry]:
    """Parse `omarchy menu keybindings --print` output ('COMBO → Description')."""
    entries: list[KeybindEntry] = []
    seen: set[tuple[str, str]] = set()
    for line in raw.splitlines():
        if "→" not in line:
            continue
        left, right = line.split("→", 1)
        combo = normalize_keybind_combo(left)
        desc = right.strip()
        if not combo or not desc:
            continue
        key = (combo, desc.lower())
        if key in seen:
            continue
        seen.add(key)
        entries.append(
            KeybindEntry(
                description=desc,
                combo=combo,
                raw_combo=left.strip(),
                tokens=tokenize(desc, drop_stopwords=True),
            )
        )
    return entries


def scan_omarchy_keybinds() -> list[KeybindEntry]:
    """Scan Omarchy keybindings (graceful no-op if `omarchy` CLI isn't installed)."""
    if not shutil.which("omarchy"):
        return []
    try:
        out = subprocess.check_output(
            ["omarchy", "menu", "keybindings", "--print"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3.0,
        )
        return parse_omarchy_keybindings_output(out)
    except Exception:
        return []


class DesktopCatalog:
    """In-memory cached catalog of installed .desktop apps and Omarchy keybindings."""

    def __init__(
        self,
        apps: list[AppEntry] | None = None,
        keybinds: list[KeybindEntry] | None = None,
    ) -> None:
        self.apps: list[AppEntry] = apps if apps is not None else scan_desktop_entries()
        self.keybinds: list[KeybindEntry] = keybinds if keybinds is not None else scan_omarchy_keybinds()

    def match_relevant(self, user_text: str, limit: int = 5) -> list[dict[str, Any]]:
        """Fast (<2ms) fuzzy/keyword matcher returning top installed apps & Omarchy keybinds."""
        q_tokens = tokenize(user_text, drop_stopwords=True)
        if not q_tokens:
            return []
        q_low = user_text.lower()
        scored: list[tuple[float, dict[str, Any]]] = []

        for kb in self.keybinds:
            overlap = q_tokens & kb.tokens
            if not overlap:
                continue
            score = float(len(overlap)) * 3.0
            if kb.description.lower() in q_low:
                score += 4.0
            # Slight bonus when every token of a concise keybind description matched
            if kb.tokens and overlap == kb.tokens:
                score += 2.5
            scored.append((
                score,
                {
                    "kind": "keybind",
                    "name": kb.description,
                    "combo": kb.combo,
                    "score": round(score, 2),
                },
            ))

        for app in self.apps:
            overlap = q_tokens & app.tokens
            if not overlap:
                continue
            name_overlap = q_tokens & app.name_tokens
            score = float(len(overlap)) * 1.5 + float(len(name_overlap)) * 2.5
            if app.name.lower() in q_low or app.binary.lower() in q_low:
                score += 4.0
            scored.append((
                score,
                {
                    "kind": "app",
                    "name": app.name,
                    "exec": app.exec_cmd,
                    "binary": app.binary,
                    "score": round(score, 2),
                },
            ))

        scored.sort(key=lambda item: (-item[0], item[1]["kind"] != "keybind", item[1]["name"]))
        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        for _, item in scored:
            dedup_key = f"{item['kind']}:{item['name'].lower()}"
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            results.append(item)
            if len(results) >= limit:
                break
        return results

    def format_context(self, user_text: str, limit: int = 5) -> str:
        """Format compact (~35-50 tok) catalog hint line for CU prompt injection."""
        matches = self.match_relevant(user_text, limit=limit)
        if not matches:
            return ""
        parts: list[str] = []
        for m in matches:
            if m["kind"] == "keybind":
                parts.append(f"{m['name']} (use_bind: {m['combo']})")
            else:
                parts.append(f"{m['name']} (launch: {m['binary']})")
        return "Relevant installed apps & shortcuts: " + " | ".join(parts)

    def find_candidates(self, query: str, limit: int = 3) -> list[dict[str, Any]]:
        """3-band candidate search: exact + phonetic (Metaphone-style) + SequenceMatcher similarity."""
        raw = re.sub(r"\s+", " ", (query or "").strip())
        if not raw:
            return []

        ranked: list[tuple[float, dict[str, Any]]] = []
        for app in self.apps:
            phrases = [app.name, app.binary]
            if app.generic_name:
                phrases.append(app.generic_name)
            score, band = score_phrase_match(raw, phrases)
            if band == "none" and app.keywords:
                kw_score, kw_band = score_phrase_match(raw, app.keywords[:6])
                if kw_band != "none":
                    score = min(0.84, kw_score * 0.90)
                    band = "close" if score >= 0.58 else "none"
            if band != "none":
                ranked.append((
                    score,
                    {
                        "kind": "app",
                        "name": app.name,
                        "binary": app.binary,
                        "exec": app.exec_cmd,
                        "score": round(score, 3),
                        "band": band,
                    },
                ))

        for kb in self.keybinds:
            score, band = score_phrase_match(raw, [kb.description])
            if band != "none":
                ranked.append((
                    score,
                    {
                        "kind": "keybind",
                        "name": kb.description,
                        "combo": kb.combo,
                        "score": round(score, 3),
                        "band": band,
                    },
                ))

        ranked.sort(key=lambda item: (-item[0], item[1]["kind"] != "app", item[1]["name"].lower()))
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for _, item in ranked:
            dedup = f"{item['kind']}:{item['name'].lower()}"
            if dedup in seen:
                continue
            seen.add(dedup)
            out.append(item)
            if len(out) >= limit:
                break
        return out

    def find_app(self, query: str) -> dict[str, Any] | None:
        """Resolve a spoken app/action name dynamically to an installed app or keybind."""
        raw = (query or "").strip()
        if not raw:
            return None
        low = raw.lower()

        # 1. Exact binary or name match in installed .desktop apps
        for app in self.apps:
            if app.binary.lower() == low or app.name.lower() == low:
                return {"kind": "app", "name": app.name, "binary": app.binary, "exec": app.exec_cmd}

        # 2. Exact keybind description match
        for kb in self.keybinds:
            if kb.description.lower() == low:
                return {"kind": "keybind", "name": kb.description, "combo": kb.combo}

        # 3. Best fuzzy catalog match (minimum score threshold so random nouns don't mis-match)
        matches = self.match_relevant(raw, limit=1)
        if matches and matches[0]["score"] >= 3.0:
            return matches[0]
        return None
