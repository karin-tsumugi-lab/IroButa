"""CPU-only validator and request planner for `IrobutaSchemaV5.0`.

Single faithful pipeline:
- Rejects legacy `Koebuta schema_version: 1`, `emotion` emoji IDs, and `acting_description`
- Separates `voice_caption` (VoiceDesign only) and `style_caption` (both Design and Clone)
- Validates v5 inline `[...]` / scoped `<...>` tags and non-collision with rubies
- Supports opt-in `continuation` (Preceding Audio) with chained cache fingerprints and zero double-pause
"""
from __future__ import annotations

import copy
import math
from pathlib import Path
import re
from typing import Any

from .core import (
    CONTRACT,
    DEFAULT_MODEL,
    SCHEMA_VERSION,
    SPEAKER_ATTRS,
    TTS_MODELS,
    digest,
    file_hash,
    identifier,
    load_json_strict,
)
from .ruby_bridge import check_added_ruby_schema, check_notes
from .ruby_core import (
    _KANJI_CHAR_RE,
    _PIXIV_RUBY_RE,
    RubySyntaxError,
    normalize_safe_ruby_formats,
    parse_aozora_ruby,
)
from .text_conversion import FORMATS, reading
from .v5_tags import (
    V5TagSyntaxError,
    parse_v5_tags,
    spoken_char_count,
    validate_tts_parts_tags,
)

SETTINGS_KEYS = {
    "title",
    "reading",
    "voiceMode",
    "baseVoiceCaption",
    "style",
    "continuationMode",
    "seed",
    "steps",
    "pause",
    "ttsModel",
    "durationScale",
    "cfgGuidanceMode",
    "cfgScaleText",
    "cfgScaleSpeaker",
    "cfgScaleVoice",
    "cfgScaleStyle",
    "cfgScaleTag",
    "textOptions",
    "speakerVoices",
    "voices",
}

DEFAULTS: dict[str, Any] = dict(
    title="新しい朗読",
    reading="cast",
    voiceMode="design",
    baseVoiceCaption="自然で聞き取りやすい日本語の朗読。",
    style=True,
    continuationMode="off",
    seed=314,
    steps=40,
    pause=0.28,
    ttsModel=DEFAULT_MODEL,
    durationScale=1.0,
    cfgGuidanceMode="independent",
    cfgScaleText=3.0,
    cfgScaleSpeaker=5.0,
    cfgScaleVoice=3.0,
    cfgScaleStyle=5.0,
    cfgScaleTag=5.0,
)

SCENARIO_TOP_KEYS = {"schema", "title", "source", "speakers", "segments", "notes"}
SPEAKER_ALLOWED_KEYS = {"name", "kind", "bio", "voice_caption", "default_style", *SPEAKER_ATTRS}
LEGACY_SPEAKER_KEYS = {
    "acting_description": "v5では default_style を使用してください",
    "habitual_style": "v5では default_style に自然文で記述してください",
}
SEGMENT_COMMON_KEYS = {"id", "segment_type", "pause_after_ms", "notes", "speaker_id", "text"}
SEGMENT_SPEECH_KEYS = {
    *SEGMENT_COMMON_KEYS,
    "tts_text",
    "tts_parts",
    "style",
    "added_ruby",
    "text_format",
    "continuation",
}
LEGACY_SEGMENT_KEYS = {
    "emotion": "v5では絵文字感情ID emotion は廃止されました。style および tts_text 内の英語タグを使用してください",
    "emotion_locked": "v5では emotion_locked は廃止されました",
    "acting_description": "v5では発話の演技指定に style を使用してください",
    "koebuta_added_ruby": "v5では added_ruby を使用してください",
    "koebuta_tts_parts": "v5では tts_parts を使用してください",
    "blank_lines_after": "v5では blank_lines_after は廃止されました。明示的な pause_after_ms または separator を使用してください",
}


class PlanError(ValueError):
    def __init__(self, diagnostics: list[dict[str, Any]]) -> None:
        self.diagnostics = diagnostics
        super().__init__(
            "\n".join(
                f"{d['code']} {d.get('segment_id') or '全体'}"
                f"{('#' + str(d['part_index'])) if d.get('part_index') else ''}"
                f" / {d['field']}: {d['message']}"
                for d in diagnostics
                if d["level"] == "error"
            )
        )


def load_json(path: str | Path):
    return load_json_strict(path)


def project_document(raw: Any) -> dict[str, Any]:
    """Validate the transport envelope for `irobuta-v5`."""
    if (
        not isinstance(raw, dict)
        or raw.get("contract") != CONTRACT
        or not isinstance(raw.get("scenario"), dict)
        or not isinstance(raw.get("settings"), dict)
    ):
        raise ValueError(f"未対応または不正な実行契約です（{CONTRACT} が必要です）")
    return copy.deepcopy(raw)


def plan_signature(plan: dict[str, Any]) -> str:
    """Host/Colab path-independent cryptographic digest of a resolved generation plan."""
    return digest(
        {
            "contract": CONTRACT,
            "requests": [
                {k: v for k, v in row.items() if k != "request"}
                | {"request": {k: v for k, v in row["request"].items() if k != "ref_wav"}}
                for row in plan["requests"]
            ],
            "execution": plan["execution"],
            "scenario_sha256": plan["scenario_sha256"],
            "settings": plan["settings"],
        }
    )


def _authored_ruby_ranges(text: str, fmt: str) -> list[tuple[int, int]]:
    """Return `[start, end)` character spans of authored ruby syntax in `text`."""
    if fmt == "none":
        return []
    ranges = [
        (sp.source_start, sp.source_end)
        for sp in parse_aozora_ruby(
            text, strict=False, allow_ascii_bar=(fmt != "aozora")
        ).spans
    ]
    if fmt == "pixiv":
        ranges.extend(m.span() for m in _PIXIV_RUBY_RE.finditer(text))
    return ranges


def _has_unmasked_kanji_surface(
    text: str,
    surface: str,
    masked_ranges: list[tuple[int, int]],
) -> bool:
    """Return True if `surface` appears unmasked without adjacent kanji compounds."""
    for match in re.finditer(re.escape(surface), text):
        a, b = match.span()
        if any(a < mend and mstart < b for mstart, mend in masked_ranges):
            continue
        if (a > 0 and _KANJI_CHAR_RE.match(text[a - 1])) or (
            b < len(text) and _KANJI_CHAR_RE.match(text[b])
        ):
            continue
        return True
    return False


def _check_unpropagated_authored_rubies(
    speech_rows: list[dict[str, Any]],
    default_fmt: str,
    add: Any,
) -> None:
    """Warn when an authored-ruby word reappears elsewhere without ruby or kana expansion."""
    authored_rubies: dict[str, list[str]] = {}
    row_authored_ranges: list[list[tuple[int, int]]] = []

    for row in speech_rows:
        raw_text = row.get("text", "")
        fmt = row.get("text_format", default_fmt)
        ranges = _authored_ruby_ranges(raw_text, fmt)
        row_authored_ranges.append(ranges)
        if fmt == "none":
            continue
        parsed = parse_aozora_ruby(
            normalize_safe_ruby_formats(raw_text),
            strict=False,
            allow_ascii_bar=(fmt != "aozora"),
        )
        for sp in parsed.spans:
            if not _KANJI_CHAR_RE.search(sp.surface):
                continue
            readings = authored_rubies.setdefault(sp.surface, [])
            if sp.reading not in readings:
                readings.append(sp.reading)

    if not authored_rubies:
        return

    surfaces_desc = sorted(authored_rubies.keys(), key=len, reverse=True)
    for row, authored_ranges in zip(speech_rows, row_authored_ranges):
        raw_text = row.get("text", "")
        fmt = row.get("text_format", default_fmt)
        added_ranges = [
            (entry["start"], entry["end"])
            for entry in row.get("added_ruby", [])
            if isinstance(entry, dict)
            and type(entry.get("start")) is int
            and type(entry.get("end")) is int
        ]
        masked_ranges = authored_ranges + added_ranges

        tts_text = row.get("tts_text")
        tts_stripped: str | None = None
        tts_masked: list[tuple[int, int]] = []
        if isinstance(tts_text, str) and tts_text.strip():
            try:
                tts_stripped = parse_v5_tags(tts_text).stripped_text
                tts_masked = _authored_ruby_ranges(tts_stripped, fmt if fmt != "none" else "aozora")
            except V5TagSyntaxError:
                tts_stripped = None

        sid = row.get("id")
        for surface in surfaces_desc:
            if not _has_unmasked_kanji_surface(raw_text, surface, masked_ranges):
                continue
            if tts_stripped is not None and not _has_unmasked_kanji_surface(
                tts_stripped, surface, tts_masked
            ):
                continue
            readings_str = " / ".join(authored_rubies[surface])
            add(
                "warning",
                "W_RUBY_UNPROPAGATED",
                "added_ruby",
                f"作者ルビ付き表記「{surface}」（読み例: {readings_str}）がこの発話では無ルビで出現しています。同じ読みなら added_ruby（selection='kana'）で補ってください",
                sid,
            )


def build_plan(
    scenario: Any,
    settings: Any,
    *,
    base: str | Path = ".",
    voices: dict[str, str] | None = None,
    selected: str | None = None,
    ruby_deferred: bool = False,
) -> dict[str, Any]:
    diagnostics: list[dict[str, Any]] = []

    def add(
        level: str,
        code: str,
        field: str,
        message: Any,
        sid: str | None = None,
        part: int | None = None,
    ) -> None:
        item: dict[str, Any] = dict(
            level=level,
            code=code,
            segment_id=sid,
            field=field,
            message=str(message),
        )
        if part is not None:
            item["part_index"] = part
        diagnostics.append(item)

    def error(
        field: str,
        message: Any,
        sid: str | None = None,
        code: str = "E_STRUCTURE",
        part: int | None = None,
    ) -> None:
        add("error", code, field, message, sid, part)

    def stop() -> None:
        if any(d["level"] == "error" for d in diagnostics):
            raise PlanError(diagnostics)

    def valid_id(value: Any, label: str, sid: str | None = None) -> bool:
        try:
            identifier(value, label, 40 if label == "voice profile" else 64)
            return True
        except ValueError as exc:
            error(label, exc, sid)
            return False

    # 1. Validate `settings`
    if not isinstance(settings, dict):
        error("settings", "生成設定はオブジェクトが必要です", code="E_SETTINGS")
        stop()
    if "baseCaption" in settings or "acting" in settings or "emotion" in settings or "narratorEmotion" in settings:
        error(
            "settings",
            "旧 Koebuta v3 の設定キー（baseCaption / acting / emotion / narratorEmotion）は廃止されました。"
            "baseVoiceCaption / style を使用してください",
            code="E_LEGACY_FIELD",
        )
    for key in settings.keys() - SETTINGS_KEYS - {"baseCaption", "acting", "emotion", "narratorEmotion"}:
        error(key, "未対応の生成設定です", code="E_SETTINGS")

    cfg = {**DEFAULTS, **settings}
    if type(cfg["style"]) is not bool:
        error("style", "真偽値が必要です", code="E_SETTINGS")
    for key, allowed in [
        ("reading", ("shared", "cast")),
        ("voiceMode", ("design", "clone")),
        ("continuationMode", ("marked", "same_speaker", "off")),
        ("cfgGuidanceMode", ("independent", "alternating")),
        ("ttsModel", TTS_MODELS),
    ]:
        if cfg[key] not in allowed:
            error(key, f"対応する値を指定してください: {allowed}", code="E_SETTINGS")

    if type(cfg["seed"]) is not int or not 0 <= cfg["seed"] <= 2147483647:
        error("seed", "0〜2147483647の整数が必要です", code="E_SETTINGS")
    if type(cfg["steps"]) is not int or not 1 <= cfg["steps"] <= 120:
        error("steps", "1〜120の整数を指定してください（RF標準: 40）", code="E_SETTINGS")
    if (
        type(cfg["pause"]) not in (int, float)
        or not math.isfinite(cfg["pause"])
        or not 0 <= cfg["pause"] <= 10
    ):
        error("pause", "0〜10の有限な秒数が必要です", code="E_SETTINGS")
    if (
        type(cfg["durationScale"]) not in (int, float)
        or not math.isfinite(cfg["durationScale"])
        or not 0.5 <= cfg["durationScale"] <= 2.0
    ):
        error("durationScale", "0.5〜2.0の有限な倍率が必要です", code="E_SETTINGS")

    for scale_key in ("cfgScaleText", "cfgScaleSpeaker", "cfgScaleVoice", "cfgScaleStyle", "cfgScaleTag"):
        val = cfg[scale_key]
        if type(val) not in (int, float) or not math.isfinite(val) or not 0.0 <= val <= 20.0:
            error(scale_key, "0.0〜20.0の有限な数値が必要です", code="E_SETTINGS")

    for key in ("title", "baseVoiceCaption"):
        if not isinstance(cfg[key], str):
            error(key, "文字列が必要です", code="E_SETTINGS")

    options = cfg.get("textOptions", {})
    if not isinstance(options, dict):
        error("textOptions", "オブジェクトが必要です", code="E_SETTINGS")
        options = {}
    for key in options.keys() - {"format"}:
        error("textOptions." + key, "未対応の指定です（format のみ指定可能です）", code="E_SETTINGS")
    default_fmt = options.get("format", "aozora")
    if default_fmt not in FORMATS:
        error("textOptions.format", f"未対応のルビ形式です: {default_fmt}", code="E_SETTINGS")

    assignments = cfg.get("speakerVoices", {})
    declared = cfg.get("voices", {})
    if not isinstance(assignments, dict) or not isinstance(declared, dict):
        error("voices", "声の割り当てはオブジェクトが必要です", code="E_SETTINGS")
        stop()
    if assignments and cfg["reading"] != "cast":
        error("speakerVoices", "人物別の声割り当てには reading='cast' が必要です", code="E_SETTINGS")
    for profile, path in declared.items():
        if profile == "design":
            error("voices.design", "'design' は予約名のため参照音声プロファイル名には使えません", code="E_SETTINGS")
            continue
        valid_id(profile, "voice profile")
        if not isinstance(path, str) or not path.strip():
            error("voices." + profile, "空でないファイルパスが必要です", code="E_REFERENCE")

    # 2. Validate `scenario` top-level & `IrobutaSchemaV5.0`
    if not isinstance(scenario, dict):
        error("scenario", "シナリオJSONはオブジェクトが必要です", code="E_SCHEMA")
        stop()
    if "schema_version" in scenario or "version" in scenario:
        error(
            "schema",
            f'旧スキーマは非対応です。"schema": "{SCHEMA_VERSION}" を指定してください',
            code="E_SCHEMA",
        )
        stop()
    if scenario.get("schema") != SCHEMA_VERSION:
        error("schema", f'"schema": "{SCHEMA_VERSION}" が必要です', code="E_SCHEMA")
        stop()
    for unknown_top in scenario.keys() - SCENARIO_TOP_KEYS:
        error(unknown_top, "シナリオ最上位に未対応のキーがあります")
    if "title" in scenario and not isinstance(scenario["title"], str):
        error("title", "文字列が必要です")
    if "notes" in scenario:
        try:
            check_notes(scenario)
        except ValueError as exc:
            error("notes", str(exc))

    # 3. Validate `speakers`
    speakers = scenario.get("speakers")
    segments = scenario.get("segments")
    if not isinstance(speakers, dict) or not speakers:
        error("speakers", "空でない話者一覧が必要です")
        stop()

    for spk_id, speaker in speakers.items():
        valid_id(spk_id, "speaker_id", spk_id)
        if not isinstance(speaker, dict):
            error("speaker", "オブジェクトが必要です", spk_id)
            continue
        for leg_key, hint in LEGACY_SPEAKER_KEYS.items():
            if leg_key in speaker:
                error(leg_key, hint, spk_id, "E_LEGACY_FIELD")
        for extra_key in speaker.keys() - SPEAKER_ALLOWED_KEYS - set(LEGACY_SPEAKER_KEYS):
            error(extra_key, "話者定義に未対応のキーがあります", spk_id)
        if not isinstance(speaker.get("name"), str) or not speaker["name"].strip():
            error("name", "空でない話者名が必要です", spk_id)
        if speaker.get("kind") not in ("narrator", "character"):
            error("kind", "narrator または character が必要です", spk_id)
        for key in ("bio", "voice_caption", "default_style"):
            if key in speaker and not isinstance(speaker[key], str):
                error(key, "文字列が必要です", spk_id)
        for attr_key, allowed_vals in SPEAKER_ATTRS.items():
            if attr_key in speaker and speaker[attr_key] not in allowed_vals:
                error(attr_key, f"不正な話者属性です（許容値: {allowed_vals}）", spk_id)

    for spk_id, profile in assignments.items():
        if spk_id not in speakers:
            error("speakerVoices", "未登録の話者IDです", spk_id, "E_REFERENCE")
        if profile != "design":
            valid_id(profile, "voice profile", spk_id)

    # 4. Validate `segments`
    if not isinstance(segments, list) or not segments:
        error("segments", "空でない配列が必要です")
        stop()

    seen_ids: set[str] = set()
    speech_rows: list[dict[str, Any]] = []
    units: list[dict[str, Any]] = []

    for row in segments:
        if not isinstance(row, dict):
            error("segment", "オブジェクトが必要です")
            continue
        sid = row.get("id")
        valid_id(sid, "segment.id")
        if isinstance(sid, str):
            if sid in seen_ids:
                error("id", "発話IDが重複しています", sid)
            seen_ids.add(sid)

        for leg_key, hint in LEGACY_SEGMENT_KEYS.items():
            if leg_key in row:
                error(leg_key, hint, sid, "E_LEGACY_FIELD")

        try:
            check_notes(row)
        except ValueError as exc:
            error("notes", str(exc), sid)

        typ = row.get("segment_type", "speech")
        if typ not in ("speech", "separator"):
            error("segment_type", "speech または separator を指定してください", sid)
            continue

        allowed_seg_keys = SEGMENT_COMMON_KEYS if typ == "separator" else SEGMENT_SPEECH_KEYS
        for extra_key in row.keys() - allowed_seg_keys - set(LEGACY_SEGMENT_KEYS):
            error(extra_key, f"{typ} セグメントに未対応のキーがあります", sid)

        if "pause_after_ms" in row and (
            type(row["pause_after_ms"]) is not int or not 0 <= row["pause_after_ms"] <= 10000
        ):
            error("pause_after_ms", "0〜10000の整数が必要です", sid)

        if typ == "separator":
            if "speaker_id" in row and (
                not isinstance(row["speaker_id"], str) or row["speaker_id"] not in speakers
            ):
                error("speaker_id", "未登録の話者です", sid, "E_REFERENCE")
            if "text" in row and not isinstance(row["text"], str):
                error("text", "区切りの本文は文字列が必要です", sid)
            continue

        # `speech` segment validation
        if not isinstance(row.get("speaker_id"), str) or row["speaker_id"] not in speakers:
            error("speaker_id", "未登録の話者です", sid, "E_REFERENCE")
        if not isinstance(row.get("text"), str) or not row["text"].strip():
            error("text", "空でない本文が必要です", sid)
            continue
        if "style" in row and not isinstance(row["style"], str):
            error("style", "文字列が必要です", sid)
        if "continuation" in row and type(row["continuation"]) is not bool:
            error("continuation", "真偽値（true / false）が必要です", sid)

        try:
            check_added_ruby_schema(row)
        except RubySyntaxError as exc:
            error("added_ruby", str(exc), sid, "E_RUBY_SYNTAX")

        fmt = row.get("text_format", default_fmt)
        if fmt not in FORMATS:
            error("text_format", f"未対応のルビ形式です: {fmt}", sid)
            continue

        spoken = row.get("tts_text")
        if spoken is not None and not isinstance(spoken, str):
            error("tts_text", "文字列が必要です", sid)
            continue
        if isinstance(spoken, str) and not spoken.strip():
            add("warning", "W_READING_IGNORED", "tts_text", "空の読み上げ文は未指定として扱います", sid)
            spoken = None

        if spoken is None:
            if ruby_deferred:
                spoken = normalize_safe_ruby_formats(row["text"])
            else:
                spoken, issues = reading(row["text"], fmt)
                for issue in issues:
                    error("text", issue, sid, "E_RUBY_SYNTAX")

        # Validate `tts_parts` or single `spoken` with v5 tag parser
        parts = row.get("tts_parts")
        if "tts_parts" in row:
            if not isinstance(row.get("tts_text"), str) or not row["tts_text"].strip():
                error("tts_parts", "tts_parts を使用する場合は非空の tts_text も指定してください", sid, "E_PARTS")
                continue
            try:
                validate_tts_parts_tags(spoken, parts)
            except V5TagSyntaxError as exc:
                error("tts_parts", str(exc), sid, exc.code)
                continue
        else:
            try:
                parse_v5_tags(spoken)
            except V5TagSyntaxError as exc:
                error("tts_text", str(exc), sid, exc.code)
                continue
            parts = [spoken]

        # When ruby resolution is NOT deferred, ensure no raw ruby markup remains in final TTS input.
        if not ruby_deferred:
            for idx, part in enumerate(parts, 1):
                untagged = parse_v5_tags(part).stripped_text
                if "[[rb:" in untagged or (
                    fmt != "none"
                    and "《" in untagged
                    and parse_aozora_ruby(untagged, strict=False, allow_ascii_bar=True).spans
                ):
                    error(
                        "tts_text",
                        "未展開のルビ記法が残っています。ルビ解決を通すか読み仮名へ展開してください",
                        sid,
                        "E_UNRESOLVED_RUBY",
                        idx if len(parts) > 1 else None,
                    )

        speech_rows.append(row)
        for index, part in enumerate(parts, 1):
            units.append(
                dict(
                    id=sid if len(parts) == 1 else f"{sid}#{index}",
                    segment_id=sid,
                    part_index=index,
                    part_count=len(parts),
                    speaker_id=row["speaker_id"],
                    spoken=part,
                    row=row,
                )
            )

    if not speech_rows:
        error("segments", "読み上げる発話がありません")

    # 5. Ordered `source` verification
    source = scenario.get("source")
    if "source" in scenario and source is not None and not isinstance(source, str):
        error("source", "元原稿は文字列が必要です")
    elif source is None:
        add("info", "I_SOURCE_UNCHECKED", "source", "元原稿がないため原文照合は未実施です")
    else:
        cursor = 0
        for row in segments:
            body = row.get("text") if isinstance(row, dict) else None
            if isinstance(body, str) and body:
                found = source.find(body, cursor)
                if found < 0:
                    add(
                        "warning",
                        "W_SOURCE_MISMATCH",
                        "source",
                        "順序付き部分照合の不一致。許可済み改変か本文差分かを確認してください",
                        row.get("id"),
                    )
                    break
                cursor = found + len(body)

    _check_unpropagated_authored_rubies(speech_rows, default_fmt, add)

    stop()

    # 6. Resolve authored boundary pauses & explicitness flags
    gap_after: dict[str, int] = {}
    gap_explicit: dict[str, bool] = {}
    leading = 0
    pending_seps: list[dict[str, Any]] = []
    previous_speech: dict[str, Any] | None = None

    def resolve_boundary(
        left: dict[str, Any] | None,
        separators: list[dict[str, Any]],
        edge: bool = False,
    ) -> tuple[int, bool]:
        sep_vals = [r["pause_after_ms"] for r in separators if "pause_after_ms" in r]
        has_left_pause = left is not None and "pause_after_ms" in left
        explicit = bool(has_left_pause or sep_vals)
        if has_left_pause:
            value = left["pause_after_ms"]
        elif sep_vals:
            value = max(sep_vals)
        else:
            value = 0 if edge else round(cfg["pause"] * 1000)
        competing = sep_vals + ([left["pause_after_ms"]] if has_left_pause else [])
        if any(v != value for v in competing):
            add(
                "warning",
                "W_PAUSE_CONFLICT",
                "pause_after_ms",
                f"境界には {value}ms を適用します（合算なし）",
                left["id"] if left else None,
            )
        return value, explicit

    for row in segments:
        if row.get("segment_type", "speech") == "separator":
            pending_seps.append(row)
        else:
            if previous_speech is None:
                leading, _ = resolve_boundary(None, pending_seps, True)
            else:
                val, exp = resolve_boundary(previous_speech, pending_seps, False)
                gap_after[previous_speech["id"]] = val
                gap_explicit[previous_speech["id"]] = exp
            previous_speech, pending_seps = row, []
    last_val, last_exp = resolve_boundary(previous_speech, pending_seps, True)
    gap_after[previous_speech["id"]] = last_val
    gap_explicit[previous_speech["id"]] = last_exp

    # 7. Resolve `continuation` links across all units before selection filtering
    cont_mode = cfg["continuationMode"]
    for idx, unit in enumerate(units):
        row = unit["row"]
        sid = unit["segment_id"]
        prev_unit = units[idx - 1] if idx > 0 else None
        cont_flag = row.get("continuation")
        cont_from: str | None = None

        if cont_mode == "off":
            if cont_flag is True and unit["part_index"] == 1:
                add(
                    "info",
                    "I_CONTINUATION_DISABLED",
                    "continuation",
                    "continuationMode='off' のため先行音声継続を行わず独立生成します",
                    sid,
                )
            cont_from = None
        elif cont_mode == "marked":
            if cont_flag is True:
                if prev_unit is None:
                    error(
                        "continuation",
                        "先頭の発話には先行音声がないため continuation=true を指定できません",
                        sid,
                        "E_CONTINUATION",
                    )
                elif prev_unit["speaker_id"] != unit["speaker_id"]:
                    error(
                        "continuation",
                        f"直前の発話（話者 {prev_unit['speaker_id']}）と異なる話者（{unit['speaker_id']}）へは continuation=true を指定できません",
                        sid,
                        "E_CONTINUATION",
                    )
                else:
                    cont_from = prev_unit["id"]
        elif cont_mode == "same_speaker":
            if cont_flag is not False and prev_unit is not None and prev_unit["speaker_id"] == unit["speaker_id"]:
                cont_from = prev_unit["id"]

        unit["continuation_from"] = cont_from

    stop()

    # 8. Validate `--ids` selection filter & continuation closure before resolving voice files
    chosen_ids: set[str] | None = None
    if selected is not None:
        chosen_ids = set()
        if not isinstance(selected, str) or not selected.strip():
            error("ids", "空の対象指定です", code="E_SELECTION")
        else:
            for selector in (s.strip() for s in selected.split(",")):
                matches = [u["id"] for u in units if u["segment_id"] == selector or u["id"] == selector]
                if not matches:
                    error("ids", f"存在しない発話・片、または区切りIDです: {selector}", code="E_SELECTION")
                chosen_ids.update(matches)
        stop()
        for u in units:
            if u["id"] not in chosen_ids:
                continue
            c_from = u.get("continuation_from")
            if c_from is not None and c_from not in chosen_ids:
                error(
                    "ids",
                    f"発話 '{u['id']}' は先行発話 '{c_from}' からの継続生成に依存しています。"
                    f"--ids に '{c_from}' を含めるか、設定の continuationMode を 'off' にしてください",
                    u["segment_id"],
                    "E_CONTINUATION_DEPENDENCY",
                )
        stop()

    # 9. Build requests & chained fingerprints for selected units (all units when `selected is None`)
    overrides = voices or {}
    all_used_voices: dict[str, str] = {}
    requests: list[dict[str, Any]] = []
    fp_by_id: dict[str, str] = {}

    for idx, unit in enumerate(units):
        if chosen_ids is not None and unit["id"] not in chosen_ids:
            continue
        row = unit["row"]
        sid = unit["segment_id"]
        spk_id = unit["speaker_id"]
        person = speakers[spk_id]

        if cfg["reading"] == "shared":
            is_clone = cfg["voiceMode"] == "clone"
            profile = "voice_a" if is_clone else "design"
        else:
            assigned = assignments.get(spk_id)
            if assigned == "design":
                is_clone = False
                profile = "design"
            elif assigned is not None:
                is_clone = True
                profile = assigned
            else:
                is_clone = cfg["voiceMode"] == "clone"
                profile = "voice_a" if is_clone else "design"

        reference = None
        if is_clone:
            value = overrides.get(profile, declared.get(profile))
            try:
                if not value:
                    raise ValueError(f"プロファイル '{profile}' の参照音声が未指定です")
                p = Path(value).expanduser()
                p = p if p.is_absolute() else Path(base) / p
                p = p.resolve(strict=True)
                if not p.is_file():
                    raise ValueError("参照音声は通常ファイルが必要です")
                reference = dict(profile=profile, sha256=file_hash(p))
                all_used_voices[profile] = str(p)
            except (ValueError, OSError) as exc:
                error("voices." + profile, exc, sid, "E_REFERENCE")
                continue
            voice_caption = None
        else:
            raw_vc = (
                cfg["baseVoiceCaption"]
                if cfg["reading"] == "shared"
                else person.get("voice_caption", "")
            )
            voice_caption = raw_vc.strip()
            if not voice_caption:
                error(
                    "voice_caption",
                    "VoiceDesign の声質説明（voice_caption / baseVoiceCaption）が空です",
                    sid,
                    "E_VOICE_CAPTION",
                )

        style_items = [
            person.get("default_style", "").strip(),
            row.get("style", "").strip(),
        ]
        if cfg["style"]:
            style_caption = "\n".join(s for s in style_items if s) or None
        else:
            style_caption = None
            if any(style_items):
                add(
                    "warning",
                    "W_DIRECTIVE_DISABLED",
                    "style",
                    "style=false のため演技・スタイル指定は無効化されています",
                    sid,
                    unit["part_index"],
                )

        spoken_count = spoken_char_count(unit["spoken"], ruby_deferred=ruby_deferred)
        if spoken_count == 0:
            add(
                "warning",
                "W_TAG_ONLY",
                "tts_text",
                "読み上げ文字が0文字（非言語タグのみ）の発話です",
                sid,
                unit["part_index"],
            )
        elif spoken_count < 6:
            add(
                "warning",
                "W_LENGTH",
                "tts_text",
                f"極短文警告: {spoken_count}文字（推奨6〜120文字）。前後無音のばらつきに注意してください",
                sid,
                unit["part_index"],
            )
        elif spoken_count > 120:
            add(
                "info",
                "W_LENGTH",
                "tts_text",
                f"長文通知: {spoken_count}文字（推奨6〜120文字、単一生成上限60秒）",
                sid,
                unit["part_index"],
            )

        req_payload: dict[str, Any] = dict(
            text=unit["spoken"],
            voice_caption=voice_caption,
            style_caption=style_caption,
            seed=cfg["seed"],
            num_steps=cfg["steps"],
            duration_scale=float(cfg["durationScale"]),
            cfg_guidance_mode=cfg["cfgGuidanceMode"],
            cfg_scale_text=float(cfg["cfgScaleText"]),
            cfg_scale_speaker=float(cfg["cfgScaleSpeaker"]),
            cfg_scale_voice=float(cfg["cfgScaleVoice"]),
            cfg_scale_style=float(cfg["cfgScaleStyle"]),
            cfg_scale_tag=float(cfg["cfgScaleTag"]),
        )
        if is_clone:
            req_payload["ref_wav"] = all_used_voices[profile]

        cont_from = unit["continuation_from"]
        preceding_fp = fp_by_id.get(cont_from) if cont_from else None

        # Boundary pause after this unit:
        # If the NEXT unit continues directly from this unit and no explicit pause_after_ms was authored,
        # suppress the default boundary pause (0ms) because Preceding Audio already generates natural lead pause.
        next_unit = units[idx + 1] if idx + 1 < len(units) else None
        next_continues_here = next_unit is not None and next_unit["continuation_from"] == unit["id"]
        if unit["part_index"] < unit["part_count"]:
            pause_ms = 0
        elif next_continues_here and not gap_explicit.get(sid, False):
            pause_ms = 0
        else:
            pause_ms = gap_after[sid]
            if next_continues_here and pause_ms > 0:
                add(
                    "info",
                    "I_CONTINUATION_PAUSE",
                    "pause_after_ms",
                    f"継続生成の自然な間に加え、明示指定された {pause_ms}ms の無音を挿入します",
                    sid,
                )

        identity = {k: v for k, v in req_payload.items() if k != "ref_wav"}
        fp = digest(
            dict(
                contract=CONTRACT,
                request=identity,
                reference=reference,
                segment_id=sid,
                parts=row.get("tts_parts"),
                continuation_from=cont_from,
                preceding_fingerprint=preceding_fp,
            )
        )
        fp_by_id[unit["id"]] = fp

        requests.append(
            dict(
                id=unit["id"],
                unit_id=unit["id"],
                segment_id=sid,
                part_index=unit["part_index"],
                part_count=unit["part_count"],
                role=spk_id,
                continuation_from=cont_from,
                request=req_payload,
                reference=reference,
                fingerprint=fp,
                pause_after_ms=pause_ms,
            )
        )

    stop()

    used_voices: dict[str, str] = {}
    for r in requests:
        ref = r.get("reference")
        if ref is not None:
            prof = ref["profile"]
            used_voices[prof] = all_used_voices[prof]

    selected_ids = {r["id"] for r in requests}
    complete_parents = [
        r["id"]
        for r in speech_rows
        if all(u["id"] in selected_ids for u in units if u["segment_id"] == r["id"])
    ]
    execution = dict(
        contract=CONTRACT,
        scope="full" if selected is None else "selection",
        selection=selected,
        total_unit_count=len(units),
        selected_unit_count=len(requests),
        selected_unit_ids=[r["id"] for r in requests],
        complete_segment_ids=complete_parents,
        leading_pause_ms=leading if requests[0]["id"] == units[0]["id"] else 0,
        trailing_pause_ms=gap_after[speech_rows[-1]["id"]]
        if requests[-1]["id"] == units[-1]["id"]
        else 0,
    )
    effective_settings = {k: cfg[k] for k in DEFAULTS}
    effective_settings["textOptions"] = {"format": default_fmt}

    return dict(
        contract=CONTRACT,
        requests=requests,
        execution=execution,
        diagnostics=diagnostics,
        scenario_sha256=digest(scenario),
        settings=effective_settings,
        voices=used_voices,
    )
