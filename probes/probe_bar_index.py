"""Plan, build or check the persistent regular-session index from local Massive minutes."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from datetime import date, datetime
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "probes")]
from mb_market_data import minute_access as access, minute_archive as archive
from mb_market_data.bar_index import BarIndex
from probe_minute_access import measure, workloads

FIRST = date(2026, 12, 2)
LAST = date(2026, 12, 15)
MIB = 1024**2


def parse(argv):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--archive-root", type=Path, default=Path.home() / "mb_history")
    p.add_argument("--index", type=Path, default=Path.home() / "mb_indexes" / "massive-bars-v1.sqlite3")
    p.add_argument("--start", type=date.fromisoformat, help="First calendar date (default 2026-12-02)")
    p.add_argument("--through", type=date.fromisoformat, help="Last calendar date (default 2026-12-15)")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--build", action="store_true", help="Add absent sessions and check existing ones")
    modes.add_argument("--verify", action="store_true", help="Read back every block against the archive")
    modes.add_argument("--benchmark", action="store_true", help="Compare reopened index with gzip reads")
    modes.add_argument("--rebuild", type=date.fromisoformat, metavar="YYYY-MM-DD",
                       help="Replace just one existing minute session atomically")
    p.add_argument("--batch-size", type=int, default=500, help="Dense symbol count (default 500)")
    p.add_argument("--passes", type=int, default=3, help="Benchmark repetitions (default 3)")
    a = p.parse_args(argv)
    if a.rebuild:
        if a.start or a.through:
            p.error("Use --rebuild with a single session and no date range")
        a.start = a.through = a.rebuild
    elif bool(a.start) != bool(a.through):
        p.error("Specify both --start and --through or neither")
    elif not a.start:
        a.start, a.through = FIRST, LAST
    if not 1 <= a.batch_size <= 500 or not 1 <= a.passes <= 7:
        p.error("Choose --batch-size 1 to 500 and --passes 1 to 7")
    return a


def benchmark(idx, sources, args):
    cases = workloads(sources, idx.counts(sources[-1].day), args.batch_size)
    readers = {"Gzip": access.read_gzip,
               "Index": lambda s, symbols: idx.get_many(symbols, s.day, resolution="1m")}
    results = [measure(name, req, readers, args.passes) for name, req in cases.items()]
    if sources != [access.verified_source(args.archive_root, s.day) for s in sources]:
        raise ValueError("Source inventory changed during benchmark")
    print(f"Median milliseconds | {args.passes} pass(es) | ordinary OS caching | open SQLite connection")
    print("Workload            Calls       Bars  Empty  Gzip total  Index total   Gzip/call  Index/call")
    for r in results:
        times = "".join(f"{t:12,.3f}" for t in r["total"] + r["per_call"])
        print(f"{r['label']:<19}{r['calls']:6}{r['rows']:11,}{r['empty']:7}{times}")
    print("PASS | Returned bars match gzip | Sources rechecked | Read-only benchmark")


def run(args):
    path = args.index
    if path.resolve().is_relative_to(args.archive_root.resolve()):
        raise ValueError("Keep the index outside the original archive")
    sessions = archive.schedule(args.start, args.through, datetime.now(archive.ET))
    if args.benchmark and len(sessions) > 10:
        raise ValueError("Select at most ten sessions for the benchmark")
    print(f"1m | XNYS regular hours | {sessions[0].day} through {sessions[-1].day} | "
          f"{len(sessions)} sessions\nArchive  {args.archive_root}\nIndex    {path}", flush=True)
    sources = []
    for session in sessions:
        sources.append(access.verified_source(args.archive_root, session.day))
        if len(sources) % 50 == 0:
            print(f"Source hashes checked through {session.day}", flush=True)
    print(f"Checked {len(sources)} receipts and SHA-256 hashes | "
          f"{sum(s.size for s in sources) / MIB:,.2f} MiB originals", flush=True)

    preview = not (args.build or args.rebuild or args.verify or args.benchmark)
    if args.rebuild and not path.exists():
        raise FileNotFoundError(path)
    handle = (nullcontext(None) if preview and not path.exists()
              else BarIndex(path, writable=bool(args.build or args.rebuild)))
    added = reused = verified = symbols = bars = 0
    started = perf_counter()
    with handle as idx:
        for i, source in enumerate(sources, 1):
            prefix = f"[{i}/{len(sources)}] {source.day}"
            prior = idx.status(source) if idx and not args.rebuild else None
            if preview:
                reused += int(prior is not None)
                print(prefix, "PRESENT" if prior else "MISSING", flush=True)
                continue
            if args.build or args.rebuild:
                action = "REBUILD" if args.rebuild else "REUSE" if prior else "BUILD"
                print(prefix, action, flush=True)
                counts = idx.build_day(source, rebuild=bool(args.rebuild))
                reused += int(bool(prior))
                added += int(not prior and not args.rebuild)
            else:
                print(prefix, "CHECK" if args.benchmark else "VERIFY", flush=True)
                counts = idx.verify_day(source, deep=args.verify)
                verified += 1
            symbols += counts.symbols
            bars += counts.bars
            print(f"  {counts.symbols:,} blocks | {counts.bars:,} bars | "
                  f"Elapsed {perf_counter() - started:.1f}s", flush=True)
        if preview:
            print(f"PLAN_ONLY | Present {reused} | Missing {len(sources)-reused} | "
                  "Metadata only for index | No writes, provider requests or credentials")
            return
        print(f"Selected {symbols:,} symbol/date blocks | {bars:,} regular bars | "
              f"Entire database {path.stat().st_size / MIB:,.2f} MiB", flush=True)
        if args.benchmark:
            benchmark(idx, sources, args)
        elif args.verify:
            print(f"PASS | Verified {verified}/{len(sources)} sessions against originals | Read-only")
        else:
            print(f"PASS | Added {added} | Reused {reused} | Rebuilt {int(bool(args.rebuild))} | "
                  "Originals unchanged")


def main(argv=None):
    args = parse(argv)
    try:
        run(args)
        return 0
    except KeyboardInterrupt:
        print("Cancelled. Committed sessions remain available. Repeat the same command to resume.",
              file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"REVIEW | {type(exc).__name__} | {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
