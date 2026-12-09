"""Immutable takes, verified caches, Preceding Audio wiring, and streaming WAV assembly."""
from __future__ import annotations

import contextlib
import json
import os
import socket
import time
import uuid
import wave
from pathlib import Path
from typing import Any

from .core import atomic_json, digest, file_hash, read_json

# v5-Small supports up to 60s single generation; warn near the 60s ceiling.
V5_DURATION_CEILING_WARN_SEC = 58.0


def wav_info(path: str | Path) -> dict[str, Any]:
    with wave.open(str(path), "rb") as wav:
        if (
            wav.getcomptype() != "NONE"
            or wav.getsampwidth() != 2
            or wav.getnchannels() != 1
            or wav.getnframes() <= 0
        ):
            raise ValueError("空でないモノラルPCM16 WAVが必要です")
        frames, rate = wav.getnframes(), wav.getframerate()
        actual = 0
        while chunk := wav.readframes(65536):
            actual += len(chunk)
        if rate <= 0 or actual != frames * 2:
            raise ValueError("WAVのフレームが不正です")
        return {"frames": frames, "sample_rate": rate, "seconds": frames / rate}


def inside(job: str | Path, relative: str) -> Path:
    path = (Path(job) / relative).resolve()
    if not path.is_relative_to(Path(job).resolve()):
        raise ValueError("ジョブ外の音声パスは使えません")
    return path


@contextlib.contextmanager
def execution_guard(job: Path):
    """OS-owned lock: process death releases it."""
    with (job / ".execution.lock").open("a+b") as guard:
        try:
            if os.name == "nt":
                import msvcrt

                if guard.seek(0, 2) == 0:
                    guard.write(b"\0")
                    guard.flush()
                guard.seek(0)
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("この処理は実行中です。完了または停止後に再試行してください") from None
        yield


@contextlib.contextmanager
def job_lock(job: str | Path):
    job_dir = Path(job)
    job_dir.mkdir(parents=True, exist_ok=True)
    lock = job_dir / ".lock"
    token = uuid.uuid4().hex
    with execution_guard(job_dir):
        if lock.exists():
            lock.unlink()
        with lock.open("x", encoding="utf-8") as stream:
            json.dump(
                {"pid": os.getpid(), "host": socket.gethostname(), "token": token, "lock_version": 2},
                stream,
            )
        try:
            yield
        finally:
            if lock.exists() and read_json(lock).get("token") == token:
                lock.unlink()


def load_manifest(job: str | Path) -> dict[str, Any]:
    path = Path(job) / "job.json"
    return (
        read_json(path)
        if path.exists()
        else {
            "version": 5,
            "status": "new",
            "takes": [],
            "combined": None,
            "human_listening_review": "required; code does not validate voice identity, acting or emotional quality",
        }
    )


def find_take(job: str | Path, manifest: dict[str, Any], request_row: dict[str, Any]) -> dict[str, Any] | None:
    for take in reversed(manifest["takes"]):
        if take["id"] != request_row["id"] or take["fingerprint"] != request_row["fingerprint"]:
            continue
        path = inside(job, take["file"])
        try:
            if path.is_file() and file_hash(path) == take["sha256"]:
                wav_info(path)
                return take
        except (ValueError, wave.Error, EOFError):
            pass
    return None


def control(job: str | Path, action: str) -> None:
    job_dir = Path(job)
    if not (job_dir / "job.json").is_file():
        raise ValueError("既存ジョブを指定してください")
    if action == "resume":
        for name in (".pause", ".stop"):
            (job_dir / name).unlink(missing_ok=True)
    elif action in ("pause", "stop"):
        atomic_json(job_dir / f".{action}", {"requested_at": time.time()})
    else:
        raise ValueError("pause / stop / resume を指定してください")


def assembly(
    job: str | Path,
    plan: list[dict[str, Any]],
    pause: float,
    manifest: dict[str, Any],
    *,
    leading_pause_ms: int = 0,
    trailing_pause_ms: int = 0,
) -> dict[str, Any] | None:
    takes = [find_take(job, manifest, row) for row in plan]
    if any(take is None for take in takes):
        manifest["combined"] = None
        return None
    rates = {take["sample_rate"] for take in takes}
    if len(rates) != 1:
        raise ValueError("結合対象のサンプルレートが一致しません")
    rate = rates.pop()
    relative = f"combined/conversation_{uuid.uuid4().hex[:12]}.wav"
    destination = inside(job, relative)
    destination.parent.mkdir(parents=True, exist_ok=True)

    with wave.open(str(destination), "wb") as output:
        output.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        output.writeframesraw(b"\x00\x00" * int(rate * leading_pause_ms / 1000))
        for index, take in enumerate(takes):
            if index:
                gap = plan[index - 1].get("pause_after_ms")
                output.writeframesraw(
                    b"\x00\x00" * int(rate * (pause if gap is None else gap / 1000))
                )
            with wave.open(str(inside(job, take["file"])), "rb") as stream:
                while chunk := stream.readframes(65536):
                    output.writeframesraw(chunk)
        output.writeframesraw(b"\x00\x00" * int(rate * trailing_pause_ms / 1000))

    info = wav_info(destination)
    manifest["combined"] = {
        "file": relative,
        **info,
        "sha256": file_hash(destination),
        "take_files": [take["file"] for take in takes],
        "pause": pause,
    }
    return manifest["combined"]


def generate(
    job: str | Path,
    plan: list[dict[str, Any]],
    pause: float,
    synthesize,
    *,
    selected: list[str] | set[str] | None = None,
    regenerate: bool = False,
    provenance: dict[str, Any] | None = None,
    execution: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute synthesis requests sequentially, wiring Preceding Audio when `continuation_from` is set."""
    job_dir = Path(job)
    selected_set = set(selected or [r["id"] for r in plan])
    if not selected_set <= {r["id"] for r in plan}:
        raise ValueError("選択した発話IDが存在しません")

    row_by_id = {r["id"]: r for r in plan}

    with job_lock(job_dir):
        if execution is not None and (job_dir / "job.json").exists():
            raise ValueError("忠実生成には新しいジョブIDが必要です")
        manifest = load_manifest(job_dir)
        manifest.update(
            status="running",
            combined=None,
            errors=[],
            plan_sha256=digest(plan),
            provenance=provenance or {},
        )
        if execution is not None:
            manifest["execution"] = execution
        atomic_json(job_dir / "plan.json", plan)
        atomic_json(job_dir / "job.json", manifest)

        pending = [
            r
            for r in plan
            if r["id"] in selected_set and (regenerate or not find_take(job_dir, manifest, r))
        ]
        processed = 0
        for row in plan:
            if (job_dir / ".stop").exists() or (job_dir / ".pause").exists():
                manifest["status"] = "stopped" if (job_dir / ".stop").exists() else "paused"
                atomic_json(job_dir / "job.json", manifest)
                return manifest
            if row["id"] not in selected_set or (not regenerate and find_take(job_dir, manifest, row)):
                continue

            processed += 1
            print(f"PROGRESS 音声生成: {processed}/{len(pending)}件目を処理中", flush=True)
            relative = f"audio/{row['id']}_{row['fingerprint'][:12]}_{uuid.uuid4().hex[:8]}.wav"
            destination = inside(job_dir, relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            temporary = destination.with_suffix(".partial.wav")
            try:
                actual_request = dict(row["request"])
                cont_from = row.get("continuation_from")
                if cont_from is not None:
                    src_row = row_by_id.get(cont_from)
                    src_take = find_take(job_dir, manifest, src_row) if src_row else None
                    if src_row is None or src_take is None:
                        raise RuntimeError(f"先行発話 '{cont_from}' の生成済み音声が見つからないため継続生成できません")
                    actual_request["continuation_wav"] = str(inside(job_dir, src_take["file"]))
                    actual_request["original_text"] = src_row["request"]["text"]

                started = time.perf_counter()
                synthesize(actual_request, temporary)
                info = wav_info(temporary)
                os.replace(temporary, destination)
                take = {
                    "id": row["id"],
                    "fingerprint": row["fingerprint"],
                    "file": relative,
                    **info,
                    "sha256": file_hash(destination),
                    "seed": row["request"]["seed"],
                    "continuation_from": cont_from,
                    "generation_seconds": time.perf_counter() - started,
                }
                manifest["takes"].append(take)
                print("WAV_READY", relative, flush=True)
            except Exception as exc:
                temporary.unlink(missing_ok=True)
                manifest["errors"].append({"id": row["id"], "error": str(exc)})
                print("WAV_FAILED", row["id"], str(exc), flush=True)
            atomic_json(job_dir / "job.json", manifest)

        try:
            print("PROGRESS 音声生成: 結合・整合性確認中", flush=True)
            manifest["duration_warnings"] = [
                {
                    "id": row["id"],
                    "seconds": take["seconds"],
                    "reason": "60秒上限付近のため、末尾の欠落を試聴してください。必要なら分割して再生成してください。",
                }
                for row in plan
                if (take := find_take(job_dir, manifest, row))
                and take["seconds"] >= V5_DURATION_CEILING_WARN_SEC
            ]
            combined = (
                assembly(
                    job_dir,
                    plan,
                    pause,
                    manifest,
                    leading_pause_ms=execution["leading_pause_ms"],
                    trailing_pause_ms=execution["trailing_pause_ms"],
                )
                if execution is not None
                else assembly(job_dir, plan, pause, manifest)
            )
            manifest["status"] = (
                "failed" if manifest["errors"] else ("complete" if combined else "partial")
            )
        except Exception as exc:
            manifest["errors"].append({"id": "assembly", "error": str(exc)})
            manifest["status"] = "failed"
        atomic_json(job_dir / "job.json", manifest)
        return manifest
