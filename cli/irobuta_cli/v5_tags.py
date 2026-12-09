"""v5 inline `[...]` and scoped `<tag>...</tag>` annotation parser and validator.

Guarantees:
- Zero collision with pixiv ruby `[[rb:base > reading]]`
- Strict bracket and scope balance checking (no unclosed, crossed, duplicate, or empty scopes)
- ASCII-only inline descriptions `[...]` to prevent accidental stripping of Japanese prose
- Accurate spoken character count excluding annotation tags and ruby markup
- Safe `tts_parts` boundary checking (never splits inside tags, open scopes, rubies, or grapheme clusters)
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

SCOPED_TAGS: tuple[str, ...] = (
    "whisper",
    "emphasis",
    "soft",
    "fast",
    "slow",
    "stress",
    "forceful",
)
SCOPED_TAG_SET = frozenset(SCOPED_TAGS)

_PIXIV_HEAD_RE = re.compile(r"\[\[rb:([^\[\]\r\n>]+?)\s*>\s*([^\[\]\r\n]+?)\]\]")


class V5TagSyntaxError(ValueError):
    """Raised when v5 inline or scoped tag syntax is invalid."""

    def __init__(self, code: str, position: int, message: str, fragment: str = "") -> None:
        self.code = code
        self.position = position
        self.detail = message
        self.fragment = fragment
        suffix = f" ({fragment!r})" if fragment else ""
        super().__init__(f"{code} at {position}: {message}{suffix}")


@dataclass(frozen=True)
class TagToken:
    kind: Literal["inline", "scope_open", "scope_close", "pixiv_ruby"]
    raw: str
    name: str
    start: int
    end: int
    stripped_offset: int


@dataclass(frozen=True)
class TagInsertion:
    """An inline or scope tag removed from `stripped_text`, anchored at `stripped_offset`."""

    stripped_offset: int
    raw: str
    kind: Literal["inline", "scope_open", "scope_close"]
    name: str


@dataclass(frozen=True)
class V5TagParseResult:
    source_text: str
    stripped_text: str
    stripped_to_source: tuple[int, ...]
    tokens: tuple[TagToken, ...]
    insertions: tuple[TagInsertion, ...]


def parse_v5_tags(text: str) -> V5TagParseResult:
    """Parse and validate v5 inline/scoped tags while preserving pixiv/Aozora ruby markup."""
    if not isinstance(text, str):
        raise TypeError("text must be a str")

    stripped_chunks: list[str] = []
    stripped_to_source: list[int] = []
    tokens: list[TagToken] = []
    insertions: list[TagInsertion] = []
    # Stack items: (tag_name, open_start_idx, open_end_idx, open_stripped_offset)
    scope_stack: list[tuple[str, int, int, int]] = []

    i = 0
    n = len(text)
    stripped_len = 0

    def append_literal(span_str: str, src_start: int) -> None:
        nonlocal stripped_len
        for offset, ch in enumerate(span_str):
            stripped_chunks.append(ch)
            stripped_to_source.append(src_start + offset)
        stripped_len += len(span_str)

    while i < n:
        ch = text[i]

        # 1. Double-bracket check: protect pixiv ruby `[[rb:base > reading]]` first
        if ch == "[" and i + 1 < n and text[i + 1] == "[":
            if text.startswith("[[rb:", i):
                m = _PIXIV_HEAD_RE.match(text, i)
                if m is None:
                    raise V5TagSyntaxError(
                        "E_PIXIV_RUBY_SYNTAX",
                        i,
                        "不正または閉じられていない pixiv ルビ記法です（[[rb:親文字 > 読み]]）",
                        text[i : min(n, i + 24)],
                    )
                base, reading = m.group(1).strip(), m.group(2).strip()
                if not base or not reading:
                    raise V5TagSyntaxError(
                        "E_PIXIV_RUBY_SYNTAX",
                        i,
                        "pixiv ルビの親文字または読みが空です",
                        m.group(0),
                    )
                raw = m.group(0)
                tokens.append(
                    TagToken(
                        kind="pixiv_ruby",
                        raw=raw,
                        name=f"{base}>{reading}",
                        start=i,
                        end=m.end(),
                        stripped_offset=stripped_len,
                    )
                )
                append_literal(raw, i)
                i = m.end()
                continue
            raise V5TagSyntaxError(
                "E_TAG_NESTED_BRACKET",
                i,
                "二重角括弧 '[[' は [[rb:親文字 > 読み]] ルビ記法以外では使用できません",
                text[i : min(n, i + 20)],
            )

        # 2. Inline tag `[...]`
        if ch == "[":
            close_idx = text.find("]", i + 1)
            if close_idx == -1:
                raise V5TagSyntaxError(
                    "E_TAG_UNCLOSED",
                    i,
                    "インラインタグ '[' に対応する閉じ ']' がありません",
                    text[i : min(n, i + 24)],
                )
            inner = text[i + 1 : close_idx]
            if any(bad in inner for bad in ("\r", "\n", "[", "<", ">", "｜", "《", "》")):
                raise V5TagSyntaxError(
                    "E_TAG_SYNTAX",
                    i,
                    "インラインタグ '[...]' 内に改行・括弧・ルビ記号を含めることはできません",
                    text[i : min(n, close_idx + 1)],
                )
            if close_idx + 1 < n and text[close_idx + 1] == "]":
                raise V5TagSyntaxError(
                    "E_TAG_NESTED_BRACKET",
                    close_idx + 1,
                    "インラインタグの直後に余分な ']' があります",
                    text[i : min(n, close_idx + 2)],
                )
            if not inner.strip():
                raise V5TagSyntaxError(
                    "E_TAG_EMPTY",
                    i,
                    "空のインラインタグ '[]' は指定できません",
                    text[i : close_idx + 1],
                )
            if any(ord(c) < 0x20 or ord(c) > 0x7E for c in inner):
                raise V5TagSyntaxError(
                    "E_TAG_NON_ASCII",
                    i,
                    "v5インラインタグ '[...]' には英語（ASCII）タグのみ指定できます。本文の括弧には全角括弧を使用してください",
                    text[i : close_idx + 1],
                )
            raw = text[i : close_idx + 1]
            tokens.append(
                TagToken(
                    kind="inline",
                    raw=raw,
                    name=inner.strip(),
                    start=i,
                    end=close_idx + 1,
                    stripped_offset=stripped_len,
                )
            )
            insertions.append(
                TagInsertion(
                    stripped_offset=stripped_len,
                    raw=raw,
                    kind="inline",
                    name=inner.strip(),
                )
            )
            i = close_idx + 1
            continue

        if ch == "]":
            raise V5TagSyntaxError(
                "E_TAG_ORPHAN_CLOSE",
                i,
                "対応する '[' のない閉じ ']' があります",
                text[max(0, i - 8) : min(n, i + 8)],
            )

        # 3. Scoped tag `<tag>` / `</tag>`
        if ch == "<":
            close_idx = text.find(">", i + 1)
            if close_idx == -1:
                raise V5TagSyntaxError(
                    "E_TAG_UNCLOSED",
                    i,
                    "スコープタグ '<' に対応する閉じ '>' がありません",
                    text[i : min(n, i + 24)],
                )
            inner = text[i + 1 : close_idx]
            if any(bad in inner for bad in ("\r", "\n", "<", "[", "]", "｜", "《", "》")):
                raise V5TagSyntaxError(
                    "E_TAG_SYNTAX",
                    i,
                    "スコープタグ '<...>' 内に不正な記号または改行が含まれています",
                    text[i : min(n, close_idx + 1)],
                )
            if not inner.strip():
                raise V5TagSyntaxError(
                    "E_TAG_EMPTY",
                    i,
                    "空のタグ '<>' は指定できません",
                    text[i : close_idx + 1],
                )
            raw = text[i : close_idx + 1]
            if inner.startswith("/"):
                name = inner[1:]
                if name not in SCOPED_TAG_SET:
                    raise V5TagSyntaxError(
                        "E_TAG_UNKNOWN_SCOPE",
                        i,
                        f"未対応のスコープ閉じタグ '</{name}>' です（対応タグ: {', '.join(SCOPED_TAGS)}）",
                        raw,
                    )
                if not scope_stack:
                    raise V5TagSyntaxError(
                        "E_TAG_MISMATCHED_SCOPE",
                        i,
                        f"開始されていないスコープ閉じタグ '</{name}>' があります",
                        raw,
                    )
                open_name, open_start, _, open_stripped_off = scope_stack.pop()
                if open_name != name:
                    raise V5TagSyntaxError(
                        "E_TAG_MISMATCHED_SCOPE",
                        i,
                        f"スコープタグの開閉が一致しません: '<{open_name}>' (位置 {open_start}) に対して '</{name}>' が指定されています",
                        raw,
                    )
                enclosed_spoken = "".join(stripped_chunks[open_stripped_off:stripped_len])
                if not enclosed_spoken.strip():
                    raise V5TagSyntaxError(
                        "E_TAG_EMPTY_SCOPE",
                        open_start,
                        f"スコープタグ '<{name}>...</{name}>' 内に読み上げる本文がありません",
                        text[open_start : close_idx + 1],
                    )
                tokens.append(
                    TagToken(
                        kind="scope_close",
                        raw=raw,
                        name=name,
                        start=i,
                        end=close_idx + 1,
                        stripped_offset=stripped_len,
                    )
                )
                insertions.append(
                    TagInsertion(
                        stripped_offset=stripped_len,
                        raw=raw,
                        kind="scope_close",
                        name=name,
                    )
                )
            else:
                name = inner
                if name not in SCOPED_TAG_SET:
                    raise V5TagSyntaxError(
                        "E_TAG_UNKNOWN_SCOPE",
                        i,
                        f"未対応のスコープタグ '<{name}>' です（対応タグ: {', '.join(SCOPED_TAGS)}）",
                        raw,
                    )
                if any(s[0] == name for s in scope_stack):
                    raise V5TagSyntaxError(
                        "E_TAG_DUPLICATE_SCOPE",
                        i,
                        f"同一スコープタグ '<{name}>' を入れ子にすることはできません",
                        raw,
                    )
                scope_stack.append((name, i, close_idx + 1, stripped_len))
                tokens.append(
                    TagToken(
                        kind="scope_open",
                        raw=raw,
                        name=name,
                        start=i,
                        end=close_idx + 1,
                        stripped_offset=stripped_len,
                    )
                )
                insertions.append(
                    TagInsertion(
                        stripped_offset=stripped_len,
                        raw=raw,
                        kind="scope_open",
                        name=name,
                    )
                )
            i = close_idx + 1
            continue

        if ch == ">":
            raise V5TagSyntaxError(
                "E_TAG_ORPHAN_CLOSE",
                i,
                "対応する '<' のない閉じ '>' があります",
                text[max(0, i - 8) : min(n, i + 8)],
            )

        append_literal(ch, i)
        i += 1

    if scope_stack:
        open_name, open_start, _, _ = scope_stack[-1]
        raise V5TagSyntaxError(
            "E_TAG_UNCLOSED_SCOPE",
            open_start,
            f"スコープタグ '<{open_name}>' が閉じられていません",
            text[open_start : min(n, open_start + 24)],
        )

    return V5TagParseResult(
        source_text=text,
        stripped_text="".join(stripped_chunks),
        stripped_to_source=tuple(stripped_to_source),
        tokens=tuple(tokens),
        insertions=tuple(insertions),
    )


def strip_v5_tags(text: str) -> str:
    """Validate and remove v5 inline `[...]` and scoped `<...>` tags, keeping rubies and prose."""
    return parse_v5_tags(text).stripped_text


def is_safe_unicode_boundary(text: str, offset: int) -> bool:
    """Return False if splitting `text` at `offset` breaks a grapheme cluster or CRLF."""
    if offset <= 0 or offset >= len(text):
        return True
    left, right = text[offset - 1], text[offset]
    if (
        unicodedata.category(right).startswith("M")
        or right in ("\ufe0e", "\ufe0f", "\u200d", "\u200c")
        or left == "\u200d"
        or unicodedata.combining(left) == 9
        or 0x1F3FB <= ord(right) <= 0x1F3FF
    ):
        return False
    if (left == "\r" and right == "\n") or (0xE0020 <= ord(right) <= 0xE007F):
        return False

    def hangul(char: str) -> str:
        code = ord(char)
        if 0x1100 <= code <= 0x115F or 0xA960 <= code <= 0xA97C:
            return "L"
        if 0x1160 <= code <= 0x11A7 or 0xD7B0 <= code <= 0xD7C6:
            return "V"
        if 0x11A8 <= code <= 0x11FF or 0xD7CB <= code <= 0xD7FB:
            return "T"
        if 0xAC00 <= code <= 0xD7A3:
            return "LV" if (code - 0xAC00) % 28 == 0 else "LVT"
        return ""

    a, b = hangul(left), hangul(right)
    if (
        (a == "L" and b in ("L", "V", "LV", "LVT"))
        or (a in ("LV", "V") and b in ("V", "T"))
        or (a in ("LVT", "T") and b == "T")
    ):
        return False
    if 0x1F1E6 <= ord(left) <= 0x1F1FF and 0x1F1E6 <= ord(right) <= 0x1F1FF:
        run = 0
        for char in reversed(text[:offset]):
            if not 0x1F1E6 <= ord(char) <= 0x1F1FF:
                break
            run += 1
        if run % 2:
            return False
    return True


def validate_tts_parts_tags(full_text: str, parts: list[str]) -> V5TagParseResult:
    """Validate `full_text` and each split piece in `parts` so no tag, scope, or cluster is cut."""
    if (
        not isinstance(parts, list)
        or len(parts) < 2
        or any(not isinstance(p, str) or not p.strip() for p in parts)
        or "".join(parts) != full_text
    ):
        raise V5TagSyntaxError(
            "E_PARTS_MISMATCH",
            0,
            "tts_parts は2個以上の非空文字列で、連結値が tts_text と完全一致する必要があります",
        )
    full_parsed = parse_v5_tags(full_text)
    offset = 0
    for idx, part in enumerate(parts, 1):
        if idx < len(parts):
            boundary = offset + len(part)
            if not is_safe_unicode_boundary(full_text, boundary):
                raise V5TagSyntaxError(
                    "E_PARTS_BOUNDARY",
                    boundary,
                    f"tts_parts 第{idx}片の末尾が結合文字・書記素クラスタの途中を切断しています",
                )
        try:
            parse_v5_tags(part)
        except V5TagSyntaxError as exc:
            raise V5TagSyntaxError(
                "E_PARTS_TAG_SPLIT",
                offset + exc.position,
                f"tts_parts 第{idx}片でタグまたはスコープが切断されています: {exc.detail}",
                exc.fragment,
            ) from exc
        offset += len(part)
    return full_parsed


def spoken_char_count(text: str, *, ruby_deferred: bool = False) -> int:
    """Count non-whitespace spoken characters after stripping v5 inline/scoped tags.

    Also strips pixiv/Aozora ruby markup down to its spoken reading (or plain surface when
    `ruby_deferred` is True) so length diagnostics reflect actual spoken length.
    """
    stripped = strip_v5_tags(text)
    if "[[rb:" in stripped or "《" in stripped:
        from .ruby_core import normalize_safe_ruby_formats, parse_aozora_ruby, apply_ruby_selections

        norm = normalize_safe_ruby_formats(stripped)
        parsed = parse_aozora_ruby(norm, strict=False, allow_ascii_bar=True)
        if ruby_deferred:
            stripped = parsed.plain_text
        else:
            stripped = apply_ruby_selections(parsed.plain_text, parsed.spans, [True] * len(parsed.spans))
    return sum(1 for ch in stripped if not ch.isspace())
