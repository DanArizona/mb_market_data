"""Session-scoped presentation-only quiet requests for the independent monitor.

No collector, credentials, journal, scheduler, or process-control operations.
The monitor remains responsible for detecting and recording urgent conditions.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import time as clock
from uuid import uuid4
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
UTC = timezone.utc
NAME = "alert-control.json"
CONTRACT = "polling-alert-control-v1"


def now():
    return datetime.now(UTC)


def aware(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("An aware timestamp is required")
    return value.astimezone(UTC)


def parse_time(value):
    return aware(datetime.fromisoformat(value))


def next_midnight(day):
    return datetime.combine(day + timedelta(days=1), time.min, ET).astimezone(UTC)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def normal(reason, request_id=None, expires=None):
    return dict(mode="normal", active=False, request_id=request_id,
                expires_at_utc=expires, reason=reason)


def read_control(path, session_date, *, at):
    """Default to ordinary alarms if missing, invalid, expired or wrong day."""
    at = aware(at)
    try:
        day = date.fromisoformat(session_date)
        if day != at.astimezone(ET).date():
            return normal("not_current_et_session")
        value = read_json(path)
        if (not isinstance(value, dict) or value.get("contract") != CONTRACT
                or value.get("session_date") != session_date
                or type(value.get("request_id")) is not str
                or len(value["request_id"]) != 32
                or any(c not in "0123456789abcdef" for c in value["request_id"])):
            return normal("invalid_or_wrong_session_request")
        request_id = value["request_id"]
        issued = parse_time(value["requested_at_utc"])
        if issued > at or issued.astimezone(ET).date() != day:
            return normal("invalid_request_time")
        if value.get("mode") == "normal" and value.get("expires_at_utc") is None:
            return normal("operator_normal", request_id)
        if value.get("mode") != "quiet":
            return normal("invalid_mode")
        end = parse_time(value["expires_at_utc"])
        if not issued < end <= next_midnight(day):
            return normal("invalid_expiry")
        if at >= end:
            return normal("expired", request_id, end.isoformat())
        return dict(mode="quiet", active=True, request_id=request_id,
                    expires_at_utc=end.isoformat(), reason="operator_quiet")
    except FileNotFoundError:
        return normal("no_request")
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return normal("unreadable_or_invalid_request")


def create_request(day, mode, *, at, minutes=None, until_normal=False):
    at = aware(at)
    if day != at.astimezone(ET).date():
        raise ValueError("Only the current ET session can be controlled")
    if mode not in ("quiet", "normal"):
        raise ValueError("Unknown mode")
    if type(until_normal) is not bool:
        raise ValueError("Invalid duration")
    if mode == "normal":
        if minutes is not None or until_normal:
            raise ValueError("Normal mode has no duration")
        expires = None
    else:
        if until_normal:
            if minutes is not None:
                raise ValueError("Choose only one duration")
            expires = next_midnight(day)
        else:
            if minutes is None:
                minutes = 120
            if type(minutes) is not int or not 1 <= minutes <= 1440:
                raise ValueError("Quiet minutes must be 1..1440")
            expires = min(at + timedelta(minutes=minutes), next_midnight(day))
    return dict(contract=CONTRACT, session_date=str(day), request_id=uuid4().hex,
                mode=mode, requested_at_utc=at.isoformat(),
                expires_at_utc=expires.isoformat() if expires is not None else None)


def current_session_directory(data_root, *, at):
    """Require an existing exact dated controller plan; never create a session."""
    day = aware(at).astimezone(ET).date()
    root = Path(data_root).expanduser().resolve()
    state = root/"output"/"daily_session"/str(day)
    plan = read_json(state/"plan.json")
    if (not isinstance(plan, dict) or plan.get("contract") != "one-unlock-daily-flow-v1"
            or plan.get("session_date") != str(day)
            or Path(plan["data_root"]).resolve() != root
            or Path(plan["state_root"]).resolve() != state
            or not plan.get("independent_monitor")):
        raise ValueError("No matching independent-monitor session plan")
    return day, state/"health"


def status(directory, day, *, at):
    at = aware(at)
    requested = read_control(directory/NAME, str(day), at=at)
    observed = None
    confirmed = False
    try:
        supervisor = read_json(directory/"supervisor.json")
        ready = read_json(directory/"ready.json")
        if not isinstance(supervisor, dict) or not isinstance(ready, dict):
            raise ValueError("Invalid monitor acknowledgment")
        age = (at - parse_time(supervisor["at"])).total_seconds()
        mode = supervisor.get("alert_control")
        if (0 <= age <= 5 and supervisor["pid"] == ready["pid"]
                and supervisor["owner_pid"] == ready["owner_pid"]
                and ready.get("alarm_started") is True and isinstance(mode, dict)):
            observed = dict(mode=mode, at=supervisor["at"], pid=supervisor["pid"])
            confirmed = mode == requested
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        pass
    return dict(session_date=str(day), control_file=str(directory/NAME),
                requested=requested, monitor_acknowledgment=observed,
                confirmed=confirmed, provider_requests=0, polling_changes=False)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("quiet","normal","status","demo"))
    parser.add_argument("--market-data-root",type=Path)
    duration=parser.add_mutually_exclusive_group()
    duration.add_argument("--minutes",type=int)
    duration.add_argument("--until-normal",action="store_true")
    args=parser.parse_args(argv)
    if args.action=="demo":
        if args.market_data_root is not None or args.minutes is not None or args.until_normal:
            parser.error("Demo is isolated and takes no session/duration arguments")
        return desktop_demo()
    if args.market_data_root is None:
        parser.error("Exact --market-data-root required")
    if args.action!="quiet" and (args.minutes is not None or args.until_normal):
        parser.error("Duration applies only to quiet")
    at=now()
    day,directory=current_session_directory(args.market_data_root,at=at)
    if args.action!="status":
        from .acquisition_health import atomic_json
        request=create_request(day,args.action,at=at,minutes=args.minutes,
                               until_normal=args.until_normal)
        atomic_json(directory/NAME,request)
    # Do not claim that an old monitor or a pending request is already quiet.
    result=status(directory,day,at=now())
    if args.action!="status":
        deadline=clock.monotonic()+4
        while not result["confirmed"] and clock.monotonic()<deadline:
            clock.sleep(.2)
            result=status(directory,day,at=now())
        result["requested_command_id"]=request["request_id"]
        result["confirmed"]=result["confirmed"] and result["requested"]["request_id"]==request["request_id"]
    print(json.dumps(result,indent=2))
    if not result["confirmed"]:
        print("NOT CONFIRMED: check monitor status before relying on alert suppression.")
    return 0 if result["confirmed"] else 1


def desktop_demo():
    """Explicitly synthetic, audible desktop check; no production plan or file."""
    from .polling_alarm import DesktopAlarm
    alarm=DesktopAlarm()
    def payload(urgent):
        return dict(urgent=urgent,notices={},text="SYNTHETIC quiet-mode test only.",
                    channel_states={"uni":"RUNNING","focus":"RUNNING","hot":"RUNNING"},
                    observed_at_utc=now().isoformat(),status_path="")
    alarm.start()
    try:
        print("1: Normal: test alert should appear and sound.",flush=True)
        alarm.publish(payload({"hot:test":"Synthetic initial alert"}),quiet=False)
        clock.sleep(4)
        print("2: Quiet: alert should disappear; a new urgent condition must stay quiet.",flush=True)
        alarm.publish(payload({"hot:test":"Synthetic initial alert","uni:new":"Synthetic new alert"}),quiet=True)
        clock.sleep(12)
        print("3: Normal: outstanding alert should appear and sound.",flush=True)
        alarm.publish(payload({"uni:new":"Synthetic new alert"}),quiet=False)
        clock.sleep(4)
        print("4: Quiet and recovery: no popup or sound.",flush=True)
        alarm.publish(payload({}),quiet=True)
        clock.sleep(3)
        print("5: Normal: retained resolved notice should appear silently.",flush=True)
        alarm.publish(payload({}),quiet=False)
        clock.sleep(5)
    finally:
        alarm.close()
    print("Desktop demo finished. Confirm all five stages manually.")
    return 0
