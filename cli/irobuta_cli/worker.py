"""Colab GPU worker for IroButa v5 (`irobuta-v5` single faithful pipeline)."""
from __future__ import annotations

import argparse
import copy
import inspect
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from .core import CONTRACT, atomic_json, digest, file_hash
from .jobs import assembly, generate
from .planner import build_plan, load_json, plan_signature, project_document
from .ruby_bridge import apply_ruby_to_scenario
from .ruby_core import DEFAULT_RUBY_THRESHOLD, DEFAULT_SINGLE_TOKEN_THRESHOLD

OUTPUT_HEADROOM_DB = -3.0
OUTPUT_PEAK_CEILING_DB = -1.0


def apply_output_headroom(
    audio: Any,
    *,
    headroom_db: float = OUTPUT_HEADROOM_DB,
    ceiling_db: float = OUTPUT_PEAK_CEILING_DB,
) -> tuple[Any, dict[str, float]]:
    """Apply fixed headroom attenuation and linear peak ceiling protection before PCM_16 write.

    Works with NumPy float arrays (Colab runtime) and plain Python sequences (host unit tests).
    """
    headroom_lin = 10.0 ** (headroom_db / 20.0)
    ceiling_lin = 10.0 ** (ceiling_db / 20.0)
    is_numpy = hasattr(audio, "dtype") and hasattr(audio, "size")
    if is_numpy:
        if not audio.size:
            return audio, {
                "raw_peak": 0.0,
                "raw_peak_db": -99.9,
                "applied_gain_db": headroom_db,
                "output_peak_db": -99.9,
            }
        raw_peak = float(abs(audio).max())
    else:
        if not audio:
            return audio, {
                "raw_peak": 0.0,
                "raw_peak_db": -99.9,
                "applied_gain_db": headroom_db,
                "output_peak_db": -99.9,
            }
        raw_peak = float(max(abs(v) for v in audio))

    gain = headroom_lin
    if raw_peak * gain > ceiling_lin and raw_peak > 0.0:
        gain = ceiling_lin / raw_peak
    out_peak = raw_peak * gain
    raw_peak_db = 20.0 * math.log10(raw_peak) if raw_peak > 1e-12 else -99.9
    out_peak_db = 20.0 * math.log10(out_peak) if out_peak > 1e-12 else -99.9
    applied_gain_db = 20.0 * math.log10(gain) if gain > 1e-12 else -99.9
    if is_numpy:
        scaled = audio * audio.dtype.type(gain)
    else:
        scaled = [float(v) * gain for v in audio]
    return scaled, {
        "raw_peak": round(raw_peak, 6),
        "raw_peak_db": round(raw_peak_db, 2),
        "applied_gain_db": round(applied_gain_db, 2),
        "output_peak_db": round(out_peak_db, 2),
    }


def _resolve_ruby_plan(
    document: dict[str, Any],
    planned: dict[str, Any],
    voices: dict[str, str],
    ruby_scorer: Any = None,
):
    """Apply remote ruby selection at the scenario level while preserving v5 tags."""
    ruby_filter = document.get("ruby_filter")
    if not ruby_filter or ruby_filter.get("mode", "none") == "none":
        return None, []
    mode = ruby_filter["mode"]
    threshold = float(ruby_filter.get("threshold", DEFAULT_RUBY_THRESHOLD))
    single_th = ruby_filter.get("single_token_threshold", DEFAULT_SINGLE_TOKEN_THRESHOLD)
    default_fmt = (
        document.get("settings", {}).get("textOptions", {}).get("format", "aozora")
        if isinstance(document.get("settings"), dict)
        else "aozora"
    )
    selected_sids = {r["segment_id"] for r in planned["requests"]}
    converted_scenario, ruby_decisions = apply_ruby_to_scenario(
        document["scenario"],
        mode=mode,
        threshold=threshold,
        single_token_threshold=single_th,
        default_fmt=default_fmt,
        strict=True,
        scorer=ruby_scorer,
        selected_segment_ids=selected_sids,
    )
    effective_plan = build_plan(
        converted_scenario,
        document["settings"],
        voices=voices,
        selected=document.get("selection"),
        ruby_deferred=False,
    )
    return effective_plan, ruby_decisions


def execute(
    document: dict[str, Any],
    voices: dict[str, str],
    job: str | Path,
    infer,
    engine: dict[str, Any] | None = None,
    ruby_scorer: Any = None,
) -> dict[str, Any]:
    """CPU-testable synthesis execution path."""
    document = project_document(document)
    if document.get("contract") != CONTRACT:
        raise ValueError(f"{CONTRACT} の実行契約が必要です")
    job_dir = Path(job)
    if (job_dir / "job.json").exists():
        raise ValueError("新しいジョブIDを指定してください。既存の生成結果は変更しません")

    planned = build_plan(
        document["scenario"],
        document["settings"],
        voices=voices,
        selected=document.get("selection"),
        ruby_deferred=bool(document.get("ruby_filter")),
    )
    signature = plan_signature(planned)
    if signature != document.get("expected_plan"):
        raise ValueError("ホストと遠隔の生成計画が一致しません。生成を開始しません")

    ruby_filter = document.get("ruby_filter")
    ruby_decisions = []
    rows = copy.deepcopy(planned["requests"])
    if ruby_filter and ruby_filter.get("mode", "none") != "none":
        if ruby_scorer is None and hasattr(infer, "get_ruby_scorer"):
            ruby_scorer = infer.get_ruby_scorer()
        effective_plan, ruby_decisions = _resolve_ruby_plan(
            document, planned, voices, ruby_scorer=ruby_scorer
        )
        for row, eff_row in zip(rows, effective_plan["requests"], strict=True):
            row["request"]["text"] = eff_row["request"]["text"]
            row["fingerprint"] = digest(
                dict(effective=eff_row["fingerprint"], engine=engine or {})
            )
    else:
        for row in rows:
            row["fingerprint"] = digest(
                dict(authored=row["fingerprint"], engine=engine or {})
            )

    manifest = generate(
        job_dir,
        rows,
        planned["settings"]["pause"],
        infer,
        provenance=engine,
        execution=planned["execution"],
    )
    manifest["authored_plan_signature"] = signature
    manifest["parent_audio"] = {}
    if manifest["status"] == "complete":
        try:
            for sid in planned["execution"]["complete_segment_ids"]:
                parent_rows = [r for r in rows if r["segment_id"] == sid]
                if parent_rows and parent_rows[0]["part_count"] > 1:
                    parent_rows = [{**r, "pause_after_ms": 0} for r in parent_rows]
                    record = assembly(job_dir, parent_rows, 0, copy.deepcopy(manifest))
                    manifest["parent_audio"][sid] = record
        except Exception as exc:
            manifest["status"] = "failed"
            manifest["errors"].append({"id": "parent_assembly", "error": str(exc)})
    if ruby_decisions:
        manifest["ruby_decisions"] = ruby_decisions
    atomic_json(job_dir / "job.json", manifest)
    return manifest


def build_ruby_review(planned: dict[str, Any], ruby_decisions: list[dict[str, Any]]) -> dict[str, Any]:
    """Extract `kana`-flagged auto ruby spans with local plain-text context."""
    flagged = []
    total_spans = 0
    for rd in ruby_decisions:
        sid = rd.get("segment_id")
        decisions = rd.get("decisions", [])
        plain = rd.get("plain_text", "")
        for d in decisions:
            if d.get("selection", "auto") != "auto":
                continue
            total_spans += 1
            if d.get("selected") == "kana":
                start = max(0, int(d.get("plain_start", 0)) - 8)
                end = min(len(plain), int(d.get("plain_end", 0)) + 8)
                flagged.append(
                    {
                        "segment_id": sid,
                        "surface": d["surface"],
                        "reading": d["reading"],
                        "score": d["score"],
                        "context": plain[start:end],
                    }
                )
    return {
        "total_segments": len({r["segment_id"] for r in planned["requests"]}),
        "total_units": len(planned["requests"]),
        "total_ruby_spans": total_spans,
        "flagged_count": len(flagged),
        "flagged_items": flagged,
    }


def execute_preflight(
    document: dict[str, Any],
    voices: dict[str, str],
    job: str | Path,
    scorer: Any = None,
    engine: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run ruby preflight scoring without synthesizing audio."""
    document = project_document(document)
    if document.get("contract") != CONTRACT:
        raise ValueError(f"{CONTRACT} の実行契約が必要です")
    job_dir = Path(job)
    if (job_dir / "job.json").exists():
        raise ValueError("新しいジョブIDを指定してください。既存の生成結果は変更しません")

    planned = build_plan(
        document["scenario"],
        document["settings"],
        voices=voices,
        selected=document.get("selection"),
        ruby_deferred=bool(document.get("ruby_filter")),
    )
    signature = plan_signature(planned)
    if signature != document.get("expected_plan"):
        raise ValueError("ホストと遠隔の生成計画が一致しません。判定を開始しません")

    if not document.get("ruby_filter"):
        document = copy.deepcopy(document)
        document["ruby_filter"] = {
            "mode": "auto_select",
            "threshold": DEFAULT_RUBY_THRESHOLD,
            "single_token_threshold": DEFAULT_SINGLE_TOKEN_THRESHOLD,
        }

    _, ruby_decisions = _resolve_ruby_plan(document, planned, voices, ruby_scorer=scorer)
    review = build_ruby_review(planned, ruby_decisions)
    job_dir.mkdir(parents=True, exist_ok=True)
    atomic_json(job_dir / "ruby_decisions.json", ruby_decisions)
    atomic_json(job_dir / "ruby_review.json", review)
    manifest = {
        "status": "preflight_complete",
        "authored_plan_signature": signature,
        "execution": planned["execution"],
        "provenance": engine or {},
        "ruby_decisions": ruby_decisions,
        "ruby_review": review,
    }
    atomic_json(job_dir / "job.json", manifest)
    return manifest


def _prepare_runtime_spec(model: str, runtimes: dict[str, Any]):
    """Download pinned v5 checkpoint + bundled tokenizer + codec and build provenance."""
    os.environ["USE_TF"] = "0"
    from . import environments as env_mod

    repo = env_mod.root() / "Irodori-TTS"
    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))

    import importlib.metadata
    from huggingface_hub import hf_hub_download, snapshot_download
    from .environments import IRODORI_COMMIT, MODEL_REVISIONS
    from .tts_dependencies import TOKENIZER_REVISIONS, WATERMARK_REVISION

    snap_dir = Path(
        snapshot_download(
            repo_id=model,
            revision=MODEL_REVISIONS[model],
            allow_patterns=["model.safetensors", "tokenizer/*"],
        )
    )
    checkpoint = str(snap_dir / "model.safetensors")
    tok_json = snap_dir / "tokenizer/tokenizer.json"
    if not Path(checkpoint).is_file() or not tok_json.is_file():
        raise RuntimeError(f"チェックポイントまたは同封トークナイザーが見つかりません: {snap_dir}")

    codec_repo = "Aratako/Semantic-DACVAE-Japanese-32dim"
    codec = hf_hub_download(codec_repo, "weights.pth", revision=MODEL_REVISIONS[codec_repo])
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    if commit != IRODORI_COMMIT:
        raise RuntimeError(f"Irodori-TTS のコードが検証済みの版と一致しません: {commit} != {IRODORI_COMMIT}")

    engine = dict(
        model=model,
        checkpoint_sha256=file_hash(checkpoint),
        bundled_tokenizer_sha256=file_hash(tok_json),
        irodori_commit=commit,
        model_revision=MODEL_REVISIONS[model],
        codec_revision=MODEL_REVISIONS[codec_repo],
        watermark_expected_payload="IRDTS",
        watermark_model_revision=WATERMARK_REVISION,
        tokenizer_revisions=TOKENIZER_REVISIONS,
        watermark_loader_sha256=file_hash(Path(__file__).parent / "tts_dependencies.py"),
        torch=importlib.metadata.version("torch"),
        worker_sha256=file_hash(__file__),
        contract=CONTRACT,
    )
    key = digest(engine)
    runtime = runtimes.get(key)
    if runtimes and runtime is None:
        raise RuntimeError("ロード済みモデルの実行契約が異なります。解放後に再実行してください")
    return engine, key, runtime, checkpoint, codec


def _ensure_loaded_runtime(
    runtime,
    key: str,
    runtimes: dict[str, Any],
    checkpoint: str,
    codec: str,
    label: str = "Irodori-TTS v5 をGPUへロードしています",
):
    if runtime is not None:
        return runtime
    from irodori_tts.inference_runtime import InferenceRuntime, RuntimeKey
    from .tts_dependencies import (
        pinned_text_tokenizers,
        pinned_watermark_backend,
        require_watermark,
    )

    print(f"PROGRESS {label}", flush=True)
    with pinned_watermark_backend(), pinned_text_tokenizers():
        runtime = InferenceRuntime.from_key(
            RuntimeKey(
                checkpoint=checkpoint,
                codec_repo=codec,
                model_device="cuda",
                codec_device="cuda",
                model_precision="fp32",
                codec_precision="fp32",
            )
        )
    require_watermark(runtime)
    runtimes[key] = runtime
    return runtime


def runtime_infer(model: str, runtimes: dict[str, Any]):
    engine, key, runtime, checkpoint, codec = _prepare_runtime_spec(model, runtimes)

    def get_ruby_scorer():
        nonlocal runtime
        from .ruby_core import RuntimeSpanScorer

        runtime = _ensure_loaded_runtime(runtime, key, runtimes, checkpoint, codec)
        scorer = getattr(runtime, "_irobuta_ruby_scorer", None)
        if scorer is None:
            scorer = RuntimeSpanScorer(runtime)
            runtime._irobuta_ruby_scorer = scorer
        return scorer

    def infer(request: dict[str, Any], destination: Path):
        nonlocal runtime
        import numpy as np
        import soundfile as sf
        from irodori_tts.inference_runtime import SamplingRequest
        from .tts_dependencies import require_watermark

        missing = set(request) - set(inspect.signature(SamplingRequest).parameters)
        if missing:
            raise RuntimeError(f"SamplingRequest の仕様が異なります: {sorted(missing)}")
        runtime = _ensure_loaded_runtime(runtime, key, runtimes, checkpoint, codec)
        result = runtime.synthesize(SamplingRequest(**request))
        require_watermark(runtime, result)
        audio = result.audios[0].detach().cpu().float().view(-1).numpy()
        if not audio.size or not np.isfinite(audio).all():
            raise RuntimeError("空または非有限値の音声が生成されました")
        audio, _ = apply_output_headroom(audio)
        sf.write(str(destination), audio, int(result.sample_rate), subtype="PCM_16")

    infer.get_ruby_scorer = get_ruby_scorer
    return infer, engine


def main(argv=None, runtimes: dict[str, Any] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--job", required=True)
    parser.add_argument("--voice", action="append", default=[])
    parser.add_argument("--runtime", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    document = project_document(load_json(args.project))
    if document.get("contract") != CONTRACT:
        raise ValueError(f"{CONTRACT} の実行契約が必要です")
    if (Path(args.job) / "job.json").exists():
        raise ValueError("新しいジョブIDを指定してください")
    voices = dict(item.split("=", 1) for item in args.voice)

    plan = build_plan(
        document["scenario"],
        document["settings"],
        voices=voices,
        selected=document.get("selection"),
        ruby_deferred=bool(document.get("ruby_filter")),
    )
    if plan_signature(plan) != document.get("expected_plan"):
        raise ValueError("ホストと遠隔の生成計画が一致しません")

    if runtimes is None and not args.runtime:
        from . import resident
        from .environments import executable

        Path(args.job).mkdir(parents=True, exist_ok=True)
        arguments = ["--project", args.project, "--job", args.job]
        for voice in args.voice:
            arguments += ["--voice", voice]
        if resident.enabled():
            resident.run(executable("tts"), ["synthesize", *arguments], args.job, args.project)
            return 0
        return subprocess.run(
            [executable("tts"), "-u", "-m", "irobuta_cli.worker", "--runtime", *arguments]
        ).returncode

    rt_map = runtimes if runtimes is not None else {}
    infer, engine = runtime_infer(plan["settings"]["ttsModel"], rt_map)
    if document.get("ruby_preflight"):
        mode = (document.get("ruby_filter") or {}).get("mode", "auto_select")
        scorer = infer.get_ruby_scorer() if mode == "auto_select" else None
        manifest = execute_preflight(document, voices, args.job, scorer=scorer, engine=engine)
        print(
            "JOB_STATUS",
            manifest["status"],
            f"flagged={manifest['ruby_review']['flagged_count']}",
            flush=True,
        )
        return 0

    manifest = execute(document, voices, args.job, infer, engine)
    if manifest["status"] != "complete":
        raise RuntimeError("選択範囲の生成が完了していません。job.jsonを確認してください")
    print("JOB_STATUS", manifest["status"], manifest["execution"]["scope"], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
