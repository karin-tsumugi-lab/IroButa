"""IroButa v5 ruby bridge: host validation, v5 tag preservation, and remote/local selection."""
from __future__ import annotations

import copy
from dataclasses import replace
from difflib import SequenceMatcher
from typing import Any

from .ruby_core import (
    DEFAULT_RUBY_THRESHOLD,
    DEFAULT_SINGLE_TOKEN_THRESHOLD,
    RubyParseResult,
    RubySpan,
    RubySyntaxError,
    StandaloneSpanScorer,
    apply_ruby_selections,
    convert_ruby_text,
    normalize_safe_ruby_formats,
    parse_aozora_ruby,
    reconstruct_with_v5_tags,
    score_ruby_span,
)
from .text_conversion import strip_aozora_layout
from .v5_tags import V5TagSyntaxError, parse_v5_tags, validate_tts_parts_tags


def create_local_irodori_scorer():
    """Instantiate the self-contained local v5-Small span scorer."""
    return StandaloneSpanScorer()


def check_notes(row: dict[str, Any]) -> None:
    if "notes" in row and (
        not isinstance(row["notes"], list) or any(not isinstance(note, str) for note in row["notes"])
    ):
        raise ValueError("notes は文字列の配列で指定してください")


def check_added_ruby_schema(row: dict[str, Any]) -> None:
    if "added_ruby" not in row:
        return
    entries = row["added_ruby"]
    if not isinstance(entries, list):
        raise RubySyntaxError("added_ruby は配列で指定してください")
    original = row.get("text")
    if not isinstance(original, str):
        return
    occupied: list[tuple[int, int]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise RubySyntaxError("追加ルビの要素はオブジェクトで指定してください")
        extra = set(entry) - {"start", "end", "surface", "reading", "selection"}
        if extra:
            raise RubySyntaxError(f"追加ルビに未対応のキーがあります: {sorted(extra)}")
        a, b, surface, reading, selection = (
            entry.get(k) for k in ("start", "end", "surface", "reading", "selection")
        )
        if (
            type(a) is not int
            or type(b) is not int
            or not 0 <= a < b <= len(original)
            or original[a:b] != surface
            or not isinstance(reading, str)
            or not reading.strip()
            or selection not in ("auto", "kana", "surface")
        ):
            raise RubySyntaxError(f"追加ルビの対象範囲・表記・読み・採用状態を確認してください: {surface!r}")
        if any(a < end and start < b for start, end in occupied):
            raise RubySyntaxError(f"追加ルビの範囲が重複しています: {surface!r}")
        occupied.append((a, b))


def _validate_and_parse_parts(
    normalized_source: str,
    raw_parts: Any,
    *,
    strict: bool = True,
):
    """Validate v5 tags and ruby boundaries inside `tts_parts`."""
    if (
        not isinstance(raw_parts, list)
        or len(raw_parts) < 2
        or any(not isinstance(p, str) or not p.strip() for p in raw_parts)
    ):
        return None, None
    norm_parts = [normalize_safe_ruby_formats(p) for p in raw_parts]
    if "".join(norm_parts) != normalized_source:
        raise RubySyntaxError("E_PARTS_MISMATCH: tts_parts の連結値がルビ正規化後の tts_text と一致しません")
    try:
        validate_tts_parts_tags(normalized_source, norm_parts)
    except V5TagSyntaxError as exc:
        raise RubySyntaxError(str(exc)) from exc

    full_untagged = parse_v5_tags(normalized_source).stripped_text
    part_tag_parses = [parse_v5_tags(p) for p in norm_parts]
    full_parsed = parse_aozora_ruby(full_untagged, strict=strict, allow_ascii_bar=True)
    part_parses = [
        parse_aozora_ruby(tp.stripped_text, strict=strict, allow_ascii_bar=True)
        for tp in part_tag_parses
    ]
    flat_spans = [(s.surface, s.reading, s.explicit_bar) for pp in part_parses for s in pp.spans]
    full_spans = [(s.surface, s.reading, s.explicit_bar) for s in full_parsed.spans]
    if flat_spans != full_spans:
        raise RubySyntaxError("E_PARTS_RUBY_BOUNDARY: tts_parts の分割境界がルビ親文字の途中を切断しています")
    return norm_parts, list(zip(part_tag_parses, part_parses))


def _speech_rows(scenario: dict[str, Any]):
    rows = scenario.get("segments") if isinstance(scenario, dict) else None
    if isinstance(rows, list):
        yield from (
            row
            for row in rows
            if isinstance(row, dict) and row.get("segment_type", "speech") != "separator"
        )


def _default_format(scenario: dict[str, Any], default_fmt: str = "aozora") -> str:
    return default_fmt


def _requires_ruby_resolution(row: dict[str, Any], *, default_fmt: str = "aozora", include_implicit: bool = False) -> bool:
    if "added_ruby" in row:
        check_added_ruby_schema(row)
        if row["added_ruby"]:
            return True
    original = row.get("text")
    working = row.get("tts_text")
    if not isinstance(original, str):
        return False
    if isinstance(working, str) and working.strip():
        if "[[rb:" in working:
            return True
        try:
            untagged = parse_v5_tags(working).stripped_text
        except V5TagSyntaxError as exc:
            raise RubySyntaxError(str(exc)) from exc
        if (
            "《" in untagged
            and ("｜" in untagged or "|" in untagged or include_implicit or row.get("text_format", default_fmt) == "aozora")
            and parse_aozora_ruby(untagged, strict=False).spans
        ):
            return True
    fmt = row.get("text_format", default_fmt)
    if fmt in ("pixiv", "narou", "kakuyomu"):
        if not isinstance(working, str) or not working.strip():
            return False
        from .text_conversion import convert_with_map

        _, _, pieces = convert_with_map(original, fmt)
        return any(piece["operation"] == "ruby" for piece in pieces)
    return fmt != "none" and "《" in original and bool(parse_aozora_ruby(original, strict=False).spans)


def requires_ruby_resolution(
    scenario: dict[str, Any],
    *,
    default_fmt: str = "aozora",
    include_implicit: bool = False,
) -> bool:
    return any(
        _requires_ruby_resolution(row, default_fmt=default_fmt, include_implicit=include_implicit)
        for row in _speech_rows(scenario)
    )


def has_automatic_ruby(scenario: dict[str, Any]) -> bool:
    for row in _speech_rows(scenario):
        entries = row.get("added_ruby")
        if isinstance(entries, list) and any(
            isinstance(e, dict) and e.get("selection") == "auto" for e in entries
        ):
            return True
    return False


def _project_source_ruby(original: str, source_format: str):
    from .text_conversion import convert_with_map

    _, issues, source_map = convert_with_map(original, source_format)
    if issues:
        raise RubySyntaxError("原文のルビを特定できません: " + " / ".join(issues))
    parts, spans, cursor = [], [], 0
    for piece in source_map:
        value = piece["rendered"]
        if piece["operation"] == "ruby":
            start, end = piece["source_span"]
            markup = original[start:end]
            if source_format == "pixiv":
                surface = markup[5:-2].split(">", 1)[0].strip()
            elif "《" in markup:
                surface = markup.split("《", 1)[0].lstrip("｜|")
            else:
                surface = markup.replace("（", "(", 1).split("(", 1)[0]
            if not surface:
                raise RubySyntaxError(f"原文のルビの親文字を特定できません: {markup}")
            spans.append(RubySpan(surface, value, cursor, cursor + len(surface), True))
            value = surface
        parts.append(value)
        piece["tts_span"] = [cursor, cursor + len(value)]
        cursor += len(value)
    return RubyParseResult(original, "".join(parts), tuple(spans)), source_map


def _managed_ruby(
    row: dict[str, Any],
    mode: str,
    threshold: float,
    single_threshold: float | None,
    scorer: Any,
    *,
    default_fmt: str = "aozora",
) -> dict[str, Any]:
    """Resolve authored readings and `added_ruby` while preserving v5 inline/scoped tags."""
    check_added_ruby_schema(row)
    original = row["text"]
    source_format = row.get("text_format", default_fmt)
    source_map = None
    raw_tts = row.get("tts_text")

    def parse_plain_aozora(txt: str, *, working: bool = False) -> RubyParseResult:
        if "《《" in txt:
            raise RubySyntaxError("読み上げ文の強調傍点《《…》》は除去し、ルビは青空文庫形式（｜親文字《読み》）にしてください")
        parsed = parse_aozora_ruby(
            txt,
            strict=True,
            literal_unpaired_bars=working and source_format == "none",
        )
        if working and any(not span.explicit_bar for span in parsed.spans):
            raise RubySyntaxError("読み上げ文のルビには縦棒が必要です（｜親文字《読み》）")
        return parsed

    if source_format in ("narou", "kakuyomu", "pixiv"):
        from .text_conversion import convert_with_map
        from .text_map import mapped_boundary

        if not raw_tts or not raw_tts.strip():
            raise RubySyntaxError("原文を保持し、青空文庫形式（または [[rb:親 > 読み]]）に変換した読み上げ文を tts_text に指定してください")
        authored, source_map = _project_source_ruby(original, source_format)
    elif source_format == "none":
        authored = RubyParseResult(original, original)
    else:
        authored = parse_plain_aozora(strip_aozora_layout(normalize_safe_ruby_formats(original)))

    # Parse `tts_text` (extracting v5 tags first so tag tokens never perturb SequenceMatcher or BERT)
    tag_insertions = ()
    raw_parts = row.get("tts_parts")
    part_boundaries_in_untagged: list[int] | None = None

    if not raw_tts or not raw_tts.strip():
        resolved = authored
    else:
        cleaned_tts = strip_aozora_layout(normalize_safe_ruby_formats(raw_tts))
        if raw_parts is not None:
            cleaned_parts = [strip_aozora_layout(normalize_safe_ruby_formats(p)) for p in raw_parts]
            _validate_and_parse_parts(cleaned_tts, cleaned_parts, strict=True)
            part_boundaries_in_untagged = []
            acc = 0
            for cp in cleaned_parts[:-1]:
                acc += len(parse_v5_tags(cp).stripped_text)
                part_boundaries_in_untagged.append(acc)
        try:
            tag_parsed = parse_v5_tags(cleaned_tts)
        except V5TagSyntaxError as exc:
            raise RubySyntaxError(str(exc)) from exc
        tag_insertions = tag_parsed.insertions
        untagged_tts = tag_parsed.stripped_text

        if source_format == "narou":
            from .text_conversion import convert_with_map

            _, _, tts_map = convert_with_map(untagged_tts, source_format)
            if any(
                piece["operation"] == "ruby" and "《" not in untagged_tts[slice(*piece["source_span"])]
                for piece in tts_map
            ):
                raise RubySyntaxError("なろう形式のルビを青空文庫形式（｜親文字《読み》）へ変換してください")

        if source_map is None and untagged_tts == original and not tag_insertions:
            resolved = authored
        elif source_format == "none" and not parse_aozora_ruby(untagged_tts, strict=False).spans:
            resolved = RubyParseResult(untagged_tts, untagged_tts)
        else:
            resolved = parse_plain_aozora(untagged_tts, working=True)

    plain = resolved.plain_text
    mandatory = {(s.plain_start, s.plain_end): s for s in resolved.spans}
    edits = (
        SequenceMatcher(None, authored.plain_text, plain, autojunk=False).get_opcodes()
        if authored.plain_text != plain
        else ()
    )

    def locate(start: int, end: int, surface: str, reading: str | None = None) -> tuple[int, int]:
        if authored.plain_text == plain:
            return start, end
        mapped = []
        for pos in (start, end):
            candidates = {c + pos - a for tag, a, b, c, d in edits if tag == "equal" and a <= pos <= b}
            candidates.update(c for tag, a, b, c, d in edits if tag == "replace" and pos == a)
            candidates.update(d for tag, a, b, c, d in edits if tag == "replace" and pos == b)
            mapped.append(candidates)
        if reading is not None and all(len(m) == 1 for m in mapped):
            left, right = (next(iter(m)) for m in mapped)
            if plain[left:right] == reading:
                return left, right
        for tag, a, b, c, d in edits:
            if tag == "equal" and a <= start < end <= b:
                context = authored.plain_text[a:b]
                if (
                    authored.plain_text.find(context) == authored.plain_text.rfind(context)
                    and plain.find(context) == plain.rfind(context)
                ):
                    return c + start - a, c + end - a
            if tag == "replace" and (a, b) == (start, end) and plain[c:d] == reading:
                return c, d
        hint = f" 作者指定の読みを展開する場合は「{reading}」を記してください。" if reading else ""
        raise RubySyntaxError(f"読み上げ文で対象「{surface}」を特定できません。要確認。{hint}")

    for span in authored.spans:
        loc = locate(span.plain_start, span.plain_end, span.surface, span.reading)
        existing = mandatory.get(loc)
        if existing is not None and existing.reading != span.reading:
            raise RubySyntaxError(
                f"原文ルビ「{span.surface}《{span.reading}》」と読み上げ文のルビ「{existing.reading}」が一致しません。要確認"
            )
        mandatory[loc] = replace(span, plain_start=loc[0], plain_end=loc[1])

    replacements: list[tuple[int, int, str]] = [
        (a, b, span.reading) for (a, b), span in mandatory.items()
    ]
    entries = row.get("added_ruby", [])
    decisions = []
    ignored = []

    for entry in entries:
        a, b, surface, reading, selection = (
            entry.get(key) for key in ("start", "end", "surface", "reading", "selection")
        )
        if source_map is not None:
            from .text_map import mapped_boundary

            if any(
                piece["operation"] == "ruby"
                and a < piece["source_span"][1]
                and piece["source_span"][0] < b
                for piece in source_map
            ):
                ignored.append(entry)
                continue

            def source_boundary(pos: int) -> int | None:
                boundary = mapped_boundary(source_map, pos)
                if boundary is not None:
                    return boundary
                for piece in source_map:
                    left, right = piece["source_span"]
                    if piece["operation"] == "emphasis" and left + 2 <= pos <= right - 2:
                        return piece["tts_span"][0] + pos - left - 2
                return None

            start, end = source_boundary(a), source_boundary(b)
            if start is None or end is None:
                raise RubySyntaxError(f"追加ルビの対象位置を確認してください: {surface}")
        else:
            if source_format == "none":
                start = a
            else:
                norm_orig_prefix = strip_aozora_layout(normalize_safe_ruby_formats(original[:a]))
                norm_orig_upto_b = strip_aozora_layout(normalize_safe_ruby_formats(original[:b]))
                left = len(norm_orig_prefix)
                right = len(norm_orig_upto_b)
                if any(left < span.source_end and span.source_start < right for span in authored.spans):
                    ignored.append(entry)
                    continue
                start = len(parse_aozora_ruby(norm_orig_prefix, strict=False).plain_text)
            end = start + len(surface)

        if authored.plain_text[start:end] != surface:
            raise RubySyntaxError(f"追加ルビの対象位置を確認してください: {surface}")
        if any(start < span.plain_end and span.plain_start < end for span in authored.spans):
            ignored.append(entry)
            continue

        loc = locate(start, end, surface, reading if selection == "kana" else None)
        start, end = loc
        if plain[start:end] != surface:
            continue
        if any(start < right and left < end for left, right in mandatory):
            ignored.append(entry)
            continue

        use_kana = selection == "kana"
        score = None
        if selection == "auto" and mode == "auto_select":
            span = RubySpan(surface, reading, start, end, True)
            score, use_kana = score_ruby_span(plain, span, scorer, threshold, single_threshold)
        if use_kana:
            replacements.append((start, end, reading))
        decisions.append(
            dict(
                surface=surface,
                reading=reading,
                plain_start=start,
                plain_end=end,
                score=score,
                selection=selection,
                selected="kana" if use_kana else "kanji",
            )
        )

    replacements.sort()
    if any(left[1] > right[0] for left, right in zip(replacements, replacements[1:])):
        raise RubySyntaxError("必須ルビの範囲が重なっています。要確認")

    if part_boundaries_in_untagged is not None:
        # Resolve each part independently while preserving its own v5 tags.
        cleaned_parts = [strip_aozora_layout(normalize_safe_ruby_formats(p)) for p in raw_parts]
        new_parts: list[str] = []
        p_cursor = 0
        for cp in cleaned_parts:
            ptag = parse_v5_tags(cp)
            pruby = parse_plain_aozora(ptag.stripped_text, working=True)
            plen = len(pruby.plain_text)
            p_end = p_cursor + plen
            local_reps = []
            for ra, rb, rval in replacements:
                if p_cursor <= ra < rb <= p_end:
                    local_reps.append((ra - p_cursor, rb - p_cursor, rval))
                elif ra < p_end and p_cursor < rb:
                    raise RubySyntaxError("ルビの途中に tts_parts の分割境界があります。要確認")
            new_parts.append(
                reconstruct_with_v5_tags(pruby.plain_text, pruby.spans, local_reps, ptag.insertions)
            )
            p_cursor = p_end
        row["tts_parts"] = new_parts
        row["tts_text"] = "".join(new_parts)
    else:
        row["tts_text"] = reconstruct_with_v5_tags(
            plain,
            resolved.spans if (raw_tts and raw_tts.strip()) else authored.spans,
            replacements,
            tag_insertions,
        )

    return dict(
        segment_id=row.get("id"),
        plain_text=plain,
        tts_text=row["tts_text"],
        decisions=decisions,
        ignored_due_to_mandatory_ruby=ignored,
    )


def prepare_remote_ruby_scenario(
    scenario: dict[str, Any],
    *,
    default_fmt: str = "aozora",
    strict: bool = True,
) -> dict[str, Any]:
    """Validate ruby & v5 tag syntax on host before sending `auto_select` to Colab GPU."""
    updated = copy.deepcopy(scenario)
    if requires_ruby_resolution(scenario, default_fmt=default_fmt):
        apply_ruby_to_scenario(scenario, mode="none", default_fmt=default_fmt)
        return updated

    segments = updated.get("segments")
    if not isinstance(segments, list):
        return updated

    for row in segments:
        if not isinstance(row, dict) or row.get("segment_type", "speech") == "separator":
            continue
        raw_tts = row.get("tts_text")
        source_field = raw_tts if isinstance(raw_tts, str) and raw_tts.strip() else row.get("text")
        if not isinstance(source_field, str) or not source_field.strip():
            continue
        normalized = normalize_safe_ruby_formats(source_field)
        try:
            tag_parsed = parse_v5_tags(normalized)
        except V5TagSyntaxError as exc:
            raise RubySyntaxError(f"{row.get('id', '?')}: {exc}") from exc
        parse_aozora_ruby(tag_parsed.stripped_text, strict=strict, allow_ascii_bar=True)
        if "tts_parts" in row:
            norm_parts, _ = _validate_and_parse_parts(normalized, row.get("tts_parts"), strict=strict)
            if norm_parts is not None:
                row["tts_parts"] = norm_parts
        row["tts_text"] = normalized
    return updated


def apply_ruby_to_scenario(
    scenario: dict[str, Any],
    *,
    mode: str = "none",
    threshold: float = DEFAULT_RUBY_THRESHOLD,
    single_token_threshold: float | None = DEFAULT_SINGLE_TOKEN_THRESHOLD,
    default_fmt: str = "aozora",
    strict: bool = True,
    scorer: Any = None,
    selected_segment_ids: set[str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Apply ruby conversion to `IrobutaSchemaV5.0` scenario `tts_text` (and `tts_parts`)."""
    include_implicit = mode == "none"
    managed = requires_ruby_resolution(
        scenario, default_fmt=default_fmt, include_implicit=include_implicit
    )
    if managed:
        updated = copy.deepcopy(scenario)
        reports = []
        for row in updated["segments"]:
            if (
                not isinstance(row, dict)
                or row.get("segment_type", "speech") == "separator"
                or not _requires_ruby_resolution(
                    row, default_fmt=default_fmt, include_implicit=include_implicit
                )
                or not isinstance(row.get("text"), str)
                or (row.get("tts_text") is not None and not isinstance(row["tts_text"], str))
            ):
                continue
            if selected_segment_ids is not None and row.get("id") not in selected_segment_ids:
                continue
            try:
                if mode == "auto_select" and scorer is None and has_automatic_ruby({"segments": [row]}):
                    scorer = create_local_irodori_scorer()
                reports.append(
                    _managed_ruby(
                        row,
                        mode,
                        threshold,
                        single_token_threshold,
                        scorer,
                        default_fmt=default_fmt,
                    )
                )
            except RubySyntaxError as exc:
                raise RubySyntaxError(f"{row.get('id', '?')}: {exc}") from exc
        return updated, reports

    if mode == "none":
        return scenario, []

    if mode == "auto_select" and scorer is None:
        scorer = create_local_irodori_scorer()

    updated = copy.deepcopy(scenario)
    report: list[dict[str, Any]] = []
    segments = updated.get("segments")
    if not isinstance(segments, list):
        return updated, report

    for row in segments:
        if not isinstance(row, dict) or row.get("segment_type", "speech") == "separator":
            continue
        sid = row.get("id")
        raw_tts = row.get("tts_text")
        source_field = raw_tts if isinstance(raw_tts, str) and raw_tts.strip() else row.get("text")
        if not isinstance(source_field, str) or not source_field.strip():
            continue

        normalized_source = normalize_safe_ruby_formats(source_field)
        part_pairs = None
        if "tts_parts" in row:
            _, part_pairs = _validate_and_parse_parts(
                normalized_source, row.get("tts_parts"), strict=strict
            )

        try:
            tag_parsed = parse_v5_tags(normalized_source)
        except V5TagSyntaxError as exc:
            raise RubySyntaxError(f"{sid or '?'}: {exc}") from exc

        if selected_segment_ids is not None and sid not in selected_segment_ids:
            parse_aozora_ruby(tag_parsed.stripped_text, strict=strict, allow_ascii_bar=True)
            continue

        result = convert_ruby_text(
            normalized_source,
            mode=mode,
            threshold=threshold,
            single_token_threshold=single_token_threshold,
            scorer=scorer,
            strict=strict,
            allow_ascii_bar=True,
        )
        row["tts_text"] = result.tts_text
        if part_pairs is not None:
            flags = [d.selected == "kana" for d in result.decisions]
            converted_parts: list[str] = []
            offset = 0
            for ptag, pruby in part_pairs:
                k = len(pruby.spans)
                local_flags = flags[offset : offset + k]
                local_reps = [
                    (sp.plain_start, sp.plain_end, sp.reading)
                    for sp, flg in zip(pruby.spans, local_flags)
                    if flg
                ]
                converted_parts.append(
                    reconstruct_with_v5_tags(
                        pruby.plain_text, pruby.spans, local_reps, ptag.insertions
                    )
                )
                offset += k
            row["tts_parts"] = converted_parts

        if result.decisions:
            report.append(
                {
                    "segment_id": sid,
                    "plain_text": result.plain_text,
                    "tts_text": result.tts_text,
                    "decisions": [
                        {
                            "surface": d.span.surface,
                            "reading": d.span.reading,
                            "plain_start": d.span.plain_start,
                            "plain_end": d.span.plain_end,
                            "score": round(d.score, 6),
                            "selected": d.selected,
                        }
                        for d in result.decisions
                    ],
                }
            )
    return updated, report
