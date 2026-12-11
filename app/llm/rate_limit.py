"""Aaj kitni LLM calls hui, uska simple counter.

Phase 1 mein counter memory mein hai, to server restart par 0 ho jaata hai.
Phase 3 mein ise DB (app.jobs_log jaisi table) mein le jaayenge.
"""

from dataclasses import dataclass, field
from datetime import date


class DailyLimitReached(Exception):
    """Aaj ki apni rakhi hui limit poori ho gayi."""


@dataclass
class DailyCounter:
    limit: int
    _day: date = field(default_factory=date.today)
    _count: int = 0

    def _roll(self) -> None:
        today = date.today()
        if today != self._day:
            self._day, self._count = today, 0

    def take(self) -> None:
        """Ek call ginna. Limit paar ho to DailyLimitReached."""
        self._roll()
        if self._count >= self.limit:
            raise DailyLimitReached(
                f"Aaj ki {self.limit} LLM calls poori ho gayi. Kal try karo."
            )
        self._count += 1

    @property
    def near_limit(self) -> bool:
        """80% par True, taaki agent pehle se bata sake."""
        self._roll()
        return self._count >= int(self.limit * 0.8)

    @property
    def used(self) -> int:
        self._roll()
        return self._count
