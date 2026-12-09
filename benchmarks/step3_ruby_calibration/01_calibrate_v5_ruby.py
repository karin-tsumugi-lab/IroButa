"""Step 3: Colab T4 calibration & parity check for Irodori-TTS-v5-Small auto_select."""
from __future__ import annotations

import importlib.metadata
import json
import pathlib
import shutil
import subprocess
import sys
import zipfile

UPSTREAM_REPO = "https://github.com/Aratako/Irodori-TTS.git"
UPSTREAM_COMMIT = "2cb61fbec0594815809cb59ed01487b1c7157060"
MODEL_REPO = "Aratako/Irodori-TTS-v5-Small"
MODEL_REV = "c3d7e80b0a139367c55c366b1b66106fed10ba06"


def ensure_environment() -> None:
    repo_dir = pathlib.Path("/content/Irodori-TTS")
    if not repo_dir.exists():
        subprocess.run(["git", "init", str(repo_dir)], check=True)
        subprocess.run(["git", "-C", str(repo_dir), "remote", "add", "origin", UPSTREAM_REPO], check=True)
        subprocess.run(["git", "-C", str(repo_dir), "fetch", "--depth", "1", "origin", UPSTREAM_COMMIT], check=True)
        subprocess.run(["git", "-C", str(repo_dir), "checkout", "--detach", "FETCH_HEAD"], check=True)

    missing = []
    for pkg in ("dacvae", "silentcipher", "transformers", "safetensors", "huggingface-hub", "peft"):
        try:
            importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            missing.append(pkg)
    if missing:
        print("Installing missing inference packages:", missing, flush=True)
        pkgs = [
            "dacvae @ git+https://github.com/facebookresearch/dacvae",
            "silentcipher @ git+https://github.com/SesameAILabs/silentcipher.git@d46d7d0893a583d8968ab3a6626e2289faec9152",
            "transformers>=5.12.1,<6",
            "huggingface-hub>=0.34.0",
            "safetensors>=0.7.0",
            "soundfile>=0.12.0",
            "sentencepiece>=0.1.99,<0.2",
            "peft>=0.18.0",
            "pyyaml>=6.0",
            "tqdm>=4.67.3",
        ]
        res = subprocess.run(
            ["uv", "pip", "install", "--system", "--no-build-isolation", *pkgs],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            subprocess.run(["uv", "pip", "install", "--system", *pkgs], check=True)

    pkg_dir = pathlib.Path("/content/irobuta_cli_pkg")
    if pkg_dir.exists():
        shutil.rmtree(pkg_dir)
    with zipfile.ZipFile("/content/irobuta_cli_code.zip") as zf:
        zf.extractall(pkg_dir)

    for mod_name in [m for m in list(sys.modules) if m == "irobuta_cli" or m.startswith("irobuta_cli.")]:
        del sys.modules[mod_name]

    sys.path.insert(0, str(repo_dir))
    sys.path.insert(0, str(pkg_dir))


def compute_auroc(rows: list[dict], key: str) -> float:
    pos = [r[key] for r in rows if r["is_error"] == 1]
    neg = [r[key] for r in rows if r["is_error"] == 0]
    if not pos or not neg:
        return float("nan")
    wins = 0.0
    for p in pos:
        for n in neg:
            if p < n:
                wins += 1.0
            elif p == n:
                wins += 0.5
    return wins / (len(pos) * len(neg))


def sweep_thresholds(rows: list[dict], key: str = "v5_cos_cond") -> list[dict]:
    if not rows:
        return []
    vals = sorted({r[key] for r in rows})
    cuts = [vals[0] - 0.01]
    for a, b in zip(vals, vals[1:]):
        cuts.append(round((a + b) / 2.0, 6))
    cuts.append(vals[-1] + 0.01)

    n_pos = sum(r["is_error"] == 1 for r in rows)
    n_neg = sum(r["is_error"] == 0 for r in rows)
    out = []
    for t in cuts:
        tp = sum(r["is_error"] == 1 and r[key] <= t for r in rows)
        fn = n_pos - tp
        fp = sum(r["is_error"] == 0 and r[key] <= t for r in rows)
        tn = n_neg - fp
        rec = tp / n_pos if n_pos else 0.0
        spec = tn / n_neg if n_neg else 0.0
        acc = (tp + tn) / len(rows)
        j = rec + spec - 1.0
        out.append({
            "threshold": round(t, 6),
            "tp": tp,
            "fn": fn,
            "tn": tn,
            "fp": fp,
            "recall": round(rec, 4),
            "specificity": round(spec, 4),
            "accuracy": round(acc, 4),
            "youden_j": round(j, 4),
        })
    return out


def main() -> None:
    ensure_environment()

    from huggingface_hub import snapshot_download
    import irodori_tts.inference_runtime as rt_mod
    from irobuta_cli.ruby_bridge import apply_ruby_to_scenario
    from irobuta_cli.ruby_core import (
        RubySpan,
        RuntimeSpanScorer,
        StandaloneSpanScorer,
        score_ruby_span,
    )

    dataset = json.loads(
        pathlib.Path("/content/calibration_dataset_89.json").read_text(encoding="utf-8")
    )
    print(f"Loaded {len(dataset)} calibration items.", flush=True)

    snap_dir = pathlib.Path(
        snapshot_download(
            repo_id=MODEL_REPO,
            revision=MODEL_REV,
            allow_patterns=["model.safetensors", "tokenizer/*"],
        )
    )
    ckpt_path = str(snap_dir / "model.safetensors")
    print("Checkpoint:", ckpt_path, flush=True)

    key = rt_mod.RuntimeKey(
        checkpoint=ckpt_path,
        model_device="cuda",
        model_precision="fp32",
        codec_device="cpu",
        codec_precision="fp32",
    )
    rt_ret = rt_mod.get_cached_runtime(key)
    runtime = rt_ret[0] if isinstance(rt_ret, tuple) else rt_ret

    rt_cond = RuntimeSpanScorer(runtime, metric="cos_cond")
    rt_bb = RuntimeSpanScorer(runtime, metric="cos_bb")
    st_cond = StandaloneSpanScorer(checkpoint_path=ckpt_path, metric="cos_cond", device="cuda")
    st_bb = StandaloneSpanScorer(checkpoint_path=ckpt_path, metric="cos_bb", device="cuda")

    print("Tokenizer vocab len:", len(rt_cond.hf_tokenizer), "vs standalone:", len(st_cond.hf_tokenizer))
    assert len(rt_cond.hf_tokenizer) == len(st_cond.hf_tokenizer) == 102414

    max_diff_cond = 0.0
    max_diff_bb = 0.0
    rows_out = []

    for item in dataset:
        text = item["text"]
        s, e = item["char_start"], item["char_end"]
        reading = item["reading"]
        repl = text[:s] + reading + text[e:]

        v_rt_cond, tok_rt_cond = rt_cond.score_span(text, repl, s, e, reading)
        v_st_cond, tok_st_cond = st_cond.score_span(text, repl, s, e, reading)
        v_rt_bb, tok_rt_bb = rt_bb.score_span(text, repl, s, e, reading)
        v_st_bb, tok_st_bb = st_bb.score_span(text, repl, s, e, reading)

        assert tok_rt_cond == tok_st_cond == tok_rt_bb == tok_st_bb
        diff_cond = abs(v_rt_cond - v_st_cond)
        diff_bb = abs(v_rt_bb - v_st_bb)
        max_diff_cond = max(max_diff_cond, diff_cond)
        max_diff_bb = max(max_diff_bb, diff_bb)

        rows_out.append({
            **{k: item[k] for k in ("dataset", "id", "surface", "reading", "char_start", "char_end", "is_error", "heard", "v41_cos_cond", "v41_cos_bb")},
            "span_tokens": tok_rt_cond,
            "v5_cos_cond": round(v_rt_cond, 6),
            "v5_cos_bb": round(v_rt_bb, 6),
            "standalone_cos_cond": round(v_st_cond, 6),
            "standalone_cos_bb": round(v_st_bb, 6),
            "diff_cond": diff_cond,
            "diff_bb": diff_bb,
        })

    print(f"Parity check: max_diff_cond={max_diff_cond:.3e}, max_diff_bb={max_diff_bb:.3e}", flush=True)

    # Tag invariance test on Alice 4 sentences (19 words)
    def make_added_ruby(plain_text: str, items: list[tuple[str, str]]) -> list[dict]:
        entries = []
        for surf, reading in items:
            pos = plain_text.index(surf)
            entries.append(
                {
                    "start": pos,
                    "end": pos + len(surf),
                    "surface": surf,
                    "reading": reading,
                    "selection": "auto",
                }
            )
        return entries

    s01_text = "おはようございます、ご主人様。本日も素晴らしい朝でございますね。"
    s02_text = "紅茶のご用意はすでに整っております。冷めないうちに、どうぞお目覚めくださいませ。"
    s03_text = "もっとも、昨夜も夜更かしをされていたようですから、お顔が少しばかりお疲れのようですが。"
    s04_text = "さあ、お支度を済ませましょう。今日も一日、わたくしがしっかりとお支えいたします。"

    alice_tagged_scenario = {
        "schema": "IrobutaSchemaV5.0",
        "speakers": {"alice": {"name": "アリス", "kind": "character", "voice_caption": "落ち着いた女性の声。"}},
        "segments": [
            {
                "id": "s01",
                "speaker_id": "alice",
                "text": s01_text,
                "tts_text": "[gentle, teasing]おはようございます、ご主人様。本日も<emphasis>素晴らしい</emphasis>朝でございますね。",
                "added_ruby": make_added_ruby(
                    s01_text,
                    [("主人様", "しゅじんさま"), ("本日", "ほんじつ"), ("素晴らしい", "すばらしい"), ("朝", "あさ")],
                ),
            },
            {
                "id": "s02",
                "speaker_id": "alice",
                "text": s02_text,
                "tts_text": "[calm]紅茶のご用意はすでに整っております。[pause]<soft>冷めないうちに、</soft>どうぞお目覚めくださいませ。",
                "added_ruby": make_added_ruby(
                    s02_text,
                    [("紅茶", "こうちゃ"), ("用意", "ようい"), ("整って", "ととのって"), ("冷め", "さめ"), ("目覚め", "めざめ")],
                ),
            },
            {
                "id": "s03",
                "speaker_id": "alice",
                "text": s03_text,
                "tts_text": "[exasperated]もっとも、昨夜も夜更かしをされていたようですから、<whisper>お顔が少しばかりお疲れのようですが。</whisper>",
                "added_ruby": make_added_ruby(
                    s03_text,
                    [("昨夜", "さくや"), ("夜更かし", "よふかし"), ("顔", "かお"), ("少し", "すこし"), ("疲れ", "つかれ")],
                ),
            },
            {
                "id": "s04",
                "speaker_id": "alice",
                "text": s04_text,
                "tts_text": "さあ、お支度を済ませましょう。[pause]<emphasis>今日も一日、</emphasis>わたくしがしっかりとお支えいたします。",
                "added_ruby": make_added_ruby(
                    s04_text,
                    [("支度", "したく"), ("済ませ", "すませ"), ("今日", "きょう"), ("一日", "いちにち"), ("支え", "ささえ")],
                ),
            },
        ],
    }

    _, tag_reports = apply_ruby_to_scenario(
        alice_tagged_scenario,
        mode="auto_select",
        threshold=0.8327,
        single_token_threshold=0.65,
        scorer=rt_cond,
    )
    plain_alice_scores = {
        (r["id"], r["surface"]): r["v5_cos_cond"]
        for r in rows_out
        if r["dataset"] == "alice_morning"
    }
    max_tag_diff = 0.0
    for rep in tag_reports:
        sid = rep["segment_id"]
        for dec in rep["decisions"]:
            expected = plain_alice_scores[(sid, dec["surface"])]
            diff = abs(round(dec["score"], 6) - expected)
            max_tag_diff = max(max_tag_diff, diff)

    # Direct score_ruby_span call with tagged text
    tagged_s3 = alice_tagged_scenario["segments"][2]["tts_text"]
    pos_kao = tagged_s3.index("顔")
    direct_score, _ = score_ruby_span(
        tagged_s3,
        RubySpan("顔", "かお", pos_kao, pos_kao + 1, True),
        rt_cond,
        0.8327,
        0.65,
    )
    direct_diff = abs(round(direct_score, 6) - plain_alice_scores[("s03", "顔")])
    max_tag_diff = max(max_tag_diff, direct_diff)
    print(f"Tag invariance check: max_tag_diff={max_tag_diff:.3e}", flush=True)

    # Group AUROCs & threshold sweeps
    sangetsuki_prose = [r for r in rows_out if r["dataset"] in ("sangetsuki_prose", "sangetsuki_ko")]
    alice_prose = [r for r in rows_out if r["dataset"] == "alice_morning"]
    combined_prose = sangetsuki_prose + alice_prose

    auroc_summary = {}
    for gname, subset in [
        ("sangetsuki_prose_ko_n53", sangetsuki_prose),
        ("alice_morning_n19", alice_prose),
        ("combined_prose_n72", combined_prose),
        ("all_89", rows_out),
    ]:
        auroc_summary[gname] = {
            "n": len(subset),
            "n_error": sum(r["is_error"] for r in subset),
            "n_ok": sum(r["is_error"] == 0 for r in subset),
            "auroc_v5_cos_cond": round(compute_auroc(subset, "v5_cos_cond"), 4),
            "auroc_v5_cos_bb": round(compute_auroc(subset, "v5_cos_bb"), 4),
        }

    single_tok_prose = [r for r in combined_prose if r["span_tokens"] == 1]
    multi_tok_prose = [r for r in combined_prose if r["span_tokens"] >= 2]

    report = {
        "model_repo": MODEL_REPO,
        "model_revision": MODEL_REV,
        "upstream_commit": UPSTREAM_COMMIT,
        "vocab_size": len(rt_cond.hf_tokenizer),
        "parity": {
            "max_abs_diff_cos_cond": max_diff_cond,
            "max_abs_diff_cos_bb": max_diff_bb,
            "passed_1e_5": max_diff_cond < 1e-5 and max_diff_bb < 1e-5,
        },
        "tag_invariance": {
            "max_abs_diff": max_tag_diff,
            "passed_1e_6": max_tag_diff < 1e-6,
        },
        "auroc_summary": auroc_summary,
        "combined_prose_counts": {
            "total": len(combined_prose),
            "single_token": {
                "n": len(single_tok_prose),
                "n_error": sum(r["is_error"] for r in single_tok_prose),
                "n_ok": sum(r["is_error"] == 0 for r in single_tok_prose),
            },
            "multi_token": {
                "n": len(multi_tok_prose),
                "n_error": sum(r["is_error"] for r in multi_tok_prose),
                "n_ok": sum(r["is_error"] == 0 for r in multi_tok_prose),
            },
        },
        "sweeps": {
            "combined_prose_all": sweep_thresholds(combined_prose, "v5_cos_cond"),
            "combined_prose_single_token": sweep_thresholds(single_tok_prose, "v5_cos_cond"),
            "combined_prose_multi_token": sweep_thresholds(multi_tok_prose, "v5_cos_cond"),
            "sangetsuki_prose_all": sweep_thresholds(sangetsuki_prose, "v5_cos_cond"),
        },
        "rows": rows_out,
    }

    out_path = pathlib.Path("/content/v5_ruby_calibration_report.json")
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("AUROC Summary:", json.dumps(auroc_summary, ensure_ascii=False, indent=2))
    print("Saved report to", out_path)


if __name__ == "__main__":
    main()
