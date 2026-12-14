"""Download runner: one worker thread per host, pacing, retries, block handling and storage."""

from __future__ import annotations

import fcntl
import os
import sqlite3
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from ..sources import ContractError
from . import _common as c
from . import audit, exchange, local_import, mops, plan, store, taifex
from ._common import ParseResult
from .endpoints import INTERVALS, Response, Transport, TransportError, urllib_transport
from .plan import TABLE_OF, Unit

LOCK_NAME = "deriv.lock"
MAX_ATTEMPTS = 3
BACKOFF = (10.0, 30.0, 90.0)
BLOCK_WAIT = timedelta(minutes=30)
TIMEOUT = 120.0
MAX_BYTES = 512 * 1024 * 1024
MAX_PAGES = 500
_BLOCK_WORDS = ("captcha", "cannot be accessed", "can not be accessed", "驗證碼", "頻繁", "請稍後")
_BLOCK_MARKERS = tuple(word.encode(codec) for word in _BLOCK_WORDS for codec in ("utf-8", "big5"))


class BusyError(RuntimeError):
    """Another write command holds the lock of the derivatives root."""


@contextmanager
def write_lock(root: str | Path) -> Iterator[None]:
    """Exclusive non-blocking lock on ``<root>/deriv.lock``."""
    base = store.check_write_root(root)
    fd = os.open(base / LOCK_NAME, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BusyError("another derivatives write command is already running") from None
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def block_reason(status: int, body: bytes) -> str | None:
    """Why a response counts as a block (status 403/429 or a rate-limit/captcha page)."""
    if status in (403, 429):
        return f"HTTP {status}"
    if status < 500:
        head = body[:4096]
        lowered = head.lower()
        if any(m in lowered or m in head for m in _BLOCK_MARKERS):
            return "block page"
    return None


def describe(exc: Exception) -> str:
    """Error text without response content: contract errors carry fixed messages only."""
    if isinstance(exc, ContractError):
        return f"ContractError: {exc}"
    return type(exc).__name__


def parse_unit(unit: Unit, body: bytes) -> ParseResult:
    m = unit.meta
    name = unit.endpoint
    if name == "taifex_fut_range":
        return taifex.parse_fut_daily(body, start=str(m["start"]), end=str(m["end"]))
    if name == "taifex_fut_year":
        return taifex.parse_fut_year_zip(body, year=int(m["year"]))
    if name == "taifex_large_trader":
        return taifex.parse_large_trader(body, start=str(m["start"]), end=str(m["end"]))
    if name == "taifex_adjust":
        return taifex.parse_contract_adjust(body, year=int(m["year"]))
    if name == "twse_quotes":
        return exchange.parse_warrant_twse(body, str(m["date"]))
    if name == "tpex_quotes":
        return exchange.parse_warrant_tpex(body, str(m["date"]))
    if name == "twse_oddlot":
        return exchange.parse_oddlot_twse(body, str(m["date"]))
    if name == "tpex_oddlot":
        return exchange.parse_oddlot_tpex(body, str(m["date"]))
    if name in ("mops_expired", "mops_listed", "mops_page"):
        return mops.parse_warrant_terms(body, str(m["market"]))
    raise ValueError("unknown endpoint")


def follow_up_pages(unit: Unit, body: bytes, rows: int) -> list[Unit]:
    """Validate the pager of a MOPS page and return the units of the pages that follow.

    ``rows`` is the number of parsed rows of the page. The first page schedules pages
    ``2..total``. Any page at or beyond the pager total that holds a full page of rows
    (``mops.PAGE_SIZE``) schedules the next page, because the pager total is rounded and
    can leave out the last partial page. A page past the total that answers with the
    no-data text and no pager is a valid, terminal empty page.
    """
    if not unit.endpoint.startswith("mops_"):
        return []
    if rows > mops.PAGE_SIZE:
        raise c.err("unexpected page size")
    if unit.endpoint == "mops_page":
        page, total = int(unit.meta["page"]), int(unit.meta["total"])
        info = mops.page_info(body, beyond_total=True)
        if info is None:
            if page > total and rows == 0 and mops.has_no_data_text(body):
                return []
            raise c.err("unexpected pager")
        if info != (page, total):
            raise c.err("unexpected pager")
        return _next_page(unit, page, total, rows)
    info = mops.page_info(body)
    if info is None:
        if rows:
            raise c.err("missing pager")
        return []
    page, total = info
    if page != 1 or total > MAX_PAGES:
        raise c.err("unexpected pager")
    return [plan.page_unit(unit, n, total) for n in range(2, total + 1)] + _next_page(
        unit, page, total, rows
    )


def _next_page(unit: Unit, page: int, total: int, rows: int) -> list[Unit]:
    """The page after ``page`` when ``page`` is the last announced page and is full."""
    if rows != mops.PAGE_SIZE or page < total:
        return []
    if page + 1 > MAX_PAGES:
        raise c.err("too many pages")
    return [plan.page_unit(unit, page + 1, total)]


class _Shared:
    """State shared by the host workers of one run."""

    def __init__(self, budget: int | None) -> None:
        self.lock = threading.Lock()
        self.budget = budget
        self.requests = 0
        self.local_imports = 0
        self.exhausted = False
        self.stop = threading.Event()
        self.stopped_hosts: list[str] = []
        self.blocks: list[str] = []
        self.created: list[int] = []
        self.errors: list[str] = []

    def take(self) -> bool:
        with self.lock:
            if self.budget is not None and self.requests >= self.budget:
                self.exhausted = True
                return False
            self.requests += 1
            return True


class _Worker:
    def __init__(
        self,
        runner: Runner,
        host: str,
        items: deque[audit.UnitRow],
        shared: _Shared,
        run_id: int,
    ) -> None:
        self.r = runner
        self.host = host
        self.queue = items
        self.shared = shared
        self.run_id = run_id
        self.last_start: float | None = None
        self.consecutive_blocks = 0
        self.stopped = False
        self.quotes: sqlite3.Connection | None = None

    def run(self) -> None:
        self.audit = store.open_audit(self.r.root)
        self.data = store.open_root_for_write(self.r.root)
        for db in (self.audit, self.data):
            db.execute("PRAGMA busy_timeout=30000")
        try:
            if self.r.quotes_root is not None and any(i.dataset == "D5" for i in self.queue):
                self.quotes = store.open_quotes_readonly(self.r.quotes_root)
            self._initial_block()
            while self.queue and not self.stopped and not self.shared.stop.is_set():
                row = self.queue.popleft()
                try:
                    if not self._process(row):
                        break
                except Exception as exc:
                    audit.set_status(
                        self.audit, row.request_id, "failed", self.r.now(), describe(exc)
                    )
        finally:
            self.audit.close()
            self.data.close()
            if self.quotes is not None:
                self.quotes.close()

    # -- pacing and blocks ------------------------------------------------------------------
    def _pace(self) -> None:
        interval = self.r.intervals.get(self.host, 4.0)
        if self.last_start is not None:
            wait = self.last_start + interval - self.r.clock()
            if wait > 0:
                self.r.sleep(wait)
        self.last_start = self.r.clock()

    def _initial_block(self) -> None:
        latest = audit.latest_block(self.audit, self.host)
        if latest is None:
            return
        until, count = latest
        remaining = (until - self.r.now()).total_seconds()
        if remaining > 0:
            self.consecutive_blocks = count
            self.r.sleep(remaining)

    def _block(self, row: audit.UnitRow, reason: str) -> bool:
        """Record a block; True when the host may continue after waiting."""
        moment = self.r.now()
        self.consecutive_blocks += 1
        until = moment + BLOCK_WAIT
        audit.record_block(self.audit, self.host, moment, until, reason, self.consecutive_blocks)
        with self.shared.lock:
            self.shared.blocks.append(self.host)
        audit.set_status(self.audit, row.request_id, "pending", None, f"blocked: {reason}")
        if self.consecutive_blocks >= 2:
            self.stopped = True
            with self.shared.lock:
                self.shared.stopped_hosts.append(self.host)
            return False
        self.r.sleep(max(0.0, (until - self.r.now()).total_seconds()))
        return True

    # -- units ------------------------------------------------------------------------------
    def _process(self, row: audit.UnitRow) -> bool:
        """Process one unit; False when the run must stop for this host."""
        unit = row.unit
        if unit.dataset == "D5" and self.quotes is not None and self._import_local(row, unit):
            return True
        request = unit.request()
        attempt = 0
        while attempt < MAX_ATTEMPTS:
            if not self.shared.take():
                return False
            self._pace()
            audit.mark_attempt(self.audit, row.request_id, self.run_id, self.r.now())
            try:
                response = self.r.transport(request, TIMEOUT, MAX_BYTES)
            except TransportError as exc:
                outcome, error = "retry", f"TransportError: {exc}"
            else:
                outcome, error = self._handle(row, unit, response)
            if outcome == "done":
                return True
            if outcome == "block":
                if not self._block(row, error):
                    return False
                continue
            if outcome == "failed":
                audit.set_status(self.audit, row.request_id, "failed", self.r.now(), error)
                return True
            attempt += 1  # retryable failure
            if attempt >= MAX_ATTEMPTS:
                audit.set_status(self.audit, row.request_id, "failed", self.r.now(), error)
                return True
            audit.set_error(self.audit, row.request_id, error)
            self.r.sleep(BACKOFF[attempt - 1])
        return True

    def _handle(self, row: audit.UnitRow, unit: Unit, response: Response) -> tuple[str, str]:
        """Store and parse a response. Returns ``(outcome, error)``."""
        now = self.r.now()
        body = response.body
        ref = store.store_raw(self.r.root, unit.source, body, now=now) if body else None
        success = 200 <= response.status < 300
        audit.record_response(
            self.audit,
            row.request_id,
            http_status=response.status,
            sha256=ref.sha256 if ref else None,
            path=ref.path if ref else None,
            first_success_at=audit.iso(now) if success else None,
            error=None,
        )
        reason = block_reason(response.status, body)
        if reason is not None:
            return "block", reason
        self.consecutive_blocks = 0
        if response.status >= 500:
            return "retry", f"HTTP {response.status}"
        if not success:
            return "failed", f"HTTP {response.status}"
        if ref is None:
            return "failed", "ContractError: empty response body"
        try:
            result = parse_unit(unit, body)
            pages = follow_up_pages(unit, body, len(result.rows))
        except Exception as exc:
            return "failed", describe(exc)
        self._store(row, unit, result, ref.sha256, audit.iso(now), pages, None)
        return "done", ""

    def _store(
        self,
        row: audit.UnitRow,
        unit: Unit,
        result: ParseResult,
        sha256: str,
        fetched_at: str,
        pages: Sequence[Unit],
        extra: Mapping[str, object] | None,
    ) -> None:
        if result.rows:
            store.upsert(
                self.data, TABLE_OF[unit.dataset], result.rows,
                source_snapshot=sha256, fetched_at=fetched_at,
            )  # fmt: skip
        params = {**row.params, **extra} if extra else None
        status = "done" if result.rows else "empty"
        created = audit.complete_unit(
            self.audit, row.request_id, self.run_id, status, self.r.now(), pages, params
        )
        queued = {r.request_id for r in self.queue}
        fresh = [
            r for r in created if r.status in ("pending", "failed") and r.request_id not in queued
        ]
        with self.shared.lock:
            self.shared.created.extend(r.request_id for r in created)
        self.queue.extendleft(reversed(fresh))

    def _import_local(self, row: audit.UnitRow, unit: Unit) -> bool:
        """Import a TPEx daily-quote file from the local quotes store; False means fall back."""
        assert self.quotes is not None and self.r.quotes_root is not None
        day = str(unit.meta["date"])
        found = local_import.find_snapshot(self.quotes, Path(self.r.quotes_root), day)
        if found is None:
            return False
        body, fetched_at = found
        try:
            result = exchange.parse_warrant_tpex(body, day)
        except Exception:
            return False
        ref = store.store_raw(self.r.root, "tpex", body, now=self.r.now())
        audit.record_response(
            self.audit, row.request_id, http_status=None, sha256=ref.sha256, path=ref.path,
            first_success_at=audit.iso(self.r.now()), error=None,
        )  # fmt: skip
        self._store(row, unit, result, ref.sha256, fetched_at, (), {"local_import": True})
        with self.shared.lock:
            self.shared.local_imports += 1
        return True


class Runner:
    """Plans, executes and reports download units of one derivatives root."""

    def __init__(
        self,
        root: str | Path,
        *,
        transport: Transport = urllib_transport,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] | None = None,
        now: Callable[[], datetime] | None = None,
        quotes_root: str | Path | None = None,
        intervals: Mapping[str, float] | None = None,
    ) -> None:
        self.root = Path(root).expanduser()
        self.transport = transport
        self.clock = clock
        self._sleep = sleep
        self.now: Callable[[], datetime] = now or (lambda: datetime.now(UTC))
        self.quotes_root = Path(quotes_root).expanduser() if quotes_root is not None else None
        self.intervals = dict(INTERVALS if intervals is None else intervals)
        self._stop = threading.Event()

    def sleep(self, seconds: float) -> None:
        if self._sleep is not None:
            self._sleep(seconds)
        else:
            self._stop.wait(seconds)

    def today(self) -> date:
        return plan.taipei_today(self.now())

    # -- commands ---------------------------------------------------------------------------
    def backfill(
        self,
        start: str,
        end: str,
        datasets: Sequence[str] | str | None,
        sessions: Mapping[str, Sequence[str]],
        *,
        init: bool = False,
        max_requests: int | None = None,
    ) -> dict[str, object]:
        _check_budget(max_requests)
        units = plan.plan(start, end, plan.parse_datasets(datasets), sessions, self.today())
        self._check_quotes()
        if init:
            store.init_root(self.root)
        else:
            store.check_write_root(self.root)
        with write_lock(self.root):
            db = store.open_audit(self.root)
            try:
                run_id = audit.start_run(db, "deriv-backfill", self.now())
                rows = audit.add_units(db, run_id, units, self.now())
                ids = {r.unit_id for r in rows}
                refresh = {u.unit_id for u in units if plan.is_refresh(u, end)}
                audit.requeue(db, [r.request_id for r in rows if r.unit_id in refresh])
                scope = [r for r in audit.load_units(db).values() if _in_scope(r, ids)]
                added, problems = repair_chains(db, self.root, run_id, scope, self.now())
                if added:
                    scope = [r for r in audit.load_units(db).values() if _in_scope(r, ids)]
            finally:
                db.close()
            todo = [r for r in scope if r.status in ("pending", "failed")]
            return self._execute(
                run_id, todo, [r.request_id for r in scope], max_requests, problems
            )

    def resume(self, max_requests: int | None = None) -> dict[str, object]:
        _check_budget(max_requests)
        store.check_write_root(self.root)
        self._check_quotes()
        with write_lock(self.root):
            db = store.open_audit(self.root)
            try:
                run_id = audit.start_run(db, "deriv-resume", self.now())
                scope = list(audit.load_units(db).values())
                added, problems = repair_chains(db, self.root, run_id, scope, self.now())
                if added:
                    scope = list(audit.load_units(db).values())
            finally:
                db.close()
            todo = [r for r in scope if r.status in ("pending", "failed")]
            return self._execute(
                run_id, todo, [r.request_id for r in scope], max_requests, problems
            )

    def status(self) -> dict[str, object]:
        return audit.status_report(self.root, self.now())

    # -- internals --------------------------------------------------------------------------
    def _check_quotes(self) -> None:
        if self.quotes_root is not None:
            store.open_quotes_readonly(self.quotes_root).close()

    def _execute(
        self,
        run_id: int,
        todo: list[audit.UnitRow],
        scope_ids: list[int],
        max_requests: int | None,
        problems: Sequence[str] = (),
    ) -> dict[str, object]:
        started = self.clock()
        shared = _Shared(max_requests)
        shared.errors.extend(problems)
        by_host: dict[str, deque[audit.UnitRow]] = defaultdict(deque)
        for row in todo:
            by_host[row.unit.host].append(row)
        threads: list[threading.Thread] = []
        for host, items in by_host.items():
            worker = _Worker(self, host, items, shared, run_id)
            threads.append(threading.Thread(target=self._guard, args=(worker, shared), name=host))
        interrupted = False
        try:
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        except KeyboardInterrupt:
            interrupted = True
            shared.stop.set()
            self._stop.set()
            for t in threads:
                t.join()
        db = store.open_audit(self.root)
        try:
            ids = set(scope_ids) | set(shared.created)
            pairs = [
                (str(r["dataset"]), str(r["status"]))
                for r in db.execute("SELECT request_id, dataset, status FROM requests")
                if int(r["request_id"]) in ids
            ]
            states = audit.counts(pairs)
            if interrupted:
                state = "interrupted"
            elif shared.stopped_hosts:
                state = "blocked"
            elif shared.errors:
                state = "failed"
            elif any(s == "failed" for _, s in pairs):
                state = "failed"
            elif shared.exhausted and any(s == "pending" for _, s in pairs):
                state = "partial"
            else:
                state = "completed"
            audit.finish_run(db, run_id, state, self.now(), "; ".join(shared.errors) or None)
        finally:
            db.close()
        message = None
        if shared.stopped_hosts:
            message = (
                f"blocked twice in a row on {', '.join(sorted(set(shared.stopped_hosts)))}; "
                "the remaining units stay pending (rerun deriv-resume after the wait)"
            )
        return {
            "state": state,
            "run_id": run_id,
            "elapsed_seconds": round(self.clock() - started, 3),
            "requests": shared.requests,
            "local_imports": shared.local_imports,
            "datasets": states,
            "blocks_recorded": sorted(set(shared.blocks)),
            "blocked_hosts": sorted(set(shared.stopped_hosts)),
            "errors": shared.errors,
            "message": message,
        }

    @staticmethod
    def _guard(worker: _Worker, shared: _Shared) -> None:
        try:
            worker.run()
        except Exception as exc:
            with shared.lock:
                shared.errors.append(f"{worker.host}: {describe(exc)}")


def _chain_of(row: audit.UnitRow) -> tuple[str, int] | None:
    """``(first-page unit id, page number)`` of a MOPS listing unit, None for other units."""
    endpoint = row.params.get("endpoint")
    if endpoint in ("mops_expired", "mops_listed"):
        return row.unit_id, 1
    meta = row.params.get("meta")
    if endpoint == "mops_page" and isinstance(meta, dict):
        return str(meta["parent"]), int(meta["page"])
    return None


def repair_chains(
    db: sqlite3.Connection,
    root: Path,
    run_id: int,
    rows: Iterable[audit.UnitRow],
    moment: datetime,
) -> tuple[int, list[str]]:
    """Add the next page to every MOPS listing whose last scheduled page is done with a full
    page of rows (data fetched before the paging rule counted full last pages).

    The row count of a done page is taken by parsing its stored raw file again. Returns the
    number of pages added (pending) and the problems met (page left alone).
    """
    rows = list(rows)
    by_id = {r.unit_id: r for r in rows}
    last: dict[str, tuple[int, audit.UnitRow]] = {}
    for row in rows:
        found = _chain_of(row)
        if found is None:
            continue
        first, page = found
        if first not in last or page > last[first][0]:
            last[first] = (page, row)
    new: list[Unit] = []
    problems: list[str] = []
    for first, (page, row) in sorted(last.items()):
        if row.status != "done" or first not in by_id or page >= MAX_PAGES:
            continue
        raw = audit.raw_path(db, row.request_id)
        try:
            if raw is None:
                raise c.err("stored raw file is missing")
            body = store.read_raw(root, raw)
            count = len(mops.parse_warrant_terms(body, str(row.unit.meta["market"])).rows)
        except Exception as exc:
            problems.append(f"repair {row.unit_id}: {describe(exc)}")
            continue
        if count == mops.PAGE_SIZE:
            meta = row.unit.meta
            total = int(meta["total"]) if "total" in meta else 1
            new.append(plan.page_unit(row.unit, page + 1, total))
    if new:
        audit.add_units(db, run_id, new, moment)
    return len(new), problems


def _check_budget(max_requests: int | None) -> None:
    if max_requests is not None and max_requests < 1:
        raise ValueError("max-requests must be a positive integer")


def _in_scope(row: audit.UnitRow, ids: set[str]) -> bool:
    meta = row.params.get("meta")
    parent = meta.get("parent") if isinstance(meta, dict) else None
    return row.unit_id in ids or (isinstance(parent, str) and parent in ids)
