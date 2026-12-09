"""Bounded, read-only Colab discovery for IroButa v5."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path


def capture(cli: list[str], args: list[str], timeout: int = 45) -> str:
    from irobuta_colab_cli import timed_colab_command

    result = subprocess.run(
        timed_colab_command(cli, args, timeout),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if result.returncode:
        details = (result.stderr + "\n" + result.stdout).lower()
        if "connection was lost" in details:
            raise RuntimeError("Colabとの通信が途中で切れました。再接続して状態を確認してください")
        if any(word in details for word in ("invalid_grant", "unauthenticated", "authentication failed")):
            raise RuntimeError("Colab CLIの認証を確認してください")
        raise RuntimeError("Colab CLIから正常な応答を受け取れませんでした。通信・認証を確認してください")
    return re.sub(r"\x1b\[[0-9;]*m", "", result.stdout + "\n" + result.stderr)


def inventory(cli: list[str]) -> list[dict[str, str]]:
    raw = capture(cli, ["sessions"])
    entries = []
    for line in raw.splitlines():
        match = re.fullmatch(
            r"\[([A-Za-z0-9_-]{1,60})\]\s+([^|\s]+)\s*\|\s*Hardware:\s*([^|]+)(?:\|.*)?",
            line.strip(),
        )
        if match:
            entries.append({"name": match[1], "identity": match[2], "hardware": match[3].strip()})
    if not entries and "No active sessions found on server." not in raw:
        raise RuntimeError(
            "ランタイム一覧の応答形式を確認できません。ランタイムが無いとは判断しません"
            "（Colab CLI 0.7.5 専用です。0.8.0以降へ更新していないか確認してください）"
        )
    if len({e["name"] for e in entries}) != len(entries):
        raise RuntimeError("ランタイム名が重複しています")
    return entries


def probe(cli: list[str], session: str, job: str, nonce: str = "") -> dict:
    from . import environments as runtime_env
    from irobuta_colab_cli import remote_path

    expected = {
        engine: {
            "signature": runtime_env.signature(engine),
            "python": runtime_env.python_path(engine).as_posix(),
        }
        for engine in runtime_env.ENGINES
    }
    path = Path(__file__).resolve().parent.parent / "irobuta_session_probe.py"
    raw = capture(
        cli,
        [
            "exec",
            "-s",
            session,
            "--timeout",
            "30",
            "--env",
            "IROBUTA_PROBE_JOB=" + job,
            "--env",
            "IROBUTA_PROBE_NONCE=" + nonce,
            "--env",
            "IROBUTA_EXPECT_RUNTIME=" + json.dumps(expected),
            "-f",
            remote_path(path),
        ],
        45,
    )
    lines = [
        line.partition("IROBUTA_CONNECTION ")[2]
        for line in raw.splitlines()
        if line.startswith("IROBUTA_CONNECTION ")
    ]
    if len(lines) != 1:
        raise RuntimeError("Colabから接続確認の応答を受け取れませんでした")
    value = json.loads(lines[0])
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("workers"), list)
        or type(value.get("prepared")) is not bool
    ):
        raise ValueError("接続確認の応答が不正です")
    return value
