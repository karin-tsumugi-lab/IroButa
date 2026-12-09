#!/usr/bin/env python3
"""IroButa v5 準拠の単一話者・即時読み上げパイプライン（ローカルGPU推論向け）。

入力:
  * `SPEAK_PROMPT_JA.md` 形式の軽量台本テキスト（ブロック先頭の `[style: ...]` でスタイル指定可）
  * `IrobutaSchemaV5.0` シナリオJSON（単一話者のみ）

台本テキストは `IrobutaSchemaV5.0` JSON に正規化し、音声生成時に限って
6〜120文字目安で短文結合・長文分割を行う。元のシナリオJSONは変更しない。

  python3 fast/speak_pipeline.py --input fast/reply_example.txt --emit-json > scenario.json
  python3 fast/speak_pipeline.py --input fast/reply_example.txt --plan-only
  python3 fast/speak_pipeline.py --input fast/reply_example.txt --ref voice.wav --out speech_out
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parent.parent
CLI_DIR = ROOT / 'cli'
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

from irobuta_cli.v5_tags import (
    V5TagSyntaxError,
    is_safe_unicode_boundary,
    parse_v5_tags,
    spoken_char_count,
)

DEFAULT_MODEL_ID = 'Aratako/Irodori-TTS-v5-Small'
DEFAULT_MODEL_REVISION = 'c3d7e80b0a139367c55c366b1b66106fed10ba06'
FAST_MF_MODEL_ID = 'Aratako/Irodori-TTS-v5-Small-MF'
SUPPORTED_MODELS = {
    DEFAULT_MODEL_ID: DEFAULT_MODEL_REVISION,
    FAST_MF_MODEL_ID: None,  # Resolve latest snapshot if user chooses MF variant
}
CODEC_ID = 'Aratako/Semantic-DACVAE-Japanese-32dim'
CODEC_REVISION = '47376ee24834d7a05a48ebabfe3cde29b3c5e214'

MIN_CHARS = 6
MAX_CHARS = 120
PAUSE_MS = 280
STYLE_HEADER_RE = re.compile(r'^\s*(?:#\s*style\s*:|\[\s*(?:style|スタイル)\s*:\s*(.*?)\s*\])\s*(.*?)\s*$')
DELIMITER = re.compile(r'[。！？!?、，,；;：:\n\s]')
RUBY_LIKE = re.compile(r'｜[^《\n]+《[^》\n]+》|[一-龥々]+《[^》\n]+》|\[\[rb:')


def parse_script(text: str) -> list[dict[str, str]]:
    """軽量台本をブロック解析する。空行で区切り、先頭の `[style: ...]` / `# style: ...` だけをスタイルにする。"""
    chunks: list[dict[str, str]] = []
    current_style = ''
    lines: list[str] = []

    def flush() -> None:
        nonlocal current_style, lines
        body = '\n'.join(lines).strip()
        if body:
            chunks.append({'style': current_style, 'text': body})
        current_style = ''
        lines = []

    for raw_line in text.replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        stripped = raw_line.strip()
        if not stripped:
            flush()
            continue
        if not lines and not current_style:
            m = STYLE_HEADER_RE.fullmatch(stripped)
            if m is not None:
                current_style = (m.group(1) or m.group(2) or '').strip()
                continue
        lines.append(raw_line)
    flush()
    return chunks


def script_to_scenario(script: str, *, default_style: str = '', voice_caption: str = '') -> dict:
    """台本テキストを検証済み `IrobutaSchemaV5.0` 単一話者JSONへ変換する。"""
    chunks = parse_script(script)
    if not chunks:
        raise ValueError('読み上げる本文がありません')
    speaker: dict[str, str] = {'name': 'アシスタント', 'kind': 'character'}
    if voice_caption.strip():
        speaker['voice_caption'] = voice_caption.strip()
    if default_style.strip():
        speaker['default_style'] = default_style.strip()

    segments: list[dict] = []
    for i, c in enumerate(chunks, 1):
        parsed = parse_v5_tags(c['text'])
        seg: dict = {
            'id': f't{i:04d}',
            'speaker_id': 'assistant',
            'text': parsed.stripped_text or c['text'],
        }
        if parsed.tokens:
            seg['tts_text'] = c['text']
        if c['style']:
            seg['style'] = c['style']
        segments.append(seg)

    return {
        'schema': 'IrobutaSchemaV5.0',
        'speakers': {'assistant': speaker},
        'segments': segments,
    }


def validate_scenario(scenario: dict) -> None:
    """`IrobutaSchemaV5.0` 単一話者構造とv5タグ・ルビを検査する。"""
    if not isinstance(scenario, dict):
        raise ValueError('シナリオJSONはオブジェクトが必要です')
    if 'schema_version' in scenario or 'version' in scenario:
        raise ValueError('旧 Koebuta schema_version: 1 には非対応です。"schema": "IrobutaSchemaV5.0" を使用してください')
    if scenario.get('schema') != 'IrobutaSchemaV5.0':
        raise ValueError('"schema": "IrobutaSchemaV5.0" のJSONが必要です')

    speakers = scenario.get('speakers')
    segments = scenario.get('segments')
    if not isinstance(speakers, dict) or len(speakers) != 1:
        raise ValueError('簡素版 fast は単一話者の speakers のみ対応します')
    speaker_id, speaker = next(iter(speakers.items()))
    if not isinstance(speaker_id, str) or not speaker_id or not isinstance(speaker, dict):
        raise ValueError('話者IDと話者情報が不正です')
    if speaker.get('kind') not in ('character', 'narrator'):
        raise ValueError('話者の kind は character または narrator にしてください')
    if not isinstance(segments, list) or not segments:
        raise ValueError('segments は空でない配列でなければなりません')

    ids: set[str] = set()
    has_speech = False
    for i, seg in enumerate(segments, 1):
        if not isinstance(seg, dict):
            raise ValueError(f'segments[{i}] はオブジェクトが必要です')
        seg_id = seg.get('id')
        if not isinstance(seg_id, str) or not seg_id or seg_id in ids:
            raise ValueError(f'segments[{i}] の id が欠落・重複しています')
        ids.add(seg_id)
        for legacy in ('emotion', 'acting_description', 'koebuta_added_ruby', 'koebuta_tts_parts', 'blank_lines_after'):
            if legacy in seg:
                raise ValueError(f'{seg_id}: 旧v3フィールド {legacy!r} は使用できません')
        kind = seg.get('segment_type', 'speech')
        if kind == 'separator':
            pass
        elif kind == 'speech':
            has_speech = True
            if seg.get('speaker_id') != speaker_id:
                raise ValueError(f'{seg_id}: speaker_id が未定義です')
            if not isinstance(seg.get('text'), str) or not seg['text'].strip():
                raise ValueError(f'{seg_id}: 空または不正な text')
            if 'style' in seg and not isinstance(seg['style'], str):
                raise ValueError(f'{seg_id}: style は文字列が必要です')
            if 'continuation' in seg and type(seg['continuation']) is not bool:
                raise ValueError(f'{seg_id}: continuation は真偽値が必要です')
            if seg.get('added_ruby') or 'tts_parts' in seg:
                raise ValueError(
                    f'{seg_id}: fast版は added_ruby / tts_parts に対応していません。'
                    'cli/irobuta_generate.py を使用するか tts_text に展開してください'
                )
            tts = seg.get('tts_text')
            if tts is not None and not isinstance(tts, str):
                raise ValueError(f'{seg_id}: tts_text は文字列が必要です')
            target_spoken = tts.strip() if isinstance(tts, str) and tts.strip() else seg['text']
            parse_v5_tags(target_spoken)
            if RUBY_LIKE.search(seg['text']) and not (isinstance(tts, str) and tts.strip()):
                raise ValueError(f'{seg_id}: 未展開のルビが含まれます。tts_text を指定してください')
        else:
            raise ValueError(f'{seg_id}: 未知の segment_type={kind!r}')
        if 'pause_after_ms' in seg and (type(seg['pause_after_ms']) is not int or not 0 <= seg['pause_after_ms'] <= 10000):
            raise ValueError(f'{seg_id}: pause_after_ms は 0〜10000 の整数が必要です')
    if not has_speech:
        raise ValueError('読み上げる発話がありません')


def load_scenario(raw: str, input_format: str = 'auto', *, default_style: str = '', voice_caption: str = '') -> dict:
    if input_format not in ('auto', 'script', 'json'):
        raise ValueError('不明な入力形式です')
    if input_format == 'script' or (input_format == 'auto' and not raw.lstrip().startswith('{')):
        scenario = script_to_scenario(raw, default_style=default_style, voice_caption=voice_caption)
    else:
        scenario = json.loads(raw)
    validate_scenario(scenario)
    return scenario


def _blocked_v5_ranges(text: str) -> list[tuple[int, int]]:
    """Return index intervals inside tags, pixiv rubies, or open scopes where splitting is forbidden."""
    parsed = parse_v5_tags(text)
    blocked: list[tuple[int, int]] = []
    open_starts: dict[str, int] = {}
    for tok in parsed.tokens:
        if tok.kind in ('inline', 'pixiv_ruby'):
            blocked.append((tok.start, tok.end))
        elif tok.kind == 'scope_open':
            blocked.append((tok.start, tok.end))
            open_starts[tok.name] = tok.start
        elif tok.kind == 'scope_close':
            blocked.append((tok.start, tok.end))
            start_pos = open_starts.pop(tok.name, tok.start)
            blocked.append((start_pos, tok.end))
    return blocked


def _safe_cut(text: str, pos: int) -> int:
    """Grapheme cluster および v5 タグ・スコープ範囲の内側を避けて安全な切断位置を返す。"""
    n = len(text)
    pos = max(0, min(n, pos))
    while 0 < pos < n and not is_safe_unicode_boundary(text, pos):
        pos -= 1
    blocked = _blocked_v5_ranges(text)
    changed = True
    while changed and 0 < pos < n:
        changed = False
        for a, b in blocked:
            if a < pos < b:
                pos = a if a > 0 else b
                changed = True
                break
    return pos


def split_text(text: str, limit: int = MAX_CHARS) -> list[str]:
    """v5タグやオープン中のスコープを一切切断せず、`limit` 文字以下へ安全分割する。"""
    if limit < 2:
        raise ValueError('limit は2以上にしてください')
    parse_v5_tags(text)
    parts: list[str] = []
    remaining = text
    while spoken_char_count(remaining) > limit or len(remaining) > limit * 2:
        # Use raw scan bound that can include tag overhead up to end of `remaining`
        scan_limit = min(len(remaining), max(limit, int(limit * 1.5)))
        choices = []
        for m in DELIMITER.finditer(remaining[:scan_limit]):
            pos = _safe_cut(remaining, m.end())
            if not 0 < pos < len(remaining):
                continue
            left_cnt = spoken_char_count(remaining[:pos])
            right_cnt = spoken_char_count(remaining[pos:])
            if left_cnt >= MIN_CHARS and right_cnt >= MIN_CHARS and left_cnt <= limit:
                if remaining[pos - 1] in '。！？!?':
                    while pos < len(remaining) and remaining[pos] in '」』”"）)】':
                        pos += 1
                    pos = _safe_cut(remaining, pos)
                    priority = 0
                elif remaining[pos - 1] == '\n':
                    priority = 1
                else:
                    priority = 2
                if 0 < pos < len(remaining) and spoken_char_count(remaining[:pos]) <= limit:
                    choices.append((priority, abs(spoken_char_count(remaining[:pos]) - min(60, limit)), -pos, pos))
        pos = min(choices)[-1] if choices else _safe_cut(remaining, min(limit, len(remaining) - 1))
        if pos <= 0 or pos >= len(remaining):
            # Forced forward search beyond open scope if tag span is very long
            candidate = _safe_cut(remaining, limit)
            pos = candidate if 0 < candidate < len(remaining) else len(remaining)
        if pos >= len(remaining):
            break
        parts.append(remaining[:pos])
        remaining = remaining[pos:]
    if remaining:
        parts.append(remaining)
    assert ''.join(parts) == text
    return parts


def _make_unit(text: str, style: str, origin: str, pause: int | None, *, continuation: bool = False) -> dict:
    return {
        'text': text,
        'style': style,
        'origin': origin,
        'pause_after_ms': pause,
        'barrier_after': pause is not None,
        'continuation': continuation,
    }


def _merge_units(left: dict, right: dict) -> dict:
    if left['style'] and right['style'] and left['style'] != right['style']:
        merged_style = f"{left['style']} → {right['style']}"
    else:
        merged_style = left['style'] or right['style']
    return {
        'text': left['text'] + right['text'],
        'style': merged_style,
        'origin': left['origin'] + '+' + right['origin'],
        'pause_after_ms': right['pause_after_ms'],
        'barrier_after': right['barrier_after'],
        'continuation': left['continuation'],
    }


def plan_units(scenario: dict, min_chars: int = MIN_CHARS, max_chars: int = MAX_CHARS) -> list[dict]:
    """元シナリオJSONを変更せず、音声生成単位の分割・極短文結合を行う。"""
    validate_scenario(scenario)
    units: list[dict] = []
    for seg in scenario['segments']:
        if seg.get('segment_type', 'speech') == 'separator':
            if units:
                units[-1]['barrier_after'] = True
                if units[-1]['pause_after_ms'] is None:
                    units[-1]['pause_after_ms'] = seg.get('pause_after_ms', PAUSE_MS)
            continue
        spoken = seg.get('tts_text')
        if not isinstance(spoken, str) or not spoken.strip():
            spoken = seg['text']
        style = (seg.get('style') or '').strip()
        cont = bool(seg.get('continuation', False))
        parts = split_text(spoken, max_chars)
        for j, part in enumerate(parts):
            last = j == len(parts) - 1
            pause = seg.get('pause_after_ms') if last else None
            unit = _make_unit(part, style, seg['id'], pause, continuation=(cont and j == 0))
            if cont and j > 0:
                unit['continuation'] = True
            units.append(unit)

    i = 0
    while i < len(units):
        if spoken_char_count(units[i]['text']) >= min_chars:
            i += 1
            continue
        options = []
        for j in (i - 1, i + 1):
            if not 0 <= j < len(units):
                continue
            left_i = min(i, j)
            left, right = units[left_i], units[left_i + 1]
            if left['barrier_after'] or right['continuation']:
                continue
            combined = left['text'] + right['text']
            total = spoken_char_count(combined)
            if total > max_chars:
                continue
            mismatch = int(left['style'] != right['style'])
            options.append(((total < min_chars, mismatch, abs(total - 40), j != i + 1), left_i))
        if not options:
            i += 1
            continue
        left_i = min(options)[1]
        units[left_i : left_i + 2] = [_merge_units(units[left_i], units[left_i + 1])]
        i = max(0, left_i - 1)

    for u in units:
        if spoken_char_count(u['text']) < min_chars:
            print(f'警告: {u["origin"]} は {min_chars}文字未満ですが結合できる隣接発話がありません', file=sys.stderr)
    return units


def build_requests(
    units: list[dict],
    *,
    ref_wav: str | None = None,
    voice_caption: str | None = None,
    default_style: str = '',
    continuation_mode: str = 'off',
    seed: int = 314,
    steps: int = 40,
) -> list[dict]:
    """Irodori-TTS v5 の SamplingRequest 引数辞書列を構築する（Clone / VoiceDesign 自動切替）。"""
    if continuation_mode not in ('off', 'marked'):
        raise ValueError(f'未対応の continuation_mode です: {continuation_mode!r}')
    if not ref_wav and not (voice_caption and voice_caption.strip()):
        raise ValueError('Clone時は --ref、VoiceDesign時は --voice-caption が必要です')
    requests: list[dict] = []
    for idx, u in enumerate(units):
        style_parts = [p for p in (default_style.strip(), u['style'].strip()) if p]
        style_caption = '\n'.join(style_parts) if style_parts else None
        req: dict = {
            'text': u['text'],
            'voice_caption': None if ref_wav else voice_caption.strip(),
            'style_caption': style_caption,
            'num_steps': steps,
            'seed': seed,
            'continuation': bool(continuation_mode == 'marked' and u.get('continuation') and idx > 0),
        }
        if ref_wav:
            req['ref_wav'] = ref_wav
        requests.append(req)
    return requests


class Speaker:
    """Irodori-TTS v5 ランタイム（1回ロードして使い回す）。"""

    def __init__(self, irodori_dir: str | None = None, model_id: str = DEFAULT_MODEL_ID):
        if irodori_dir:
            sys.path.insert(0, irodori_dir)
        from huggingface_hub import snapshot_download
        from irodori_tts.inference_runtime import InferenceRuntime, RuntimeKey

        revision = SUPPORTED_MODELS.get(model_id)
        ckpt_kwargs = {'revision': revision} if revision else {}
        snap_dir = Path(
            snapshot_download(
                repo_id=model_id,
                allow_patterns=['model.safetensors', 'tokenizer/*'],
                **ckpt_kwargs,
            )
        )
        ckpt = str(snap_dir / 'model.safetensors')
        codec = str(
            Path(
                snapshot_download(
                    repo_id=CODEC_ID,
                    revision=CODEC_REVISION,
                    allow_patterns=['weights.pth'],
                )
            )
            / 'weights.pth'
        )
        self.runtime = InferenceRuntime.from_key(
            RuntimeKey(
                checkpoint=ckpt,
                codec_repo=codec,
                model_device='cuda',
                codec_device='cuda',
                model_precision='fp32',
                codec_precision='fp32',
            )
        )

    def synthesize(self, request: dict, *, continuation_wav: str | None = None, original_text: str | None = None):
        import numpy as np
        from irodori_tts.inference_runtime import SamplingRequest

        payload = {k: v for k, v in request.items() if k != 'continuation'}
        if continuation_wav and original_text:
            payload['continuation_wav'] = continuation_wav
            payload['original_text'] = original_text
        result = self.runtime.synthesize(SamplingRequest(**payload))
        audio = result.audios[0].detach().cpu().float().view(-1).numpy()
        if not audio.size or not np.isfinite(audio).all():
            raise RuntimeError('空または異常な音声が生成されました')
        return audio, int(result.sample_rate)


def play_worker(play_queue: queue.Queue) -> None:
    while True:
        path = play_queue.get()
        try:
            if path is None:
                return
            subprocess.run(['ffplay', '-nodisp', '-autoexit', '-loglevel', 'quiet', str(path)], check=False)
        finally:
            play_queue.task_done()


def run(
    script_text: str,
    *,
    ref_wav: str | None = None,
    voice_caption: str | None = None,
    default_style: str = '',
    continuation_mode: str = 'off',
    out_dir: str = 'speech_out',
    seed: int = 314,
    steps: int = 40,
    play: bool = False,
    irodori_dir: str | None = None,
    model_id: str = DEFAULT_MODEL_ID,
    input_format: str = 'auto',
) -> Path:
    import numpy as np
    import soundfile as sf

    scenario = load_scenario(script_text, input_format, default_style=default_style, voice_caption=voice_caption or '')
    speaker_info = next(iter(scenario['speakers'].values()))
    eff_voice_caption = voice_caption if voice_caption is not None else speaker_info.get('voice_caption', '')
    eff_default_style = default_style or speaker_info.get('default_style', '')
    units = plan_units(scenario)
    requests = build_requests(
        units,
        ref_wav=ref_wav,
        voice_caption=eff_voice_caption,
        default_style=eff_default_style,
        continuation_mode=continuation_mode,
        seed=seed,
        steps=steps,
    )
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if play and shutil.which('ffplay') is None:
        raise RuntimeError('--play の利用には ffplay が必要です')
    speaker = Speaker(irodori_dir, model_id=model_id)
    play_queue = queue.Queue() if play else None
    thread = None
    if play_queue is not None:
        thread = threading.Thread(target=play_worker, args=(play_queue,), daemon=True)
        thread.start()

    full_path = out / 'speech.wav'
    temp_path = out / 'speech.partial.wav'
    merged = None
    sample_rate = None
    pending_pause = None
    prev_part_path: str | None = None
    prev_text: str | None = None
    try:
        for i, (unit, request) in enumerate(zip(units, requests), 1):
            cont_wav = prev_part_path if request['continuation'] else None
            orig_txt = prev_text if request['continuation'] else None
            audio, sr = speaker.synthesize(request, continuation_wav=cont_wav, original_text=orig_txt)
            if merged is None:
                sample_rate = sr
                merged = sf.SoundFile(str(temp_path), mode='w', samplerate=sr, channels=1, subtype='PCM_16')
            if sr != sample_rate:
                raise RuntimeError('生成単位ごとにサンプリング周波数が変化しました')
            if i > 1:
                if request['continuation'] and pending_pause is None:
                    ms = 0
                else:
                    ms = pending_pause if pending_pause is not None else PAUSE_MS
                samples = int(sample_rate * ms / 1000)
                while samples:
                    count = min(samples, sample_rate)
                    merged.write(np.zeros(count, dtype='float32'))
                    samples -= count
            merged.write(audio)
            pending_pause = unit['pause_after_ms']
            part_path = out / f'chunk_{i:03d}.wav'
            sf.write(str(part_path), audio, sr, subtype='PCM_16')
            prev_part_path = str(part_path)
            prev_text = request['text']
            print(f'[{i}/{len(requests)}] {unit["origin"]} {unit["text"][:30]}', file=sys.stderr)
            if play_queue is not None:
                play_queue.put(part_path)
        if merged is not None:
            merged.close()
            merged = None
        temp_path.replace(full_path)
    finally:
        if merged is not None:
            merged.close()
        if play_queue is not None:
            play_queue.put(None)
            play_queue.join()
            if thread:
                thread.join()
    return full_path


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description='単一話者の IroButa v5 自動読み上げ（軽量台本 / IrobutaSchemaV5.0 JSON）')
    ap.add_argument('--ref', help='クローン用参照WAV')
    ap.add_argument('--voice-caption', help='VoiceDesign 時の声質説明（--ref 未使用時）')
    ap.add_argument('--style-file', help='基本話し方（default_style）のテキストファイル')
    ap.add_argument('--model', default=DEFAULT_MODEL_ID, choices=sorted(SUPPORTED_MODELS), help='使用するv5モデル')
    ap.add_argument('--input', help='台本テキストまたは IrobutaSchemaV5.0 JSON。省略時は標準入力')
    ap.add_argument('--format', choices=('auto', 'script', 'json'), default='auto')
    ap.add_argument('--out', default='speech_out', help='音声の保存先フォルダー')
    ap.add_argument('--seed', type=int, default=314)
    ap.add_argument('--steps', type=int, default=40)
    ap.add_argument('--continuation-mode', choices=('off', 'marked'), default='off', help='先行音声継続（既定: off）')
    ap.add_argument('--play', action='store_true', help='合成と並行して ffplay で再生')
    ap.add_argument('--irodori-dir', help='Irodori-TTS チェックアウトパス')
    ap.add_argument('--emit-json', action='store_true', help='IrobutaSchemaV5.0 JSON を標準出力して終了（GPU不要）')
    ap.add_argument('--plan-only', action='store_true', help='生成単位とリクエスト計画をJSON表示して終了（GPU不要）')
    args = ap.parse_args(argv)

    if not 1 <= args.steps <= 120:
        ap.error('--steps は 1〜120 の整数を指定してください')

    if args.emit_json and args.plan_only:
        ap.error('--emit-json と --plan-only は同時に使えません')
    if (args.emit_json or args.plan_only) and args.play:
        ap.error('--play は音声生成時だけ指定できます')
    if not (args.emit_json or args.plan_only):
        if not args.ref and not args.voice_caption:
            ap.error('音声生成時は --ref <WAV> または --voice-caption "<声質>" が必要です')
        if args.ref and not Path(args.ref).is_file():
            ap.error(f'参照WAVが見つかりません: {args.ref}')

    default_style = Path(args.style_file).read_text(encoding='utf-8').strip() if args.style_file else ''
    raw = Path(args.input).read_text(encoding='utf-8') if args.input else sys.stdin.read()
    try:
        scenario = load_scenario(raw, args.format, default_style=default_style, voice_caption=args.voice_caption or '')
        if args.emit_json:
            print(json.dumps(scenario, ensure_ascii=False, indent=2))
            return
        if args.plan_only:
            units = plan_units(scenario)
            print(
                json.dumps(
                    {
                        'schema': 'IrobutaSchemaV5.0',
                        'model': args.model,
                        'planned_units': [{k: v for k, v in u.items() if k != 'barrier_after'} for u in units],
                        'min_chars': MIN_CHARS,
                        'max_chars': MAX_CHARS,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        full = run(
            raw,
            ref_wav=args.ref,
            voice_caption=args.voice_caption,
            default_style=default_style,
            continuation_mode=args.continuation_mode,
            out_dir=args.out,
            seed=args.seed,
            steps=args.steps,
            play=args.play,
            irodori_dir=args.irodori_dir,
            model_id=args.model,
            input_format=args.format,
        )
        print(full)
    except (ValueError, V5TagSyntaxError, json.JSONDecodeError) as exc:
        ap.exit(2, f'入力エラー: {exc}\n')


if __name__ == '__main__':
    main()
