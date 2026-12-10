"""Offline qualification of explicitly late-start Nasdaq admission catch-up."""
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import test_daily_membership as fixtures
from mb_market_data import daily_membership as dm, daily_nasdaq_source as ns
from mb_market_data import daily_flow as df, daily_runtime as rt
from mb_market_data.nasdaq_halts import HaltRecord, HaltFeed
from mb_market_data.acquisition_health import atomic_json


class StartupCatchupTests(fixtures.Fixture):
    def setUp(self):
        super().setUp()
        self.plan['late_start']=True
        self.root_nasdaq=self.state/'nasdaq'
        self.inbox=self.state/'membership'/'inbox'
        self.since=self.at

    def record(self, symbol='NEW', *, halted=None, reason='LUDP', resumed=True):
        at=(halted or self.since-timedelta(minutes=5)).astimezone(df.ET)
        return HaltRecord(at.strftime('%m/%d/%Y'),at.strftime('%H:%M:%S.%f'),
            symbol,'Synthetic issue','NASDAQ','Q',reason,'',
            at.strftime('%m/%d/%Y') if resumed else '',
            '09:39:00' if resumed else '', '09:39:00' if resumed else '',
            self.at.isoformat(),'HISTORICAL')

    def feed(self, records, *, mode='HISTORICAL', day=None, raw=b'<rss><channel/></rss>'):
        return HaltFeed('https://example.invalid/synthetic',self.at,mode,
                        (day or self.day) if mode=='HISTORICAL' else None,raw,
                        tuple(replace(r,retrieval_mode=mode) for r in records))

    def capture(self, records, **kwargs):
        return ns.accept_capture(self.plan,self.feed(records,**kwargs),owner_pid=100,
                                 eligible_since=self.since,root=self.root_nasdaq)

    def commands(self):
        return [dm.read(p) for p in self.inbox.glob('*.json')]

    def test_late_history_deduplicates_resumed_and_active_symbols(self):
        records=[self.record('ABC',halted=self.since-timedelta(minutes=8)),
                 self.record('ABC',halted=self.since-timedelta(minutes=2)),
                 self.record('NEW',resumed=False),self.record('NEWS',reason='T1'),
                 self.record('PRE',halted=self.open-timedelta(minutes=1)),
                 self.record('OLD',halted=self.open-timedelta(days=1)),
                 self.record('FUTURE',halted=self.at+timedelta(minutes=1))]
        result=self.capture(records)
        self.assertEqual(result['catchup_queued'],2)
        commands={c['symbol']:c for c in self.commands()}
        self.assertEqual(set(commands),{'ABC','NEW'})
        self.assertEqual(dm.timestamp(commands['ABC']['halted_at']),self.since-timedelta(minutes=2))
        self.assertEqual(commands['ABC']['admission_kind'],ns.CATCHUP_KIND)
        self.assertTrue(Path(commands['ABC']['capture_file']).is_file())
        saved=dm.read(self.root_nasdaq/ns.CATCHUP_FILE)
        self.assertEqual([c['symbol'] for c in saved['candidates']],['ABC','NEW'])
        self.assertTrue(saved['submission_complete'])

    def test_current_feed_does_not_freeze_incomplete_history(self):
        result=self.capture([self.record()],mode='CURRENT')
        self.assertEqual(result['catchup_queued'],0)
        self.assertEqual(result['startup_catchup']['state'],'WAITING_FOR_HISTORY')
        self.assertFalse((self.root_nasdaq/ns.CATCHUP_FILE).exists())
        self.assertEqual(self.capture([self.record()])['catchup_queued'],1)

    def test_normal_session_preserves_original_cutoff(self):
        self.plan.pop('late_start')
        result=self.capture([self.record()])
        self.assertEqual(result['queued'],0)
        self.assertEqual(result['startup_catchup']['state'],'NOT_APPLICABLE')

    def test_restart_reuses_frozen_snapshot_new_halts_still_admitted(self):
        self.capture([self.record()])
        before=dm.read(self.root_nasdaq/ns.CATCHUP_FILE)
        self.step()
        new=self.record(halted=self.at-timedelta(seconds=1))
        result=self.capture([self.record(),self.record('OLDNEW'),new])
        self.assertEqual(result['catchup_queued'],0)
        self.assertEqual(result['ordinary_queued'],1)
        self.assertEqual(dm.read(self.root_nasdaq/ns.CATCHUP_FILE),before)
        self.assertEqual(len(self.commands()),2)

    def test_partial_submission_recovers_without_duplicates(self):
        actual=ns.atomic_json
        def interrupted(path,value):
            if Path(path).parent==self.inbox and value.get('symbol')=='NEW':
                raise OSError('synthetic interruption')
            return actual(path,value)
        records=[self.record('ABC',halted=self.since-timedelta(minutes=1)),
                 self.record('NEW')]
        with patch.object(ns,'atomic_json',side_effect=interrupted):
            with self.assertRaises(OSError):self.capture(records)
        self.assertEqual([c['symbol'] for c in self.commands()],['ABC'])
        self.assertFalse(dm.read(self.root_nasdaq/ns.CATCHUP_FILE)['submission_complete'])
        self.step()
        result=self.capture([],mode='CURRENT')
        self.assertEqual(result['catchup_queued'],1)
        self.assertEqual({c['symbol'] for c in self.commands()},{'ABC','NEW'})
        self.assertTrue(dm.read(self.root_nasdaq/ns.CATCHUP_FILE)['submission_complete'])

    def test_bad_history_never_completes_catchup(self):
        with self.assertRaises(ValueError):
            self.capture([],day=self.day-timedelta(days=1))
        with self.assertRaises(ValueError):
            self.capture([],raw=b'<html/>')
        self.assertFalse((self.root_nasdaq/ns.CATCHUP_FILE).exists())

    def test_already_hot_no_revision_and_receipt_is_idempotent(self):
        self.capture([self.record('INTC')])
        command,=self.commands()
        revision=dm.latest_revision(self.plan).revision
        result=self.engine.apply(command)
        self.assertEqual(result['status'],'IGNORED')
        self.assertIn('Already in Hot',result['message'])
        self.assertEqual(self.engine.apply(command),result)
        self.assertEqual(dm.latest_revision(self.plan).revision,revision)
        self.assertEqual(ns.catchup_status(self.plan,self.root_nasdaq,self.since,at=self.at)['counts'],{'IGNORED':1})

    def test_promotion_future_effective_nested_and_demotion_respected(self):
        self.capture([self.record('NEW')])
        command,=self.commands()
        result=self.engine.apply(command)
        self.assertGreater(dm.timestamp(result['effective_at']),self.at)
        rev=dm.latest_revision(self.plan)
        self.assertTrue(all('NEW' in rev.symbols_for(c) for c in ('uni','focus','hot')))
        self.assertNotIn('NEW',self.store.latest_membership_revision_effective_at(self.at).hot_symbols)
        self.step();self.apply('NEW','focus','demote');self.step()
        self.capture([self.record('NEW')])
        self.assertNotIn('NEW',dm.latest_revision(self.plan).hot_symbols)
        self.apply('NEW','hot','promote','nasdaq',self.at-timedelta(seconds=1))
        self.assertIn('NEW',dm.latest_revision(self.plan).hot_symbols)

    def test_manual_demotion_before_delayed_catchup_wins(self):
        old=self.record('INTC')
        self.apply();self.step()
        self.capture([old])
        command,=self.commands()
        result=self.engine.apply(command)
        self.assertEqual(result['status'],'IGNORED')
        self.assertIn('demotion',result['message'])
        self.assertNotIn('INTC',dm.latest_revision(self.plan).hot_symbols)

    def test_capacity_rejection_is_reported_without_identity_lookup(self):
        self.plan['membership_max_hot']=3
        self.capture([self.record()])
        command,=self.commands()
        with self.assertRaises(dm.Rejected) as cm:self.engine.apply(command)
        self.assertFalse(self.client.calls)
        self.assertIn('capacity',str(cm.exception))
        atomic_json(self.engine.receipts/(command['id']+'.json'),
                    {'id':command['id'],'status':'REJECTED','message':str(cm.exception),
                     'command_sha256':dm.fingerprint(command)})
        status=ns.catchup_status(self.plan,self.root_nasdaq,self.since,at=self.at)
        self.assertEqual(status['counts'],{'REJECTED':1})
        self.assertIn('capacity',status['results'][0]['message'])

    def test_late_run_fetches_history_first_and_records_status(self):
        calls=[]
        def fetch(day,*,timeout):
            calls.append(day)
            return self.feed([self.record()])
        ns.run(self.plan,owner_pid=100,
               stop=lambda:(self.root_nasdaq/ns.CATCHUP_FILE).is_file(),
               clock=lambda:self.at,sleep=lambda _:None,fetcher=fetch)
        self.assertEqual(calls,[self.day])
        self.assertEqual(dm.read(self.root_nasdaq/'status.json')['startup_catchup']['counts'],{'PENDING':1})

    def test_readable_status_reports_catchup_counts(self):
        value={'session_date':str(self.day),'at':self.at.isoformat(),'pid':1,
               'phase':'COLLECTING','services':{'nasdaq':{'pid':2,'exit_code':None,
               'status':{'state':'RUNNING','startup_catchup':{'state':'SUBMITTED',
                         'candidate_count':3,'counts':{'REJECTED':1,'PENDING':2}}}}}}
        text=rt.readable_status(value)
        self.assertIn('Startup catch-up: SUBMITTED | Candidates 3',text)
        self.assertIn('"REJECTED": 1',text)
