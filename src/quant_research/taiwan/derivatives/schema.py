"""Table definitions of the derivatives store (single source of truth for store and read API)."""

from __future__ import annotations

from dataclasses import dataclass

META_COLUMNS = ("source_snapshot", "fetched_at")


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[tuple[str, str], ...]  # (column, SQLite type) without the meta columns
    key: tuple[str, ...]
    date_column: str
    code_column: str | None  # column matched by the ``symbols`` filter of the read API

    @property
    def data_columns(self) -> tuple[str, ...]:
        return tuple(c for c, _ in self.columns)

    @property
    def all_columns(self) -> tuple[str, ...]:
        return (*self.data_columns, *META_COLUMNS)

    def create_sql(self) -> str:
        cols = [f"{c} {t}" for c, t in self.columns]
        cols += [f"{c} TEXT NOT NULL" for c in META_COLUMNS]
        cols.append(f"PRIMARY KEY ({', '.join(self.key)})")
        return f"CREATE TABLE IF NOT EXISTS {self.name} ({', '.join(cols)})"


def _t(
    name: str,
    spec: str,
    key: tuple[str, ...],
    date_column: str,
    code_column: str | None,
) -> Table:
    columns = tuple((c.split(":")[0], c.split(":")[1]) for c in spec.split())
    return Table(name, columns, key, date_column, code_column)


TABLES: dict[str, Table] = {
    t.name: t
    for t in (
        _t(
            "fut_daily",
            "trade_date:TEXT contract:TEXT expiry:TEXT session:TEXT open:REAL high:REAL low:REAL "
            "close:REAL change:REAL volume:INTEGER settle:REAL open_interest:INTEGER "
            "best_bid:REAL best_ask:REAL hist_high:REAL hist_low:REAL halted:INTEGER "
            "spread_volume:INTEGER",
            ("trade_date", "contract", "expiry", "session"),
            "trade_date",
            "contract",
        ),
        _t(
            "large_trader",
            "trade_date:TEXT contract:TEXT contract_name:TEXT expiry:TEXT trader_type:INTEGER "
            "top5_buy:INTEGER top5_sell:INTEGER top10_buy:INTEGER top10_sell:INTEGER "
            "market_oi:INTEGER",
            ("trade_date", "contract", "expiry", "trader_type"),
            "trade_date",
            "contract",
        ),
        _t(
            "contract_map",
            "trade_date:TEXT contract:TEXT quote_contract:TEXT underlying_symbol:TEXT "
            "match_method:TEXT contract_name:TEXT quote_match:TEXT",
            ("trade_date", "contract"),
            "trade_date",
            "contract",
        ),
        _t(
            "security_names",
            "symbol:TEXT market:TEXT name:TEXT first_date:TEXT last_date:TEXT",
            ("symbol", "market", "name", "first_date"),
            "first_date",
            "symbol",
        ),
        _t(
            "adjust_events",
            "prefix:TEXT adjusted_code:TEXT effective_date:TEXT last_date:TEXT",
            ("adjusted_code", "effective_date"),
            "effective_date",
            "adjusted_code",
        ),
        _t(
            "contract_adjust",
            "announce_date:TEXT title:TEXT contract_codes:TEXT action:TEXT",
            ("announce_date", "title"),
            "announce_date",
            None,
        ),
        _t(
            "warrant_daily",
            "trade_date:TEXT market:TEXT code:TEXT name:TEXT volume:INTEGER trades:INTEGER "
            "amount:INTEGER open:REAL high:REAL low:REAL close:REAL best_bid:REAL "
            "best_bid_vol:INTEGER best_ask:REAL best_ask_vol:INTEGER",
            ("trade_date", "market", "code"),
            "trade_date",
            "code",
        ),
        _t(
            "warrant_terms",
            "market:TEXT code:TEXT name:TEXT issuer:TEXT wtype:TEXT quote_method:TEXT "
            "list_date:TEXT exercise_start:TEXT last_trade_date:TEXT expiry:TEXT "
            "settle_method:TEXT issue_units:INTEGER underlying_symbol:TEXT underlying_name:TEXT "
            "ratio_latest:REAL strike_orig:REAL upper_orig:REAL lower_orig:REAL "
            "strike_latest:REAL upper_latest:REAL lower_latest:REAL",
            ("market", "code", "list_date"),
            "list_date",
            "code",
        ),
        _t(
            "oddlot_daily",
            "trade_date:TEXT market:TEXT symbol:TEXT name:TEXT volume:INTEGER trades:INTEGER "
            "amount:INTEGER first:REAL last:REAL high:REAL low:REAL best_bid:REAL "
            "best_bid_vol:INTEGER best_ask:REAL best_ask_vol:INTEGER",
            ("trade_date", "market", "symbol"),
            "trade_date",
            "symbol",
        ),
    )
}

# Tables rebuilt by ``deriv-derive`` from other tables (never downloaded).
DERIVED_TABLES = ("security_names", "contract_map", "adjust_events")

# Indexes beyond the primary keys. The keys already serve ``trade_date`` scans of fut_daily,
# large_trader, warrant_daily and oddlot_daily and the (market, code) lookup of warrant_terms.
INDEXES = (
    "CREATE INDEX IF NOT EXISTS fut_daily_by_contract ON fut_daily(contract, session, trade_date)",
)
