"""Local operator CLI. All alarm changes go through the authenticated Unix socket."""

import argparse
import getpass
import json
import socket
import sys
import warnings
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

from .io.local import DEFAULT_SOCKET
from .store import HISTORY_DEFAULT, HISTORY_MAX


def request(path: Path, body: dict) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(10)
        sock.connect(str(path))
        sock.sendall(json.dumps(body).encode() + b"\n")
        with sock.makefile("rb") as response:
            result = json.loads(response.readline())
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        raise TypeError("invalid daemon response")
    return result


def _show(op: str, result: dict) -> None:
    if not result["ok"]:
        print(result.get("message") or result.get("error", "Request refused."), file=sys.stderr)
    elif op == "history":
        if not result["events"]:
            print("No household alarm events recorded yet.")
        for event in result["events"]:
            when = datetime.fromtimestamp(event["at"]).astimezone()
            print(f"{when:%Y-%m-%d %H:%M:%S %Z}  {event['message']}")
    elif op == "doctor":
        print(result["homeowner_message"])
        for action in result["actions"]:
            print(f"- {action}")
        if not result["actions"]:
            print("No maintenance issues detected.")
    elif op.startswith("walk_"):
        print(f"Walk test: {result['state']}. {result['reason']}")
        for step in result["steps"]:
            print(f"- {step.get('label', step['zone'])}: {step['step']}. {step['instruction']}")
    elif op.startswith("contacts_"):
        print(f"Contact test: {result['state']}.")
        for who, state in result["contacts"].items():
            print(f"- {who}: {state.replace('_', ' ')}")
        if result["state"] == "pending":
            print("Ask each contact to tap Confirm on their test notification.")
    elif op == "commission_record":
        for name, entry in result["checks"].items():
            note = entry.get("evidence", entry["instructions"])
            print(f"- {name}: {entry['result']}. {note}")
        print(
            "All physical checks recorded as passed."
            if result["complete"]
            else "Physical commissioning is incomplete."
        )
    else:
        print(result.get("message", "Done."))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ostiary")
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('ostiary')}")
    parser.add_argument("--socket", type=Path, default=DEFAULT_SOCKET)
    parser.add_argument("--json", action="store_true", help="print the machine-readable response")
    commands = parser.add_subparsers(dest="op", required=True)
    commands.add_parser("status", help="show alarm state and zones")
    history = commands.add_parser(
        "history", help="show recent household alarm events in local time"
    )
    history.add_argument(
        "--limit",
        type=int,
        default=HISTORY_DEFAULT,
        metavar="N",
        help=f"show the last N events, 1–{HISTORY_MAX} (default: {HISTORY_DEFAULT})",
    )
    commands.add_parser("disarm", help="disarm and stop the siren")
    arm = commands.add_parser("arm")
    arm.add_argument("mode", choices=("home", "away"))
    arm.add_argument(
        "--bypass",
        metavar="ZONE",
        action="append",
        default=[],
        help="bypass one zone for this arming cycle (repeatable)",
    )
    setup = commands.add_parser("setup", help="create a sensor configuration interactively")
    setup.add_argument("--output", type=Path, required=True)
    setup.add_argument("--from-config", type=Path)
    commands.add_parser("commission", help="guide a live walk and two-contact test")
    commands.add_parser("doctor", help="explain current problems and how to fix them")
    commands.add_parser("set-pin", help="set or change the household PIN using a hidden prompt")
    for name, choices in (("walk", ("start", "status", "stop")), ("contacts", ("start", "status"))):
        commands.add_parser(name).add_argument("action", choices=choices)
    record = commands.add_parser("commission-record", help="show or record physical kit checks")
    subs = record.add_subparsers(dest="action", required=True)
    subs.add_parser("show")
    save = subs.add_parser("set")
    from .commissioning import CHECKS

    save.add_argument("check", choices=CHECKS)
    save.add_argument("result", choices=("pass", "fail", "pending"))
    save.add_argument("--evidence", required=True)
    args = parser.parse_args(argv)
    try:
        if args.op in {"setup", "commission"}:
            from .setup import commission, configure

            if args.op == "setup":
                return configure(args.output, args.from_config)
            return commission(lambda body: request(args.socket, body))
        op = args.op.replace("-", "_")
        body = {"op": op}
        if op == "history":
            if not 1 <= args.limit <= HISTORY_MAX:
                parser.error(f"--limit must be between 1 and {HISTORY_MAX}")
            body["limit"] = args.limit
        elif op == "arm":
            body.update(mode=args.mode, bypass=args.bypass)
        elif op == "set_pin":
            # getpass normally falls back to echoing on stdin. Fail closed without a tty.
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                pin = getpass.getpass("New household PIN (4–8 digits): ")
                if pin != getpass.getpass("Repeat new PIN: "):
                    raise ValueError("PINs did not match. Try again.")
            body["pin"] = pin
        elif op in {"walk", "contacts"}:
            op = body["op"] = op + "_" + args.action
        elif op == "commission_record":
            body["action"] = args.action
            if args.action == "set":
                body.update(check=args.check, result=args.result, evidence=args.evidence)
        result = request(args.socket, body)
    except (OSError, TypeError, ValueError, EOFError, getpass.GetPassWarning) as exc:
        print(f"ostiary: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    if args.json or op in ("status", "arm", "disarm"):
        print(json.dumps(result, indent=2))
    else:
        _show(op, result)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
