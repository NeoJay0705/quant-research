"""JSON command-line interface for local Taiwan data."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from .derivatives import derive as deriv_derive
from .derivatives import plan as deriv_plan
from .derivatives import report as deriv_report
from .derivatives.runner import BusyError
from .derivatives.runner import Runner as DerivRunner
from .official_workflow import OfficialWorkflow
from .schedule import write_units
from .storage import DEFAULT_ROOT, TaiwanData, WriterBusyError


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="quant-data")
    p.add_argument("--root", default=str(DEFAULT_ROOT))
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("sync")
    s.add_argument("--expected-date")
    s.add_argument("--max-tasks", type=int)
    s.add_argument("--markets", nargs="+", choices=("twse", "tpex"))
    evsync = sub.add_parser("sync-events")
    evsync.add_argument("--start", required=True)
    evsync.add_argument("--end")
    evsync.add_argument("--markets", nargs="+", choices=("twse", "tpex"))
    evsync.add_argument("--max-tasks", type=int)
    evsync.add_argument("--refresh", action="store_true")
    maintain = sub.add_parser("maintain-events")
    maintain.add_argument("--expected-date")
    maintain.add_argument("--max-tasks", type=int)
    maintain.add_argument("--markets", nargs="+", choices=("twse", "tpex"))
    maintain.add_argument("--recent-months", type=int, default=2)
    maintain.add_argument("--detail-refresh-days", type=int, default=7)
    universe = sub.add_parser("observation-universe")
    universe.add_argument("--date", required=True)
    universe.add_argument("--source", choices=("official", "twse", "tpex"), default="official")
    universe.add_argument("--limit", type=int, default=20000)
    universe.add_argument("--offset", type=int, default=0)
    availability = sub.add_parser("availability")
    availability.add_argument("--start", required=True)
    availability.add_argument("--end", required=True)
    availability.add_argument("--source", choices=("official", "twse", "tpex"), default="official")
    b = sub.add_parser("backfill")
    b.add_argument("--start", default="2018-01-01")
    b.add_argument("--end")
    b.add_argument("--max-tasks", type=int)
    b.add_argument("--refresh", action="store_true")
    b.add_argument("--markets", nargs="+", choices=("twse", "tpex"))
    r = sub.add_parser("resume")
    r.add_argument("--max-tasks", type=int)
    r.add_argument("--lane", default="quotes")
    sub.add_parser("status")
    symbols = sub.add_parser("symbols")
    symbols.add_argument(
        "--source", choices=("official", "twse", "tpex", "finmind"), default="official"
    )
    q = sub.add_parser("quotes")
    q.add_argument("--symbol", required=True)
    q.add_argument("--source", required=True)
    q.add_argument("--start")
    q.add_argument("--end")
    e = sub.add_parser("events")
    e.add_argument("--symbol")
    e.add_argument("--dataset")
    e.add_argument("--source", choices=("official", "twse", "tpex", "finmind"), default="official")
    e.add_argument("--include-unverified", action="store_true")
    actions = sub.add_parser("corporate-actions")
    actions.add_argument("--symbol")
    actions.add_argument("--source", choices=("official", "twse", "tpex"), default="official")
    actions.add_argument("--start")
    actions.add_argument("--end")
    links = sub.add_parser("event-links")
    links.add_argument("--symbol")
    links.add_argument("--source", choices=("official", "twse", "tpex"), default="official")
    links.add_argument("--include-history", action="store_true")
    coverage = sub.add_parser("event-coverage")
    coverage.add_argument("--source", choices=("official", "twse", "tpex"), default="official")
    schedule = sub.add_parser("write-schedule")
    schedule.add_argument("--directory", required=True)
    schedule.add_argument("--lane", choices=("quotes", "events", "all"), default="quotes")
    fb = sub.add_parser("flows-backfill")
    fb.add_argument("--flows-root", required=True)
    fb.add_argument("--calendar-cache", required=True)
    fb.add_argument("--end", required=True)
    fb.add_argument("--max-tasks", type=int)
    fr = sub.add_parser("flows-resume")
    fr.add_argument("--flows-root", required=True)
    fr.add_argument("--max-tasks", type=int)
    fe = sub.add_parser("flows-recheck-empty")
    fe.add_argument("--flows-root", required=True)
    fe.add_argument("--end", required=True)
    fe.add_argument("--max-tasks", type=int)
    fs = sub.add_parser("flows-status")
    fs.add_argument("--flows-root", required=True)
    fu = sub.add_parser("flows-unblock")
    fu.add_argument("--flows-root", required=True)
    fu.add_argument("--source", required=True, choices=("twse", "tpex"))
    db = sub.add_parser(
        "deriv-backfill", help="download and store derivatives, warrant and odd-lot data"
    )
    db.add_argument("--deriv-root", required=True)
    db.add_argument("--calendar-cache", required=True)
    db.add_argument("--start", required=True)
    db.add_argument("--end", required=True)
    db.add_argument("--datasets", help="comma separated subset of D1..D8 (default: all)")
    db.add_argument("--quotes-root", help="read TPEx daily quotes from this local store first")
    db.add_argument("--init", action="store_true", help="create the root directory")
    db.add_argument("--max-requests", type=int)
    dr = sub.add_parser("deriv-resume", help="continue pending and failed download units")
    dr.add_argument("--deriv-root", required=True)
    dr.add_argument("--quotes-root")
    dr.add_argument("--max-requests", type=int)
    ds = sub.add_parser("deriv-status", help="read-only download status of a derivatives root")
    ds.add_argument("--deriv-root", required=True)
    dd = sub.add_parser(
        "deriv-derive",
        help="rebuild security names, futures contract mapping and adjusted-contract periods",
    )
    dd.add_argument("--deriv-root", required=True)
    dd.add_argument("--quotes-root", required=True, help="official quotes store (opened read-only)")
    dp = sub.add_parser(
        "deriv-report", help="read-only row counts, missing days, null rates and mapping coverage"
    )
    dp.add_argument("--deriv-root", required=True)
    dp.add_argument("--calendar-cache", required=True)
    dp.add_argument(
        "--counts-only-from",
        metavar="YYYY-MM-DD",
        help="from this date on, report only row counts and missing days",
    )
    dp.add_argument("--out", help="write the JSON report to this file (default: stdout)")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "write-schedule":
        try:
            print(
                json.dumps({"created": write_units(args.directory, root=args.root, lane=args.lane)})
            )
            return 0
        except (OSError, ValueError) as exc:
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
            return 2
    try:
        result: object
        if args.command in {
            "status",
            "symbols",
            "quotes",
            "events",
            "corporate-actions",
            "event-links",
            "event-coverage",
            "observation-universe",
            "availability",
        }:
            data = TaiwanData(args.root)
        if args.command == "status":
            result = data.status()
        elif args.command == "symbols":
            result = data.symbols(source=args.source)
        elif args.command == "quotes":
            result = data.quotes(args.symbol, source=args.source, start=args.start, end=args.end)
        elif args.command == "events":
            result = data.events(
                args.symbol,
                dataset=args.dataset,
                source=args.source,
                include_unverified=args.include_unverified,
            )
        elif args.command == "corporate-actions":
            result = data.corporate_actions(
                args.symbol, source=args.source, start=args.start, end=args.end
            )
        elif args.command == "event-links":
            result = data.event_links(
                args.symbol, source=args.source, include_history=args.include_history
            )
        elif args.command == "event-coverage":
            result = data.event_coverage(source=args.source)
        elif args.command == "observation-universe":
            result = data.observation_universe(
                args.date, source=args.source, limit=args.limit, offset=args.offset
            )
        elif args.command == "availability":
            result = data.availability(args.start, args.end, source=args.source)
        elif args.command == "deriv-derive":
            result = deriv_derive.derive(args.deriv_root, args.quotes_root)
        elif args.command == "deriv-report":
            from pathlib import Path

            from quant_research.research.cache import market_sessions

            cache = Path(args.calendar_cache)
            report = deriv_report.build_report(
                args.deriv_root,
                lambda market, start, end: market_sessions(cache, market, start, end),
                counts_only_from=args.counts_only_from,
            )
            if args.out is None:
                result = report
            else:
                Path(args.out).write_text(
                    json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
                )
                result = {"written": args.out}
        elif args.command.startswith("deriv-"):
            runner = DerivRunner(args.deriv_root, quotes_root=getattr(args, "quotes_root", None))
            if args.command == "deriv-backfill":
                from pathlib import Path

                from quant_research.research.cache import market_sessions

                deriv_plan.check_window(args.start, args.end, runner.today())
                cache = Path(args.calendar_cache)
                result = runner.backfill(
                    args.start,
                    args.end,
                    deriv_plan.parse_datasets(args.datasets),
                    {
                        market: market_sessions(cache, market, args.start, args.end)
                        for market in ("twse", "tpex")
                    },
                    init=args.init,
                    max_requests=args.max_requests,
                )
            elif args.command == "deriv-resume":
                result = runner.resume(args.max_requests)
            else:
                result = runner.status()
        elif args.command.startswith("flows-"):
            flows = OfficialWorkflow(args.flows_root)
            if args.command == "flows-backfill":
                # Lazy import: the research package is only needed to read the calendar cache.
                from pathlib import Path

                from quant_research.research.cache import market_sessions

                from .official_workflow import FLOWS_START

                cache = Path(args.calendar_cache)
                result = flows.flows_backfill(
                    args.end,
                    {
                        market: market_sessions(cache, market, FLOWS_START, args.end)
                        for market in ("twse", "tpex")
                    },
                    max_tasks=args.max_tasks,
                )
            elif args.command == "flows-resume":
                result = flows.flows_resume(args.max_tasks)
            elif args.command == "flows-recheck-empty":
                result = flows.flows_recheck_empty(args.end, args.max_tasks)
            elif args.command == "flows-unblock":
                result = flows.flows_unblock(args.source)
            else:
                result = flows.flows_status()
        else:
            workflow = OfficialWorkflow(args.root)
            if args.command == "sync":
                result = workflow.sync(args.expected_date, args.max_tasks, markets=args.markets)
            elif args.command == "maintain-events":
                result = workflow.maintain_events(
                    args.expected_date,
                    args.max_tasks,
                    markets=args.markets,
                    recent_months=args.recent_months,
                    detail_refresh_days=args.detail_refresh_days,
                )
            elif args.command == "sync-events":
                result = workflow.sync_events(
                    args.start,
                    args.end,
                    markets=args.markets,
                    max_tasks=args.max_tasks,
                    refresh=args.refresh,
                )
            elif args.command == "backfill":
                result = workflow.backfill(
                    args.start,
                    args.end,
                    markets=args.markets,
                    max_tasks=args.max_tasks,
                    refresh=args.refresh,
                )
            else:
                result = workflow.resume(args.max_tasks, lane=args.lane)
        print(json.dumps(result, ensure_ascii=False, default=str))
        if isinstance(result, dict) and result.get("message"):
            print(result["message"], file=sys.stderr)
        if isinstance(result, dict) and result.get("state") in {
            "failed",
            "blocked",
            "partial",
            "interrupted",
        }:
            return 1
        return 0
    except (WriterBusyError, BusyError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 75
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    except Exception as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
