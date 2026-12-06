"""Paced Nasdaq source -> shared membership inbox; never a membership writer.

Reuses the existing Nasdaq RSS downloader/parser. CURRENT and same-day HISTORY
alternate, one request per minute total. Raw and normalized captures are retained.
The persisted source-start cutoff still gates ordinary admissions. An explicit
late-start plan also receives a one-time same-day historical catch-up, with a
frozen per-symbol candidate roster and ordinary shared-writer safeguards.
"""
from __future__ import annotations
from dataclasses import asdict
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
import xml.etree.ElementTree as XML
from uuid import uuid4

from .acquisition_health import atomic_json, operation_lock
from .nasdaq_halts import fetch_trade_halts, normalize_nasdaq_xml, VOLATILITY_REASON_CODES
from .daily_membership import timestamp, normalized, read, fingerprint

UTC=timezone.utc
CATCHUP_KIND='late-start-catch-up-v1'
CATCHUP_FILE='startup_catchup.json'

def halt_time(record):
    text=record.halt_date.strip()
    try:day=datetime.strptime(text,'%m/%d/%Y').date()
    except ValueError:day=datetime.fromisoformat(text).date()
    from .daily_flow import ET
    return datetime.combine(day,datetime.strptime(record.halt_time.strip(),'%H:%M:%S.%f' if '.' in record.halt_time else '%H:%M:%S').time(),tzinfo=ET).astimezone(UTC)


def validate_feed(feed):
    root=XML.fromstring(normalize_nasdaq_xml(feed.raw_xml))
    if root.tag!='rss' or root.find('channel') is None:
        raise ValueError('Response is not a Nasdaq RSS channel; an HTML/error response is not an empty feed')


def resumption_history(previous, row, observed):
    """Retain when each reported trade-resumption endpoint became known.

    A revision of a scheduled endpoint is a new report. Blank fields in a
    later feed do not withdraw a previously reported endpoint. Migrated rows
    remain marked incomplete so the read-only viewer can use old captures.
    """
    history=list(previous.get('resumption_updates',[]))
    complete=previous.get('resumption_history_complete',not bool(previous))
    if not history and previous.get('record',{}).get('resumption_trade_time'):
        old=previous['record']
        history.append({'resumption_date':old.get('resumption_date',''),
            'resumption_trade_time':old['resumption_trade_time'],
            'observed_at':previous['last_observed_at']})
    if row.get('resumption_trade_time'):
        current={key:row.get(key,'') for key in ('resumption_date','resumption_trade_time')}
        if not history or any(history[-1].get(key)!=value for key,value in current.items()):
            history.append({**current,'observed_at':observed.isoformat()})
    return history,complete


def episode_id(symbol, halted):
    return 'nasdaq-'+hashlib.sha256((symbol+'|'+halted.isoformat()).encode()).hexdigest()


def catchup_enabled(plan):
    return plan.get('late_start') is True


def catchup_snapshot(plan, feed, *, eligible_since, capture_file):
    """Freeze the latest eligible pre-start episode per symbol.

    Historical capture receipt is not the original halt time. Do not filter out
    a halt merely because trading has already resumed.
    """
    if feed.retrieval_mode != 'HISTORICAL':
        raise ValueError('Startup catch-up requires historical Nasdaq evidence')
    if feed.requested_halt_date != date.fromisoformat(plan['session_date']):
        raise ValueError('Startup catch-up history requested for a different session')
    observed=feed.retrieved_at_et.astimezone(UTC)
    opening=timestamp(plan['opens_at'])
    closing=timestamp(plan['closes_at'])
    latest={}
    for record in feed.records:
        try:
            halted=halt_time(record);symbol=normalized(record.symbol)
        except (ValueError,TypeError):
            continue
        if (record.reason_code.strip().upper() not in VOLATILITY_REASON_CODES
                or not opening<=halted<min(eligible_since,closing)
                or halted>observed):
            continue
        if symbol not in latest or halted>latest[symbol]:
            latest[symbol]=halted
    # Most recent prior halt first, deterministic symbol tie-break. This only
    # sets queue order; the shared writer still enforces every admission limit.
    candidates=[{'symbol':symbol,'halted_at':halted.isoformat(),
                 'id':episode_id(symbol,halted)}
                for symbol,halted in sorted(latest.items(),
                    key=lambda item:(-item[1].timestamp(),item[0]))]
    return {'contract':CATCHUP_KIND,'session_date':plan['session_date'],
            'opening_content_sha256':plan['opening_content_sha256'],
            'eligible_since':eligible_since.isoformat(),
            'snapshot_observed_at':observed.isoformat(),
            'capture_file':str(capture_file),
            'candidates':candidates,'submission_complete':False}


def load_catchup(plan, root, eligible_since):
    path=root/CATCHUP_FILE
    if not path.is_file():return None
    saved=read(path)
    if (saved.get('contract')!=CATCHUP_KIND
            or saved.get('session_date')!=plan['session_date']
            or saved.get('opening_content_sha256')!=plan['opening_content_sha256']
            or saved.get('eligible_since')!=eligible_since.isoformat()):
        raise ValueError('Startup catch-up snapshot identity mismatch')
    return saved


def submit_catchup(plan, feed, *, owner_pid, eligible_since, root, capture_file):
    """Resume a partially submitted frozen snapshot without repeating handled IDs."""
    if not catchup_enabled(plan):return 0
    observed=feed.retrieved_at_et.astimezone(UTC)
    if not timestamp(plan['opens_at'])<=observed<timestamp(plan['closes_at']):
        return 0
    saved=load_catchup(plan,root,eligible_since)
    if saved is None:
        if feed.retrieval_mode!='HISTORICAL':return 0
        saved=catchup_snapshot(plan,feed,eligible_since=eligible_since,
                               capture_file=capture_file)
        atomic_json(root/CATCHUP_FILE,saved)
    if saved['submission_complete']:return 0
    inbox=root.parent/'membership'/'inbox'
    receipts=root.parent/'membership'/'receipts'
    queued=0
    for row in saved['candidates']:
        cid=row['id']
        # Writer creates its receipt before removing the inbox file. Check
        # inbox first to avoid requeueing a just-completed request.
        if (inbox/(cid+'.json')).exists() or (receipts/(cid+'.json')).exists():
            continue
        command={'id':cid,'source':'nasdaq','action':'promote','target':'hot',
                 'symbol':row['symbol'],'halted_at':row['halted_at'],
                 'submitted_at':observed.isoformat(),'owner_pid':owner_pid,
                 'opening_content_sha256':plan['opening_content_sha256'],
                 'capture_file':saved['capture_file'],
                 'admission_kind':CATCHUP_KIND,
                 'catchup_snapshot_observed_at':saved['snapshot_observed_at']}
        atomic_json(inbox/(cid+'.json'),command);queued+=1
    atomic_json(root/CATCHUP_FILE,dict(saved,submission_complete=True))
    return queued


def catchup_status(plan, root, eligible_since, *, at):
    """Read receipt outcomes; submission is not evidence of membership."""
    if not catchup_enabled(plan):return {'state':'NOT_APPLICABLE'}
    try:
        saved=load_catchup(plan,root,eligible_since)
        if saved is None:return {'state':'WAITING_FOR_HISTORY'}
        counts={}
        results=[]
        membership=root.parent/'membership'
        for row in saved['candidates']:
            cid=row['id'];receipt=membership/'receipts'/(cid+'.json')
            if receipt.is_file():
                value=read(receipt);status=value.get('status','UNKNOWN')
                if status=='PUBLISHED_PENDING_EFFECTIVE' and at>=timestamp(value['effective_at']):
                    status='EFFECTIVE_AS_PUBLISHED'
                detail={k:value[k] for k in ('message','effective_at','revision','error_type') if k in value}
            elif (membership/'inbox'/(cid+'.json')).is_file():
                status='PENDING';detail={}
            else:
                # A receipt may have appeared between the two checks. Re-read
                # on the next capture rather than assuming the request failed.
                status='UNACCOUNTED' if saved['submission_complete'] else 'NOT_SUBMITTED'
                detail={}
            counts[status]=counts.get(status,0)+1
            results.append({**row,'status':status,**detail})
        return {'state':'SUBMITTED' if saved['submission_complete'] else 'SUBMITTING',
                'candidate_count':len(saved['candidates']),
                'snapshot_observed_at':saved['snapshot_observed_at'],
                'counts':counts,'results':results}
    except (OSError,ValueError,KeyError,TypeError) as error:
        return {'state':'EVIDENCE_ERROR','error_type':type(error).__name__}


def accept_capture(plan,feed,*,owner_pid,eligible_since,root):
    """Save feed evidence BEFORE submitting events. No synthetic live inputs."""
    validate_feed(feed)
    observed=feed.retrieved_at_et.astimezone(UTC)
    if (catchup_enabled(plan) and feed.retrieval_mode=='HISTORICAL'
            and feed.requested_halt_date!=date.fromisoformat(plan['session_date'])):
        raise ValueError('Late-start history requested for a different session')
    stamp=observed.strftime('%H%M%S%f')+'-'+uuid4().hex[:4]
    captures=root/'captures';captures.mkdir(exist_ok=True,parents=True)
    raw=captures/(stamp+'.xml');raw.write_bytes(feed.raw_xml)
    payload={'observed_at':observed.isoformat(),'mode':feed.retrieval_mode,'url':feed.url,
        'raw_sha256':hashlib.sha256(feed.raw_xml).hexdigest(),'records':[asdict(r) for r in feed.records]}
    atomic_json(captures/(stamp+'.json'),payload)
    inbox=root.parent/'membership'/'inbox';inbox.mkdir(exist_ok=True,parents=True)
    receipts=root.parent/'membership'/'receipts'
    events_path=root/'events.json'
    events=read(events_path) if events_path.is_file() else {}
    queued=0;bad=0;ignored=0
    for record in feed.records:
        try:
            halted=halt_time(record);symbol=normalized(record.symbol)
        except (ValueError,TypeError):bad+=1;continue
        key=symbol+'@'+halted.isoformat()
        if timestamp(plan['opens_at']).date()==halted.date() and halted<=observed:
            previous=events.get(key,{})
            row=asdict(record)
            for field in ('resumption_date','resumption_quote_time','resumption_trade_time'):
                if not row.get(field) and previous.get('record',{}).get(field):
                    row[field]=previous['record'][field]
            history,complete=resumption_history(previous,row,observed)
            events[key]={'record':row,'first_observed_at':previous.get('first_observed_at',observed.isoformat()),
                'last_observed_at':observed.isoformat(),'capture_file':str(captures/(stamp+'.json')),
                'resumption_updates':history,'resumption_history_complete':complete}
        if record.reason_code.strip().upper() not in VOLATILITY_REASON_CODES:continue
        if halted<max(timestamp(plan['opens_at']),eligible_since) or halted>observed or halted>=timestamp(plan['closes_at']):
            ignored+=1;continue
        # Identity excludes mutable reason/resumption fields. The same halt can
        # update its release time without creating another promotion command.
        cid=episode_id(symbol,halted)
        if (inbox/(cid+'.json')).exists() or (receipts/(cid+'.json')).exists():continue
        command={'id':cid,'source':'nasdaq','action':'promote','target':'hot','symbol':symbol,
                 'halted_at':halted.isoformat(),'submitted_at':observed.isoformat(),
                 'owner_pid':owner_pid,'opening_content_sha256':plan['opening_content_sha256'],
                 'capture_file':str(captures/(stamp+'.json'))}
        atomic_json(inbox/(cid+'.json'),command);queued+=1
    # Retain the full episode and receipt history before catch-up publication.
    atomic_json(events_path,events)
    catchup_queued=submit_catchup(plan,feed,owner_pid=owner_pid,
        eligible_since=eligible_since,root=root,capture_file=captures/(stamp+'.json'))
    payload.update(queued=queued+catchup_queued,ordinary_queued=queued,
        catchup_queued=catchup_queued,invalid_rows=bad,startup_or_other_session_ignored=ignored,
        startup_catchup=catchup_status(plan,root,eligible_since,at=observed))
    atomic_json(root/'latest.json',payload)
    return payload


def run(plan,*,owner_pid,stop,clock=lambda:datetime.now(UTC),sleep=time.sleep,fetcher=fetch_trade_halts):
    root=Path(plan['state_root'])/'nasdaq';root.mkdir(exist_ok=True,parents=True)
    interval=max(60,float(plan.get('nasdaq_interval_seconds',60)))
    with operation_lock('daily-nasdaq:'+str(Path(plan['journal']).resolve()).casefold()):
        binding_path=root/'binding.json'
        if binding_path.is_file():
            binding=read(binding_path)
            if binding['opening_content_sha256']!=plan['opening_content_sha256']:raise ValueError('Nasdaq source bound to another session')
            since=timestamp(binding['eligible_since'])
        else:
            since=clock().astimezone(UTC)
            atomic_json(binding_path,{'eligible_since':since.isoformat(),'opening_content_sha256':plan['opening_content_sha256']})
        # First request is the dated history for a late start. Subsequent
        # requests keep the same one-per-minute alternating cadence.
        index=1 if catchup_enabled(plan) and not (root/CATCHUP_FILE).is_file() else 0
        next_poll=0;last_success=None;errors=0
        while not stop() and clock()<timestamp(plan['closes_at']):
            if time.monotonic()<next_poll:
                sleep(min(.25,max(0,next_poll-time.monotonic())));continue
            # Pace start-to-start with real elapsed time, including failures.
            next_poll=time.monotonic()+interval
            mode='CURRENT' if index%2==0 else 'HISTORICAL';index+=1
            try:
                feed=fetcher(None if mode=='CURRENT' else datetime.fromisoformat(plan['session_date']).date(),timeout=8)
                if stop():break
                value=accept_capture(plan,feed,owner_pid=owner_pid,eligible_since=since,root=root)
                last_success=clock().isoformat();state='RUNNING';error=None
            except Exception as exc:
                errors+=1;state='STALE';error=type(exc).__name__
                # Failure affects automatic discovery, not active membership or
                # manual controls. Never clear Hot because a feed is unavailable.
                value={}
            atomic_json(root/'status.json',{'state':state,'at':clock().isoformat(),'pid':os.getpid(),
                'owner_pid':owner_pid,'last_success_at':last_success,'errors':errors,'error_type':error,
                'mode':mode,'request_interval_seconds':interval,'queued':value.get('queued',0),
                'startup_catchup':catchup_status(plan,root,since,at=clock().astimezone(UTC))})
        atomic_json(root/'status.json',{'state':'STOPPED','at':clock().isoformat(),'pid':os.getpid(),
                    'owner_pid':owner_pid,'last_success_at':last_success,'errors':errors,
                    'startup_catchup':catchup_status(plan,root,since,at=clock().astimezone(UTC))})
    return 0
