"""Resolve the Colab CLI executable and WSL/Windows paths without shell interpolation."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent


def wsl_path(path: str | Path) -> str:
    p = Path(path).resolve()
    return "/mnt/" + p.drive[0].lower() + "/" + p.as_posix()[3:] if os.name == "nt" else str(p)


def colab_command() -> list[str]:
    """Resolve the `colab` CLI executable."""
    override = os.environ.get("IROBUTA_COLAB_BIN") or os.environ.get("YOMIBUTA_COLAB_BIN")
    if os.name != "nt":
        binary = override or shutil.which("colab")
        if not binary:
            candidate = Path.home() / ".local/bin/colab"
            if candidate.is_file():
                binary = str(candidate)
        if not binary:
            raise RuntimeError("Colab CLI が見つかりません。IROBUTA_COLAB_BIN で実行ファイルを指定してください")
        return [binary]

    if not override:
        command = [
            "wsl",
            "-e",
            "python3",
            "-c",
            "from pathlib import Path; import shutil; p=shutil.which('colab'); q=Path.home()/'.local/bin/colab'; print(p or (str(q) if q.is_file() else ''))",
        ]
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8", timeout=30
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                "WSLの起動・Colab CLIの確認が時間切れです。IROBUTA_COLAB_BIN で実行ファイルを指定してください"
            ) from None
        override = result.stdout.strip() if result.returncode == 0 else ""
    if not override or "\n" in override or "\r" in override:
        raise RuntimeError(
            "WSLのColab CLIが見つかりません。IROBUTA_COLAB_BIN でWSL内の実行ファイルを指定してください"
        )
    os.environ["IROBUTA_COLAB_BIN"] = override
    return ["wsl", "-e", override]


if __name__ == "__main__":
    raise SystemExit(subprocess.run([sys.executable, *sys.argv[1:]]).returncode)
