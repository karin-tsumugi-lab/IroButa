"""Fixed Colab CLI entry for IroButa v5: emits receipts and immutable recovery ZIPs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import traceback
import zipfile

job_id = os.environ["IROBUTA_JOB"]
if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", job_id):
    raise ValueError("Invalid job ID")

runtime_root = Path(os.environ.get("IROBUTA_RUNTIME_ROOT", "/content"))
root = runtime_root / "irobuta_cli_runs" / job_id
root.mkdir(parents=True, exist_ok=True)
background = os.environ.get("IROBUTA_BACKGROUND") == "1"
code_root = (
    Path(os.environ["IROBUTA_CODE_ROOT"])
    if background
    else Path(tempfile.mkdtemp(prefix="irobuta-cli-code-", dir=str(runtime_root)))
)
if not background:
    with zipfile.ZipFile(runtime_root / "irobuta_cli_code.zip") as archive:
        for member in archive.infolist():
            path = (code_root / member.filename).resolve()
            if not path.is_relative_to(code_root.resolve()) or not member.filename.endswith(".py"):
                raise ValueError("Invalid code archive")
        archive.extractall(code_root)

sys.path.insert(0, str(code_root))
from irobuta_cli.core import CONTRACT, atomic_json, read_json
from irobuta_cli.planner import project_document

action = os.environ["IROBUTA_ACTION"]
args = json.loads(os.environ.get("IROBUTA_ARGS", "[]"))
nonce = os.environ["IROBUTA_NONCE"]
if not re.fullmatch(r"[a-f0-9]{32}", nonce):
    raise ValueError("Invalid invocation nonce")

receipt_path = root / "receipts" / f"{nonce}.json"
active_path = root / ".active.json"
receipt = {"action": action, "job_id": job_id, "nonce": nonce, "ok": False, "exit_code": 1}
if background:
    receipt = read_json(receipt_path)


def write_recovery(value: dict) -> None:
    archive_path = runtime_root / f"irobuta_cli_{job_id}_{nonce}_recovery.zip"
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("receipt.json", json.dumps(value, ensure_ascii=False))
        for path in root.rglob("*"):
            if path.name == "receipt.json" or (
                value.get("exit_code") is None and path.suffix == ".wav"
            ):
                continue
            if (
                path.is_file()
                and not path.is_symlink()
                and path.resolve().is_relative_to(root.resolve())
            ):
                archive.write(path, path.relative_to(root).as_posix())


if action == "inspect":
    workers = []
    for marker in root.parent.glob("*/.active.json"):
        active = read_json(marker)
        try:
            os.kill(active["pid"], 0)
        except ProcessLookupError:
            continue
        workers.append({"job": marker.parent.name, "pid": active["pid"]})
    receipt.update(ok=True, exit_code=0, inspection={"active_workers": workers})
    atomic_json(receipt_path, receipt)
    write_recovery(receipt)
    print("REMOTE_INSPECTION", json.dumps(receipt), flush=True)
elif action == "collect":
    receipt = read_json(receipt_path)
    log = root / f"execution_{nonce}.log"
    if log.exists():
        with log.open("rb") as stream:
            stream.seek(max(0, log.stat().st_size - 12000))
            lines = stream.read().decode("utf-8", errors="replace").splitlines()
        progress = [line for line in lines if line.startswith("PROGRESS ")]
        if progress:
            print(progress[-1], flush=True)
    write_recovery(receipt)
    print("REMOTE_STATUS", json.dumps(receipt, ensure_ascii=False), flush=True)
elif not background and action in ("prepare", "synthesize"):
    import fcntl

    with (root.parent / ".launch.lock").open("a") as launch_lock:
        fcntl.flock(launch_lock, fcntl.LOCK_EX)
        for marker in root.parent.glob("*/.active.json"):
            active = read_json(marker)
            try:
                os.kill(active["pid"], 0)
            except ProcessLookupError:
                continue
            raise RuntimeError("このColabランタイムには実行中の工程があります。重複起動しません")
        upload = runtime_root / f"irobuta_cli_{job_id}_project_upload.json"
        if os.environ.get("IROBUTA_IMPORT_PROJECT") == "1":
            incoming = project_document(read_json(upload))
            if incoming.get("contract") == CONTRACT and (root / "job/job.json").exists():
                receipt.update(
                    status="failed",
                    error="新しいジョブIDを指定してください",
                    exit_code=1,
                    ok=False,
                )
                write_recovery(receipt)
                atomic_json(receipt_path, receipt)
                raise SystemExit(1)
            atomic_json(root / "project.json", incoming)
        receipt.update(exit_code=None, status="running")
        atomic_json(receipt_path, receipt)
        env = {
            **os.environ,
            "IROBUTA_BACKGROUND": "1",
            "IROBUTA_IMPORT_PROJECT": "0",
            "IROBUTA_CODE_ROOT": str(code_root),
        }
        with (root / f"launcher_{nonce}.log").open("a", encoding="utf-8") as stream:
            process = subprocess.Popen(
                [sys.executable, str(code_root / "irobuta_colab_entry.py")],
                env=env,
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        atomic_json(active_path, {"nonce": nonce, "pid": process.pid})
    print("REMOTE_STARTED", process.pid, flush=True)
else:
    def execute() -> None:
        global receipt
        try:
            if action == "prepare":
                command = [sys.executable, "-u", "-m", "irobuta_cli.prepare", *args]
            elif action == "synthesize":
                command = [
                    sys.executable,
                    "-u",
                    "-m",
                    "irobuta_cli.worker",
                    "--job",
                    str(root / "job"),
                    "--project",
                    str(root / "project.json"),
                    *args,
                ]
            elif action == "status":
                command = [
                    sys.executable,
                    "-u",
                    "-m",
                    "irobuta_cli",
                    "status",
                    "--job",
                    str(root / "job"),
                    *args,
                ]
            elif action == "control":
                command = [sys.executable, "-u", "-m", "irobuta_cli", "control", *args]
            else:
                raise ValueError(f"Unsupported remote action: {action}")

            environment = {
                **os.environ,
                "PYTHONPATH": str(code_root),
                "PYTHONUNBUFFERED": "1",
                "IROBUTA_RESIDENT_TTS": "1",
            }
            with (root / f"execution_{nonce}.log").open("a", encoding="utf-8") as log:
                process = subprocess.Popen(
                    command,
                    cwd=code_root,
                    env=environment,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                for line in process.stdout:
                    log.write(line)
                    log.flush()
                    print(line, end="", flush=True)
                    if line.startswith("PROGRESS "):
                        receipt["progress_message"] = line[9:].strip()[:240]
                        atomic_json(receipt_path, receipt)
                receipt["exit_code"] = process.wait()
                receipt["ok"] = receipt["exit_code"] == 0
                env_marker = runtime_root / "irobuta_environment.json"
                if action == "prepare" and env_marker.is_file():
                    atomic_json(root / "job/runtime_environment.json", read_json(env_marker))
        except Exception:
            receipt["error"] = traceback.format_exc()
            receipt.update(exit_code=1, ok=False)
        finally:
            receipt["status"] = "complete" if receipt["ok"] else "failed"
            write_recovery(receipt)
            atomic_json(receipt_path, receipt)
            if background:
                if active_path.exists() and read_json(active_path).get("nonce") == nonce:
                    active_path.unlink()
            print("REMOTE_RECEIPT", json.dumps(receipt, ensure_ascii=False), flush=True)

    execute()
