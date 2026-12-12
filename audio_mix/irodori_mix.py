#!/usr/bin/env python3
"""IroButa v5 Audio Mixing Helper: Mix TTS utterances with SFX & ambience WAVs.

Standard-library only (Python 3.10+). Supports 16/24/32-bit PCM and 32-bit IEEE float WAVs,
automatic 48kHz stereo conversion, active-RMS category leveling with max gain cap,
opt-in high-pass filtering with pre/post RMS attenuation warnings, utterance-gap SFX insertion,
ducked ambience overlays, binaural spatialization, simultaneous twin whispers, and soft peak limiting (-1.0 dBFS).
"""
from __future__ import annotations

import argparse
from array import array
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import wave
import zipfile

TARGET_SAMPLE_RATE = 48000
HPF_ATTENUATION_WARN_DB = 6.0

# Category presets relative to TTS active RMS (default TTS active RMS = -18.0 dBFS).
# Default hpf_hz is 0.0 (disabled) so low-frequency ASMR/foley assets (clock ticks, ear-cupping, bonten)
# are not silently attenuated; specify hpf_hz (e.g. 80.0 / 90.0) per track when cutting rumble/HVAC noise.
CATEGORIES: dict[str, dict[str, float | bool]] = {
    'action': {
        'rel_db': -8.0,      # Prominent action SE between utterances
        'peak_ceiling_db': -6.0,
        'max_gain_db': 24.0,
        'hpf_hz': 0.0,
    },
    'foley': {
        'rel_db': -16.0,     # Subtle foley (cloth, footsteps, rustling)
        'peak_ceiling_db': -10.0,
        'max_gain_db': 24.0,
        'hpf_hz': 0.0,
    },
    'ambience': {
        'rel_db': -22.0,     # Continuous background ambience under speech
        'peak_ceiling_db': -14.0,
        'max_gain_db': 24.0,
        'hpf_hz': 0.0,
    },
    'distant': {
        'rel_db': -28.0,     # Muffled / behind-door / distant background
        'peak_ceiling_db': -18.0,
        'max_gain_db': 24.0,
        'hpf_hz': 0.0,
    },
}

# Binaural / ASMR spatial presets (pan: -1.0=left, 0.0=center, +1.0=right)
SPATIAL_PRESETS: dict[str, dict[str, float]] = {
    'center': {'pan_start': 0.0, 'pan_end': 0.0, 'proximity': 0.0, 'distance_db': 0.0, 'far_lpf_hz': 0.0},
    'far_center': {'pan_start': 0.0, 'pan_end': 0.0, 'proximity': 0.0, 'distance_db': -4.5, 'far_lpf_hz': 4200.0},
    'left_mid': {'pan_start': -0.58, 'pan_end': -0.58, 'proximity': 0.40, 'distance_db': 0.0, 'far_lpf_hz': 0.0},
    'right_mid': {'pan_start': 0.58, 'pan_end': 0.58, 'proximity': 0.40, 'distance_db': 0.0, 'far_lpf_hz': 0.0},
    'left_close': {'pan_start': -0.82, 'pan_end': -0.82, 'proximity': 1.0, 'distance_db': 0.0, 'far_lpf_hz': 0.0},
    'right_close': {'pan_start': 0.82, 'pan_end': 0.82, 'proximity': 1.0, 'distance_db': 0.0, 'far_lpf_hz': 0.0},
    'move_center_to_right': {'pan_start': 0.0, 'pan_end': 0.80, 'proximity': 0.65, 'distance_db': 0.0, 'far_lpf_hz': 0.0},
    'move_center_to_left': {'pan_start': 0.0, 'pan_end': -0.80, 'proximity': 0.65, 'distance_db': 0.0, 'far_lpf_hz': 0.0},
    'move_right_to_left': {'pan_start': 0.85, 'pan_end': -0.85, 'proximity': 0.85, 'distance_db': 0.0, 'far_lpf_hz': 0.0},
    'move_left_to_right': {'pan_start': -0.85, 'pan_end': 0.85, 'proximity': 0.85, 'distance_db': 0.0, 'far_lpf_hz': 0.0},
}

SPATIAL_KEYS: frozenset[str] = frozenset({
    'preset',
    'pan_start',
    'pan_end',
    'proximity',
    'distance_db',
    'far_lpf_hz',
    'micro_motion',
    'proximity_eq',
})

# Lightweight short reverb presets for matching dry TTS voices to reverberant spaces (e.g. bathroom ASMR)
REVERB_PRESETS: dict[str, dict[str, float]] = {
    'none': {'wet': 0.0, 'rt60_s': 0.0, 'damping_hz': 4500.0, 'pre_delay_ms': 0.0},
    'room': {'wet': 0.10, 'rt60_s': 0.28, 'damping_hz': 4200.0, 'pre_delay_ms': 8.0},
    'bath': {'wet': 0.18, 'rt60_s': 0.55, 'damping_hz': 6200.0, 'pre_delay_ms': 10.0},
    'hall': {'wet': 0.24, 'rt60_s': 0.95, 'damping_hz': 3800.0, 'pre_delay_ms': 16.0},
}

REVERB_KEYS: frozenset[str] = frozenset({'preset', 'wet', 'rt60_s', 'damping_hz', 'pre_delay_ms'})
_SPATIAL_NOTE_RE = re.compile(r'\[空間\]\s*([A-Za-z0-9_]+)')


def extract_spatial_from_notes(notes: list[str] | None) -> str | None:
    """Extract the first valid SPATIAL_PRESETS name from '[空間] <preset>' notes."""
    if not notes:
        return None
    for note in notes:
        if not isinstance(note, str):
            continue
        m = _SPATIAL_NOTE_RE.search(note)
        if m and m.group(1) in SPATIAL_PRESETS:
            return m.group(1)
    return None


def parse_reverb_spec(spec: str | dict | None) -> dict[str, float] | None:
    """Validate and normalize a reverb preset name or custom parameter dict (idempotent)."""
    if spec is None:
        return None
    if isinstance(spec, str):
        if spec not in REVERB_PRESETS:
            raise ValueError(f'未対応のリバーブプリセットです: {spec}（選択可能: {", ".join(REVERB_PRESETS)}）')
        return dict(REVERB_PRESETS[spec])
    if isinstance(spec, dict):
        if not spec:
            raise ValueError('reverb オブジェクトが空です')
        unknown = sorted(set(spec.keys()) - REVERB_KEYS)
        if unknown:
            raise ValueError(
                f'reverb に未対応のキーがあります: {", ".join(unknown)}'
                f'（使用可能: {", ".join(sorted(REVERB_KEYS))}）'
            )
        preset_name = spec.get('preset', 'room')
        if not isinstance(preset_name, str) or preset_name not in REVERB_PRESETS:
            raise ValueError(
                f'未対応のリバーブプリセットです: {preset_name}（選択可能: {", ".join(REVERB_PRESETS)}）'
            )
        base = REVERB_PRESETS[preset_name]
        wet = _coerce_finite_float(spec.get('wet', base['wet']), 'reverb.wet')
        rt60_s = _coerce_finite_float(spec.get('rt60_s', base['rt60_s']), 'reverb.rt60_s')
        damping_hz = _coerce_finite_float(spec.get('damping_hz', base['damping_hz']), 'reverb.damping_hz')
        pre_delay_ms = _coerce_finite_float(spec.get('pre_delay_ms', base['pre_delay_ms']), 'reverb.pre_delay_ms')
        if not (0.0 <= wet <= 0.6):
            raise ValueError(f'reverb.wet は 0.0〜0.6 の範囲で指定してください: {wet}')
        if not (0.0 <= rt60_s <= 2.5):
            raise ValueError(f'reverb.rt60_s は 0.0〜2.5 の範囲で指定してください: {rt60_s}')
        if not (500.0 <= damping_hz <= 16000.0):
            raise ValueError(f'reverb.damping_hz は 500〜16000 の範囲で指定してください: {damping_hz}')
        if not (0.0 <= pre_delay_ms <= 60.0):
            raise ValueError(f'reverb.pre_delay_ms は 0〜60 の範囲で指定してください: {pre_delay_ms}')
        return {
            'wet': wet,
            'rt60_s': rt60_s,
            'damping_hz': damping_hz,
            'pre_delay_ms': pre_delay_ms,
        }
    raise ValueError(f'reverb にはプリセット名またはオブジェクトを指定してください: {spec!r}')


def _is_noop_reverb(cfg: dict[str, float] | None) -> bool:
    return cfg is None or cfg['wet'] <= 1e-5 or cfg['rt60_s'] <= 1e-4


def _coerce_finite_float(val: object, field_name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise ValueError(f'position.{field_name} には有限の数値を指定してください: {val!r}')
    return float(val)


def _default_micro_motion(pan_start: float, pan_end: float, proximity: float) -> float:
    if abs(pan_end - pan_start) > 1e-4:
        return 0.0
    return 0.045 * proximity if (proximity >= 0.3 and abs(pan_start) >= 0.4) else 0.0


def parse_spatial_spec(position: str | dict | None) -> dict[str, float | bool] | None:
    """Validate and normalize a spatial preset name or custom parameter dict (idempotent)."""
    if position is None:
        return None
    if isinstance(position, str):
        if position not in SPATIAL_PRESETS:
            raise ValueError(f'未対応の空間プリセットです: {position}（選択可能: {", ".join(SPATIAL_PRESETS)}）')
        base = SPATIAL_PRESETS[position]
        return {
            **base,
            'micro_motion': _default_micro_motion(base['pan_start'], base['pan_end'], base['proximity']),
            'proximity_eq': False,
        }
    if isinstance(position, dict):
        if not position:
            raise ValueError('position オブジェクトが空です')
        unknown = sorted(set(position.keys()) - SPATIAL_KEYS)
        if unknown:
            raise ValueError(
                f'position に未対応のキーがあります: {", ".join(unknown)}'
                f'（使用可能: {", ".join(sorted(SPATIAL_KEYS))}）'
            )
        preset_name = position.get('preset', 'center')
        if not isinstance(preset_name, str) or preset_name not in SPATIAL_PRESETS:
            raise ValueError(f'未対応の空間プリセットです: {preset_name}（選択可能: {", ".join(SPATIAL_PRESETS)}）')
        base = SPATIAL_PRESETS[preset_name]

        pan_start = _coerce_finite_float(position.get('pan_start', base['pan_start']), 'pan_start')
        if 'pan_end' in position:
            pan_end = _coerce_finite_float(position['pan_end'], 'pan_end')
        elif 'preset' in position:
            pan_end = base['pan_end']
        else:
            pan_end = pan_start
        proximity = _coerce_finite_float(position.get('proximity', base['proximity']), 'proximity')
        distance_db = _coerce_finite_float(position.get('distance_db', base['distance_db']), 'distance_db')
        far_lpf_hz = _coerce_finite_float(position.get('far_lpf_hz', base['far_lpf_hz']), 'far_lpf_hz')
        if far_lpf_hz < 0.0:
            raise ValueError(f'position.far_lpf_hz は 0 以上で指定してください: {far_lpf_hz}')

        proximity_eq = position.get('proximity_eq', False)
        if type(proximity_eq) is not bool:
            raise ValueError(f'position.proximity_eq には真偽値（true / false）を指定してください: {proximity_eq!r}')

        c_pan_start = max(-1.0, min(1.0, pan_start))
        c_pan_end = max(-1.0, min(1.0, pan_end))
        c_prox = max(0.0, min(1.0, proximity))

        if 'micro_motion' in position:
            raw_mm = _coerce_finite_float(position['micro_motion'], 'micro_motion')
            if raw_mm < 0.0 or raw_mm > 0.25:
                raise ValueError(f'position.micro_motion は 0.0〜0.25 の範囲で指定してください: {raw_mm}')
            micro_motion = 0.0 if abs(c_pan_end - c_pan_start) > 1e-4 else raw_mm
        else:
            micro_motion = _default_micro_motion(c_pan_start, c_pan_end, c_prox)

        return {
            'pan_start': c_pan_start,
            'pan_end': c_pan_end,
            'proximity': c_prox,
            'distance_db': distance_db,
            'far_lpf_hz': far_lpf_hz,
            'micro_motion': micro_motion,
            'proximity_eq': proximity_eq,
        }
    raise ValueError('position はプリセット名またはオブジェクトで指定してください')


def _is_noop_spatial(cfg: dict[str, float]) -> bool:
    return (
        abs(cfg['pan_start']) < 1e-4
        and abs(cfg['pan_end']) < 1e-4
        and cfg['proximity'] < 1e-4
        and abs(cfg['distance_db']) < 0.05
        and cfg['far_lpf_hz'] <= 0.0
        and cfg.get('micro_motion', 0.0) < 1e-5
    )


def _is_true_stereo(left: array, right: array) -> bool:
    """Detect whether L/R contain genuinely distinct stereo/binaural channels rather than dual-mono."""
    n = len(left)
    if n == 0 or n != len(right):
        return False
    stride = max(1, n // 4096)
    max_diff = 0.0
    diff_sq = 0.0
    sum_sq = 0.0
    for i in range(0, n, stride):
        lv = left[i]
        rv = right[i]
        d = abs(lv - rv)
        if d > max_diff:
            max_diff = d
        diff_sq += (lv - rv) * (lv - rv)
        sum_sq += lv * lv + rv * rv
    return max_diff > 1e-3 and diff_sq > 1e-4 * max(1e-12, sum_sq)


def _head_shadow_one_pole_beta(sr: int, shadow_mix: float) -> float:
    """Compute 1st-order LPF coefficient beta without comb-filtering; approaches exact 1.0 as shadow_mix -> 0."""
    if shadow_mix <= 1e-4:
        return 1.0
    # At shadow_mix=1.0 -> fc=1600Hz; as shadow_mix->0 -> omega->inf -> beta->1.0 smoothly
    omega = (2.0 * math.pi * 1600.0 / sr) / (shadow_mix ** 1.2)
    if omega >= 36.0:
        return 1.0
    return 1.0 - math.exp(-omega)


def _equal_power_binaural_gains(apan: float, max_ild_db: float) -> tuple[float, float]:
    """Compute equal-power-normalized near and far ear gains preserving ILD ratio and center loudness."""
    far_rel = db_to_lin(-apan * max_ild_db)
    near_gain = min(1.35, math.sqrt(2.0 / (1.0 + far_rel * far_rel)))
    return near_gain, near_gain * far_rel


def _apply_biquad(samples: array, b0: float, b1: float, b2: float, a1: float, a2: float) -> array:
    out = array('f', [0.0]) * len(samples)
    x1 = x2 = y1 = y2 = 0.0
    for i, x0 in enumerate(samples):
        y0 = b0 * x0 + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        out[i] = y0
        x2, x1 = x1, x0
        y2, y1 = y1, y0
    return out


def apply_lowpass_biquad(samples: array, sr: int, cutoff_hz: float, q: float = 0.707) -> array:
    if cutoff_hz <= 0.0 or cutoff_hz >= sr * 0.48 or not samples:
        return samples
    w0 = 2.0 * math.pi * cutoff_hz / sr
    cw = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q)
    b0 = (1.0 - cw) * 0.5
    b1 = 1.0 - cw
    b2 = b0
    a0 = 1.0 + alpha
    a1 = -2.0 * cw
    a2 = 1.0 - alpha
    return _apply_biquad(samples, b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


def apply_shelf_biquad(samples: array, sr: int, freq_hz: float, gain_db: float, *, high: bool = False, q: float = 0.707) -> array:
    if abs(gain_db) < 0.05 or freq_hz <= 0.0 or freq_hz >= sr * 0.48 or not samples:
        return samples
    amp = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * freq_hz / sr
    cw = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q)
    two_sqrt_a_alpha = 2.0 * math.sqrt(amp) * alpha
    if not high:
        b0 = amp * ((amp + 1.0) - (amp - 1.0) * cw + two_sqrt_a_alpha)
        b1 = 2.0 * amp * ((amp - 1.0) - (amp + 1.0) * cw)
        b2 = amp * ((amp + 1.0) - (amp - 1.0) * cw - two_sqrt_a_alpha)
        a0 = (amp + 1.0) + (amp - 1.0) * cw + two_sqrt_a_alpha
        a1 = -2.0 * ((amp - 1.0) + (amp + 1.0) * cw)
        a2 = (amp + 1.0) + (amp - 1.0) * cw - two_sqrt_a_alpha
    else:
        b0 = amp * ((amp + 1.0) + (amp - 1.0) * cw + two_sqrt_a_alpha)
        b1 = -2.0 * amp * ((amp - 1.0) + (amp + 1.0) * cw)
        b2 = amp * ((amp + 1.0) + (amp - 1.0) * cw - two_sqrt_a_alpha)
        a0 = (amp + 1.0) - (amp - 1.0) * cw + two_sqrt_a_alpha
        a1 = 2.0 * ((amp - 1.0) - (amp + 1.0) * cw)
        a2 = (amp + 1.0) - (amp - 1.0) * cw - two_sqrt_a_alpha
    return _apply_biquad(samples, b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


def apply_peaking_biquad(samples: array, sr: int, freq_hz: float, gain_db: float, q: float = 2.2) -> array:
    if abs(gain_db) < 0.05 or freq_hz <= 0.0 or freq_hz >= sr * 0.48 or not samples:
        return samples
    amp = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * freq_hz / sr
    cw = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q)
    b0 = 1.0 + alpha * amp
    b1 = -2.0 * cw
    b2 = 1.0 - alpha * amp
    a0 = 1.0 + alpha / amp
    a1 = -2.0 * cw
    a2 = 1.0 - alpha / amp
    return _apply_biquad(samples, b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


def _apply_distance_and_proximity_chain(
    samples: array,
    sr: int,
    dist_db: float,
    far_lpf: float,
    prox: float,
    *,
    proximity_eq: bool = False,
) -> array:
    out = array('f', samples)
    if far_lpf > 0.0:
        out = apply_lowpass_biquad(out, sr, far_lpf)
    if abs(dist_db) >= 0.05:
        dg = db_to_lin(dist_db)
        for i in range(len(out)):
            out[i] *= dg
    if proximity_eq and prox > 0.01:
        out = apply_shelf_biquad(out, sr, 180.0, 1.8 * prox, high=False)
        out = apply_shelf_biquad(out, sr, 9500.0, 1.0 * prox, high=True)
        out = apply_peaking_biquad(out, sr, 7400.0, -1.8 * prox, q=3.0)
    return out


def _add_subtle_early_reflections(
    out_l: array,
    out_r: array,
    mono: array,
    sr: int,
    prox: float,
    pan_bias: float = 0.0,
) -> None:
    """Add ultra-subtle, direction-aware short early reflections (-25 dB) to relieve in-head/back localization."""
    n = len(mono)
    if n == 0 or prox <= 0.01:
        return
    er_src = apply_lowpass_biquad(mono, sr, 3400.0, q=0.707)
    scale = 0.55 + 0.45 * prox
    far_er_atten = 1.0 - 0.35 * min(1.0, abs(pan_bias))
    primary_taps = ((int(sr * 0.0074), 0.038 * scale), (int(sr * 0.0136), -0.026 * scale))
    secondary_taps = (
        (int(sr * 0.0097), 0.036 * scale * far_er_atten),
        (int(sr * 0.0168), -0.024 * scale * far_er_atten),
    )
    if pan_bias >= 0.0:
        r_taps, l_taps = primary_taps, secondary_taps
    else:
        l_taps, r_taps = primary_taps, secondary_taps
    for d, g in l_taps:
        if 0 < d < n:
            for i in range(d, n):
                out_l[i] += er_src[i - d] * g
    for d, g in r_taps:
        if 0 < d < n:
            for i in range(d, n):
                out_r[i] += er_src[i - d] * g


def apply_binaural_spatial(
    left: array,
    right: array,
    sr: int,
    position: str | dict | None,
    *,
    micro_phase: float = 0.0,
) -> tuple[array, array]:
    """Render mono/stereo audio into binaural ASMR space using ITD, equal-power ILD, 1-pole head shadow, and proximity EQ."""
    cfg = parse_spatial_spec(position)
    if cfg is None or _is_noop_spatial(cfg):
        return left, right

    n = len(left)
    if n == 0:
        return left, right

    dist_db = float(cfg['distance_db'])
    far_lpf = float(cfg['far_lpf_hz'])
    prox = float(cfg['proximity'])
    pan_start = float(cfg['pan_start'])
    pan_end = float(cfg['pan_end'])
    micro_motion_cfg = float(cfg['micro_motion'])
    prox_eq = bool(cfg.get('proximity_eq', False))

    # Protect pre-recorded 2ch binaural/stereo assets from destructive mono collapse
    if _is_true_stereo(left, right):
        print(
            'WARNING: 2chステレオ素材に position が指定されました。'
            '元のバイノーラル位相を保護するためモノラル統合をスキップし、距離減衰・EQ・音量バランスのみ適用します。',
            file=sys.stderr,
        )
        out_l = _apply_distance_and_proximity_chain(left, sr, dist_db, far_lpf, prox, proximity_eq=prox_eq)
        out_r = _apply_distance_and_proximity_chain(right, sr, dist_db, far_lpf, prox, proximity_eq=prox_eq)
        if abs(pan_start) >= 0.01 or abs(pan_end) >= 0.01:
            inv_n = 1.0 / max(1, n - 1)
            moving_st = abs(pan_end - pan_start) > 1e-4
            if not moving_st:
                atten = db_to_lin(-abs(pan_start) * 6.0)
                if pan_start > 0.0:
                    for i in range(n):
                        out_l[i] *= atten
                else:
                    for i in range(n):
                        out_r[i] *= atten
            else:
                for b0 in range(0, n, 32):
                    b1 = min(n, b0 + 32)
                    t_mid = 0.5 - 0.5 * math.cos(math.pi * ((0.5 * (b0 + b1 - 1)) * inv_n))
                    pan_m = pan_start + (pan_end - pan_start) * t_mid
                    atten = db_to_lin(-abs(pan_m) * 6.0)
                    if pan_m >= 0.0:
                        for i in range(b0, b1):
                            out_l[i] *= atten
                    else:
                        for i in range(b0, b1):
                            out_r[i] *= atten
        return out_l, out_r

    # Mix dual-mono source to single buffer for point-source HRTF rendering
    mono = array('f', (0.5 * (left[i] + right[i]) for i in range(n)))
    mono = _apply_distance_and_proximity_chain(mono, sr, dist_db, far_lpf, prox, proximity_eq=prox_eq)

    if abs(pan_start) < 0.01 and abs(pan_end) < 0.01 and micro_motion_cfg < 1e-5:
        return mono, array('f', mono)

    # Optional near-ear frontal pinna presence (3.2 kHz boost), enabled only when proximity_eq=True
    has_pinna = prox_eq and prox > 0.01
    pinna_diff = (
        array('f', (b - m for m, b in zip(mono, apply_peaking_biquad(mono, sr, 3200.0, 2.2 * prox, q=1.2))))
        if has_pinna
        else None
    )

    # Max ITD ~ 0.60 ms (approx 29 samples at 48kHz)
    max_itd_samples = 0.00060 * sr
    # Max ILD ratio on far ear relative to near ear: up to 12.5 dB when close to ear
    max_ild_db = 8.0 + 4.5 * prox
    shadow_scale = 0.70 + 0.30 * prox
    pan_bias = 0.5 * (pan_start + pan_end)

    out_l = array('f', [0.0]) * n
    out_r = array('f', [0.0]) * n
    moving = abs(pan_end - pan_start) > 1e-4
    micro_motion_amp = 0.0 if moving else micro_motion_cfg

    # Fast path for static positioning without micro-motion: precompute all constants outside the sample loop
    if not moving and micro_motion_amp == 0.0:
        pan = pan_start
        apan = abs(pan)
        delay = apan * max_itd_samples
        near_gain, far_gain = _equal_power_binaural_gains(apan, max_ild_db)
        beta = _head_shadow_one_pole_beta(sr, min(1.0, apan * shadow_scale))
        lp_state = 0.0
        near_src = (
            array('f', (mono[i] + apan * pinna_diff[i] for i in range(n)))
            if pinna_diff is not None
            else mono
        )

        if pan >= 0.0:
            near_out, far_out = out_r, out_l
        else:
            near_out, far_out = out_l, out_r

        for i in range(n):
            near_out[i] = near_src[i] * near_gain
            src_pos = i - delay
            if src_pos <= 0.0:
                delayed = 0.0
            else:
                idx = int(src_pos)
                frac = src_pos - idx
                delayed = mono[idx] * (1.0 - frac) + mono[idx + 1] * frac if idx + 1 < n else mono[n - 1]
            lp_state += beta * (delayed - lp_state)
            far_out[i] = lp_state * far_gain
        _add_subtle_early_reflections(out_l, out_r, mono, sr, prox, pan_bias)
        return out_l, out_r

    # Moving or micro-motion trajectory path: 32-sample (~0.67ms) control-rate updates with per-sample smooth ITD
    inv_n = 1.0 / max(1, n - 1)
    micro_w = 2.0 * math.pi * 0.28 / sr
    lp_state = 0.0
    for b0 in range(0, n, 32):
        b1 = min(n, b0 + 32)
        if moving:
            t0 = 0.5 - 0.5 * math.cos(math.pi * (b0 * inv_n))
            t1 = 0.5 - 0.5 * math.cos(math.pi * (min(n - 1, b1) * inv_n))
            pan0 = pan_start + (pan_end - pan_start) * t0
            pan1 = pan_start + (pan_end - pan_start) * t1
        else:
            pan0 = max(-1.0, min(1.0, pan_start + micro_motion_amp * math.sin(micro_w * b0 + micro_phase)))
            pan1 = max(-1.0, min(1.0, pan_start + micro_motion_amp * math.sin(micro_w * min(n - 1, b1) + micro_phase)))
        d_pan = (pan1 - pan0) / max(1, b1 - b0)

        pan_mid = 0.5 * (pan0 + pan1)
        apan_mid = abs(pan_mid)
        near_g0, far_g0 = _equal_power_binaural_gains(abs(pan0), max_ild_db)
        near_g1, far_g1 = _equal_power_binaural_gains(abs(pan1), max_ild_db)
        inv_blk = 1.0 / max(1, b1 - b0)
        d_near_g = (near_g1 - near_g0) * inv_blk
        d_far_g = (far_g1 - far_g0) * inv_blk
        beta = _head_shadow_one_pole_beta(sr, min(1.0, apan_mid * shadow_scale))

        pan = pan0
        near_gain = near_g0
        far_gain = far_g0
        for i in range(b0, b1):
            apan = abs(pan)
            delay = apan * max_itd_samples
            src_pos = i - delay
            if src_pos <= 0.0:
                delayed = 0.0
            else:
                idx = int(src_pos)
                frac = src_pos - idx
                delayed = mono[idx] * (1.0 - frac) + mono[idx + 1] * frac if idx + 1 < n else mono[n - 1]
            lp_state += beta * (delayed - lp_state)
            near_val = mono[i] + apan * pinna_diff[i] if pinna_diff is not None else mono[i]
            near_sample = near_val * near_gain
            far_sample = lp_state * far_gain
            if pan >= 0.0:
                out_r[i] = near_sample
                out_l[i] = far_sample
            else:
                out_l[i] = near_sample
                out_r[i] = far_sample
            pan += d_pan
            near_gain += d_near_g
            far_gain += d_far_g

    _add_subtle_early_reflections(out_l, out_r, mono, sr, prox, pan_bias)
    return out_l, out_r


def _render_reverb_channel(
    src: array,
    sr: int,
    rt60_s: float,
    damping_hz: float,
    pre_delay_samples: int,
    comb_delays: tuple[int, ...],
    allpass_delay: int,
    out_len: int,
) -> array:
    """Lightweight damped parallel-comb + 1-stage allpass reverberator (wet signal only)."""
    n_src = len(src)
    wet_acc = [0.0] * out_len
    # 1-pole low-pass damping coefficient inside each comb feedback loop
    damp = math.exp(-2.0 * math.pi * min(damping_hz, 0.45 * sr) / sr)
    one_minus_damp = 1.0 - damp
    inv_combs = 1.0 / len(comb_delays)

    for d_len in comb_delays:
        d = max(8, d_len)
        fb = min(0.94, 10.0 ** (-3.0 * d / (rt60_s * sr)))
        buf = [0.0] * d
        filt = 0.0
        idx = 0
        for i in range(out_len):
            si = i - pre_delay_samples
            x = src[si] if 0 <= si < n_src else 0.0
            y = buf[idx]
            filt = y * one_minus_damp + filt * damp
            buf[idx] = x + filt * fb
            wet_acc[i] += y * inv_combs
            idx += 1
            if idx == d:
                idx = 0

    # 1-stage Schroeder allpass diffuser to smooth metallic comb resonances
    ap_d = max(8, allpass_delay)
    ap_buf = [0.0] * ap_d
    ap_g = 0.5
    ap_idx = 0
    out = array('f', [0.0]) * out_len
    for i in range(out_len):
        x = wet_acc[i]
        delayed = ap_buf[ap_idx]
        ap_buf[ap_idx] = x + delayed * ap_g
        out[i] = delayed - x * ap_g
        ap_idx += 1
        if ap_idx == ap_d:
            ap_idx = 0
    return out


def apply_short_reverb(
    left: array,
    right: array,
    sr: int,
    spec: str | dict | None,
    *,
    extra_tail_samples: int = 0,
) -> tuple[array, array]:
    """Blend lightweight stereo short reverb into (left, right), optionally extending by extra_tail_samples."""
    cfg = parse_reverb_spec(spec)
    if _is_noop_reverb(cfg) or len(left) == 0:
        return left, right
    assert cfg is not None
    wet_g = float(cfg['wet'])
    rt60_s = float(cfg['rt60_s'])
    damping_hz = float(cfg['damping_hz'])
    pre_delay = max(0, int(round(sr * float(cfg['pre_delay_ms']) / 1000.0)))
    n = len(left)
    out_len = n + max(0, extra_tail_samples)

    # Mutually prime comb delays scaled to sr (~23ms..38ms), with slight L/R stereo spread (+23 samples)
    scale = sr / 48000.0
    combs_l = tuple(max(16, int(round(d * scale))) for d in (1117, 1327, 1559, 1789))
    combs_r = tuple(max(16, int(round((d + 23) * scale))) for d in (1117, 1327, 1559, 1789))
    ap_l = max(16, int(round(241 * scale)))
    ap_r = max(16, int(round(263 * scale)))

    # Feed slightly cross-blended stereo input into L/R reverb tanks for natural room cohesion
    in_l = array('f', (0.75 * left[i] + 0.25 * right[i] for i in range(n)))
    in_r = array('f', (0.75 * right[i] + 0.25 * left[i] for i in range(n)))
    wet_l = _render_reverb_channel(in_l, sr, rt60_s, damping_hz, pre_delay, combs_l, ap_l, out_len)
    wet_r = _render_reverb_channel(in_r, sr, rt60_s, damping_hz, pre_delay, combs_r, ap_r, out_len)

    out_l = array('f', [0.0]) * out_len
    out_r = array('f', [0.0]) * out_len
    for i in range(n):
        out_l[i] = left[i] + wet_l[i] * wet_g
        out_r[i] = right[i] + wet_r[i] * wet_g
    for i in range(n, out_len):
        out_l[i] = wet_l[i] * wet_g
        out_r[i] = wet_r[i] * wet_g
    return out_l, out_r


def db_to_lin(db: float) -> float:
    return 10.0 ** (db / 20.0)


def lin_to_db(val: float) -> float:
    return 20.0 * math.log10(val) if val > 1e-9 else -99.9


def _decode_pcm_slice(
    pcm: bytes,
    fmt_tag: int,
    ch: int,
    sr: int,
    bits: int,
    label: str,
) -> tuple[int, int, array, array, str]:
    bps = bits // 8
    total_samples = len(pcm) // bps
    frames = total_samples // ch
    if fmt_tag == 1 and bits == 16:
        raw = array('h')
        raw.frombytes(pcm[: frames * ch * 2])
        if sys.byteorder != 'little':
            raw.byteswap()
        scale = 1.0 / 32768.0
        interleaved = array('f', (v * scale for v in raw))
        fmt_desc = f'{sr}Hz {ch}ch 16bit-PCM'
    elif fmt_tag == 1 and bits == 24:
        scale = 1.0 / 8388608.0
        mv = memoryview(pcm)
        interleaved = array('f', (
            int.from_bytes(mv[i : i + 3], 'little', signed=True) * scale
            for i in range(0, frames * ch * 3, 3)
        ))
        fmt_desc = f'{sr}Hz {ch}ch 24bit-PCM'
    elif fmt_tag == 1 and bits == 32:
        raw = array('i')
        raw.frombytes(pcm[: frames * ch * 4])
        if sys.byteorder != 'little':
            raw.byteswap()
        scale = 1.0 / 2147483648.0
        interleaved = array('f', (v * scale for v in raw))
        fmt_desc = f'{sr}Hz {ch}ch 32bit-PCM'
    elif fmt_tag == 3 and bits == 32:
        interleaved = array('f')
        interleaved.frombytes(pcm[: frames * ch * 4])
        if sys.byteorder != 'little':
            interleaved.byteswap()
        for idx, v in enumerate(interleaved):
            if not math.isfinite(v):
                interleaved[idx] = 0.0
        fmt_desc = f'{sr}Hz {ch}ch 32bit-float'
    else:
        raise ValueError(f'未対応のWAVビット深度/形式です (tag={fmt_tag}, bits={bits}): {label}')

    if ch == 1:
        left = interleaved
        right = array('f', interleaved)
    else:
        left = interleaved[0::2]
        right = interleaved[1::2]
    return sr, ch, left, right, fmt_desc


def _parse_wav_header_from_stream(fh, label: str) -> tuple[int, int, int, int, int, int]:
    """Read RIFF/WAVE headers without loading the full data payload.

    Returns (fmt_tag, ch, sr, bits, data_offset, data_size).
    """
    head = fh.read(12)
    if len(head) < 12 or head[:4] != b'RIFF' or head[8:12] != b'WAVE':
        raise ValueError(f'WAV形式ではありません: {label}')
    fmt_tag = ch = sr = bits = None
    data_offset = data_size = None
    pos = 12
    while True:
        hdr = fh.read(8)
        if len(hdr) < 8:
            break
        cid = hdr[:4]
        sz = struct.unpack_from('<I', hdr, 4)[0]
        body_pos = pos + 8
        if cid == b'fmt ':
            body = fh.read(sz)
            if len(body) >= 16:
                fmt_tag, ch, sr, _, _, bits = struct.unpack_from('<HHIIHH', body, 0)
                if fmt_tag == 0xFFFE and len(body) >= 40:
                    fmt_tag = struct.unpack_from('<H', body, 24)[0]
            if sz % 2:
                fh.seek(1, os.SEEK_CUR)
        elif cid == b'data':
            data_offset = body_pos
            data_size = sz
            break
        else:
            fh.seek(sz + (sz % 2), os.SEEK_CUR)
        pos = body_pos + sz + (sz % 2)
    if data_offset is None or data_size is None or fmt_tag is None or ch not in (1, 2) or not sr or not bits:
        raise ValueError(f'未対応のWAVフォーマットです（1ch/2chのPCMまたは32bit floatに対応）: {label}')
    return fmt_tag, ch, sr, bits, data_offset, data_size


def read_wav_bytes(
    data: bytes,
    label: str = '<memory>',
    *,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> tuple[int, int, array, array, str]:
    """Decode PCM (16/24/32-bit) or IEEE 32-bit float WAV into stereo float32 arrays (L, R)."""
    if len(data) < 44 or data[:4] != b'RIFF' or data[8:12] != b'WAVE':
        raise ValueError(f'WAV形式ではありません: {label}')
    pos = 12
    fmt_tag = ch = sr = bits = None
    pcm = None
    while pos + 8 <= len(data):
        cid = data[pos : pos + 4]
        sz = struct.unpack_from('<I', data, pos + 4)[0]
        body = data[pos + 8 : pos + 8 + sz]
        if cid == b'fmt ' and len(body) >= 16:
            fmt_tag, ch, sr, _, _, bits = struct.unpack_from('<HHIIHH', body, 0)
            if fmt_tag == 0xFFFE and len(body) >= 40:
                sub_tag = struct.unpack_from('<H', body, 24)[0]
                fmt_tag = sub_tag
        elif cid == b'data':
            pcm = body
        pos += 8 + sz + (sz % 2)
    if pcm is None or fmt_tag is None or ch not in (1, 2) or not sr or not bits:
        raise ValueError(f'未対応のWAVフォーマットです（1ch/2chのPCMまたは32bit floatに対応）: {label}')

    frame_bytes = (bits // 8) * ch
    total_frames = len(pcm) // frame_bytes
    f_start = max(0, min(total_frames, int(math.floor(start_sec * sr)))) if start_sec is not None else 0
    f_end = max(f_start, min(total_frames, int(math.ceil(end_sec * sr)))) if end_sec is not None else total_frames
    pcm_slice = pcm[f_start * frame_bytes : f_end * frame_bytes]
    return _decode_pcm_slice(pcm_slice, fmt_tag, ch, sr, bits, label)


def read_wav_file(
    path: Path,
    *,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> tuple[int, int, array, array, str]:
    """Read only the needed frame window of a WAV file from disk and decode to stereo float32."""
    if start_sec is None and end_sec is None:
        return read_wav_bytes(path.read_bytes(), str(path))
    with path.open('rb') as fh:
        fmt_tag, ch, sr, bits, data_offset, data_size = _parse_wav_header_from_stream(fh, str(path))
        frame_bytes = (bits // 8) * ch
        total_frames = data_size // frame_bytes
        f_start = max(0, min(total_frames, int(math.floor(start_sec * sr)))) if start_sec is not None else 0
        f_end = max(f_start, min(total_frames, int(math.ceil(end_sec * sr)))) if end_sec is not None else total_frames
        fh.seek(data_offset + f_start * frame_bytes)
        pcm_slice = fh.read((f_end - f_start) * frame_bytes)
    return _decode_pcm_slice(pcm_slice, fmt_tag, ch, sr, bits, str(path))


def _load_resampled_via_ffmpeg(
    path: Path,
    target_sr: int,
    *,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> tuple[array, array] | None:
    """Use external ffmpeg for fast polyphase resampling when available; return None on fallback."""
    ffmpeg_bin = shutil.which('ffmpeg')
    if not ffmpeg_bin:
        return None
    cmd = [ffmpeg_bin, '-v', 'error', '-nostdin']
    if start_sec is not None and start_sec > 0.0:
        cmd.extend(['-ss', f'{start_sec:.6f}'])
    cmd.extend(['-i', str(path)])
    if end_sec is not None:
        dur = max(0.0, end_sec - (start_sec or 0.0))
        cmd.extend(['-t', f'{dur:.6f}'])
    cmd.extend(['-ar', str(target_sr), '-ac', '2', '-f', 'f32le', 'pipe:1'])
    try:
        proc = subprocess.run(cmd, capture_output=True, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    raw = proc.stdout
    n_floats = (len(raw) // 8) * 2
    interleaved = array('f')
    interleaved.frombytes(raw[: n_floats * 4])
    if sys.byteorder != 'little':
        interleaved.byteswap()
    return interleaved[0::2], interleaved[1::2]


def resample_channel(samples: array, src_sr: int, dst_sr: int) -> array:
    if src_sr == dst_sr or not samples:
        return samples
    n_src = len(samples)
    n_dst = max(1, int(round(n_src * dst_sr / src_sr)))
    ratio = src_sr / dst_sr
    out = array('f', [0.0]) * n_dst
    last = n_src - 1
    for i in range(n_dst):
        pos = i * ratio
        idx = int(pos)
        if idx >= last:
            out[i] = samples[last]
        else:
            frac = pos - idx
            out[i] = samples[idx] * (1.0 - frac) + samples[idx + 1] * frac
    return out


def apply_hpf_1st_order(samples: array, sr: int, cutoff_hz: float) -> array:
    """Apply a lightweight 1st-order high-pass filter to remove low-frequency rumble."""
    if cutoff_hz <= 0.0 or not samples:
        return samples
    rc = 1.0 / (2.0 * math.pi * cutoff_hz)
    dt = 1.0 / sr
    alpha = rc / (rc + dt)
    out = array('f', [0.0]) * len(samples)
    prev_y = 0.0
    prev_x = samples[0]
    for i, x in enumerate(samples):
        y = alpha * (prev_y + x - prev_x)
        out[i] = y
        prev_y = y
        prev_x = x
    return out


def measure_levels(left: array, right: array, sr: int) -> dict[str, float]:
    """Compute Peak, overall RMS, active RMS (above -50dB or top energy frames), and max 200ms RMS."""
    n = len(left)
    if n == 0:
        return {'peak_db': -99.9, 'rms_db': -99.9, 'active_rms_db': -99.9, 'max_200ms_db': -99.9}

    # Subsample at ~12kHz for fast yet accurate RMS/peak measurement
    stride = max(1, sr // 12000)
    peak = 0.0
    sum_sq = 0.0
    count = 0
    win_samples = max(1, int(0.2 * sr / stride))
    win_energies: list[float] = []
    cur_sq = 0.0
    cur_cnt = 0

    for i in range(0, n, stride):
        lv = left[i]
        rv = right[i]
        al = abs(lv)
        ar = abs(rv)
        if al > peak:
            peak = al
        if ar > peak:
            peak = ar
        e = 0.5 * (lv * lv + rv * rv)
        sum_sq += e
        count += 1
        cur_sq += e
        cur_cnt += 1
        if cur_cnt >= win_samples:
            win_energies.append(cur_sq / cur_cnt)
            cur_sq = 0.0
            cur_cnt = 0
    if cur_cnt > 0:
        win_energies.append(cur_sq / cur_cnt)

    rms = math.sqrt(sum_sq / count) if count else 0.0
    max_win = math.sqrt(max(win_energies)) if win_energies else rms

    # Active RMS: average energy of 200ms windows within 20 dB of the loudest window
    if win_energies and max_win > 1e-9:
        gate = (max_win * db_to_lin(-20.0)) ** 2
        active_wins = [e for e in win_energies if e >= gate]
        active_rms = math.sqrt(sum(active_wins) / len(active_wins)) if active_wins else rms
    else:
        active_rms = rms

    return {
        'peak_db': round(lin_to_db(peak), 2),
        'rms_db': round(lin_to_db(rms), 2),
        'active_rms_db': round(lin_to_db(active_rms), 2),
        'max_200ms_db': round(lin_to_db(max_win), 2),
    }


def measure_channel_rms(left: array, right: array, sr: int) -> tuple[float, float]:
    """Return overall RMS (dBFS) for left and right channels individually."""
    n = len(left)
    if n == 0:
        return -99.9, -99.9
    stride = max(1, sr // 12000)
    sq_l = 0.0
    sq_r = 0.0
    cnt = 0
    for i in range(0, n, stride):
        lv = left[i]
        rv = right[i]
        sq_l += lv * lv
        sq_r += rv * rv
        cnt += 1
    if cnt == 0:
        return -99.9, -99.9
    return round(lin_to_db(math.sqrt(sq_l / cnt)), 2), round(lin_to_db(math.sqrt(sq_r / cnt)), 2)


def measure_timeline_rms(
    left: array,
    right: array,
    sr: int,
    chunk_seconds: float = 5.0,
) -> list[dict[str, float]]:
    """Measure combined-channel RMS and Peak in fixed time chunks for locating active SE regions."""
    n = len(left)
    if n == 0 or sr <= 0:
        return []
    if isinstance(chunk_seconds, bool) or not isinstance(chunk_seconds, (int, float)) or not math.isfinite(chunk_seconds) or chunk_seconds <= 0.0:
        raise ValueError(f'chunk_seconds は有限の正の数で指定してください: {chunk_seconds!r}')
    stride = max(1, sr // 12000)
    chunk_frames = max(1, int(round(sr * chunk_seconds)))
    bins: list[dict[str, float]] = []
    for start in range(0, n, chunk_frames):
        end = min(n, start + chunk_frames)
        sum_sq = 0.0
        peak = 0.0
        cnt = 0
        for i in range(start, end, stride):
            lv = left[i]
            rv = right[i]
            al = abs(lv)
            ar = abs(rv)
            if al > peak:
                peak = al
            if ar > peak:
                peak = ar
            sum_sq += 0.5 * (lv * lv + rv * rv)
            cnt += 1
        rms = math.sqrt(sum_sq / cnt) if cnt else 0.0
        bins.append({
            'start_s': round(start / sr, 2),
            'end_s': round(end / sr, 2),
            'rms_db': round(lin_to_db(rms), 1),
            'peak_db': round(lin_to_db(peak), 1),
        })
    return bins


def compute_category_gain(
    stats: dict[str, float],
    category: str,
    target_tts_rms_db: float,
    *,
    gain_offset_db: float = 0.0,
    max_gain_db: float | None = None,
) -> tuple[float, bool]:
    """Compute gain in dB for an SFX/ambience asset based on category preset and caps."""
    if category not in CATEGORIES:
        raise ValueError(f'未対応のカテゴリです: {category}（選択可能: {", ".join(CATEGORIES)}）')
    preset = CATEGORIES[category]
    target_rms = target_tts_rms_db + float(preset['rel_db']) + float(gain_offset_db)
    src_rms = stats['active_rms_db']
    if src_rms <= -95.0:
        return 0.0, False
    desired_gain = target_rms - src_rms
    cap = float(preset['max_gain_db']) if max_gain_db is None else float(max_gain_db)
    capped = False
    if desired_gain > cap:
        desired_gain = cap
        capped = True
    # Also respect peak ceiling so transients don't jump too loudly
    peak_ceiling = float(preset['peak_ceiling_db']) + float(gain_offset_db)
    if stats['peak_db'] + desired_gain > peak_ceiling:
        desired_gain = peak_ceiling - stats['peak_db']
    return round(desired_gain, 2), capped


def _parse_non_negative_hz(val: object, field_name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0.0:
        raise ValueError(f'{field_name} は 0 以上の有限な数値で指定してください: {val!r}')
    return float(val)


def _prepare_se_track_levels(
    left: array,
    right: array,
    sr: int,
    spec: dict,
    cat: str,
    target_tts_rms: float,
) -> tuple[array, array, dict[str, float], dict[str, float], float, float, float, bool, str | None]:
    """Validate category/HPF, apply optional HPF, compute gain, and emit attenuation warnings."""
    if cat not in CATEGORIES:
        raise ValueError(f'未対応のカテゴリです: {cat}（選択可能: {", ".join(CATEGORIES)}）')
    raw_stats = measure_levels(left, right, sr)
    hpf_hz = _parse_non_negative_hz(spec.get('hpf_hz', CATEGORIES[cat]['hpf_hz']), 'hpf_hz')
    if hpf_hz > 0:
        left = apply_hpf_1st_order(left, sr, hpf_hz)
        right = apply_hpf_1st_order(right, sr, hpf_hz)
        post_stats = measure_levels(left, right, sr)
    else:
        post_stats = raw_stats
    hpf_atten_db = (
        round(raw_stats['active_rms_db'] - post_stats['active_rms_db'], 2)
        if hpf_hz > 0 and raw_stats['active_rms_db'] > -90.0
        else 0.0
    )
    gain_db, capped = compute_category_gain(
        post_stats,
        cat,
        target_tts_rms,
        gain_offset_db=float(spec.get('gain_offset_db', 0.0)),
        max_gain_db=spec.get('max_gain_db'),
    )
    warn_msg: str | None = None
    if hpf_hz > 0 and hpf_atten_db >= HPF_ATTENUATION_WARN_DB:
        warn_msg = (
            f'{spec["wav"]}: HPF({hpf_hz:g}Hz) によりアクティブRMSが '
            f'{hpf_atten_db:.1f} dB 減衰しています'
            f'（{raw_stats["active_rms_db"]:.1f} -> {post_stats["active_rms_db"]:.1f} dB）。'
            '低域が主体のSEでは hpf_hz: 0 を検討してください'
        )
    return left, right, raw_stats, post_stats, hpf_hz, hpf_atten_db, gain_db, capped, warn_msg


def apply_fade(
    left: array,
    right: array,
    sr: int,
    fade_in_ms: int,
    fade_out_ms: int,
    *,
    length: int | None = None,
) -> None:
    n = len(left) if length is None else min(len(left), max(0, length))
    fi = min(n, max(0, int(sr * fade_in_ms / 1000)))
    fo = min(n, max(0, int(sr * fade_out_ms / 1000)))
    if fi > 0:
        inv = 1.0 / fi
        for i in range(fi):
            g = i * inv
            left[i] *= g
            right[i] *= g
    if fo > 0:
        inv = 1.0 / fo
        start = n - fo
        for i in range(fo):
            g = (fo - i) * inv
            left[start + i] *= g
            right[start + i] *= g


def fill_looped_buffer(
    src_l: array,
    src_r: array,
    span_len: int,
    sr: int,
    xfade_ms: int = 60,
) -> tuple[array, array]:
    """Repeat stereo buffers up to `span_len` with smooth crossfade at every loop seam."""
    buf_l = array('f', [0.0]) * span_len
    buf_r = array('f', [0.0]) * span_len
    src_len = len(src_l)
    if src_len == 0 or span_len <= 0:
        return buf_l, buf_r
    if src_len >= span_len:
        buf_l[:span_len] = src_l[:span_len]
        buf_r[:span_len] = src_r[:span_len]
        return buf_l, buf_r

    xfade = min(max(0, int(sr * xfade_ms / 1000)), src_len // 4)
    if xfade < 2:
        for i in range(span_len):
            idx_s = i % src_len
            buf_l[i] = src_l[idx_s]
            buf_r[i] = src_r[idx_s]
        return buf_l, buf_r

    stride = src_len - xfade
    first_end = min(span_len, src_len)
    buf_l[:first_end] = src_l[:first_end]
    buf_r[:first_end] = src_r[:first_end]

    pos = stride
    inv_xf = 1.0 / xfade
    while pos < span_len:
        ov_end = min(span_len - pos, xfade)
        for k in range(ov_end):
            w = k * inv_xf
            w_prev = 1.0 - w
            buf_l[pos + k] = buf_l[pos + k] * w_prev + src_l[k] * w
            buf_r[pos + k] = buf_r[pos + k] * w_prev + src_r[k] * w
        body_start = pos + xfade
        if body_start < span_len:
            copy_len = min(span_len - body_start, src_len - xfade)
            buf_l[body_start : body_start + copy_len] = src_l[xfade : xfade + copy_len]
            buf_r[body_start : body_start + copy_len] = src_r[xfade : xfade + copy_len]
        pos += stride
    return buf_l, buf_r


def slice_audio(left: array, right: array, sr: int, start_ms: int | None, end_ms: int | None) -> tuple[array, array]:
    n = len(left)
    a = max(0, int(sr * start_ms / 1000)) if start_ms is not None else 0
    b = min(n, int(sr * end_ms / 1000)) if end_ms is not None else n
    if a >= b:
        return array('f'), array('f')
    return left[a:b], right[a:b]


def write_stereo_wav16(path: Path, left: array, right: array, sr: int, ceiling_db: float = -1.0) -> dict[str, float]:
    """Soft-limit at ceiling_db and write 16-bit PCM stereo WAV."""
    ceiling = db_to_lin(ceiling_db)
    knee = ceiling * 0.85
    n = len(left)
    pcm = array('h', [0]) * (n * 2)
    peak_out = 0.0
    limited_samples = 0

    def soft_limit(x: float) -> float:
        nonlocal limited_samples
        ax = abs(x)
        if ax <= knee:
            return x
        limited_samples += 1
        # Smooth tanh saturation from knee to ceiling
        excess = (ax - knee) / max(1e-6, (ceiling - knee))
        y = knee + (ceiling - knee) * math.tanh(excess)
        return y if x >= 0.0 else -y

    for i in range(n):
        lv = soft_limit(left[i])
        rv = soft_limit(right[i])
        al = abs(lv)
        ar = abs(rv)
        if al > peak_out:
            peak_out = al
        if ar > peak_out:
            peak_out = ar
        pcm[i * 2] = max(-32768, min(32767, int(round(lv * 32767.0))))
        pcm[i * 2 + 1] = max(-32768, min(32767, int(round(rv * 32767.0))))

    if sys.byteorder != 'little':
        pcm.byteswap()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as output_file, wave.open(output_file, 'wb') as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(sr)
        out.writeframes(pcm.tobytes())
    return {
        'duration_seconds': round(n / sr, 3),
        'output_peak_db': round(lin_to_db(peak_out), 2),
        'limited_samples': limited_samples,
    }


def init_plan(plan_path: Path, run_dir: Path, scenario_path: Path | None = None, overwrite: bool = False) -> int:
    plan_path = plan_path.expanduser().resolve()
    if plan_path.exists() and not overwrite:
        raise FileExistsError(f'出力先が既に存在します（上書きする場合は --overwrite）: {plan_path}')
    run_dir = run_dir.expanduser().resolve()
    seg_zip = run_dir / 'segments.zip'
    plan_json = run_dir / 'plan.json'
    if not seg_zip.is_file():
        raise FileNotFoundError(f'segments.zip が見つかりません: {seg_zip}')
    if not plan_json.is_file():
        raise FileNotFoundError(f'plan.json が見つかりません: {plan_json}')

    cli_plan = json.loads(plan_json.read_text(encoding='utf-8'))
    notes_map: dict[str, list[str]] = {}
    if scenario_path is not None:
        sc = json.loads(scenario_path.expanduser().resolve().read_text(encoding='utf-8'))
        for row in sc.get('segments', []):
            if isinstance(row, dict) and row.get('id') and row.get('notes'):
                notes_map[row['id']] = list(row['notes'])

    with zipfile.ZipFile(seg_zip, 'r') as zf:
        zip_files = [name for name in zf.namelist() if name.startswith('audio/') and name.endswith('.wav')]

    utterances = []
    auto_spatial_count = 0
    for req in cli_plan.get('requests', []):
        uid = req['id']
        sid = req.get('segment_id', uid)
        is_final_part = int(req.get('part_index', 1)) == int(req.get('part_count', 1))
        # CLI filenames end with the fingerprint and take ID after the full utterance ID.
        matched = next((f for f in zip_files
                        if f.removeprefix('audio/').removesuffix('.wav').rsplit('_', 2)[0] == uid), None)
        if matched is None:
            raise FileNotFoundError(f'segments.zip 内に発話 {uid} のWAVが見つかりません')
        entry: dict = {
            'id': uid,
            'file': matched,
            'pause_after_ms': int(req.get('pause_after_ms', 280)),
        }
        if sid in notes_map:
            auto_pos = extract_spatial_from_notes(notes_map[sid])
            if auto_pos is not None:
                entry['position'] = auto_pos
                auto_spatial_count += 1
        if is_final_part and sid in notes_map:
            entry['notes'] = notes_map[sid]
            entry['insert_after'] = []
        utterances.append(entry)

    try:
        rel_zip = Path(os.path.relpath(seg_zip, plan_path.parent)).as_posix()
    except ValueError:
        rel_zip = str(seg_zip)

    mix_doc = {
        'target_tts_rms_db': -18.0,
        'sample_rate': TARGET_SAMPLE_RATE,
        'segments_zip': rel_zip,
        'leading_pause_ms': int(cli_plan.get('execution', {}).get('leading_pause_ms', 0)),
        'trailing_pause_ms': int(cli_plan.get('execution', {}).get('trailing_pause_ms', 0)),
        'utterances': utterances,
        'overlays': [],
    }
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(json.dumps(mix_doc, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    pos_msg = f', {auto_spatial_count} spatial positions auto-applied' if auto_spatial_count else ''
    print(f'MIX_PLAN_READY {plan_path} ({len(utterances)} utterances{pos_msg})')
    return 0


def inspect_wavs(paths: list[Path], target_tts_rms_db: float, chunk_seconds: float = 5.0) -> int:
    for raw in paths:
        p = raw.expanduser().resolve()
        sr, ch, left, right, desc = read_wav_file(p)
        stats = measure_levels(left, right, sr)
        dur = len(left) / sr
        print(f'=== {p.name} ({desc}, {dur:.2f}s) ===')
        print(f'  Peak: {stats["peak_db"]:6.1f} dB | RMS: {stats["rms_db"]:6.1f} dB | ActiveRMS: {stats["active_rms_db"]:6.1f} dB')
        if ch == 2:
            l_db, r_db = measure_channel_rms(left, right, sr)
            if abs(l_db - r_db) >= 6.0:
                print(f'  L/Rバランス: L {l_db:6.1f} dB / R {r_db:6.1f} dB（片耳寄り素材・両ch合算で計測）')
        rec = []
        for cat in CATEGORIES:
            g, capped = compute_category_gain(stats, cat, target_tts_rms_db)
            tag = '(上限到達)' if capped else ''
            rec.append(f'{cat}: {g:+.1f}dB{tag}')
        print(f'  推奨ゲイン (TTS={target_tts_rms_db:g}dB基準): ' + ' / '.join(rec))
        timeline = measure_timeline_rms(left, right, sr, chunk_seconds=chunk_seconds)
        if timeline:
            max_bin_rms = max(b['rms_db'] for b in timeline)
            active_floor = max(-60.0, max_bin_rms - 15.0)
            active_ranges: list[list[float]] = []
            for b in timeline:
                if b['rms_db'] >= active_floor and max_bin_rms > -85.0:
                    if active_ranges and abs(active_ranges[-1][1] - b['start_s']) < 1e-3:
                        active_ranges[-1][1] = b['end_s']
                    else:
                        active_ranges.append([b['start_s'], b['end_s']])
            if active_ranges:
                spans_str = ', '.join(f'{a:.1f}s-{b:.1f}s' for a, b in active_ranges)
                print(f'  アクティブ区間目安 (>={active_floor:.1f} dB): {spans_str}')
            print(f'  エネルギー分布 ({chunk_seconds:g}秒刻み・両ch合算RMS):')
            for b in timeline:
                bar_len = max(0, min(16, int(round((b['rms_db'] + 72.0) / 4.5))))
                bar = '#' * bar_len
                print(f'    {b["start_s"]:5.1f}-{b["end_s"]:5.1f}s: {b["rms_db"]:6.1f} dB (Peak {b["peak_db"]:6.1f}) {bar}')
    return 0


def run_mix(plan_path: Path, out_path: Path | None, *, dry_run: bool = False, use_ffmpeg: bool = True) -> int:
    if not dry_run:
        if out_path is None:
            raise ValueError('書き出し先 --out <出力.wav> を指定してください')
        out_path = out_path.expanduser().absolute()
        if out_path.exists() or out_path.is_symlink():
            raise FileExistsError(f'出力先が既に存在します。別のWAVファイル名を指定してください: {out_path}')

    plan_path = plan_path.expanduser().resolve()
    base_dir = plan_path.parent
    plan = json.loads(plan_path.read_text(encoding='utf-8'))

    sr = int(plan.get('sample_rate', TARGET_SAMPLE_RATE))
    target_tts_rms = float(plan.get('target_tts_rms_db', -18.0))
    explicit_tts_gain = plan.get('tts_gain_db')
    sim_tts_atten_db = _coerce_finite_float(
        plan.get('simultaneous_tts_atten_db', -2.0),
        'simultaneous_tts_atten_db',
    )
    if sim_tts_atten_db > 0.0:
        raise ValueError(f'simultaneous_tts_atten_db は 0.0 以下で指定してください: {sim_tts_atten_db}')
    master_reverb_spec = plan.get('reverb')
    master_reverb_cfg = parse_reverb_spec(master_reverb_spec) if master_reverb_spec is not None else None
    utterances = plan.get('utterances', [])
    if not utterances:
        raise ValueError('utterances が空です')

    seg_zip_rel = plan.get('segments_zip')
    zf = zipfile.ZipFile((base_dir / seg_zip_rel).resolve(), 'r') if seg_zip_rel else None

    def load_audio_source(
        spec_path: str,
        from_zip: bool = False,
        *,
        trim_start_ms: int | None = None,
        trim_end_ms: int | None = None,
        max_duration_s: float | None = None,
        skip_resample: bool = False,
    ) -> tuple[array, array, int, str]:
        start_sec = max(0.0, trim_start_ms / 1000.0) if trim_start_ms is not None else None
        end_sec = max(0.0, trim_end_ms / 1000.0) if trim_end_ms is not None else None
        if max_duration_s is not None and max_duration_s > 0.0:
            cap_end = (start_sec or 0.0) + max_duration_s
            end_sec = min(end_sec, cap_end) if end_sec is not None else cap_end
        if start_sec is not None and end_sec is not None and end_sec <= start_sec:
            return array('f'), array('f'), sr, f'{sr}Hz 2ch empty'

        if from_zip and zf is not None:
            src_sr, _, l_arr, r_arr, desc = read_wav_bytes(
                zf.read(spec_path), spec_path, start_sec=start_sec, end_sec=end_sec
            )
            if src_sr != sr and not skip_resample:
                l_arr = resample_channel(l_arr, src_sr, sr)
                r_arr = resample_channel(r_arr, src_sr, sr)
                desc += f' -> {sr}Hz'
                return l_arr, r_arr, sr, desc
            return l_arr, r_arr, src_sr, desc

        p = Path(spec_path).expanduser()
        if not p.is_absolute():
            p = (base_dir / p).resolve()
        if not skip_resample and use_ffmpeg:
            with p.open('rb') as fh:
                fmt_tag, ch, src_sr, bits, _, _ = _parse_wav_header_from_stream(fh, str(p))
            if src_sr != sr:
                ff = _load_resampled_via_ffmpeg(p, sr, start_sec=start_sec, end_sec=end_sec)
                if ff is not None:
                    fmt_name = '32bit-float' if (fmt_tag == 3 and bits == 32) else f'{bits}bit-PCM'
                    return ff[0], ff[1], sr, f'{src_sr}Hz {ch}ch {fmt_name} -> {sr}Hz (ffmpeg)'
        src_sr, _, l_arr, r_arr, desc = read_wav_file(p, start_sec=start_sec, end_sec=end_sec)
        if src_sr != sr and not skip_resample:
            l_arr = resample_channel(l_arr, src_sr, sr)
            r_arr = resample_channel(r_arr, src_sr, sr)
            desc += f' -> {sr}Hz'
            return l_arr, r_arr, sr, desc
        if src_sr != sr and skip_resample:
            desc += f' (dry-run native {src_sr}Hz -> {sr}Hz)'
        return l_arr, r_arr, src_sr, desc

    try:
        # 1. Load all TTS utterances and measure overall TTS active RMS
        loaded_utts = []
        all_tts_rms_vals = []
        for u in utterances:
            l_arr, r_arr, u_sr, desc = load_audio_source(
                u['file'],
                from_zip=(zf is not None and not Path(u['file']).is_absolute()),
                skip_resample=dry_run,
            )
            stats = measure_levels(l_arr, r_arr, u_sr)
            if stats['active_rms_db'] > -90.0:
                all_tts_rms_vals.append(stats['active_rms_db'])
            loaded_utts.append((u, l_arr, r_arr, u_sr, stats, desc))

        avg_tts_rms = sum(all_tts_rms_vals) / len(all_tts_rms_vals) if all_tts_rms_vals else target_tts_rms
        tts_gain_db = float(explicit_tts_gain) if explicit_tts_gain is not None else round(target_tts_rms - avg_tts_rms, 2)
        tts_gain_lin = db_to_lin(tts_gain_db)

        # 2. Build main timeline (utterances + inserted SEs + pauses/overlaps) and record utterance spans
        timeline_items: list[tuple[str, str, int, int, array | None, array | None, float]] = []
        cursor = max(0, int(sr * int(plan.get('leading_pause_ms', 0)) / 1000))
        sequential_frontier = cursor
        max_audio_end = cursor
        utt_spans: dict[str, tuple[int, int]] = {}
        speech_regions: list[tuple[int, int]] = []
        se_reports = []
        mix_warnings: list[str] = []
        utt_positions: dict[str, str | dict] = {}
        utt_reverbs: dict[str, str | dict] = {}
        overlap_reports: list[dict[str, object]] = []

        for idx, (u, l_arr, r_arr, u_sr, _, _) in enumerate(loaded_utts):
            uid = u['id']
            u_gain_offset_db = (
                _coerce_finite_float(u['gain_offset_db'], f'{uid}.gain_offset_db')
                if 'gain_offset_db' in u
                else 0.0
            )
            u_gain_lin = tts_gain_lin * db_to_lin(u_gain_offset_db)

            sync_id = u.get('sync_with_id')
            offset_ms = (
                _coerce_finite_float(u['start_offset_ms'], f'{uid}.start_offset_ms')
                if 'start_offset_ms' in u
                else 0.0
            )
            offset_frames = int(round(sr * offset_ms / 1000.0))
            if sync_id is not None:
                if not isinstance(sync_id, str) or sync_id not in utt_spans:
                    raise ValueError(
                        f'発話 {uid} の sync_with_id が見つかりません（先に定義された発話IDを指定してください）: {sync_id!r}'
                    )
                start_frame = utt_spans[sync_id][0] + offset_frames
            else:
                start_frame = cursor + offset_frames
            if start_frame < 0:
                raise ValueError(f'発話 {uid} の開始位置が 0 秒未満になります（start_offset_ms={offset_ms}）')

            pos_spec = u.get('position') if 'position' in u else u.get('spatial')
            if pos_spec is not None:
                parsed_pos = parse_spatial_spec(pos_spec)
                utt_positions[uid] = pos_spec
                if not dry_run and parsed_pos is not None:
                    # Golden-angle phase offset per utterance prevents lockstep swaying when whispers overlap
                    phase = (idx * 2.399963229728653) % (2.0 * math.pi)
                    l_arr, r_arr = apply_binaural_spatial(l_arr, r_arr, sr, parsed_pos, micro_phase=phase)
            if not dry_run and len(l_arr) > 0:
                apply_fade(l_arr, r_arr, sr, 5, 5)

            utt_len_at_sr = len(l_arr) if u_sr == sr else int(round(len(l_arr) * sr / u_sr))
            end_frame = start_frame + utt_len_at_sr

            # Optional per-utterance reverb override (e.g. room -> bath scene transition)
            u_rev_spec = u.get('reverb')
            if u_rev_spec is not None:
                parsed_u_rev = parse_reverb_spec(u_rev_spec)
                utt_reverbs[uid] = u_rev_spec
                if not dry_run and not _is_noop_reverb(parsed_u_rev):
                    assert parsed_u_rev is not None
                    tail_smp = int(round(min(1.5, parsed_u_rev['rt60_s'] * 1.2) * sr))
                    l_arr, r_arr = apply_short_reverb(l_arr, r_arr, sr, parsed_u_rev, extra_tail_samples=tail_smp)

            for prev_id, (p_st, p_en) in utt_spans.items():
                if start_frame < p_en and end_frame > p_st:
                    overlap_reports.append({
                        'id': uid,
                        'overlaps_with': prev_id,
                        'start_seconds': round(start_frame / sr, 3),
                        'end_seconds': round(end_frame / sr, 3),
                    })
            utt_spans[uid] = (start_frame, end_frame)
            speech_regions.append((start_frame, end_frame))
            render_end = start_frame + (len(l_arr) if not dry_run else utt_len_at_sr)
            timeline_items.append(('tts', uid, start_frame, render_end, l_arr, r_arr, u_gain_lin))
            max_audio_end = max(max_audio_end, render_end)
            local_cursor = end_frame

            inserts = u.get('insert_after') or []
            if inserts:
                for ins in inserts:
                    cat = ins.get('category', 'action')
                    pre_ms = int(ins.get('pre_gap_ms', 200))
                    post_ms = int(ins.get('post_gap_ms', 250))
                    se_pos = ins.get('position') if 'position' in ins else ins.get('spatial')
                    parsed_se_pos = parse_spatial_spec(se_pos) if se_pos is not None else None
                    se_l, se_r, se_sr, se_desc = load_audio_source(
                        ins['wav'],
                        from_zip=False,
                        trim_start_ms=ins.get('trim_start_ms'),
                        trim_end_ms=ins.get('trim_end_ms'),
                        skip_resample=dry_run,
                    )
                    se_l, se_r, raw_stats, se_stats, hpf_hz, hpf_atten_db, gain_db, capped, warn_msg = _prepare_se_track_levels(
                        se_l, se_r, se_sr, ins, cat, target_tts_rms
                    )
                    if not dry_run:
                        apply_fade(se_l, se_r, sr, int(ins.get('fade_in_ms', 30)), int(ins.get('fade_out_ms', 50)))
                        g_lin = db_to_lin(gain_db)
                        for i in range(len(se_l)):
                            se_l[i] *= g_lin
                            se_r[i] *= g_lin
                        if parsed_se_pos is not None:
                            se_l, se_r = apply_binaural_spatial(se_l, se_r, sr, parsed_se_pos)

                    se_len_at_sr = len(se_l) if se_sr == sr else int(round(len(se_l) * sr / se_sr))
                    local_cursor += max(0, int(sr * pre_ms / 1000))
                    se_start = local_cursor
                    se_end = local_cursor + se_len_at_sr
                    timeline_items.append(('se', ins['wav'], se_start, se_end, se_l, se_r, 1.0))
                    local_cursor = se_end + max(0, int(sr * post_ms / 1000))
                    max_audio_end = max(max_audio_end, local_cursor)
                    se_entry = {
                        'type': 'insert_after',
                        'after_id': uid,
                        'wav': ins['wav'],
                        'format': se_desc,
                        'category': cat,
                        'hpf_hz': hpf_hz,
                        'source_raw_active_rms_db': raw_stats['active_rms_db'],
                        'source_active_rms_db': se_stats['active_rms_db'],
                        'applied_gain_db': gain_db,
                        'gain_capped': capped,
                        'duration_seconds': round(se_len_at_sr / sr, 3),
                    }
                    if hpf_hz > 0:
                        se_entry['hpf_attenuation_db'] = hpf_atten_db
                    if warn_msg is not None:
                        se_entry['hpf_warning'] = warn_msg
                        mix_warnings.append(warn_msg)
                        print(f'WARNING: {warn_msg}', file=sys.stderr)
                    if se_pos is not None:
                        se_entry['position'] = se_pos
                    se_reports.append(se_entry)
                if idx < len(loaded_utts) - 1:
                    sequential_frontier = max(sequential_frontier, local_cursor)
                    cursor = sequential_frontier
            else:
                if idx < len(loaded_utts) - 1:
                    pause_ms = _coerce_finite_float(u.get('pause_after_ms', 280), f'{uid}.pause_after_ms')
                    pause_frames = int(round(sr * pause_ms / 1000.0))
                    next_pos = local_cursor + pause_frames
                    if next_pos < 0:
                        raise ValueError(f'発話 {uid} の pause_after_ms により次の開始位置が 0 秒未満になります: {pause_ms}ms')
                    if pause_frames < 0:
                        cursor = next_pos
                    else:
                        sequential_frontier = max(sequential_frontier, next_pos)
                        cursor = sequential_frontier

        total_frames = max_audio_end + max(0, int(sr * int(plan.get('trailing_pause_ms', 0)) / 1000))

        # 3. Prepare overlays (ambience / background tracks) — decode only up to needed span length
        overlay_tracks = []
        for ov in plan.get('overlays', []):
            cat = ov.get('category', 'ambience')
            start_id = ov.get('start_id')
            end_id = ov.get('end_id')
            if start_id and start_id not in utt_spans:
                raise ValueError(f'overlays.start_id が見つかりません: {start_id}')
            if end_id and end_id not in utt_spans:
                raise ValueError(f'overlays.end_id が見つかりません: {end_id}')
            ov_start = utt_spans[start_id][0] if start_id else 0
            ov_end = utt_spans[end_id][1] if end_id else total_frames
            if ov_end <= ov_start:
                raise ValueError(f'overlay 区間が不正です: {start_id} .. {end_id}')

            needed_span_s = (ov_end - ov_start) / sr + 0.1
            ov_l, ov_r, ov_sr, ov_desc = load_audio_source(
                ov['wav'],
                from_zip=False,
                trim_start_ms=ov.get('trim_start_ms'),
                trim_end_ms=ov.get('trim_end_ms'),
                max_duration_s=needed_span_s,
                skip_resample=dry_run,
            )
            ov_l, ov_r, ov_raw_stats, ov_stats, hpf_hz, ov_hpf_atten_db, gain_db, capped, warn_msg = _prepare_se_track_levels(
                ov_l, ov_r, ov_sr, ov, cat, target_tts_rms
            )
            duck_db = float(ov.get('duck_db', -4.0 if cat == 'ambience' else 0.0))
            overlay_tracks.append((ov, ov_start, ov_end, ov_l, ov_r, gain_db, duck_db))
            ov_entry: dict[str, object] = {
                'type': 'overlay',
                'span': f'{start_id or "START"}..{end_id or "END"}',
                'wav': ov['wav'],
                'format': ov_desc,
                'category': cat,
                'hpf_hz': hpf_hz,
                'source_raw_active_rms_db': ov_raw_stats['active_rms_db'],
                'source_active_rms_db': ov_stats['active_rms_db'],
                'applied_gain_db': gain_db,
                'duck_db': duck_db,
                'gain_capped': capped,
                'span_seconds': round((ov_end - ov_start) / sr, 3),
            }
            if hpf_hz > 0:
                ov_entry['hpf_attenuation_db'] = ov_hpf_atten_db
            if warn_msg is not None:
                ov_entry['hpf_warning'] = warn_msg
                mix_warnings.append(warn_msg)
                print(f'WARNING: {warn_msg}', file=sys.stderr)
            se_reports.append(ov_entry)

        report: dict[str, object] = {
            'status': 'dry_run_ok' if dry_run else 'mixed',
            'sample_rate': sr,
            'channels': 2,
            'utterance_count': len(loaded_utts),
            'measured_tts_active_rms_db': round(avg_tts_rms, 2),
            'target_tts_rms_db': target_tts_rms,
            'applied_tts_gain_db': tts_gain_db,
            'total_duration_seconds': round(total_frames / sr, 3),
            'tracks': se_reports,
        }
        if mix_warnings:
            report['warnings'] = mix_warnings
        if utt_positions:
            report['utterance_positions'] = utt_positions
        if master_reverb_spec is not None:
            report['reverb'] = master_reverb_spec
        if utt_reverbs:
            report['utterance_reverbs'] = utt_reverbs
        if overlap_reports:
            report['utterance_overlaps'] = overlap_reports
            report['simultaneous_tts_atten_db'] = sim_tts_atten_db
        if dry_run:
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        assert out_path is not None

        # 4. Render master stereo float32 buffer (TTS first, simultaneous-speech headroom, optional master reverb, then SE/overlays)
        mix_l = array('f', [0.0]) * total_frames
        mix_r = array('f', [0.0]) * total_frames

        for kind, _, st, en, l_arr, r_arr, item_g in timeline_items:
            if kind != 'tts' or l_arr is None or r_arr is None:
                continue
            lim = min(en - st, total_frames - st)
            for i in range(lim):
                mix_l[st + i] += l_arr[i] * item_g
                mix_r[st + i] += r_arr[i] * item_g

        if overlap_reports and sim_tts_atten_db < -0.05 and total_frames > 0:
            step = max(1, sr // 100)  # 10ms block
            n_blocks = (total_frames + step - 1) // step + 1
            counts = [0] * n_blocks
            for sp_a, sp_b in speech_regions:
                if sp_a < sp_b:
                    ba = sp_a // step
                    bb = min(n_blocks - 1, (sp_b - 1) // step)
                    for bi in range(ba, bb + 1):
                        counts[bi] += 1
            sim_env = [1.0] * (n_blocks + 1)
            cur = 1.0
            for bi in range(n_blocks):
                c = counts[bi]
                target = db_to_lin(sim_tts_atten_db * math.log2(c)) if c >= 2 else 1.0
                alpha = 0.25 if target < cur else 0.10
                cur = cur + (target - cur) * alpha
                sim_env[bi] = cur
            sim_env[n_blocks] = cur
            inv_step = 1.0 / step
            for bi in range(n_blocks):
                g0 = sim_env[bi]
                g1 = sim_env[bi + 1]
                if abs(g0 - 1.0) < 1e-4 and abs(g1 - 1.0) < 1e-4:
                    continue
                b_start = bi * step
                b_end = min(total_frames, b_start + step)
                dg = (g1 - g0) * inv_step
                g = g0
                for idx_f in range(b_start, b_end):
                    mix_l[idx_f] *= g
                    mix_r[idx_f] *= g
                    g += dg

        # Apply optional master TTS reverb (before adding SE/overlays so already-reverberant SE is untouched)
        if not _is_noop_reverb(master_reverb_cfg) and total_frames > 0:
            mix_l, mix_r = apply_short_reverb(mix_l, mix_r, sr, master_reverb_cfg)

        for kind, _, st, en, l_arr, r_arr, item_g in timeline_items:
            if kind == 'tts' or l_arr is None or r_arr is None:
                continue
            lim = min(en - st, total_frames - st)
            for i in range(lim):
                mix_l[st + i] += l_arr[i] * item_g
                mix_r[st + i] += r_arr[i] * item_g

        # Build smooth ducking envelope (1.0 during silence, duck_lin during speech)
        for ov, ov_start, ov_end, ov_l, ov_r, gain_db, duck_db in overlay_tracks:
            span_len = ov_end - ov_start
            if not ov_l or span_len <= 0:
                continue
            loop = bool(ov.get('loop', True))
            src_len = len(ov_l)
            if loop:
                buf_l, buf_r = fill_looped_buffer(ov_l, ov_r, span_len, sr)
                fade_len = span_len
            else:
                buf_l = array('f', [0.0]) * span_len
                buf_r = array('f', [0.0]) * span_len
                copy_len = min(span_len, src_len)
                buf_l[:copy_len] = ov_l[:copy_len]
                buf_r[:copy_len] = ov_r[:copy_len]
                fade_len = copy_len

            apply_fade(
                buf_l,
                buf_r,
                sr,
                int(ov.get('fade_in_ms', 800)),
                int(ov.get('fade_out_ms', 1000)),
                length=fade_len,
            )
            base_g = db_to_lin(gain_db)
            duck_g = db_to_lin(duck_db)

            # Fast block-based ducking envelope (10ms steps with per-sample linear interpolation)
            if duck_db < -0.1:
                step = max(1, sr // 100)  # 10ms
                env_blocks = (span_len + step - 1) // step + 1
                is_speech = [False] * env_blocks
                for sp_a, sp_b in speech_regions:
                    a = max(0, sp_a - ov_start)
                    b = min(span_len, sp_b - ov_start)
                    if a < b:
                        ba = a // step
                        bb = min(env_blocks - 1, (b - 1) // step)
                        for bi in range(ba, bb + 1):
                            is_speech[bi] = True
                # Smooth attack (~80ms) and release (~250ms)
                env = [1.0] * (env_blocks + 1)
                cur = 1.0
                for bi in range(env_blocks):
                    target = duck_g if is_speech[bi] else 1.0
                    alpha = 0.25 if target < cur else 0.08
                    cur = cur + (target - cur) * alpha
                    env[bi] = cur
                env[env_blocks] = cur
                inv_step = 1.0 / step
                for bi in range(env_blocks):
                    b_start = bi * step
                    if b_start >= span_len:
                        break
                    b_end = min(span_len, b_start + step)
                    g0 = base_g * env[bi]
                    g1 = base_g * env[bi + 1]
                    dg = (g1 - g0) * inv_step
                    g = g0
                    for idx_f in range(b_start, b_end):
                        mix_l[ov_start + idx_f] += buf_l[idx_f] * g
                        mix_r[ov_start + idx_f] += buf_r[idx_f] * g
                        g += dg
            else:
                for i in range(span_len):
                    mix_l[ov_start + i] += buf_l[i] * base_g
                    mix_r[ov_start + i] += buf_r[i] * base_g

        out_info = write_stereo_wav16(out_path, mix_l, mix_r, sr, ceiling_db=-1.0)
        report.update(out_info)
        report['output_wav'] = str(out_path)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print(f'MIX_READY {out_path}', flush=True)
        return 0
    finally:
        if zf is not None:
            zf.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='IroButa v5 効果音・環境音・バイノーラル空間化 自動ミキシング補助スクリプト（標準Pythonのみ）'
    )
    parser.add_argument('--init-plan', type=Path, metavar='JSON', help='IroButa CLI出力から mix_plan.json のひな形を生成')
    parser.add_argument('--run-dir', type=Path, help='IroButa CLI の生成出力フォルダー（--init-plan と併用）')
    parser.add_argument('--scenario', type=Path, help='notes を転記するシナリオJSON（--init-plan と併用・任意）')
    parser.add_argument('--overwrite', action='store_true', help='--init-plan 時に既存JSONを上書きする')
    parser.add_argument('--inspect', type=Path, nargs='+', metavar='WAV', help='効果音・環境音WAVの音量・推奨ゲイン・区間エネルギー分布を表示')
    parser.add_argument('--inspect-chunk-sec', type=float, default=5.0, metavar='SEC', help='--inspect のエネルギー分布の刻み秒数（既定: 5.0）')
    parser.add_argument('--plan', type=Path, help='ミキシング計画JSON（mix_plan.json）')
    parser.add_argument('--out', type=Path, help='合成後のステレオWAVの新規出力先')
    parser.add_argument('--dry-run', action='store_true', help='WAVを書き出さず、測定値と適用ゲイン計画のみ表示')
    parser.add_argument('--no-ffmpeg', action='store_true', help='ffmpeg があっても使用せず標準Pythonのみでリサンプリングする')
    args = parser.parse_args(argv)

    if args.inspect:
        return inspect_wavs(args.inspect, target_tts_rms_db=-18.0, chunk_seconds=args.inspect_chunk_sec)
    if args.init_plan:
        if not args.run_dir:
            parser.error('--init-plan には --run-dir <CLI出力フォルダー> が必要です')
        return init_plan(args.init_plan, args.run_dir, args.scenario, overwrite=args.overwrite)
    if args.plan:
        return run_mix(args.plan, args.out, dry_run=args.dry_run, use_ffmpeg=not args.no_ffmpeg)
    parser.error('--inspect / --init-plan / --plan のいずれかを指定してください（--help で詳細表示）')
    return 1


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    try:
        raise SystemExit(main())
    except (ValueError, FileNotFoundError, FileExistsError) as exc:
        print('ERROR:', exc, file=sys.stderr)
        raise SystemExit(1)
