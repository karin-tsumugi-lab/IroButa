"""Versioned Colab runtime contract for Irodori-TTS v5. No ML imports."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from .core import digest, read_json

PYTHON_VERSION = "3.12.15"
UV_VERSION = "0.13.5"
IRODORI_COMMIT = "2cb61fbec0594815809cb59ed01487b1c7157060"
IRODORI_FILES = {
    "pyproject.toml": "7db58588e2462ebbaf7462ee14b5059243d50244a248cc846529cc50de0c0e69",
    "uv.lock": "692305ad57d51436666c69d7d337d7c79cf840d60910cb2f8a6632b23030c0eb",
}
MODEL_REVISIONS = {
    "Aratako/Irodori-TTS-v5-Small": "c3d7e80b0a139367c55c366b1b66106fed10ba06",
    "Aratako/Semantic-DACVAE-Japanese-32dim": "47376ee24834d7a05a48ebabfe3cde29b3c5e214",
}
ENGINES = ("tts",)


def root() -> Path:
    return Path(os.environ.get("IROBUTA_RUNTIME_ROOT", "/content"))


def marker_path() -> Path:
    return root() / "irobuta_environment.json"


def python_path(engine: str = "tts") -> Path:
    if engine != "tts":
        raise ValueError(f"未対応の準備対象です: {engine}")
    return root() / "Irodori-TTS/.venv/bin/python"


def signature(engine: str = "tts") -> str:
    if engine != "tts":
        raise ValueError(f"未対応の準備対象です: {engine}")
    return digest({
        "engine": "tts",
        "python": PYTHON_VERSION,
        "uv": UV_VERSION,
        "requirements": IRODORI_FILES,
        "irodori": IRODORI_COMMIT,
        "contract": "irobuta-v5-env-1",
    })


def snapshot(python: str | Path) -> dict:
    code = (
        "import sys, json, importlib.metadata as m; "
        "print(json.dumps({'python': sys.version.split()[0], "
        "'packages': {d.metadata['Name']: d.version for d in m.distributions()}}))"
    )
    return json.loads(subprocess.check_output([str(python), "-c", code], text=True, timeout=30))


def ready(engine: str = "tts", marker: dict | None = None, verify: bool = False) -> bool:
    if engine != "tts":
        raise ValueError(f"未対応の準備対象です: {engine}")
    if marker is None:
        marker = read_json(marker_path()) if marker_path().is_file() else {}
    record = marker.get("capabilities", {}).get("tts", {})
    valid = record.get("signature") == signature("tts") and python_path("tts").is_file()
    if valid and verify:
        try:
            actual = snapshot(python_path("tts"))
            valid = (
                actual["python"] == record.get("python") == PYTHON_VERSION
                and actual["packages"] == record.get("packages")
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            return False
    return valid


def executable(engine: str = "tts") -> str:
    if engine != "tts":
        raise ValueError(f"未対応の準備対象です: {engine}")
    override = os.environ.get("IROBUTA_TTS_PYTHON")
    if override:
        if not Path(override).is_file():
            raise ValueError("指定された実行環境が見つかりません")
        return override
    if not ready("tts", verify=True):
        raise ValueError("tts: この工程のライブラリを準備してください（版の未確認・変更を検出しました）")
    return str(python_path("tts"))
