"""Deterministic ruby/layout reading conversion for source manuscripts."""
from __future__ import annotations

import re

from .text_map import TextMap

FORMATS = ("none", "aozora", "narou", "kakuyomu", "pixiv")
KANJI = r"\u3400-\u9fff\U00020000-\U0002ffff々〆〇ヶヵ"

_AOZORA_NOTE = r"［＃([^［］\n]*)］"


def _aozora_layout(match: re.Match) -> str:
    note = match[1]
    known = (
        r"(?:改ページ|改丁|改見開き|ここから[０-９0-9]+字下げ|ここで字下げ終わり|[０-９0-9]+字下げ|"
        r"「[^「」［］\n]+」に傍点|「[^「」［］\n]+」は[大中小]見出し|[大中小]見出し(?:終わり)?)"
    )
    return "" if re.fullmatch(known, note) else match[0]


def strip_aozora_layout(text: str) -> str:
    """Omit known Aozora layout annotations while keeping rubies and prose."""
    return re.sub(_AOZORA_NOTE, _aozora_layout, text)


def reading(body: str, fmt: str) -> tuple[str, list[str]]:
    """Return a reading plus review warnings; explicit tts_text bypasses this."""
    value, warnings, _ = convert_with_map(body, fmt)
    return value, warnings


def convert_with_map(body: str, fmt: str) -> tuple[str, list[str], list[dict]]:
    """Convert ruby syntax in `body` while recording source-to-rendered span offsets."""
    if fmt not in FORMATS:
        raise ValueError(f"未対応のルビ形式です: {fmt}")
    mapped = TextMap(body)
    if fmt == "none":
        return body, [], mapped.export()
    warnings: list[str] = []
    marker = "\ue000"
    while marker in body:
        marker += "\ue000"
    if fmt == "pixiv":
        mapped.sub(
            r"\[\[rb:([^\[\]\n>]+?)\s*>\s*([^\[\]\n]+?)\]\]",
            lambda m: m[2].strip(),
            "ruby",
        )
        if "[[" in mapped.rendered or "]]" in mapped.rendered:
            warnings.append("未対応または不正なpixiv記法があります")
    else:
        if fmt == "aozora":
            mapped.sub(
                r"※［＃小書き平仮名([ぁ-ゖ])、[0-9０-９]+[-－][0-9０-９]+］",
                lambda m: m[1],
                "ruby",
            )
            mapped.sub(_AOZORA_NOTE, _aozora_layout, "layout")
        if fmt == "kakuyomu":
            mapped.sub("｜《", lambda m: marker + "a", "escape")
        if fmt == "narou":
            mapped.sub(
                r"[｜|]([（(])",
                lambda m: marker + ("b" if m[1] == "(" else "c"),
                "escape",
            )
        if fmt == "kakuyomu":
            mapped.sub(r"《《([^《》\n]+)》》", r"\1", "emphasis")
        bars = "｜" if fmt == "aozora" else "｜|"
        mapped.sub("[" + bars + r"]([^｜|《》\n]+)《([^《》\n]+)》", lambda m: m[2], "ruby")
        mapped.sub("[" + KANJI + r"]+《([^《》\n]+)》", lambda m: m[1], "ruby")
        if fmt == "narou":
            mapped.sub("[" + KANJI + r"]+\(([ぁ-ゖァ-ヺー]+)\)", lambda m: m[1], "ruby")
            mapped.sub("[" + KANJI + r"]+（([ぁ-ゖァ-ヺー]+)）", lambda m: m[1], "ruby")
        if any(mark in mapped.rendered for mark in ("《", "》", "［＃", "｜", "］")):
            warnings.append("未対応または不正なルビ・注記があります")
        for suffix, value in (("a", "《"), ("b", "("), ("c", "（")):
            mapped.sub(re.escape(marker + suffix), lambda m, v=value: v, "escape")
    result = mapped.rendered
    if not result.strip():
        warnings.append("変換後に読み上げる本文がありません。区切りを指定してください")
    return result, warnings, mapped.export()
