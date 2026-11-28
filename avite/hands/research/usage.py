"""Persistent daily usage ledger for metered discovery providers (PO policy, 2026-11-27).

OpenAlex gives keyless clients a small daily allowance shared per IP (1,000 credits =
about 100 searches; resets at midnight UTC). Its documentation: basic queries need no key,
and exceeding the allowance returns HTTP 429, not charges; paid usage only spends prepaid
credit on an account, which keyless requests do not have. Avite still:

* caps itself per UTC day in SQLite (survives restarts), well below the allowance;
* stops for the rest of the day on 429 or when the provider's credit header shows that
  less than one more search remains;
* never requests a key and never asks for payment details.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from avite.memory.database import Database

DAILY_CAPS = {"openalex": 40, "stackexchange": 100}  # requests per UTC day
OPENALEX_SEARCH_CREDITS = 10  # one list/search request costs 10 credits (verified header 2026-11-27)


def _utc_day() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class UsageLedger:
    def __init__(self, db: Database, *, day: Callable[[], str] = _utc_day) -> None:
        self.db = db
        self._day = day

    def _row(self, provider: str):
        return self.db.execute("SELECT requests, exhausted FROM research_api_usage WHERE provider = ? AND day = ?",
                               (provider, self._day())).fetchone()

    def blocked(self, provider: str) -> str | None:
        """A reason not to call ``provider`` today, or None."""
        cap = DAILY_CAPS.get(provider)
        row = self._row(provider)
        if row and row["exhausted"]:
            return "the provider's free daily allowance is used up; it resets at midnight UTC"
        if cap is not None and row and row["requests"] >= cap:
            return f"Avite's daily limit for this provider ({cap} requests) is reached; it resets at midnight UTC"
        return None

    def record(self, provider: str, *, exhausted: bool = False) -> None:
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO research_api_usage (provider, day, requests, exhausted) VALUES (?, ?, 1, ?)"
                " ON CONFLICT (provider, day) DO UPDATE SET requests = requests + 1,"
                " exhausted = MAX(exhausted, excluded.exhausted)",
                (provider, self._day(), int(exhausted)))

    def mark_exhausted(self, provider: str) -> None:
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO research_api_usage (provider, day, requests, exhausted) VALUES (?, ?, 0, 1)"
                " ON CONFLICT (provider, day) DO UPDATE SET exhausted = 1", (provider, self._day()))

    def today(self, provider: str) -> tuple[int, bool]:
        row = self._row(provider)
        return (row["requests"], bool(row["exhausted"])) if row else (0, False)


def openalex_allowance_left(headers: dict[str, str]) -> bool:
    """False when OpenAlex's own headers say another search would not fit today."""
    remaining = headers.get("x-ratelimit-remaining")
    if remaining is not None and remaining.strip().isdigit():
        return int(remaining) >= OPENALEX_SEARCH_CREDITS
    usd = headers.get("x-ratelimit-remaining-usd")
    try:
        return usd is None or float(usd) >= 0.001
    except ValueError:
        return True
