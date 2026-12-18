"""The Trust and Safety desk: list hand-off cases, take one, close one.

    guest-human-desk list
    guest-human-desk take HO-0001 --name "Ana Ribeiro"
    guest-human-desk close HO-0001 --note "Guest is safe at a hotel."

Taking a case stops the automatic check-ins: the human is talking to the guest.
"""

from __future__ import annotations

import argparse
import sys

from . import safety


def _print_case(case: dict) -> None:
    signals = ", ".join(case["safety_signals"]) or "none"
    print(f"{case['case_id']}  {case['status']:<17}  {case['ticket_id']}  {case['guest_name']}")
    print(f"    opened {case['created_at']} by {case['opened_by']}; signals: {signals}")
    print(f"    reason: {case['reason']}")
    if case["status"] == safety.WAITING:
        print(f"    check-ins sent: {case['check_ins_sent']}; next at {case['next_check_in_at']}")
    elif case["taken_by"]:
        print(f"    taken by {case['taken_by']} at {case['taken_at']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="guest-human-desk", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("list", help="Show cases that are not closed.")
    show.add_argument("--all", action="store_true", help="Include closed cases.")
    take = commands.add_parser("take", help="Take a case and stop the automatic check-ins.")
    take.add_argument("case_id")
    take.add_argument("--name", required=True, help="Your name, as the guest will see it.")
    close = commands.add_parser("close", help="Close a case.")
    close.add_argument("case_id")
    close.add_argument("--note", required=True, help="What was decided.")
    args = parser.parse_args(argv)

    try:
        if args.command == "list":
            cases = safety.list_cases(include_closed=args.all)
            if not cases:
                print("No open cases.")
            for case in cases:
                _print_case(case)
        elif args.command == "take":
            _print_case(safety.take_case(args.case_id.upper(), args.name))
        else:
            _print_case(safety.close_case(args.case_id.upper(), args.note))
    except (KeyError, ValueError) as exc:
        print(exc.args[0], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
