"""Local Linux operator CLI."""

import argparse
import json
import socket
import sys
from pathlib import Path

from .io.local import DEFAULT_SOCKET


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ostiary")
    parser.add_argument("--socket", type=Path, default=DEFAULT_SOCKET)
    commands = parser.add_subparsers(dest="op", required=True)
    commands.add_parser("status", help="show alarm state and zones")
    commands.add_parser("disarm", help="disarm and stop the siren")
    arm = commands.add_parser("arm")
    arm.add_argument("mode", choices=("home", "away"))
    arm.add_argument(
        "--bypass",
        metavar="ZONE",
        action="append",
        default=[],
        help="bypass this zone for this arming cycle (repeatable)",
    )
    args = parser.parse_args(argv)
    request = {"op": args.op}
    if args.op == "arm":
        request.update(mode=args.mode, bypass=args.bypass)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(10)
            sock.connect(str(args.socket))
            sock.sendall(json.dumps(request).encode() + b"\n")
            with sock.makefile("rb") as response:
                result = json.loads(response.readline())
        if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
            raise TypeError("invalid daemon response")
    except (OSError, TypeError, ValueError) as exc:
        print(f"ostiary: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
