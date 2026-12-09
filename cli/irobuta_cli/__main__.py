"""Job control and status entry point for `python -m irobuta_cli`."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .jobs import control, load_manifest


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="irobuta_cli")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ctrl = sub.add_parser("control")
    p_ctrl.add_argument("--job", required=True)
    p_ctrl.add_argument("action", choices=["pause", "stop", "resume"])

    p_status = sub.add_parser("status")
    p_status.add_argument("--job", required=True)

    args = parser.parse_args(argv)
    if args.command == "control":
        control(Path(args.job), args.action)
        print("JOB_CONTROL", args.action, flush=True)
        return 0
    if args.command == "status":
        manifest = load_manifest(Path(args.job))
        print("JOB_STATUS_JSON", json.dumps(manifest, ensure_ascii=False), flush=True)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
