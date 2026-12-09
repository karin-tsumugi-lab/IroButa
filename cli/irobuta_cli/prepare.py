"""Prepare the pinned Irodori-TTS v5 virtual environment on Colab."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import uuid

from . import environments as env
from .core import atomic_json, file_hash


def run(command, cwd=None) -> None:
    subprocess.run([str(v) for v in command], cwd=cwd, check=True)


def bootstrap_uv():
    target = env.root() / "irobuta_tools"
    binary = target / "bin/uv"
    if binary.is_file():
        version = subprocess.check_output([str(binary), "--version"], text=True).split()[1]
        if version != env.UV_VERSION:
            raise RuntimeError("準備ツールの版が異なります。新しいランタイムを使用してください")
        return binary
    target.mkdir(parents=True, exist_ok=True)
    run([sys.executable, "-m", "pip", "install", "--no-deps", "--target", target, f"uv=={env.UV_VERSION}"])
    if not binary.is_file():
        raise RuntimeError("準備ツール(uv)を確認できません")
    return binary


def tts_repository():
    repo = env.root() / "Irodori-TTS"
    if not repo.exists():
        repo.mkdir(parents=True)
        run(["git", "init", repo])
        run(["git", "remote", "add", "origin", "https://github.com/Aratako/Irodori-TTS.git"], repo)
        run(["git", "fetch", "--depth", "1", "origin", env.IRODORI_COMMIT], repo)
        run(["git", "checkout", "--detach", "FETCH_HEAD"], repo)
    if not (repo / ".git").is_dir():
        raise RuntimeError("既存のIrodoriフォルダーを上書きしません。別のランタイムを使用してください")
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=repo, text=True).strip()
    if sha != env.IRODORI_COMMIT or dirty:
        raise RuntimeError("既存のIrodoriに変更または版の違いがあります。新しいランタイムを使用してください")
    for name, checksum in env.IRODORI_FILES.items():
        if file_hash(repo / name) != checksum:
            raise RuntimeError("Irodoriの依存定義が検証済みの版と一致しません")
    return repo


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", choices=[*env.ENGINES, "all"], default="tts")
    parser.parse_args(argv)

    marker = env.marker_path()
    previous = json.loads(marker.read_text(encoding="utf-8")) if marker.exists() else {}
    state = {
        "id": previous.get("id") or uuid.uuid4().hex,
        "schema": 2,
        "capabilities": dict(previous.get("capabilities", {})),
    }

    if env.ready("tts", state, verify=True):
        print("PROGRESS tts: 検証済みの準備を再利用します", flush=True)
    else:
        from .resident import unload

        unload()
        state["capabilities"].pop("tts", None)
        state["prepared"] = False
        atomic_json(marker, state)
        print("PROGRESS tts: 音声合成環境を準備中（モデル本体はまだ読み込みません）", flush=True)
        uv = bootstrap_uv()
        repo = tts_repository()
        run([uv, "sync", "--locked", "--no-dev", "--extra", "cu128", "--python", env.PYTHON_VERSION], repo)
        for name, checksum in env.IRODORI_FILES.items():
            if file_hash(repo / name) != checksum:
                raise RuntimeError("環境構築が依存定義を変更しました")
        versions = env.snapshot(env.python_path("tts"))
        if versions["python"] != env.PYTHON_VERSION:
            raise RuntimeError(f"Pythonの版が指定と一致しません: {versions['python']} != {env.PYTHON_VERSION}")
        state["capabilities"]["tts"] = {"signature": env.signature("tts"), **versions}
        state["prepared"] = True
        atomic_json(marker, state)

    state["prepared"] = env.ready("tts", state)
    atomic_json(marker, state)
    print(json.dumps({"prepared_engines": ["tts"], "capabilities": list(state["capabilities"])}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
