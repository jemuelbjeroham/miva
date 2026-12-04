"""Caller agent CLI (account setup and a test call). Numbers are printed masked.

python -m miva_caller number                 MIVA's numbers on the Twilio account
python -m miva_caller number --buy [--country US]
                                             buy one and write it into phone_directory.yaml as caller_id
python -m miva_caller verified               the account's verified caller IDs (a trial may only call these)
python -m miva_caller verify EMAIL           start verifying that person's number: Twilio calls it, they key
                                             in the code printed here
python -m miva_caller call EMAIL [--severity SEV1] [--channel CH-04] [--summary TEXT] [--on-air]
                                             a real test call through the desk (brief, status until it ends)
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from miva_config import settings
from miva_contracts import Severity
from miva_contracts.caller import PhoneCallRequest

from .application import CallerApplication
from .directory import PhoneDirectory, mask, set_caller_id
from .reporting import NullReporter
from .telephony.interfaces import TelephonyError
from .telephony.twilio import TwilioTelephony


async def number(buy: bool, country: str) -> int:
    cfg = settings()
    tw = TwilioTelephony(cfg)
    try:
        if buy:
            n = await tw.buy_number(country)
            set_caller_id(cfg.caller.directory_file, n)
            print(f"bought {mask(n)}; written to {cfg.caller.directory_file.name} as caller_id")
        else:
            nums = await tw.own_numbers()
            print("\n".join(mask(n) for n in nums) or "no voice numbers on the account (use --buy)")
    finally:
        await tw.aclose()
    return 0


async def verified() -> int:
    tw = TwilioTelephony(settings())
    try:
        nums = await tw.verified_numbers()
        print("\n".join(mask(n) for n in nums) or "no verified caller IDs")
    finally:
        await tw.aclose()
    return 0


async def verify(email: str) -> int:
    cfg = settings()
    who = PhoneDirectory.load(cfg.caller.directory_file).find(email)
    if who is None:
        print(f"{email} is not in {cfg.caller.directory_file.name}")
        return 2
    tw = TwilioTelephony(cfg)
    try:
        code = await tw.verify_number(who.phone, who.name)
    finally:
        await tw.aclose()
    print(f"Twilio is calling {mask(who.phone)} now: key in {code} when asked.")
    return 0


async def call(args: argparse.Namespace) -> int:
    req = PhoneCallRequest(
        incident_id=args.incident,
        people=[args.email],
        severity=Severity(args.severity),
        channel=args.channel,
        on_air=args.on_air,
        team=args.team,
        summary=args.summary,
        reason="test call",
    )
    async with CallerApplication(reporter=NullReporter()) as app:
        print(f"telephony: {app.telephony.name}; keypad: {app.desk.keypad}")
        res = await app.desk.request(req)
        print(f"accepted={res.accepted} detail={res.detail}")
        if not res.accepted or res.call is None:
            return 1
        seen = ""
        while True:
            c = app.desk.get(res.call.call_id)
            assert c is not None
            line = " | ".join(f"{a.person}: {a.state}{' answered' if a.answered else ''}" for a in c.attempts)
            if line != seen:
                print(line)
                seen = line
            if c.done:
                print(f"call {c.state}: {c.detail}")
                return 0 if c.state in ("reached", "acknowledged") else 1
            await asyncio.sleep(1)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m miva_caller")
    sub = p.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("number")
    n.add_argument("--buy", action="store_true")
    n.add_argument("--country", default="US")
    sub.add_parser("verified")
    v = sub.add_parser("verify")
    v.add_argument("email")
    c = sub.add_parser("call")
    c.add_argument("email")
    c.add_argument("--incident", default="INC-TEST")
    c.add_argument("--severity", default="SEV1", choices=[s.value for s in Severity])
    c.add_argument("--channel", default="CH-04")
    c.add_argument("--team", default="playout_sre")
    c.add_argument("--summary", default="Test call. Picture black on the main output.")
    c.add_argument("--on-air", action="store_true")
    args = p.parse_args(argv)
    try:
        if args.cmd == "number":
            return asyncio.run(number(args.buy, args.country))
        if args.cmd == "verified":
            return asyncio.run(verified())
        if args.cmd == "verify":
            return asyncio.run(verify(args.email))
        return asyncio.run(call(args))
    except TelephonyError as e:
        print(f"Twilio refused: {e} (code {e.code})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
