import json
import pathlib
import re
import sys
import time
import zipfile

sys.path.insert(0, "/content/Irodori-TTS")

import numpy as np
import soundfile as sf
import torch

import irodori_tts.inference_runtime as rt_mod
import irodori_tts.request as req_mod

REPO_ID = "Aratako/Irodori-TTS-v5-Small"
OUT_DIR = pathlib.Path("/content/step1_bench_wavs")
OUT_DIR.mkdir(parents=True, exist_ok=True)

VOICE_CAPTION = "透明感のある落ち着いた若い女性の声。"
DEFAULT_STYLE = "端正で礼儀正しい話し方。"


def strip_v5_tags(text: str) -> str:
    s = re.sub(r"\[[^\]]*\]", "", text)
    s = re.sub(r"</?[a-zA-Z_]+>", "", s)
    return s.strip()


def analyze_audio(arr: np.ndarray, sr: int) -> dict:
    dur = len(arr) / float(sr) if sr else 0.0
    rms = float(np.sqrt(np.mean(arr ** 2))) if len(arr) else 0.0
    peak = float(np.max(np.abs(arr))) if len(arr) else 0.0
    has_nan = bool(np.isnan(arr).any() or np.isinf(arr).any())

    # Active speech bounds (frame RMS > 0.01)
    hop = max(1, int(sr * 0.02))  # 20ms
    n_frames = len(arr) // hop
    if n_frames > 0:
        frames = arr[: n_frames * hop].reshape(n_frames, hop)
        frame_rms = np.sqrt(np.mean(frames ** 2, axis=1))
        active = np.where(frame_rms > 0.01)[0]
        if len(active) > 0:
            lead_ms = int(active[0] * 20)
            trail_ms = int((n_frames - 1 - active[-1]) * 20)
            active_sec = round((active[-1] - active[0] + 1) * 0.02, 2)
        else:
            lead_ms = int(dur * 1000)
            trail_ms = 0
            active_sec = 0.0
    else:
        lead_ms = 0
        trail_ms = 0
        active_sec = 0.0

    return {
        "audio_sec": round(dur, 3),
        "active_sec": active_sec,
        "lead_silence_ms": lead_ms,
        "trail_silence_ms": trail_ms,
        "rms": round(rms, 5),
        "peak_amp": round(peak, 5),
        "has_nan": has_nan,
    }


ckpt_path = rt_mod.download_hf_checkpoint(REPO_ID)
key = rt_mod.RuntimeKey(
    checkpoint=str(ckpt_path),
    model_device="cuda",
    model_precision="fp32",
    codec_device="cpu",
    codec_precision="fp32",
)
rt_ret = rt_mod.get_cached_runtime(key)
runtime = rt_ret[0] if isinstance(rt_ret, tuple) else rt_ret

results = []


def run_case(case_id: str, group: str, req: req_mod.SamplingRequest) -> pathlib.Path:
    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    res = runtime.synthesize(req)
    torch.cuda.synchronize()
    gen_sec = time.perf_counter() - t0
    peak_mib = torch.cuda.max_memory_allocated() / (1024 ** 2)

    audio = res.audio
    sr = res.sample_rate
    arr = audio.detach().cpu().float().numpy().reshape(-1) if hasattr(audio, "detach") else np.asarray(audio, dtype="float32").reshape(-1)
    wav_path = OUT_DIR / f"{case_id}.wav"
    sf.write(str(wav_path), arr, sr, subtype="PCM_16")

    stats = analyze_audio(arr, sr)
    plain = strip_v5_tags(req.text)
    char_count = len(plain)
    sec_per_char = round(stats["audio_sec"] / char_count, 3) if char_count > 0 else None

    row = {
        "case_id": case_id,
        "group": group,
        "text": req.text,
        "plain_text": plain,
        "char_count": char_count,
        "voice_caption": req.voice_caption,
        "style_caption": req.style_caption,
        "has_ref_wav": req.ref_wav is not None,
        "has_continuation": req.continuation_wav is not None,
        "seed": req.seed,
        "gen_sec": round(gen_sec, 2),
        "peak_alloc_mib": round(peak_mib, 1),
        "sec_per_char": sec_per_char,
        **stats,
        "messages": list(getattr(res, "messages", [])),
    }
    results.append(row)
    print(f"[{case_id}] chars={char_count} dur={stats['audio_sec']}s (active={stats['active_sec']}s, {sec_per_char}s/ch) gen={row['gen_sec']}s rms={stats['rms']} peak={stats['peak_amp']}")
    return wav_path


# 0. Reference audio for Clone & Prefix audio for Preceding Audio
ref_text = "おはようございます、ご主人様。本日も予定が詰まっておりますので、まずは温かい紅茶をご用意いたしました。お支度が整い次第、書斎へご案内いたしますわ。"
ref_wav = run_case(
    "00_ref_alice",
    "reference",
    req_mod.SamplingRequest(
        text=ref_text,
        voice_caption=VOICE_CAPTION,
        style_caption=DEFAULT_STYLE,
        seed=1001,
    ),
)

prefix_text = "ご主人様、もう朝ですわ。カーテンを開けてもよろしいでしょうか。"
prefix_wav = run_case(
    "D0_prefix",
    "prefix",
    req_mod.SamplingRequest(
        text=prefix_text,
        voice_caption=VOICE_CAPTION,
        style_caption="朝の挨拶らしく穏やかで礼儀正しい話し方。",
        seed=1002,
    ),
)

# Case A: Extreme short (2-6 chars), plain (no tags)
case_a = [
    ("A1_ee", "ええ。"),
    ("A2_nani", "なに？"),
    ("A3_uso", "嘘……"),
    ("A4_fufu", "ふふっ。"),
]
for cid, txt in case_a:
    run_case(
        cid,
        "CaseA_plain_short",
        req_mod.SamplingRequest(
            text=txt,
            voice_caption=VOICE_CAPTION,
            style_caption=DEFAULT_STYLE,
            seed=2001,
        ),
    )

# Case B: Extreme short + v5 inline/scope tags
case_b = [
    ("B1_softly_ee", "[softly]ええ。"),
    ("B2_surprised_nani", "[surprised]なに？"),
    ("B3_giggle_fufu", "[soft breathy giggle]ふふっ。"),
    ("B4_whisper_okite", "<whisper>ねえ、起きて。</whisper>"),
]
for cid, txt in case_b:
    run_case(
        cid,
        "CaseB_tagged_short",
        req_mod.SamplingRequest(
            text=txt,
            voice_caption=VOICE_CAPTION,
            style_caption=DEFAULT_STYLE,
            seed=2002,
        ),
    )

# Case C: Short (7-15 chars) + style_caption (VoiceDesign vs Clone)
case_c = [
    ("C1", "おはようございます。", "朝の挨拶らしく明るく穏やかに。"),
    ("C2", "ダメですわ。", "少し呆れたように優しくたしなめる口調。"),
]
for cid, txt, sty in case_c:
    run_case(
        f"{cid}_design",
        "CaseC_design",
        req_mod.SamplingRequest(
            text=txt,
            voice_caption=VOICE_CAPTION,
            style_caption=sty,
            seed=2003,
        ),
    )
    run_case(
        f"{cid}_clone",
        "CaseC_clone",
        req_mod.SamplingRequest(
            text=txt,
            ref_wav=str(ref_wav),
            style_caption=sty,
            seed=2003,
        ),
    )

# Case D: Preceding Audio continuation
case_d = [
    ("D1_cont_ee", "ええ。", DEFAULT_STYLE),
    ("D2_cont_fufu", "[soft breathy giggle]ふふっ。", "穏やかに微笑みながら。"),
    ("D3_cont_dame", "ダメですわ。", "少し呆れたように優しくたしなめる口調。"),
    ("D4_cont_whisper", "<whisper>あと五分だけ、なんておっしゃってもダメですわ。</whisper>", "耳元で優しくからかうように。"),
]
for cid, txt, sty in case_d:
    run_case(
        cid,
        "CaseD_continuation",
        req_mod.SamplingRequest(
            text=txt,
            voice_caption=VOICE_CAPTION,
            style_caption=sty,
            original_text=prefix_text,
            continuation_wav=str(prefix_wav),
            seed=2004,
        ),
    )

summary_path = OUT_DIR / "benchmark_results.json"
summary_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

zip_path = pathlib.Path("/content/step1_bench_wavs.zip")
with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
    for p in sorted(OUT_DIR.iterdir()):
        zf.write(p, arcname=p.name)

print(f"\nCompleted {len(results)} cases. Zip saved to {zip_path} ({zip_path.stat().st_size / 1024:.1f} KiB)")
