"""Offline calendar, session replacement and Dash callback checks."""
from dataclasses import replace
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from mb_market_data.observation_overlay import ET, ObservationOverlayProjector
from mb_market_data.overlay_historical_sessions import (
    HistoricalSessionContext, HistoricalSessionSwitcher, choose_symbol, disabled_days, finished_calendar,
)
from mb_market_data.overlay_session_catalog import DatedSession
from mb_market_data.quote_dashboard import create_quote_dashboard
from mb_market_data.quote_dashboard_replay import QuoteDashboardReplayController
from mb_market_data.quote_journal_replay import MembershipRevisionEvent, ReplayTimeline
from mb_market_data.sampling_membership import SamplingHierarchyRevision

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
from dashboard_quote_observation_journal import parse_args

FIRST=date(2026,9,24)
LAST=date(2026,9,28)
DAYS=(str(FIRST),str(LAST))


def at(day,h,m=0):
    return datetime(day.year,day.month,day.day,h,m,tzinfo=ET)


def revision(day,symbols,hot=()):
    return SamplingHierarchyRevision(day,0,at(day,9,30),symbols,hot,hot,"unit-test")


def context(day,symbol,symbols=("TEST","OTHER")):
    r=revision(day,symbols,(symbols[-1],))
    event=MembershipRevisionEvent(r)
    selected=choose_symbol((r,),symbol,at(day,16))
    def make(s):
        return ObservationOverlayProjector(cache=None,symbol=s,session_date=day,
            historical_close_et=at(day,16),historical_halt_intervals=(),
            historical_evidence_note="Synthetic historical day "+str(day))
    controller=QuoteDashboardReplayController(
        timeline=ReplayTimeline(day,1,event.available_at_utc,event.available_at_utc),
        event_factory=lambda:iter((event,)),overlay_projector_factory=lambda:make(selected),
        symbol_projector_factory=make,overlay_end_at_utc=at(day,16))
    controller.finish()
    return HistoricalSessionContext(day,controller,(at(day,9,30),at(day,16)),
        lambda:[("Overlay",[("Journal",str(day))])],None,lambda:{"day":str(day)})


def make_switcher(loader=None):
    return HistoricalSessionSwitcher(context(FIRST,"TEST"),DAYS,
        loader or (lambda day,symbol:context(day,symbol)))


class HistoricalCalendarTests(unittest.TestCase):
    def test_disabled_days_skip_missing_weekday_and_weekend(self):
        self.assertEqual(disabled_days(DAYS),["2026-09-25","2026-09-26","2026-09-27"])

    def test_finished_catalog_excludes_open_missing_bounds_and_weekend(self):
        def saved(day,phase):
            return DatedSession(str(day),"root","plan",str(day),phase,None,None,None)
        candidates=[saved(FIRST,"FINISHED"),saved(date(2026,9,25),"COLLECTING"),
                    saved(date(2026,9,26),"FINISHED"),saved(LAST,"FINISHED_WITH_FINDINGS")]
        with patch("mb_market_data.overlay_historical_sessions.catalog_sessions",return_value=(candidates,{})), \
             patch("mb_market_data.overlay_historical_sessions.load_indicator_session_bounds",
                   side_effect=lambda journal,day:(at(day,9,30),at(day,16))):
            days,rejected=finished_calendar("root",now=at(LAST,17))
        self.assertEqual(days,DAYS)
        self.assertEqual(set(rejected),{"2026-09-25","2026-09-26"})

    def test_atomic_switch_retains_symbol_and_speed_with_equal_event_count(self):
        switcher=make_switcher()
        old=switcher.snapshot()
        switcher.set_speed(10)
        self.assertIsNone(switcher.adjacent(-1))
        self.assertEqual(switcher.adjacent(1),str(LAST))
        changed,_=switcher.switch(str(LAST))
        self.assertTrue(changed)
        new=switcher.snapshot()
        self.assertEqual(new.applied_event_count,old.applied_event_count)
        self.assertEqual(new.observation_overlay.symbol,"TEST")
        self.assertEqual(new.observation_overlay.session_date,LAST)
        self.assertEqual(new.speed,10)
        self.assertEqual(new.replay_time_utc,at(LAST,16))
        self.assertEqual(switcher.key,{"date":str(LAST),"generation":1})
        self.assertIn(str(LAST),str(switcher.information()))
        self.assertIsNone(switcher.adjacent(1))
        self.assertEqual(switcher.adjacent(-1),str(FIRST))

    def test_missing_symbol_uses_final_hot_then_focus_then_uni(self):
        s=make_switcher(lambda day,symbol:context(day,symbol,("AAA","BBB")))
        changed,detail=s.switch(str(LAST))
        self.assertTrue(changed)
        self.assertEqual(s.snapshot().observation_overlay.symbol,"BBB")
        self.assertIn("TEST unavailable",detail)

    def test_earlier_member_can_be_retained(self):
        first=revision(FIRST,("TEST","OTHER"))
        later=SamplingHierarchyRevision(FIRST,1,at(FIRST,11),("OTHER",),(),(),"test")
        self.assertEqual(choose_symbol((first,later),"TEST",at(FIRST,16)),"TEST")

    def test_failed_or_invalid_switch_does_not_replace_current(self):
        def fail(day,symbol):raise OSError("unreadable")
        s=make_switcher(fail)
        old=s.current
        with self.assertRaises(OSError):s.switch(str(LAST))
        with self.assertRaises(ValueError):s.switch("2026-09-25")
        self.assertIs(s.current,old)
        self.assertEqual(s.generation,0)

    def test_wrong_candidate_identity_not_published(self):
        s=make_switcher(lambda day,symbol:context(FIRST,symbol))
        with self.assertRaisesRegex(ValueError,"identity"):
            s.switch(str(LAST))
        self.assertEqual(s.current.day,FIRST)

    def test_default_dash_has_no_calendar_and_realtime_is_rejected(self):
        s=make_switcher()
        app=create_quote_dashboard(s.current.controller)
        self.assertNotIn(b"historical-date-picker",app.server.test_client().get("/_dash-layout").data)
        with self.assertRaisesRegex(ValueError,"explicit Historical"):
            create_quote_dashboard(s,live_mode=True,live_refresh=lambda:(0,"ok"),historical_sessions=s)

    def test_calendar_dash_switch_and_replay_redraw_same_event_count(self):
        s=make_switcher()
        app=create_quote_dashboard(s,historical_sessions=s)
        client=app.server.test_client()
        layout=client.get("/_dash-layout").get_json()
        def find(node,id):
            if isinstance(node,dict):
                if node.get("props",{}).get("id")==id:return node["props"]
                for value in node.values():
                    found=find(value,id)
                    if found is not None:return found
            elif isinstance(node,list):
                for value in node:
                    found=find(value,id)
                    if found is not None:return found
            return None
        picker=find(layout,"historical-date-picker")
        self.assertTrue(picker["with_portal"])
        self.assertEqual(picker["disabled_days"],disabled_days(DAYS))
        key,cb=next((k,v) for k,v in app.callback_map.items()
                    if any(i["id"]=="historical-date-next" for i in v["inputs"]))
        def call(key,cb,values,states,trigger):
            outputs=[{"id":o.component_id,"property":o.component_property} for o in cb["output"]]
            response=client.post("/_dash-update-component",json={"output":key,"outputs":outputs,
                "inputs":[dict(i,value=value) for i,value in zip(cb["inputs"],values)],
                "state":[dict(i,value=value) for i,value in zip(cb["state"],states)],
                "changedPropIds":[trigger]})
            self.assertEqual(response.status_code,200,response.data[:500])
            return response.get_json()["response"]
        changed=call(key,cb,[str(FIRST),0,1],[],"historical-date-next.n_clicks")
        self.assertEqual(changed["historical-loaded-date"]["children"],str(LAST))
        self.assertEqual(changed["historical-session-key"]["data"]["generation"],1)
        self.assertTrue(changed["historical-date-next"]["disabled"])
        self.assertEqual(s.snapshot().observation_overlay.session_date,LAST)
        replay_key,replay_cb=next((k,v) for k,v in app.callback_map.items()
                                  if any(i["id"]=="replay-toggle" for i in v["inputs"]))
        updated=call(replay_key,replay_cb,[0,0,0,0,0,60,s.key],[1,None],"historical-session-key.data")
        self.assertIn("market-state-grid",updated)
        self.assertEqual(updated["rendered-event-count"]["data"],1)
        invalid=call(key,cb,["2026-09-25",0,1],[],"historical-date-picker.date")
        self.assertEqual(invalid["historical-date-picker"]["date"],str(LAST))
        self.assertNotIn("historical-session-key",invalid)

    def test_date_cli_requires_loopback_historical_evidence(self):
        args=["day.sqlite3","--overlay-symbol","TEST","--historical-evidence-root","evidence",
              "--enable-historical-date-selection"]
        self.assertTrue(parse_args(args).enable_historical_date_selection)
        with self.assertRaises(SystemExit):parse_args(args+["--host","0.0.0.0"])
        with self.assertRaises(SystemExit):
            parse_args(["day.sqlite3","--overlay-symbol","TEST","--enable-historical-date-selection"])
