"""Dependency-free core utilities and constants for IroButa v5. No ML imports."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path

from . import CONTRACT, SCHEMA_VERSION

DEFAULT_MODEL = "Aratako/Irodori-TTS-v5-Small"
TTS_MODELS = (DEFAULT_MODEL,)

SPEAKER_ATTRS = {
    "age": ("young_adult", "adult", "elderly"),
    "gender": ("feminine", "masculine"),
    "pitch": ("high", "mid", "low"),
    "timbre": ("clear", "warm", "soft", "husky", "bright", "resonant"),
}


def digest(data) -> str:
    return hashlib.sha256(
        json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()


def file_hash(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def identifier(value, label: str, length: int = 40) -> str:
    if (
        not isinstance(value, str)
        or not re.fullmatch(rf"[A-Za-z0-9_-]{{1,{length}}}", value)
        or value in {"__proto__", "constructor", "prototype"}
    ):
        raise ValueError(f"{label}: 不正なID")
    return value


def read_json(path: str | Path):
    p = Path(path)
    if p.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("JSONは2MiB以内にしてください")
    return json.loads(
        p.read_text(encoding="utf-8-sig"),
        parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"非有限値: {value}")),
    )


def load_json_strict(path: str | Path):
    """Read JSON rejecting duplicate keys, NaN/Infinity, and files over 2 MiB."""
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError("重複したJSONキー: " + key)
            out[key] = value
        return out

    p = Path(path)
    if p.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("JSONは2MiB以内にしてください")
    return json.loads(
        p.read_text(encoding="utf-8-sig"),
        object_pairs_hook=pairs,
        parse_constant=lambda v: (_ for _ in ()).throw(ValueError("非有限値: " + v)),
    )


def atomic_json(path: str | Path, data) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    temporary = p.with_name(p.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(
            json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        for attempt in range(6):
            try:
                os.replace(temporary, p)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32) or attempt == 5:
                    raise
                time.sleep(0.02 * (2 ** attempt))
    finally:
        temporary.unlink(missing_ok=True)


__all__ = [
    "CONTRACT",
    "DEFAULT_MODEL",
    "SCHEMA_VERSION",
    "SPEAKER_ATTRS",
    "TTS_MODELS",
    "atomic_json",
    "digest",
    "file_hash",
    "identifier",
    "load_json_strict",
    "read_json",
]
