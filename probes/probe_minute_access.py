"""Compare historical minute lookups on a bounded local sample. Offline preview unless --run."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import date
import hashlib
from pathlib import Path
import shutil
from statistics import median
import sys
import tempfile
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mb_market_data import minute_access as access

DEFAULT_DATES = ("2025-11-28", "2026-07-15", "2026-12-04", "2026-12-09", "2026-12-15")
STEPS = ("INTC", "MSFT", "NVDA")
PROXY = STEPS + ("GOVX", "GSIW", "AGXI", "NTHI", "JAGX", "NCI")
MIB = 1024**2


def workloads(sources, counts, batch_size):
    if len(counts) < batch_size:
        raise ValueError("Too few symbols on the last date. Reduce --batch-size.")
    # Favor dense data to exercise large reads. SHA-256 breaks ties reproducibly.
    def rank(symbol):
        return -counts[symbol], hashlib.sha256(symbol.encode()).digest()

    basket = tuple(sorted(counts, key=rank)[:batch_size])
    return {
        "Step symbols": [(sources[-1], (s,)) for s in STEPS],
        "Same 3 together": [(sources[-1], STEPS)],
        "Step MSFT dates": [(source, ("MSFT",)) for source in sources],
        "Hot proxy (9)": [(source, PROXY) for source in sources],
        f"Batch ({batch_size})": [(source, basket) for source in sources],
    }


def build(sources, stores):
    """Measure shared extraction separately so the build cost of either option is visible."""
    costs = {}
    for label, store in stores.items():
        start = perf_counter()
        store.create()
        costs[label] = perf_counter() - start

    grouped = total_rows = total_blocks = 0
    for i, source in enumerate(sources, 1):
        print(f"Building {i}/{len(sources)}  {source.day}", flush=True)
        start = perf_counter()
        blocks, counts = access.group_day(source)
        grouped += perf_counter() - start
        total_rows += sum(counts.values())
        total_blocks += len(blocks)
        for label, store in stores.items():
            start = perf_counter()
            store.insert(source.day, blocks)
            costs[label] += perf_counter() - start
            store.verify(source.day, blocks)
        del blocks
    print(f"Checked {total_blocks:,} symbol/date blocks per index | {total_rows:,} regular bars")
    print(f"Shared CSV scan and grouping {grouped:.3f} s | Index times include commits, exclude checks")
    for label, store in stores.items():
        store.reopen()
        print(f"{label:<7} {store.path.stat().st_size / MIB:9.2f} MiB additional | "
              f"index {costs[label]:.3f} s | standalone build {grouped + costs[label]:.3f} s")
    return counts


def fingerprint(result, symbols):
    """Hash the actual returned values, including missing keys' empty lists, outside timers."""
    if tuple(result) != symbols:
        raise ValueError("Reader returned unexpected symbol keys")
    digest = hashlib.sha256()
    for ticker, bars in result.items():
        digest.update(repr((ticker, bars)).encode("utf-8"))
    return digest.digest(), sum(map(len, result.values())), sum(not bars for bars in result.values())


def measure(label, requests, readers, passes):
    methods = tuple(readers)
    totals = {m: [] for m in methods}
    samples = {m: [] for m in methods}
    expected = {}
    for i in range(passes):
        start = perf_counter()
        for j, (source, symbols) in enumerate(requests):
            # Shift first position across requests and passes. Keep each timing
            # limited to the actual read, decompression, conversion and ordering.
            k = (i + j) % len(methods)
            for name in methods[k:] + methods[:k]:
                before = perf_counter()
                result = readers[name](source, symbols)
                elapsed = perf_counter() - before
                samples[name].append(elapsed * 1000)
                signature = fingerprint(result, symbols)
                del result
                if expected.setdefault(j, signature) != signature:
                    raise ValueError(f"Result mismatch in {label}, {source.day}, {name}")
        for name in methods:
            totals[name].append(sum(samples[name][-len(requests):]))
        print(f"  {label:<17} pass {i+1}/{passes} finished in {perf_counter()-start:.1f} s "
              "(including comparisons)", flush=True)

    rows = sum(signature[1] for signature in expected.values())
    empty = sum(signature[2] for signature in expected.values())
    if not rows:
        raise ValueError(f"{label} produced no bars in this sample")
    return dict(label=label, calls=len(requests), rows=rows, empty=empty,
                total=[median(totals[m]) for m in methods],
                per_call=[median(samples[m]) for m in methods])


def show(results, passes):
    print(f"\nMedian total milliseconds per pass | {passes} pass(es) | ordinary OS caching")
    print("Workload           Calls      Bars  Empty     Gzip ms    Plain ms     Zlib ms")
    for r in results:
        times = "".join(f"{t:12,.3f}" for t in r["total"])
        print(f"{r['label']:<18}{r['calls']:6}{r['rows']:10,}{r['empty']:7}{times}")
    print("Empty = symbol/date pairs without regular bars. Calls = gzip scans or indexed queries.")
    print("\nMedian milliseconds per individual request | open database connections")
    print("Workload               Gzip ms    Plain ms     Zlib ms")
    for r in results:
        print(f"{r['label']:<18}" + "".join(f"{t:12,.3f}" for t in r["per_call"]))
    print("Read times include decoding and exact numeric conversion. UI and strategy work excluded.")


def run(args, sources):
    parent = Path(tempfile.gettempdir()).resolve()
    if parent.is_relative_to(args.archive_root.resolve()):
        raise ValueError("Use a temporary directory outside the source archive")
    reserve = sum(s.rows for s in sources) * 384 + 128 * MIB
    if shutil.disk_usage(parent).free < reserve:
        raise ValueError(f"Allow about {reserve / MIB:,.0f} MiB free in TEMP or choose fewer dates")
    print("Temporary SQLite files on", parent.anchor, "| All regular-session symbols", flush=True)
    with tempfile.TemporaryDirectory(prefix="mb-minute-access-", dir=parent) as tmp, ExitStack() as stack:
        stores = {}
        for label in ("Plain", "Zlib"):
            store = access.BlockStore(Path(tmp) / f"{label}.sqlite3", label == "Zlib")
            stack.callback(store.close)
            stores[label] = store
        counts = build(sources, stores)
        cases = workloads(sources, counts, args.batch_size)
        readers = {"Gzip": access.read_gzip, **{k: v.read for k, v in stores.items()}}
        results = [measure(name, requests, readers, args.passes) for name, requests in cases.items()]

    if sources != access.sources(args.archive_root, args.dates):
        raise ValueError("The selected source inventory changed during this run")
    show(results, args.passes)
    print("PASS | All returned bars matched | Original hashes rechecked | Temporary files removed")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    ap.add_argument("--archive-root", type=Path, default=Path.home() / "mb_history")
    ap.add_argument("--dates", type=date.fromisoformat, nargs="+", metavar="YYYY-MM-DD",
                    default=[date.fromisoformat(s) for s in DEFAULT_DATES],
                    help="2 to 10 archived trading dates in ascending order")
    ap.add_argument("--batch-size", type=int, default=100, help="Dense symbols, 1 to 500")
    ap.add_argument("--passes", type=int, default=3, help="Timed passes per workload, 1 to 7")
    ap.add_argument("--run", action="store_true", help="Build disposable indexes and compare reads")
    args = ap.parse_args(argv)
    if not 1 <= args.batch_size <= 500 or not 1 <= args.passes <= 7:
        ap.error("Choose --batch-size 1 to 500 and --passes 1 to 7")
    try:
        sources = access.sources(args.archive_root, args.dates)
        print("Massive minute access | Verified original receipts and compressed SHA-256")
        for s in sources:
            print(f"  {s.day}  {s.minutes} regular minutes | {s.rows:>10,} file rows | "
                  f"{s.size / MIB:6.2f} MiB")
        scans = len(STEPS) + 1 + 3 * len(sources)
        print(f"Original gzip, all hours {sum(s.size for s in sources) / MIB:.2f} MiB | "
              f"{args.passes} pass(es) | {scans * args.passes} timed file scans")
        print(f"Same-day steps {', '.join(STEPS)} | Across dates MSFT | Hot proxy 9 | "
              f"Dense batch {args.batch_size}")
        if not args.run:
            print("PLAN_ONLY | No index builds, writes, provider requests or credentials.")
        else:
            run(args, sources)
        return 0
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"REVIEW | {type(exc).__name__} | {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
