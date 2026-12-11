#!/usr/bin/env python3
"""Pure-Python clone reference voice analyzer & tag suitability checker for IroButa v5.

Analyzes one or more WAV files (or a directory such as outputs/voice_try01) using only
the Python 3.10+ standard library and reports:
  - Effective bandwidth class (14kHz / 8-10kHz / 4kHz)
  - Spectral profile (sibilance 4.5-8.5kHz, centroid, low/sub body, 1-8kHz flatness)
  - Pitch / voicing profile (F0 median, F0 IQR, voiced ratio) and duration / level
  - Suitability grade for Aratako/Irodori-TTS-v5-Small voice cloning
  - Recommended tags, tags to avoid, safe substitute tags, and settings hints
"""
from __future__ import annotations

import argparse
from array import array
import cmath
import json
import math
from pathlib import Path
import statistics
import struct
import sys
import wave

BANDS: list[tuple[str, float, float]] = [
    ("sub", 60.0, 180.0),
    ("low", 180.0, 500.0),
    ("mid", 500.0, 2000.0),
    ("pres", 2000.0, 4500.0),
    ("sib45", 4500.0, 8500.0),
    ("sib65", 6500.0, 8500.0),
    ("air", 8500.0, 14000.0),
    ("ultra", 14000.0, 20000.0),
]

FFT_N = 1024
MAX_ANALYZE_SECONDS = 60.0


def _precompute_fft(n: int) -> tuple[list[int], list[list[complex]], list[float]]:
    bits = n.bit_length() - 1
    rev = [0] * n
    for i in range(n):
        x = i
        r = 0
        for _ in range(bits):
            r = (r << 1) | (x & 1)
            x >>= 1
        rev[i] = r
    twiddles: list[list[complex]] = []
    size = 2
    while size <= n:
        half = size // 2
        ang = -2.0 * math.pi / size
        twiddles.append([cmath.exp(1j * ang * k) for k in range(half)])
        size <<= 1
    hann = [0.5 * (1.0 - math.cos(2.0 * math.pi * i / (n - 1))) for i in range(n)]
    return rev, twiddles, hann


_REV, _TWIDDLES, _HANN = _precompute_fft(FFT_N)


def _rfft_mag2(frame: list[float]) -> list[float]:
    a = [complex(frame[_REV[i]] * _HANN[_REV[i]], 0.0) for i in range(FFT_N)]
    size = 2
    stage = 0
    while size <= FFT_N:
        half = size // 2
        tw = _TWIDDLES[stage]
        for start in range(0, FFT_N, size):
            for k in range(half):
                u = a[start + k]
                v = a[start + k + half] * tw[k]
                a[start + k] = u + v
                a[start + k + half] = u - v
        size <<= 1
        stage += 1
    half_n = FFT_N // 2 + 1
    return [a[k].real * a[k].real + a[k].imag * a[k].imag for k in range(half_n)]


def read_wav_mono(path: Path) -> tuple[int, int, float, list[float]]:
    """Read PCM (16/24/32-bit) or IEEE float (32-bit) WAV and return (sr, ch, full_dur_s, mono_samples)."""
    data = path.read_bytes()
    if len(data) < 44 or data[0:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError(f"WAVファイルではありません: {path}")

    fmt_tag = None
    channels = 0
    sr = 0
    bits_per_sample = 0
    pcm_bytes = b""

    pos = 12
    end = len(data)
    while pos + 8 <= end:
        chunk_id = data[pos : pos + 4]
        chunk_size = struct.unpack_from("<I", data, pos + 4)[0]
        chunk_start = pos + 8
        chunk_end = min(end, chunk_start + chunk_size)
        if chunk_id == b"fmt " and chunk_size >= 16:
            fmt_tag, channels, sr, _byte_rate, _block_align, bits_per_sample = struct.unpack_from(
                "<HHIIHH", data, chunk_start
            )
            if fmt_tag == 0xFFFE and chunk_size >= 40:
                subfmt = struct.unpack_from("<H", data, chunk_start + 24)[0]
                fmt_tag = subfmt
        elif chunk_id == b"data":
            pcm_bytes = data[chunk_start:chunk_end]
        pos = chunk_start + chunk_size + (chunk_size & 1)

    if fmt_tag is None or channels <= 0 or sr <= 0 or not pcm_bytes:
        # Fallback to wave module for edge-case standard PCM files
        with wave.open(str(path), "rb") as w:
            channels = w.getnchannels()
            sr = w.getframerate()
            bits_per_sample = w.getsampwidth() * 8
            pcm_bytes = w.readframes(w.getnframes())
            fmt_tag = 1

    bytes_per_sample = bits_per_sample // 8
    frame_bytes = bytes_per_sample * channels
    if frame_bytes <= 0:
        raise ValueError(f"不正なWAVフォーマットです: {path}")

    total_frames = len(pcm_bytes) // frame_bytes
    full_dur_s = total_frames / sr
    max_frames = int(MAX_ANALYZE_SECONDS * sr)
    use_frames = min(total_frames, max_frames)
    raw = pcm_bytes[: use_frames * frame_bytes]

    if fmt_tag == 1 and bits_per_sample == 16:
        arr = array("h")
        arr.frombytes(raw)
        if sys.byteorder == "big":
            arr.byteswap()
        scale = 1.0 / 32768.0
        if channels == 1:
            samples = [v * scale for v in arr]
        else:
            inv_ch = scale / channels
            samples = [
                sum(arr[i * channels : (i + 1) * channels]) * inv_ch
                for i in range(use_frames)
            ]
    elif fmt_tag == 1 and bits_per_sample == 24:
        scale = 1.0 / 8388608.0
        inv_ch = scale / channels
        samples = []
        idx = 0
        for _ in range(use_frames):
            acc = 0
            for _c in range(channels):
                v = raw[idx] | (raw[idx + 1] << 8) | (raw[idx + 2] << 16)
                if v & 0x800000:
                    v -= 0x1000000
                acc += v
                idx += 3
            samples.append(acc * inv_ch)
    elif fmt_tag == 1 and bits_per_sample == 32:
        arr = array("i")
        arr.frombytes(raw)
        if sys.byteorder == "big":
            arr.byteswap()
        scale = 1.0 / 2147483648.0
        if channels == 1:
            samples = [v * scale for v in arr]
        else:
            inv_ch = scale / channels
            samples = [
                sum(arr[i * channels : (i + 1) * channels]) * inv_ch
                for i in range(use_frames)
            ]
    elif fmt_tag == 3 and bits_per_sample == 32:
        arr = array("f")
        arr.frombytes(raw)
        if sys.byteorder == "big":
            arr.byteswap()
        if channels == 1:
            samples = [float(v) for v in arr]
        else:
            inv_ch = 1.0 / channels
            samples = [
                sum(arr[i * channels : (i + 1) * channels]) * inv_ch
                for i in range(use_frames)
            ]
    else:
        raise ValueError(
            f"未対応のWAV形式です (format={fmt_tag}, bits={bits_per_sample}): {path}"
        )

    return sr, channels, full_dur_s, samples


def estimate_f0_and_voiced(samples: list[float], sr: int) -> tuple[float, float, float]:
    """Estimate F0 median (Hz), F0 IQR (Hz), and voiced ratio via autocorrelation."""
    ds = max(1, sr // 12000)
    ds_sr = sr / ds
    x = samples[::ds]
    win = int(0.030 * ds_sr)
    hop = int(0.015 * ds_sr)
    if win < 16 or len(x) <= win:
        return 0.0, 0.0, 0.0
    min_lag = max(2, int(ds_sr / 450.0))
    max_lag = min(win - 2, int(ds_sr / 65.0))
    if min_lag >= max_lag:
        return 0.0, 0.0, 0.0

    frame_e: list[tuple[int, float]] = []
    for st in range(0, len(x) - win, hop):
        seg = x[st : st + win]
        e = sum(v * v for v in seg) / win
        frame_e.append((st, e))
    if not frame_e:
        return 0.0, 0.0, 0.0

    max_e = max(e for _, e in frame_e)
    e_thresh = max_e * 0.01

    f0s: list[float] = []
    active_frames = 0
    for st, e in frame_e:
        if e < e_thresh or e < 1e-7:
            continue
        active_frames += 1
        seg = x[st : st + win]
        mean = sum(seg) / win
        seg = [v - mean for v in seg]
        r0 = sum(v * v for v in seg)
        if r0 < 1e-9:
            continue
        best_r = -1.0
        best_lag = 0
        for lag in range(min_lag, max_lag + 1, 2):
            r = sum(seg[i] * seg[i + lag] for i in range(win - lag)) / r0
            if r > best_r:
                best_r = r
                best_lag = lag
        for lag in (best_lag - 1, best_lag + 1):
            if min_lag <= lag <= max_lag:
                r = sum(seg[i] * seg[i + lag] for i in range(win - lag)) / r0
                if r > best_r:
                    best_r = r
                    best_lag = lag
        if best_r >= 0.45 and best_lag > 0:
            f0s.append(ds_sr / best_lag)

    voiced_ratio = len(f0s) / active_frames if active_frames else 0.0
    if not f0s:
        return 0.0, 0.0, round(voiced_ratio, 3)
    f0s.sort()
    med = statistics.median(f0s)
    q1 = f0s[len(f0s) // 4]
    q3 = f0s[(3 * len(f0s)) // 4]
    return round(med, 1), round(q3 - q1, 1), round(voiced_ratio, 3)


def analyze_samples(samples: list[float], sr: int, full_duration_s: float | None = None) -> dict:
    """Compute acoustic metrics for mono normalized samples."""
    n = len(samples)
    analyzed_dur = n / sr if sr > 0 else 0.0
    dur = full_duration_s if full_duration_s is not None else analyzed_dur
    peak = max((abs(v) for v in samples), default=0.0)
    peak_db = 20.0 * math.log10(peak) if peak > 1e-9 else -99.9

    win200 = max(1, int(0.2 * sr))
    win_es = []
    for st in range(0, n, win200):
        seg = samples[st : st + win200]
        if seg:
            win_es.append(sum(v * v for v in seg) / len(seg))
    max_we = max(win_es) if win_es else 0.0
    if max_we > 1e-12:
        gate = max_we * 0.01
        act = [e for e in win_es if e >= gate]
        active_rms = math.sqrt(sum(act) / len(act)) if act else math.sqrt(max_we)
    else:
        active_rms = 0.0
    active_rms_db = 20.0 * math.log10(active_rms) if active_rms > 1e-9 else -99.9

    half_n = FFT_N // 2 + 1
    df = sr / FFT_N
    nyquist = sr / 2.0
    f0_k = max(1, int(math.ceil(1000.0 / df)))
    f1_k = min(half_n - 1, int(math.floor(min(8000.0, nyquist) / df)))

    avg_p = [0.0] * half_n
    n_spec = 0
    frame_flatness_sum = 0.0
    frame_gate = max_we * 0.005 if max_we > 1e-12 else 1e-9
    for st in range(0, n - FFT_N + 1, FFT_N):
        seg = samples[st : st + FFT_N]
        e = sum(v * v for v in seg) / FFT_N
        if e < frame_gate:
            continue
        p = _rfft_mag2(seg)
        for k in range(half_n):
            avg_p[k] += p[k]
        if f1_k >= f0_k:
            sub_p = [max(p[k], 1e-18) for k in range(f0_k, f1_k + 1)]
            geo = math.exp(sum(math.log(v) for v in sub_p) / len(sub_p))
            ari = sum(sub_p) / len(sub_p)
            if ari > 0.0:
                frame_flatness_sum += geo / ari
        n_spec += 1
    if n_spec > 0:
        avg_p = [v / n_spec for v in avg_p]
        flatness_1_8k = frame_flatness_sum / n_spec
    else:
        flatness_1_8k = 0.0

    total_p = sum(avg_p[1:]) + 1e-18
    band_db: dict[str, float] = {}
    band_lin: dict[str, float] = {}
    for bname, flo, fhi in BANDS:
        if flo >= nyquist:
            band_lin[bname] = 0.0
            band_db[bname] = -99.9
            continue
        k0 = max(1, int(math.ceil(flo / df)))
        k1 = min(half_n - 1, int(math.floor(min(fhi, nyquist) / df)))
        bp = sum(avg_p[k0 : k1 + 1]) if k1 >= k0 else 0.0
        band_lin[bname] = bp / total_p
        band_db[bname] = round(10.0 * math.log10(max(bp, 1e-18) / total_p), 2)

    body_lin = band_lin["sub"] + band_lin["low"]
    body_db = round(10.0 * math.log10(max(body_lin, 1e-18)), 2)

    c0 = max(1, int(math.ceil(60.0 / df)))
    c1 = min(half_n - 1, int(math.floor(min(14000.0, nyquist) / df)))
    if c1 >= c0:
        cp_sum = sum(avg_p[c0 : c1 + 1]) + 1e-18
        centroid = sum((k * df) * avg_p[k] for k in range(c0, c1 + 1)) / cp_sum
    else:
        centroid = 0.0

    f0_med, f0_iqr, voiced = estimate_f0_and_voiced(samples, sr)

    return {
        "sample_rate": sr,
        "duration_s": round(dur, 2),
        "analyzed_s": round(analyzed_dur, 2),
        "active_rms_db": round(active_rms_db, 2),
        "peak_db": round(peak_db, 2),
        "centroid_hz": round(centroid, 1),
        "flatness_1_8k": round(flatness_1_8k, 4),
        "f0_med_hz": f0_med,
        "f0_iqr_hz": f0_iqr,
        "voiced_ratio": voiced,
        "body_60_500_db": body_db,
        "bands": band_db,
    }


def diagnose_voice(metrics: dict) -> dict:
    """Evaluate Irodori-TTS-v5-Small cloning suitability and generate tag recommendations."""
    sr = metrics["sample_rate"]
    dur = metrics["duration_s"]
    bands = metrics["bands"]
    sib45 = bands["sib45"]
    air = bands["air"]
    low = bands["low"]
    body_db = metrics["body_60_500_db"]
    centroid = metrics["centroid_hz"]
    flat = metrics["flatness_1_8k"]
    f0_med = metrics["f0_med_hz"]
    f0_iqr = metrics["f0_iqr_hz"]
    voiced = metrics["voiced_ratio"]
    active_rms = metrics["active_rms_db"]
    peak_db = metrics["peak_db"]

    # 1. Effective bandwidth class
    if sr < 16000 or sib45 < -45.0:
        bw_class = "4kHz"
    elif sr < 28000 or air < -45.0:
        bw_class = "8-10kHz"
    else:
        bw_class = "14kHz"

    # 2. Voice register estimate
    is_low_register = 0.0 < f0_med < 175.0
    if f0_med <= 0.0:
        voice_register = "不明（無声・ノイズ優勢）"
    elif is_low_register:
        voice_register = "低〜中低音（男性寄り / 低音域）"
    elif f0_med < 235.0:
        voice_register = "中音（落ち着いた女性 / 高め男性）"
    else:
        voice_register = "高め（明るい女性 / 少女・少年寄り）"

    checks: list[dict[str, str]] = []
    score = 100

    # Bandwidth check
    if bw_class == "14kHz":
        checks.append({
            "item": "実効帯域",
            "status": "OK",
            "detail": f"14 kHz 広帯域（8.5-14kHz: {air:.1f} dB）— クローンの高帯域アンカーとして優秀",
        })
    elif bw_class == "8-10kHz":
        score -= 18
        checks.append({
            "item": "実効帯域",
            "status": "WARN",
            "detail": f"8-10 kHz 帯域（8.5-14kHz: {air:.1f} dB）— 高域の抜けがやや控えめ",
        })
    else:
        score -= 45
        checks.append({
            "item": "実効帯域",
            "status": "FAIL",
            "detail": f"4 kHz 狭帯域（電話帯域相当、4.5-8.5kHz: {sib45:.1f} dB）— 参照音声として非推奨",
        })

    # Duration check
    if dur < 5.0:
        score -= 15
        checks.append({
            "item": "長さ",
            "status": "WARN",
            "detail": f"{dur:.1f} 秒 — 短め（10〜25 秒の自然な発話が最も安定）",
        })
    elif dur <= 25.0:
        checks.append({
            "item": "長さ",
            "status": "OK",
            "detail": f"{dur:.1f} 秒（推奨 10〜25 秒帯）" if dur >= 10.0 else f"{dur:.1f} 秒（短尺だが実用範囲。10〜25 秒だとさらに安定）",
        })
    elif dur <= 40.0:
        checks.append({
            "item": "長さ",
            "status": "OK",
            "detail": f"{dur:.1f} 秒（実用範囲。長すぎる場合は 15〜25 秒へトリム推奨）",
        })
    else:
        score -= 5
        checks.append({
            "item": "長さ",
            "status": "WARN",
            "detail": f"{dur:.1f} 秒 — やや長め（状態の良い 15〜25 秒区間へ切り出し推奨）",
        })

    # Sibilance check (4.5-8.5 kHz)
    high_sib = False
    mid_sib = False
    if bw_class == "4kHz":
        checks.append({
            "item": "歯擦音 (4.5-8.5kHz)",
            "status": "INFO",
            "detail": f"{sib45:.1f} dB（帯域上限が 4 kHz のため評価対象外）",
        })
    elif sib45 <= -17.5:
        checks.append({
            "item": "歯擦音 (4.5-8.5kHz)",
            "status": "OK",
            "detail": f"{sib45:.1f} dB（基準 <= -17.5 dB）— 控えめで <whisper> 耐性が高い",
        })
    elif sib45 <= -15.0:
        mid_sib = True
        score -= 10
        checks.append({
            "item": "歯擦音 (4.5-8.5kHz)",
            "status": "WARN",
            "detail": f"{sib45:.1f} dB（やや高め）— <whisper> 長文や <emphasis> で刺さりやすい",
        })
    else:
        high_sib = True
        score -= 22
        checks.append({
            "item": "歯擦音 (4.5-8.5kHz)",
            "status": "FAIL",
            "detail": f"{sib45:.1f} dB（基準 > -15.0 dB）— 高歯擦音。<whisper> でザラつき・金属音が出やすい",
        })

    # Spectral centroid check
    high_centroid = False
    if centroid <= 720.0:
        checks.append({
            "item": "スペクトル重心",
            "status": "OK",
            "detail": f"{centroid:.0f} Hz（基準 <= 720 Hz）— 柔らかく落ち着いた響き",
        })
    elif centroid <= 800.0:
        score -= 5
        checks.append({
            "item": "スペクトル重心",
            "status": "OK",
            "detail": f"{centroid:.0f} Hz（標準 720〜800 Hz）— 汎用的に扱いやすいバランス",
        })
    else:
        high_centroid = True
        score -= 14
        checks.append({
            "item": "スペクトル重心",
            "status": "WARN",
            "detail": f"{centroid:.0f} Hz（基準 > 800 Hz）— 高め・硬めの響き。強いタグでキンつきやすい",
        })

    # Fundamental / low-mid body check
    body_metric = body_db if is_low_register else low
    body_label = "60-500Hz" if is_low_register else "180-500Hz"
    if body_metric >= -1.7:
        checks.append({
            "item": f"声帯の芯 ({body_label})",
            "status": "OK",
            "detail": f"{body_metric:.1f} dB（基準 >= -1.7 dB）— 芯が太くタグ演技でも別人化しにくい",
        })
    elif body_metric >= -4.0:
        score -= 6
        checks.append({
            "item": f"声帯の芯 ({body_label})",
            "status": "OK",
            "detail": f"{body_metric:.1f} dB（標準）",
        })
    else:
        score -= 14
        checks.append({
            "item": f"声帯の芯 ({body_label})",
            "status": "WARN",
            "detail": f"{body_metric:.1f} dB（やや細め）— <whisper> でスカスカ化・別人化しやすい",
        })

    # 1-8 kHz flatness (breathiness / noise)
    very_breathy = False
    mid_breathy = False
    if flat <= 0.065:
        checks.append({
            "item": "息ノイズ・平坦度 (1-8kHz)",
            "status": "OK",
            "detail": f"{flat:.4f}（基準 <= 0.065）— 息成分が過剰でなくクローン向き",
        })
    elif flat <= 0.075:
        mid_breathy = True
        score -= 10
        checks.append({
            "item": "息ノイズ・平坦度 (1-8kHz)",
            "status": "WARN",
            "detail": f"{flat:.4f}（やや息多め）— <whisper> を重ねると息過多になりやすい",
        })
    else:
        very_breathy = True
        score -= 22
        checks.append({
            "item": "息ノイズ・平坦度 (1-8kHz)",
            "status": "FAIL",
            "detail": f"{flat:.4f}（基準 > 0.075）— 息ノイズが強い。参照自体が囁き気味だと <whisper> で二重がけ崩壊",
        })

    # Voicing & F0 IQR
    if voiced < 0.35:
        score -= 20
        checks.append({
            "item": "有声率・抑揚",
            "status": "FAIL",
            "detail": f"有声率 {voiced:.2f}（低すぎ・無声化またはノイズ過多）, F0中央値 {f0_med:.0f} Hz",
        })
    else:
        iqr_min = 25.0 if is_low_register else 50.0
        if f0_iqr >= iqr_min:
            checks.append({
                "item": "有声率・抑揚",
                "status": "OK",
                "detail": f"F0中央値 {f0_med:.0f} Hz / IQR {f0_iqr:.0f} Hz / 有声率 {voiced:.2f} — 自然な抑揚あり",
            })
        else:
            score -= 5
            checks.append({
                "item": "有声率・抑揚",
                "status": "INFO",
                "detail": f"F0中央値 {f0_med:.0f} Hz / IQR {f0_iqr:.0f} Hz / 有声率 {voiced:.2f} — やや平坦な抑揚",
            })

    # Level / clipping check
    if peak_db >= -0.2:
        score -= 8
        checks.append({
            "item": "音量・クリップ",
            "status": "WARN",
            "detail": f"Peak {peak_db:.1f} dBFS / Active RMS {active_rms:.1f} dBFS — 音割れ（クリップ）気味",
        })
    elif active_rms < -35.0:
        score -= 8
        checks.append({
            "item": "音量・クリップ",
            "status": "WARN",
            "detail": f"Active RMS {active_rms:.1f} dBFS — 音量が小さめ（-24〜-16 dBFS 程度へ正規化推奨）",
        })
    else:
        checks.append({
            "item": "音量・クリップ",
            "status": "OK",
            "detail": f"Active RMS {active_rms:.1f} dBFS / Peak {peak_db:.1f} dBFS",
        })

    score = max(0, min(100, score))

    # Grade determination
    if bw_class == "4kHz" or voiced < 0.35 or (high_sib and very_breathy) or score < 55:
        grade = "C"
        grade_label = "C（要対策・別候補または再生成を推奨）"
    elif score >= 85 and not high_sib and not very_breathy and bw_class == "14kHz":
        grade = "A"
        grade_label = "A（良好・クローン参照音声向き）"
    else:
        grade = "B"
        grade_label = "B（標準・一部タグに注意して運用可）"

    # Build tag recommendations & substitutions
    recommended_tags: list[str] = [
        "<soft>（14 kHz 維持率 9/10・低域が豊かで最も安定）",
        "<slow>（14 kHz 維持率 9/10・音質変化ほぼゼロで間合いを伸ばせる）",
        "<soft><slow>（耳元・穏やかな朗読の主力ベース）",
        "<stress>（<emphasis>/<forceful> の安全な代用強調）",
        "英語インラインタグ（[softly], [soft sigh], [gentle, teasing] 等）＋ style 指示",
    ]

    avoid_tags: list[dict[str, str]] = [
        {
            "tag": "<forceful>（既定 cfgScaleTag: 5.0）",
            "reason": "10話者検証で 0/10 が 14 kHz、6/10 が 4 kHz 電話帯域へ転落（良質なクローン声でも発生）。",
            "substitute": "<stress> で代用。どうしても使う場合は settings.json の cfgScaleTag を 3.0 に下げる。",
        },
        {
            "tag": "<emphasis>（既定 cfgScaleTag: 5.0）",
            "reason": "2–4.5 kHz が +13.6 dB 急突出し、落ち着いた声ほど硬く豹変しやすい。",
            "substitute": "<stress> で代用、または cfgScaleTag: 3.0 と併用する。",
        },
    ]

    settings_hints: list[str] = []

    if high_sib or very_breathy or (high_centroid and mid_sib):
        avoid_tags.insert(0, {
            "tag": "<whisper>（特に単体・長文囲み）",
            "reason": "この声は高域歯擦音または息ノイズが強めなため、<whisper> で摩擦成分が過剰増幅・ザラつきやすい。",
            "substitute": "<soft> / <soft><slow> または style 単独（「耳元で優しく囁くように」）＋ [softly] / [soft sigh] を使用。",
        })
        settings_hints.append("settings.json の cfgScaleTag を 3.0〜3.5 に下げると、強いタグでの高域暴走・声質変化を抑えられます。")
        if high_sib:
            settings_hints.append("どうしてもこの声で <whisper> を使いたい場合は、参照 WAV の 5–8 kHz を -3〜-4 dB だけ穏やかに抑えてからクローンすると改善しやすいです。")
    elif mid_sib or mid_breathy or high_centroid:
        avoid_tags.insert(1, {
            "tag": "<whisper> の長文・全文囲み（40文字以上）",
            "reason": "無声化と高域摩擦が積み上がり、中盤〜語尾がザラつき・別人化しやすい。",
            "substitute": "基本は <soft> / style にし、<whisper> は 5〜15 文字の短い決めフレーズ限定、または <whisper><slow> を使用。",
        })
        settings_hints.append("強いタグ（<emphasis> / <whisper>）を多用する場合は cfgScaleTag: 3.0〜3.5 の併用が安全です。")
    else:
        avoid_tags.append({
            "tag": "<whisper> の長文・全文囲み（40文字以上）",
            "reason": "良好な声質でも 40 文字超を丸ごと <whisper> で囲むと無声化が進みすぎる場合がある。",
            "substitute": "普段は <soft> / <soft><slow> / style をベースにし、決めフレーズ（5〜15文字）だけ <whisper> または <whisper><slow> を部分適用。",
        })
        settings_hints.append("14 kHz 広帯域＋低歯擦音のため、通常は既定の cfgScaleTag: 5.0 のままで安定します（<emphasis>/<forceful> を使う場合のみ 3.0 推奨）。")

    if is_low_register and bw_class == "14kHz":
        settings_hints.append("低〜中低音ボイスは <soft> / <whisper> 時に近接低域（60–180 Hz）が豊かに伸び、高域暴走しにくい好相性です。")

    if bw_class != "14kHz":
        settings_hints.append("VoiceDesign から参照 WAV を作り直す場合は、<soft> や <slow> 寄りの穏やかな発声（14 kHz 率 9/10）で生成・選抜すると広帯域の参照音声を得やすくなります。")

    return {
        "score": score,
        "grade": grade,
        "grade_label": grade_label,
        "bandwidth_class": bw_class,
        "voice_register": voice_register,
        "checks": checks,
        "recommended_tags": recommended_tags,
        "avoid_tags": avoid_tags,
        "settings_hints": settings_hints,
    }


def collect_wav_paths(inputs: list[str]) -> list[Path]:
    paths: list[Path] = []
    seen: set[Path] = set()
    for raw in inputs:
        p = Path(raw)
        if not p.exists():
            raise FileNotFoundError(f"パスが見つかりません: {p}")
        if p.is_dir():
            found = sorted(p.glob("*.wav"))
            if not found:
                raise FileNotFoundError(f"ディレクトリ内に .wav ファイルが見つかりません: {p}")
            for f in found:
                rp = f.resolve()
                if rp not in seen:
                    seen.add(rp)
                    paths.append(f)
        else:
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                paths.append(p)
    return paths


def analyze_file(path: Path) -> dict:
    sr, channels, full_dur_s, samples = read_wav_mono(path)
    metrics = analyze_samples(samples, sr, full_duration_s=full_dur_s)
    metrics["channels"] = channels
    diagnosis = diagnose_voice(metrics)
    return {
        "file": str(path),
        "name": path.name,
        "metrics": metrics,
        "diagnosis": diagnosis,
    }


def format_report(results: list[dict]) -> str:
    lines: list[str] = []
    for res in results:
        m = res["metrics"]
        d = res["diagnosis"]
        b = m["bands"]
        lines.append("=" * 72)
        lines.append(f"ファイル: {res['name']}  ({res['file']})")
        lines.append(f"総合判定: {d['grade_label']}  [スコア: {d['score']}/100]")
        lines.append(
            f"プロファイル: 帯域={d['bandwidth_class']} / 声域={d['voice_register']} / "
            f"{m['sample_rate']}Hz {m['channels']}ch {m['duration_s']:.1f}秒"
        )
        lines.append(
            f"主要指標: 歯擦音(4.5-8.5k)={b['sib45']:.1f}dB | 重心={m['centroid_hz']:.0f}Hz | "
            f"芯(180-500)={b['low']:.1f}dB / (60-500)={m['body_60_500_db']:.1f}dB | "
            f"平坦度={m['flatness_1_8k']:.4f} | F0={m['f0_med_hz']:.0f}Hz(IQR {m['f0_iqr_hz']:.0f})"
        )
        lines.append("")
        lines.append("【項目チェック】")
        for ck in d["checks"]:
            lines.append(f"  [{ck['status']:4s}] {ck['item']}: {ck['detail']}")
        lines.append("")
        lines.append("【おすすめ主力タグ】")
        for t in d["recommended_tags"]:
            lines.append(f"  + {t}")
        lines.append("")
        lines.append("【非推奨・要注意タグと代替案】")
        for av in d["avoid_tags"]:
            lines.append(f"  ! {av['tag']}")
            lines.append(f"      理由: {av['reason']}")
            lines.append(f"      代替: {av['substitute']}")
        if d["settings_hints"]:
            lines.append("")
            lines.append("【設定・運用ヒント】")
            for h in d["settings_hints"]:
                lines.append(f"  - {h}")
        lines.append("")

    if len(results) >= 2:
        ranked = sorted(
            results,
            key=lambda r: (
                r["diagnosis"]["score"],
                1 if r["diagnosis"]["bandwidth_class"] == "14kHz" else 0,
                -r["metrics"]["bands"]["sib45"],
            ),
            reverse=True,
        )
        lines.append("=" * 72)
        lines.append("【複数候補 比較ランキング（クローン参照音声としての推奨順）】")
        lines.append(
            f"{'順位':<4} {'ファイル':<28} {'判定':<4} {'点':>3} {'帯域':<7} "
            f"{'歯擦音':>7} {'重心':>6} {'平坦度':>7} {'F0':>5}"
        )
        lines.append("-" * 72)
        for idx, r in enumerate(ranked, 1):
            m = r["metrics"]
            d = r["diagnosis"]
            name = r["name"]
            if len(name) > 27:
                name = name[:24] + "..."
            lines.append(
                f"{idx:<4} {name:<28} {d['grade']:<4} {d['score']:>3} {d['bandwidth_class']:<7} "
                f"{m['bands']['sib45']:>6.1f}d {m['centroid_hz']:>5.0f}H {m['flatness_1_8k']:>7.4f} {m['f0_med_hz']:>4.0f}H"
            )
        lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="IroButa v5 クローン参照音声の音響特性とタグ適性を診断するツール（標準ライブラリのみ）"
    )
    p.add_argument(
        "inputs",
        nargs="+",
        help="診断する WAV ファイルまたはディレクトリ（例: outputs/voice_try01 や voices/narrator.wav）",
    )
    p.add_argument(
        "--json",
        action="store_true",
        help="診断結果を JSON 形式で出力する",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        wav_paths = collect_wav_paths(args.inputs)
        results = [analyze_file(p) for p in wav_paths]
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        print(format_report(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
