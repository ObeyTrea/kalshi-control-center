"""Read-only comparison of exchange positions and the separate paper ledger.

This module never changes either book and deliberately does not net or combine
real-money exposure with simulated paper exposure.
"""


def _ticker(row):
    if not isinstance(row, dict):
        return ""
    return str(row.get("ticker") or row.get("market_ticker") or "").strip()


def reconcile_position_books(account_positions, paper_history, *,
                             account_truncated=False,
                             paper_history_complete=True):
    """Compare open-market ticker coverage without merging quantities or P/L."""
    exchange = {_ticker(row) for row in (account_positions or []) if _ticker(row)}
    paper = {
        _ticker(row) for row in (paper_history or [])
        if _ticker(row) and not bool(row.get("settled"))
    }
    overlap = sorted(exchange & paper)
    exchange_only = sorted(exchange - paper)
    paper_only = sorted(paper - exchange)
    complete = not account_truncated and paper_history_complete
    if not complete:
        status = "INCOMPLETE"
    elif not exchange and not paper:
        status = "NO_OPEN_POSITIONS"
    elif overlap:
        status = "TICKER_OVERLAP_REVIEW"
    elif exchange_only and paper_only:
        status = "SEPARATE_BOOKS_NO_TICKER_OVERLAP"
    elif exchange_only:
        status = "EXCHANGE_ONLY"
    else:
        status = "PAPER_ONLY"
    return {
        "status": status,
        "coverage_complete": complete,
        "exchange_open_ticker_count": len(exchange),
        "paper_open_ticker_count": len(paper),
        "same_ticker_in_both_books": overlap,
        "exchange_only_tickers": exchange_only,
        "paper_only_tickers": paper_only,
        "books_remain_separate": True,
        "quantities_or_pnl_netted": False,
        "orders_submitted": False,
        "orders_cancelled": False,
        "ledger_written": False,
        "execution_allowed": False,
    }
