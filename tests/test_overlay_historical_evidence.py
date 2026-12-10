"""Offline historical-completion contract using synthetic sparse minute evidence."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

from mb_market_data.observation_overlay import ET, ObservationOverlayProjector
from mb_market_data.overlay_halts import OverlayHaltInterval, OverlayHaltResumption
from mb_market_data.overlay_historical_evidence import (
    HistoricalEvidenceReader, minute_bars, aggregate_five, candidate_anchor, SOURCE,
)
from mb_market_data.observation_overlay_view import (
    resolve_halt_segments, resolve_daily_halt_markers, build_observation_overlay_figure,
)
from mb_market_data.quote_dashboard import _overlay_description
import test_observation_overlay_view as fixture

DAY = date(2026,9,24)


def et(h,m,s=0):
    return datetime(2026,9,24,h,m,s,tzinfo=ET)


def candle(t,o,h,l,c,v):
    return {"datetime":int(t.timestamp()*1000),"open":o,"high":h,"low":l,"close":c,"volume":v}


def parsed(*rows):
    return minute_bars({"symbol":"TEST","candles":list(rows)},"TEST",et(0,0),et(16,0))


def bundle(folder,meta,files):
    folder.mkdir(parents=True)
    for name,raw in files.items():
        (folder/name).write_bytes(raw)
    meta=dict(meta,sha256={name:hashlib.sha256(raw).hexdigest() for name,raw in files.items()})
    (folder/"manifest.json").write_text(json.dumps(meta),encoding="utf-8")


def minute_bundle(root,symbol,rows):
    folder=root/f"{DAY}-{symbol}"/"minute"
    bundle(folder,{"kind":"schwab-price-history-1m-v1","symbol":symbol,"session_date":str(DAY),
        "frequency_minutes_requested":1,"extended_hours":True,"request_start_et":et(0,0).isoformat(),
        "request_end_et":et(16,0).isoformat(),"request_started_utc":et(17,0).isoformat(),
        "response_received_utc":et(17,0,1).isoformat(),"http_status":200},
        {"price_history_raw.json":json.dumps({"symbol":symbol,"candles":rows}).encode()})
    return folder


def completed_view(halt,anchor=None,quotes=(),daily=()):
    return replace(fixture.overlay(),replay_time_utc=et(16,0),quote_points=quotes,
        halt_intervals=daily,historical_halt_intervals=(halt,),
        historical_halt_anchors=(anchor,) if anchor else (),historical_close_et=et(16,0),
        historical_evidence_note="Synthetic retrospective evidence")


class HistoricalCompletionTests(unittest.TestCase):
    def test_sparse_aggregation_preserves_ohlcv_and_gaps(self):
        bars=parsed(candle(et(9,30),8,9,7,8.5,100),candle(et(9,34),8.5,10,8,9.5,200),
                    candle(et(9,45),10,10,10,10,50),candle(et(16,0),99,99,99,99,1))
        five=aggregate_five("TEST",bars)
        self.assertEqual([b.start_et for b in five],[et(9,30),et(9,45)])
        self.assertEqual((five[0].open,five[0].high,five[0].low,five[0].close,five[0].volume),
                         (8,10,7,9.5,300))
        self.assertEqual(sum(b.volume for b in five),350)

    def test_minute_parser_rejects_duplicate_and_wrong_symbol(self):
        row=candle(et(9,30),8,8,8,8,1)
        with self.assertRaises(ValueError):parsed(row,row)
        with self.assertRaises(ValueError):
            minute_bars({"symbol":"OTHER","candles":[row]},"TEST",et(0,0),et(16,0))

    def test_halt_start_minute_anchor_and_no_midpoint_needed(self):
        h=OverlayHaltInterval(et(10,32,24),et(10,37,24),"LUDP")
        bars=parsed(candle(et(10,31),8,8,8,8,100),candle(et(10,32),8,9,8,9,200))
        a=candidate_anchor(h,bars,et(16,0))
        self.assertEqual((a.candle_start_et,a.price,a.kind),(et(10,32),9,"halt-start minute"))

    def test_sparse_old_fallback_without_age_cutoff(self):
        h=OverlayHaltInterval(et(14,50,2),et(14,55,2),"LUDP")
        a=candidate_anchor(h,parsed(candle(et(13,5),22.38,22.38,22.38,22.38,200)),et(16,0))
        self.assertEqual((a.price,a.kind),(22.38,"earlier available minute"))
        segment,=resolve_halt_segments(completed_view(h,a),off_hours=True)
        self.assertEqual(segment.source_age_seconds,6242)

    def test_no_resume_contamination_or_boundary_start_anchor(self):
        bars=parsed(candle(et(10,31),8,8,8,8,1),candle(et(10,32),9,9,9,9,1))
        for h in (OverlayHaltInterval(et(10,32,24),et(10,32,50),"LUDP"),
                  OverlayHaltInterval(et(10,32,24),None,"LUDP")):
            self.assertEqual(candidate_anchor(h,bars,et(16,0)).price,8)
        # Positive volume wholly inside a halt is contradictory evidence.
        boundary=OverlayHaltInterval(et(10,32),et(10,37),"LUDP")
        self.assertIsNone(candidate_anchor(boundary,bars,et(16,0)))
        self.assertEqual(candidate_anchor(boundary,bars[:1],et(16,0)).price,8)
        h=OverlayHaltInterval(et(10,32,24),et(10,37,24),"LUDP")
        inside=parsed(candle(et(10,32),9,9,9,9,1),candle(et(10,34),9,9,9,9,1))
        self.assertIsNone(candidate_anchor(h,inside,et(16,0)))

    def test_saved_bundle_exact_symbol_switch_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            minute_bundle(root,"TEST",[candle(et(9,30),8,8,8,8,100)])
            minute_bundle(root,"OTHER",[candle(et(9,30),12,12,12,12,200)])
            r=HistoricalEvidenceReader(root,session_date=DAY,opens=et(9,30),closes=et(16,0))
            self.assertEqual(r.for_symbol("TEST").cache.candles[0].close,8)
            self.assertEqual(r.for_symbol("OTHER").cache.candles[0].close,12)
            self.assertIsNone(r.for_symbol("MISSING").cache)
            self.assertEqual(r.for_symbol("TEST").cache.source,SOURCE)

    def test_bundle_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);folder=minute_bundle(root,"TEST",[])
            (folder/"price_history_raw.json").write_bytes(b"tampered")
            r=HistoricalEvidenceReader(root,session_date=DAY,opens=et(9,30),closes=et(16,0))
            with self.assertRaisesRegex(ValueError,"SHA-256"):r.for_symbol("TEST")

    def test_shared_archive_does_not_fabricate_receipts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            rows=[{"symbol":s,"halt_date":"09/24/2026","halt_time":"10:32:24",
                   "retrieval_mode":"HISTORICAL","reason_code":"LUDP",
                   "resumption_date":"09/24/2026","resumption_trade_time":"10:37:24"}
                   for s in ("TEST","OTHER")]
            bundle(root/f"{DAY}-TEST"/"nasdaq",
                   {"kind":"nasdaq-historical-v1","symbol":"TEST","session_date":str(DAY),
                    "records":2,"retrieved_at_et":et(17,0).isoformat()},
                   {"raw.xml":b"<rss/>","normalized.json":json.dumps(rows).encode()})
            r=HistoricalEvidenceReader(root,session_date=DAY,opens=et(9,30),closes=et(16,0))
            e=r.for_symbol("OTHER")
            self.assertEqual(len(e.completed_intervals),1)
            self.assertEqual(e.daily_intervals,())
            self.assertIsNone(e.completed_intervals[0].first_observed_at_utc)

    def test_final_reconstruction_separate_from_early_replay(self):
        h=OverlayHaltInterval(et(10,32,24),et(10,37,24),"LUDP")
        daily=OverlayHaltInterval(h.start_et,None,"LUDP",et(11,12))
        a=candidate_anchor(h,parsed(candle(et(10,32),9,9,9,9,1)),et(16,0))
        p=ObservationOverlayProjector(cache=None,symbol="TEST",session_date=DAY,
            halt_intervals=(daily,),historical_halt_intervals=(h,),
            historical_halt_anchors=(a,),historical_close_et=et(16,0),
            historical_evidence_note="synthetic")
        early=p.snapshot(et(11,0))
        self.assertIsNone(early.historical_halt_intervals)
        self.assertEqual(early.halt_intervals,())
        self.assertEqual(resolve_halt_segments(early,off_hours=True),())
        final=p.snapshot(et(16,0))
        segment,=resolve_halt_segments(final,off_hours=True)
        self.assertEqual((segment.price,segment.end_et),(9,h.end_et))
        self.assertEqual(segment.first_observed_at_et,et(11,12))
        self.assertIsNone(segment.resumption_observed_at_et)
        self.assertEqual(resolve_daily_halt_markers(final,off_hours=True),())
        self.assertIn("retrospective",_overlay_description(final))

    def test_actual_quote_precedes_historical_estimate(self):
        h=OverlayHaltInterval(et(10,32,24),et(10,37,24),"LUDP")
        a=candidate_anchor(h,parsed(candle(et(10,32),9,9,9,9,1)),et(16,0))
        point=replace(fixture.overlay().quote_points[0],available_at_utc=et(10,33),
            values={"quote_last_price":8.5,"realtime":1,"quote_trade_time_ms":int(et(10,32,23).timestamp()*1000)})
        segment,=resolve_halt_segments(completed_view(h,a,(point,)),off_hours=True)
        self.assertEqual(segment.price,8.5)
        self.assertIn("recorded",segment.price_source)
        resume=replace(point,available_at_utc=h.end_et)
        segment,=resolve_halt_segments(completed_view(h,a,(resume,)),off_hours=True)
        self.assertEqual(segment.price,9)

    def test_missing_price_uses_nonprice_axis_and_same_legend_group(self):
        h=OverlayHaltInterval(et(10,32,24),et(10,37,24),"LUDP")
        value=completed_view(h)
        self.assertIsNone(resolve_halt_segments(value,off_hours=True)[0].price)
        fig=build_observation_overlay_figure(value,detailed_hover=True)
        trace,=[t for t in fig.data if t.name=="Nasdaq halts (price unavailable)"]
        self.assertEqual(trace.line.color,"#C3C3C3")
        self.assertEqual(trace.yaxis,"y4")
        self.assertEqual(trace.legendgroup,"nasdaq-halts")
        self.assertEqual(tuple(fig.layout.yaxis4.range),(0,1))
        self.assertTrue(trace.showlegend)

    def test_derived_candle_hover_and_legacy_cli_isolation(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
        from dashboard_quote_observation_journal import parse_args
        args=parse_args(["day.sqlite3","--overlay-symbol","TEST","--historical-evidence-root","evidence"])
        self.assertEqual(args.historical_evidence_root,Path("evidence"))
        with self.assertRaises(SystemExit):
            parse_args(["day.sqlite3","--overlay-symbol","TEST","--historical-evidence-root","evidence",
                        "--real-time-data-root","data"])
        value=fixture.overlay()
        value=replace(value,cache=replace(value.cache,source=SOURCE),historical_evidence_note="synthetic")
        fig=build_observation_overlay_figure(value,detailed_hover=True,shift_hover=True)
        self.assertTrue(any("Retrospective Schwab one-minute aggregation" in (t.hovertemplate or "")
                            for t in fig.data if t.name=="5-minute OHLC"))
