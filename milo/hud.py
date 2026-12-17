"""In-memory structured HUD card & highlight state store with HTML sanitization and TTL expiry."""

from __future__ import annotations

import html
import re
import time
import uuid
from html.parser import HTMLParser
from typing import Any

_BLOCKED_TAGS = frozenset({
    "script", "iframe", "object", "embed", "applet", "style", "link", "meta", "base", "form", "input",
})
_DROP_CONTENT_TAGS = frozenset({"script", "iframe", "object", "style", "embed", "applet"})
_ALLOWED_RICHTEXT_TAGS = frozenset({
    "a", "b", "strong", "i", "em", "u", "s", "del", "p", "br", "hr",
    "div", "span", "pre", "code", "blockquote",
    "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "table", "thead", "tbody", "tr", "th", "td",
    "small", "big", "sub", "sup", "font", "center", "img",
})
_VOID_TAGS = frozenset({"br", "hr", "img"})
_CTRL_SPACE_RE = re.compile(r"[\x00-\x20\x7f]+")


def _clean_url_attr(attr_name: str, raw_val: str) -> str | None:
    val = (raw_val or "").strip()
    if not val:
        return None
    normalized = _CTRL_SPACE_RE.sub("", val).lower()
    if normalized.startswith(("javascript:", "vbscript:", "data:")):
        return None
    if attr_name == "src" or attr_name.endswith(":href"):
        # Never allow remote http(s) or protocol-relative loads in HUD cards
        if normalized.startswith(("http://", "https://", "//")):
            return None
        if not normalized.startswith(("file://", "/")) and ":" in normalized:
            return None
    elif attr_name == "href":
        if ":" in normalized and not normalized.startswith(("http://", "https://", "file://", "mailto:")):
            return None
        if normalized.startswith("//"):
            return None
    return val


class _HudHtmlSanitizer(HTMLParser):
    """Strict allowlist Qt RichText sanitizer stripping scripts, iframes, objects, on*, and remote src."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._out: list[str] = []
        self._drop_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _DROP_CONTENT_TAGS:
            self._drop_depth += 1
            return
        if self._drop_depth > 0 or t in _BLOCKED_TAGS or t not in _ALLOWED_RICHTEXT_TAGS:
            return

        safe_attrs: list[str] = []
        has_valid_src = False
        for raw_k, raw_v in attrs:
            k = raw_k.lower().strip()
            if k.startswith("on") or k in ("srcdoc", "sandbox", "style"):
                continue
            if k not in ("href", "src", "color", "size", "face", "alt", "title", "width", "height", "align"):
                continue
            v = "" if raw_v is None else str(raw_v)
            if k in ("href", "src"):
                cleaned = _clean_url_attr(k, v)
                if not cleaned:
                    continue
                v = cleaned
                if k == "src":
                    has_valid_src = True
            safe_attrs.append(f'{k}="{html.escape(v, quote=True)}"')

        if t == "img" and not has_valid_src:
            return

        attr_str = (" " + " ".join(safe_attrs)) if safe_attrs else ""
        self._out.append(f"<{t}{attr_str}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _DROP_CONTENT_TAGS or t in _BLOCKED_TAGS or t not in _ALLOWED_RICHTEXT_TAGS:
            return
        self.handle_starttag(t, attrs)
        if t not in _VOID_TAGS and self._out and self._out[-1].startswith(f"<{t}"):
            self._out.append(f"</{t}>")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _DROP_CONTENT_TAGS:
            if self._drop_depth > 0:
                self._drop_depth -= 1
            return
        if self._drop_depth > 0 or t in _BLOCKED_TAGS or t not in _ALLOWED_RICHTEXT_TAGS or t in _VOID_TAGS:
            return
        self._out.append(f"</{t}>")

    def handle_data(self, data: str) -> None:
        if self._drop_depth == 0:
            self._out.append(html.escape(data, quote=False))

    def handle_entityref(self, name: str) -> None:
        if self._drop_depth == 0:
            self._out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._drop_depth == 0:
            self._out.append(f"&#{name};")

    def get_html(self) -> str:
        return "".join(self._out).strip()


def sanitize_hud_html(raw_html: str) -> str:
    """Strip <script>, <iframe>, <object>, on*= attrs, javascript:, and remote http(s):// src loads."""
    if not raw_html:
        return ""
    parser = _HudHtmlSanitizer()
    parser.feed(raw_html)
    parser.close()
    return parser.get_html()


class HudStore:
    """Manages structured HUD cards (card, html, link) and target highlight boxes."""

    def __init__(self, default_ttl: float = 0.0) -> None:
        self._cards: dict[str, dict[str, Any]] = {}
        self.highlight: dict[str, Any] | None = None
        self.default_ttl: float = max(0.0, float(default_ttl))

    def set_default_ttl(self, ttl: float) -> float:
        self.default_ttl = max(0.0, float(ttl))
        return self.default_ttl

    def prune_expired(self) -> bool:
        now = time.time()
        expired = [
            cid
            for cid, card in self._cards.items()
            if card.get("expires_at") is not None and card["expires_at"] <= now
        ]
        for cid in expired:
            self._cards.pop(cid, None)
        return bool(expired)

    def add_card(
        self,
        kind: str,
        title: str,
        body: str = "",
        html: str = "",
        url: str = "",
        desc: str = "",
        card_id: str | None = None,
        x: int | None = None,
        y: int | None = None,
        ttl: float | None = None,
    ) -> dict[str, Any]:
        self.prune_expired()
        cid = (card_id or "").strip() or f"card-{uuid.uuid4().hex[:8]}"
        now = time.time()
        effective_ttl = self.default_ttl if ttl is None else float(ttl)
        expires_at = (now + effective_ttl) if effective_ttl > 0 else None
        stored_ttl = round(effective_ttl, 3) if effective_ttl > 0 else (0 if ttl == 0 else None)
        clean_html = sanitize_hud_html(html) if kind == "html" else ""
        card: dict[str, Any] = {
            "id": cid,
            "kind": kind,
            "title": title,
            "body": body,
            "html": clean_html,
            "url": url,
            "desc": desc,
            "x": x,
            "y": y,
            "ttl": stored_ttl,
            "created_at": round(now, 3),
            "expires_at": round(expires_at, 3) if expires_at is not None else None,
        }
        self._cards[cid] = card
        return card

    def dismiss(self, card_id: str) -> bool:
        self.prune_expired()
        return self._cards.pop(card_id, None) is not None

    def clear(self) -> int:
        n = len(self._cards)
        self._cards.clear()
        self.highlight = None
        return n

    def list_cards(self) -> list[dict[str, Any]]:
        self.prune_expired()
        return list(self._cards.values())

    def count(self) -> int:
        self.prune_expired()
        return len(self._cards)

    def set_highlight(self, box: dict[str, Any] | None) -> None:
        self.highlight = box
