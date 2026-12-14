"""Offline indicator sensitivity tests; no provider or production access."""
from contextlib import closing
from datetime import datetime,timezone
from decimal import Decimal
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
import probe_indicator_sensitivity as s

p,f=s.p,s.f
START=p._ms(datetime(2026,12,4,14,30,tzinfo=timezone.utc))
END=START+180000


def bar(o="10",h="12",l="9",c="11",v="2.125001"):
    return p.make_bar(o,h,l,c,v,1)


def observation(ms,volume=100,aid=None,status="Normal"):
    t=(START+ms)*1000
    return dict(t_us=t,acquisition_id=aid or str(ms),channel="hot",
                channel_revision=1,scheduled_at_utc=f.iso_us(t),
                completed_at_utc=f.iso_us(t),quote_status="quote",realtime=1,
                security_status=status,actual_price=Decimal("10"),
                actual_volume_micros=volume*p.MICROS if volume is not None else None,
                actual_trade_time_ms=START+ms-1)


def fields(rows,ohl=(10,12,9)):
    return {r["acquisition_id"]:dict(eligible=True,regular_trade=True,ohl=ohl,
            receipt_utc=r["completed_at_utc"],regular_trade_time_ms=START)
            for r in rows}


def simulate(seconds,minutes,rows,delay=0,additional=None):
    return list(s.indicator_rows(seconds,minutes,rows,
               fields(rows) if additional is None else additional,start=START,end=END,delay=delay))


class SensitivityTests(unittest.TestCase):
    def test_common_price_formula_and_unfinished_bar_exclusion(self):
        seconds={START:bar(),START+1000:bar("11","14","8","13")}
        rows=[observation(ms) for ms in (999,1000,1999,2000)]
        out=simulate(seconds,{},rows)
        self.assertIsNone(out[0]["modeled_range"]["range"])
        self.assertAlmostEqual(out[1]["modeled_range"]["range"],30)
        self.assertAlmostEqual(out[2]["modeled_range"]["range"],30)
        self.assertAlmostEqual(out[3]["modeled_range"]["range"],60)
        self.assertAlmostEqual(out[3]["modeled_range"]["pRange"],40)
        self.assertAlmostEqual(out[3]["modeled_range"]["nRange"],20)
        self.assertEqual(out[1]["actual_range"],out[1]["modeled_range"])

    def test_delay_and_minute_do_not_leak_future_range(self):
        seconds={START:bar()}
        minutes={START:bar("10","100","1","10","25")}
        rows=[observation(ms) for ms in (2999,3000,62000)]
        out=simulate(seconds,minutes,rows,delay=2000)
        self.assertIsNone(out[0]["modeled_ohl"])
        self.assertEqual(out[1]["modeled_ohl"],["10","12","9"])
        self.assertEqual(out[-1]["modeled_ohl"],out[1]["modeled_ohl"])

    def test_rolling_full_window_exact_micros(self):
        seconds={START+1000:bar(v="2.125001")}
        minutes={START:bar(v="3.250002")}
        rows=[observation(0,100),observation(60000,105),observation(62000,105)]
        out=simulate(seconds,minutes,rows)
        first=out[1]["rolling"]
        self.assertEqual(first["actual"]["status"],"ready")
        self.assertEqual(first["actual"]["mode"],"rolling")
        self.assertEqual(first["actual"]["volume_micros"],5000000)
        self.assertEqual(first["second_only"]["volume_micros"],2125001)
        self.assertEqual(first["minute_reconciled"]["volume_micros"],2125001)
        self.assertEqual(out[-1]["rolling"]["minute_reconciled"]["volume_micros"],3250002)
        self.assertEqual(out[-1]["rolling"]["second_only"]["volume_micros"],2125001)
        m=s.metrics(out)["rolling_share_differences"]
        self.assertEqual(m["second_only"]["compared"],2)
        self.assertEqual(m["second_only"]["actual_positive_model_zero"],0)

    def test_expanding_and_boundary_gap_are_not_full_comparisons(self):
        rows=[observation(10000,100),observation(11000,102),observation(90000,103)]
        out=simulate({}, {},rows)
        self.assertEqual(out[1]["rolling"]["actual"]["mode"],"first_observation_expanding")
        self.assertEqual(out[2]["rolling"]["actual"]["status"],"unavailable")
        self.assertEqual(s.metrics(out)["rolling_share_differences"]["second_only"]["compared"],0)

    def test_actual_decrease_invalidates_pair_without_reset(self):
        rows=[observation(0,100),observation(30000,150),observation(60000,130)]
        out=simulate({}, {},rows)
        self.assertEqual(out[-1]["rolling"]["actual"]["status"],"unavailable")
        self.assertEqual(s.metrics(out)["rolling_share_differences"]["second_only"]["compared"],0)

    def test_reconciliation_decrease_is_not_a_trade(self):
        seconds={START+1000:bar(v="8")}
        minutes={START:bar(v="3")}
        rows=[observation(0,100),observation(2000,105),observation(62000,110)]
        out=simulate(seconds,minutes,rows)
        self.assertEqual(out[-1]["rolling"]["minute_reconciled"]["status"],"unavailable")
        self.assertEqual(out[-1]["rolling"]["second_only"]["status"],"ready")
        self.assertEqual(out[-1]["cumulative_reconciliation_micros"],-5000000)

    def test_invalid_actual_outcome_is_excluded_from_common_samples(self):
        rows=[observation(0,100),observation(60000,105),observation(62000,105)]
        extra=fields(rows)
        extra["62000"]["eligible"]=False
        out=simulate({START:bar()}, {},rows,additional=extra)
        self.assertTrue(all(v["status"]=="partial" for v in out[-1]["rolling"].values()))
        self.assertIsNone(out[-1]["actual_range"]["range"])
        self.assertEqual(s.metrics(out)["rolling_share_differences"]["second_only"]["compared"],1)

    def test_range_requires_real_regular_session_ohl_not_last_price(self):
        rows=[observation(1000),observation(2000)]
        extra=fields(rows)
        extra["1000"]["regular_trade"]=False
        extra["2000"]["ohl"]=(10,8,9)
        out=simulate({START:bar()}, {},rows,additional=extra)
        self.assertTrue(all(r["actual_range"]["range"] is None for r in out))
        self.assertEqual(s.metrics(out)["range_percent_point_differences"]["range"]["compared"],0)

    def test_pair_metrics_zero_reference_and_empty(self):
        m=s.pair_stats([(Decimal(0),Decimal(3)),(Decimal(10),Decimal(0))])
        self.assertEqual(m["compared"],2)
        self.assertEqual(m["actual_zero_model_positive"],1)
        self.assertEqual(m["actual_positive_model_zero"],1)
        self.assertEqual(m["positive_reference_relative_difference_pct"]["count"],1)
        self.assertEqual(m["positive_reference_relative_difference_pct"]["mean"],"100")
        self.assertIsNone(s.pair_stats([])["absolute_difference"]["mean"])

    def test_read_fields_uses_original_receipt_and_identity_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal=Path(tmp)/"journal.sqlite3"
            rows=[observation(1000),observation(2000)]
            with closing(sqlite3.connect(journal)) as db,db:
                db.executescript("""
                    CREATE TABLE quote_acquisition(acquisition_id TEXT,session_date TEXT);
                    CREATE TABLE quote_observation(acquisition_id TEXT,symbol TEXT,
                    response_received_at_utc TEXT,regular_market_trade_time_ms INTEGER,
                    quote_open_price REAL,quote_high_price REAL,quote_low_price REAL);
                """)
                for r in rows:
                    db.execute("INSERT INTO quote_acquisition VALUES(?,?)",
                               (r["acquisition_id"],"2026-12-04"))
                    receipt=r["completed_at_utc"] if r is rows[0] else f.iso_us(r["t_us"]+1)
                    db.execute("INSERT INTO quote_observation VALUES(?,?,?,?,?,?,?)",
                               (r["acquisition_id"],"GOVX",receipt,START,10,12,9))
            digest=p._sha(journal.read_bytes())
            extra=s.read_fields(journal,f.c.DAY,"GOVX",rows,START,END)
            self.assertTrue(extra["1000"]["eligible"])
            self.assertFalse(extra["2000"]["eligible"])
            self.assertTrue(extra["1000"]["regular_trade"])
            self.assertEqual(extra["1000"]["ohl"],(10,12,9))
            self.assertEqual(digest,p._sha(journal.read_bytes()))


if __name__=="__main__":
    unittest.main()
