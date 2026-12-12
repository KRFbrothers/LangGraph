"""Aaj kitni calls hui (LLM, embedding, web search), uske counters.

Do tarah ke counter, dono ka ek hi async tareeka: `await counter.take()`.
- InMemoryDailyCounter: memory mein. Server restart par 0 ho jaata hai.
  Tests aur bina-DB wale mode ke liye.
- PostgresDailyCounter (app/db/daily_usage.py): Supabase mein ginti, to
  Cloud Run restart ya naya instance aane par bhi ginti bachi rehti hai.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Protocol


class DailyLimitReached(Exception):
    """Aaj ki apni rakhi hui limit poori ho gayi."""


class DailyCounter(Protocol):
    """Har counter mein bas ye ek async method chahiye."""

    async def take(self) -> None:
        """Ek call ginna. Limit paar ho to DailyLimitReached."""
        ...


@dataclass
class InMemoryDailyCounter:
    limit: int
    _day: date = field(default_factory=date.today)
    _count: int = 0

    def _roll(self) -> None:
        today = date.today()
        if today != self._day:
            self._day, self._count = today, 0

    def take_sync(self) -> None:
        """Bina await wala version (Postgres counter ka fallback isse chalta hai)."""
        self._roll()
        if self._count >= self.limit:
            raise DailyLimitReached(
                f"Aaj ki {self.limit} calls poori ho gayi. Kal try karo."
            )
        self._count += 1

    async def take(self) -> None:
        """Ek call ginna. Limit paar ho to DailyLimitReached."""
        self.take_sync()

    @property
    def near_limit(self) -> bool:
        """80% par True, taaki agent pehle se bata sake."""
        self._roll()
        return self._count >= int(self.limit * 0.8)

    @property
    def used(self) -> int:
        self._roll()
        return self._count
