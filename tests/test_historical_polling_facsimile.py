"""Deterministic offline facsimile tests; no actual providers or journals."""
from contextlib import closing
from datetime import datetime,timezone
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"probes"))
import probe_historical_polling_facsimile as f

p=f.p
START=p._ms(datetime(2026,12,4,14,30,tzinfo=timezone.utc))
END=START+p.MINUTE
AT=datetime(2026,12,13,23,0,tzinfo=timezone.utc)
KEY="synthetic-key-never-written"


def bar(price="10",volume="1.25"):
    return p.make_bar(price,price,price,price,volume,1)


def obs(ms,*,channel="hot",price="10",volume=100,security="Normal",aid=None):
    t=START*1000+ms*1000
    return dict(t_us=t,acquisition_id=aid or str(ms),channel=channel,channel_revision=1,
                scheduled_at_utc=f.iso_us(t),completed_at_utc=f.iso_us(t),
                quote_status="quote",realtime=1,security_status=security,
                actual_price=D(price) if price is not None else None,
                actual_volume_micros=volume*p.MICROS if volume is not None else None,
                actual_trade_time_ms=START+ms-1000)


class FacsimileTests(unittest.TestCase):
    def test_no_future_second_and_exact_availability_boundary(self):
        seconds={START:bar(),START+1000:bar("11","2")}
        rows=[obs(ms) for ms in (0,2999,3000,3999,4000,10000)]
        out=list(f.simulate(seconds,{},rows,second_delay_ms=2000,minute_delay_ms=2000))
        self.assertEqual([r["model_price"] for r in out],
                         [None,None,D(10),D(10),D(11),D(11)])
        self.assertEqual(out[2]["model_price_age_us"],2000000)
        self.assertEqual(out[-1]["model_price_age_us"],8000000)
        self.assertEqual(out[-1]["second_reported_volume_micros"],3250000)

    def test_minute_reconciliation_only_after_modeled_receipt(self):
        seconds={START:bar(volume="3"),START+59000:bar(volume="2")}
        minutes={START:bar(volume="7")}
        rows=[obs(ms) for ms in (1000,60000,61999,62000,90000)]
        out=list(f.simulate(seconds,minutes,rows,second_delay_ms=0,minute_delay_ms=2000))
        self.assertEqual([r["hybrid_reported_volume_micros"] for r in out],
                         [3000000,5000000,5000000,7000000,7000000])
        self.assertEqual(out[2]["cumulative_reconciliation_micros"],0)
        self.assertEqual(out[3]["cumulative_reconciliation_micros"],2000000)
        self.assertEqual(out[-1]["second_reported_volume_micros"],5000000)
        self.assertEqual(out[-1]["native_minutes_incorporated"],1)

    def test_late_second_cannot_double_count_native_minute(self):
        seconds={START+59000:bar(volume="2")}
        minutes={START:bar(volume="3")}
        rows=[obs(ms) for ms in (59999,60000,62000)]
        out=list(f.simulate(seconds,minutes,rows,second_delay_ms=2000,minute_delay_ms=0))
        self.assertEqual([r["hybrid_reported_volume_micros"] for r in out],[0,3000000,3000000])
        self.assertEqual(out[-1]["second_reported_volume_micros"],2000000)
        self.assertIsNone(out[1]["model_price"])
        self.assertEqual(out[-1]["model_price"],D(10))

    def test_negative_adjustment_preserved_and_missing_minute_not_zeroed(self):
        seconds={START:bar(volume="5"),START+p.MINUTE:bar(volume="4")}
        minutes={START:bar(volume="3")}
        rows=[obs(ms) for ms in (1000,60000,61000,120000)]
        out=list(f.simulate(seconds,minutes,rows,second_delay_ms=0,minute_delay_ms=0))
        self.assertEqual(out[1]["cumulative_reconciliation_micros"],-2000000)
        self.assertEqual(out[-1]["hybrid_reported_volume_micros"],7000000)
        self.assertEqual(out[-1]["second_reported_volume_micros"],9000000)

    def test_missing_second_does_not_generate_price_from_minute(self):
        rows=[obs(ms,security="Halted") for ms in (0,60000,120000)]
        out=list(f.simulate({}, {START:bar(volume="7")},rows,
                            second_delay_ms=0,minute_delay_ms=0))
        self.assertTrue(all(r["model_price"] is None for r in out))
        self.assertEqual(out[-1]["hybrid_reported_volume_micros"],7000000)
        self.assertEqual(f.price_metrics(out)["compared"],0)

    def test_metrics_use_valid_same_channel_pairs_exclude_reset(self):
        seconds={START:bar(volume="2"),START+1000:bar(volume="2")}
        rows=[obs(0,volume=100),obs(1000,volume=102),obs(2000,volume=104),
              obs(3000,volume=99),obs(4000,volume=None),obs(5000,volume=103),
              obs(6000,volume=103)]
        model=list(f.simulate(seconds,{},rows,second_delay_ms=0,minute_delay_ms=0))
        m=f.evaluate(model)["by_channel"]["hot"]["volume"]
        self.assertEqual(m["pairs"],3)
        self.assertEqual(m["actual_counter_decreases"],1)
        self.assertEqual(m["invalid_observations"],1)
        self.assertEqual(m["actual_sum_pair_delta_shares"],"4")
        self.assertEqual(m["second_only"]["exact_delta_pairs"],3)

    def test_price_errors_and_status_grouping(self):
        rows=[obs(1000,price="10"),obs(2000,price="12",security="Halted"),
              obs(3000,price=None)]
        model=list(f.simulate({START:bar()}, {},rows,second_delay_ms=0,minute_delay_ms=0))
        m=f.evaluate(model)
        self.assertEqual(m["price"]["compared"],2)
        self.assertEqual(m["price"]["exact"],1)
        self.assertEqual(m["price"]["absolute_price_error"]["mean"],"1")
        self.assertEqual(m["price_by_recorded_security_status"]["Halted"]["compared"],1)

    def test_read_only_outcomes_and_actual_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal=Path(tmp)/"test.sqlite3"
            with closing(sqlite3.connect(journal)) as db, db:
                db.executescript("""
                    CREATE TABLE quote_acquisition(acquisition_id TEXT,channel TEXT,
                    channel_revision INTEGER,scheduled_at_utc TEXT,completed_at_utc TEXT,
                    session_date TEXT);
                    CREATE TABLE quote_observation(acquisition_id TEXT,symbol TEXT,status TEXT,
                    realtime INTEGER,quote_last_price REAL,quote_total_volume INTEGER,
                    quote_trade_time_ms INTEGER,quote_security_status TEXT);
                """)
                for i,(stamp,status,rt) in enumerate(((START-1,"quote",1),(START,"quote",1),
                                    (START+1000,"missing",0),(END,"quote",1))):
                    t=f.iso_us(stamp*1000)
                    db.execute("INSERT INTO quote_acquisition VALUES(?,?,?,?,?,?)",
                               (str(i),"hot",1,t,t,"2026-12-04"))
                    db.execute("INSERT INTO quote_observation VALUES(?,?,?,?,?,?,?,?)",
                               (str(i),"GOVX",status,rt,10,100,stamp,"Normal"))
            before=p._sha(journal.read_bytes())
            rows=f.observations(journal,f.c.DAY,"GOVX",START,END)
            self.assertEqual(len(rows),2)
            self.assertEqual(rows[0]["actual_price"],D(10))
            self.assertIsNone(rows[1]["actual_volume_micros"])
            self.assertEqual(p._sha(journal.read_bytes()),before)

    def test_pinned_bundle_reparse_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            plan=dict(path="/synthetic",symbol="GOVX",session_date=str(f.c.DAY),
                      start_ms=START,end_ms_exclusive=END,possible_seconds=60,reference={})
            raw=json.dumps(dict(ticker="GOVX",status="OK",adjusted=False,resultsCount=1,
                        queryCount=1,results=[dict(t=START,o=10,h=10,l=10,c=10,v=1.25,n=1)])).encode()
            ref={START:bar()}
            result=p.run(root/"output",plan,ref,KEY,day=f.c.DAY,symbol="GOVX",
                         clock=lambda:AT,transport=lambda *_:(200,raw))
            folder=Path(result["evidence_folder"])
            relative=folder.name
            seconds,proof=f.load_bundle(root,plan,ref,relative,p._sha(raw))
            self.assertEqual(len(seconds),1)
            self.assertEqual(proof["raw_sha256"],p._sha(raw))
            (folder/"raw.json").write_bytes(raw+b" ")
            with self.assertRaises(ValueError):
                f.load_bundle(root,plan,ref,relative,p._sha(raw))

    def test_empty_observations_and_delay_guard(self):
        self.assertEqual(f.evaluate([])["price"]["compared"],0)
        with self.assertRaises(ValueError):
            list(f.simulate({}, {}, [],second_delay_ms=-1,minute_delay_ms=0))


if __name__=="__main__":
    unittest.main()
