import gc
import json
import pathlib
import sys
import time

sys.path.insert(0, "/content/Irodori-TTS")

import huggingface_hub
from safetensors import safe_open
import torch

import irodori_tts.inference_runtime as rt_mod
import irodori_tts.request as req_mod

REPO_ID = "Aratako/Irodori-TTS-v5-Small"
CODEC_REPO = "Aratako/Semantic-DACVAE-Japanese-32dim"

report = {
    "gpu_name": torch.cuda.get_device_name(0),
    "gpu_total_mib": round(torch.cuda.get_device_properties(0).total_memory / (1024 ** 2), 1),
    "torch_version": torch.__version__,
    "available_precisions": list(rt_mod.list_available_runtime_precisions("cuda")),
    "default_rf_steps": getattr(req_mod, "DEFAULT_RF_STEPS", None),
    "default_meanflow_steps": getattr(req_mod, "DEFAULT_MEANFLOW_STEPS", None),
}

print("Available precisions on cuda:", report["available_precisions"])
print("DEFAULT_RF_STEPS:", report["default_rf_steps"], "DEFAULT_MEANFLOW_STEPS:", report["default_meanflow_steps"])

# 1. Inspect HuggingFace repo revisions
api = huggingface_hub.HfApi()
for label, repo in [("model_repo", REPO_ID), ("codec_repo", CODEC_REPO)]:
    info = api.model_info(repo)
    report[label] = {
        "repo_id": repo,
        "sha": info.sha,
        "files": [s.rfilename for s in info.siblings],
    }
    print(f"{label}: {repo} @ {info.sha}")

# 2. Download checkpoint and inspect safetensors keys + tokenizer
ckpt_path = rt_mod.download_hf_checkpoint(REPO_ID)
ckpt_dir = pathlib.Path(ckpt_path).parent if pathlib.Path(ckpt_path).is_file() else pathlib.Path(ckpt_path)
print("Checkpoint path:", ckpt_path)
report["checkpoint_path"] = str(ckpt_path)

sf_files = sorted(ckpt_dir.glob("*.safetensors"))
if not sf_files and pathlib.Path(ckpt_path).suffix == ".safetensors":
    sf_files = [pathlib.Path(ckpt_path)]

key_summary = {}
text_encoder_keys = []
caption_encoder_keys = []
proj_norm_keys = []

for sf in sf_files:
    with safe_open(str(sf), framework="pt", device="cpu") as f:
        keys = list(f.keys())
        key_summary[sf.name] = len(keys)
        for k in keys:
            shape = list(f.get_tensor(k).shape) if (
                "embed" in k or "proj" in k or "norm" in k or "head" in k or "duration" in k or "caption" in k
            ) else None
            if any(p in k for p in ("text_encoder", "text_cond", "text_proj", "text_norm", "embed_tokens", "tok_embeddings")):
                if len(text_encoder_keys) < 40 or "embed" in k or "proj" in k or "norm" in k:
                    text_encoder_keys.append((k, shape))
            if any(p in k for p in ("caption", "voice", "style")):
                if len(caption_encoder_keys) < 40 or "embed" in k or "proj" in k or "norm" in k:
                    caption_encoder_keys.append((k, shape))
            if ("proj" in k or "norm" in k) and "blocks." not in k and "layers." not in k:
                proj_norm_keys.append((k, shape))

report["safetensors_key_counts"] = key_summary
report["text_related_keys_sample"] = text_encoder_keys[:60]
report["caption_related_keys_sample"] = caption_encoder_keys[:60]
report["top_level_proj_norm_keys"] = proj_norm_keys

# Also inspect config.json if present
cfg_file = ckpt_dir / "config.json"
if cfg_file.exists():
    report["checkpoint_config"] = json.loads(cfg_file.read_text(encoding="utf-8"))

# 3. Benchmark VRAM and speed across precisions
bench_precisions = []
for p in ["fp32", "bf16", "fp16"]:
    if p in report["available_precisions"]:
        bench_precisions.append(p)

vram_results = {}
sample_text = "[gentle]おはようございます。今日もいい天気ですね。"
sample_voice = "透明感のある落ち着いた若い女性の声。"
sample_style = "穏やかで丁寧な話し方。"

for idx, prec in enumerate(bench_precisions):
    print(f"\n=== Testing precision: {prec} ===")
    rt_mod.clear_cached_runtime()
    gc.collect()
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()

    t0 = time.perf_counter()
    key = rt_mod.RuntimeKey(
        checkpoint=str(ckpt_path),
        model_device="cuda",
        model_precision=prec,
        codec_device="cpu",
        codec_precision="fp32",
    )
    rt_ret = rt_mod.get_cached_runtime(key)
    runtime = rt_ret[0] if isinstance(rt_ret, tuple) else rt_ret
    load_sec = time.perf_counter() - t0
    torch.cuda.synchronize()
    load_alloc_mib = torch.cuda.memory_allocated() / (1024 ** 2)
    load_resv_mib = torch.cuda.memory_reserved() / (1024 ** 2)

    # On first precision, dump model internal structure & tokenizer info
    if idx == 0:
        model = runtime.model
        report["runtime_attrs"] = [a for a in dir(runtime) if not a.startswith("_")]
        report["model_class"] = type(model).__name__
        report["model_children"] = {name: type(mod).__name__ for name, mod in model.named_children()}
        report["model_total_params"] = sum(p.numel() for p in model.parameters())

        # Inspect text/caption encoders and tokenizers on runtime
        tok_info = {}
        for attr in ("text_tokenizer", "caption_tokenizer", "tokenizer"):
            tok = getattr(runtime, attr, None)
            if tok is not None:
                inner = getattr(tok, "tokenizer", tok)
                tok_info[attr] = {
                    "type": type(tok).__name__,
                    "vocab_size": getattr(inner, "vocab_size", None),
                    "len": len(inner) if hasattr(inner, "__len__") else None,
                    "added_tokens": list(getattr(inner, "added_tokens_encoder", {}).keys())[:50],
                    "num_added_tokens": len(getattr(inner, "added_tokens_encoder", {})),
                    "name_or_path": getattr(inner, "name_or_path", None),
                }
        report["tokenizers"] = tok_info

        # Inspect model sub-attributes related to text/caption conditioning
        cond_info = {}
        for name, mod in model.named_children():
            sub = {}
            for sn, sm in mod.named_children():
                sub[sn] = type(sm).__name__
            cond_info[name] = {
                "class": type(mod).__name__,
                "params": sum(p.numel() for p in mod.parameters()),
                "children": sub,
            }
        report["model_structure"] = cond_info

    # Warmup / inference measurement
    torch.cuda.reset_peak_memory_stats()
    req = req_mod.SamplingRequest(
        text=sample_text,
        voice_caption=sample_voice,
        style_caption=sample_style,
        seed=42,
    )
    t1 = time.perf_counter()
    if hasattr(runtime, "synthesize"):
        res = runtime.synthesize(req)
    elif hasattr(runtime, "sample"):
        res = runtime.sample(req)
    elif hasattr(runtime, "generate"):
        res = runtime.generate(req)
    else:
        raise AttributeError(f"Unknown synthesize method on {type(runtime)}: {[a for a in dir(runtime) if not a.startswith('_')]}")
    torch.cuda.synchronize()
    gen_sec = time.perf_counter() - t1

    peak_alloc_mib = torch.cuda.max_memory_allocated() / (1024 ** 2)
    peak_resv_mib = torch.cuda.max_memory_reserved() / (1024 ** 2)

    if idx == 0:
        report["result_attrs"] = [a for a in dir(res) if not a.startswith("_")]
    audio = None
    for attr in ("audio", "audios", "waveform", "waveforms", "wav"):
        val = getattr(res, attr, None)
        if val is not None:
            audio = val[0] if isinstance(val, (list, tuple)) else val
            break
    sr = getattr(res, "sample_rate", 48000)
    if hasattr(audio, "detach"):
        arr = audio.detach().cpu().float().numpy().reshape(-1)
    else:
        import numpy as np
        arr = np.asarray(audio, dtype="float32").reshape(-1)
    dur_sec = len(arr) / float(sr)
    rms = float((arr ** 2).mean() ** 0.5) if len(arr) else 0.0
    peak_amp = float(abs(arr).max()) if len(arr) else 0.0
    has_nan = bool(torch.isnan(torch.tensor(arr)).any().item())

    vram_results[prec] = {
        "load_sec": round(load_sec, 2),
        "load_alloc_mib": round(load_alloc_mib, 1),
        "load_reserved_mib": round(load_resv_mib, 1),
        "gen_sec": round(gen_sec, 2),
        "audio_sec": round(dur_sec, 2),
        "rtf": round(gen_sec / dur_sec, 3) if dur_sec > 0 else None,
        "peak_alloc_mib": round(peak_alloc_mib, 1),
        "peak_reserved_mib": round(peak_resv_mib, 1),
        "sample_rate": sr,
        "rms": round(rms, 5),
        "peak_amp": round(peak_amp, 5),
        "has_nan": has_nan,
    }
    print(json.dumps(vram_results[prec], ensure_ascii=False))

    # Save sample wav for quick check
    import soundfile as sf_io
    sf_io.write(f"/content/v5_prec_{prec}.wav", arr, sr)

report["vram_benchmark"] = vram_results
out_path = pathlib.Path("/content/v5_probe_report.json")
out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print("\nSaved report to", out_path)
