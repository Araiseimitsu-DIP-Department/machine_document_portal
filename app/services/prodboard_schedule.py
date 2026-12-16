from datetime import date, timedelta

import psycopg

from app.config import Settings
from app.services.next_day_sheet_service import NextDaySheetError, SheetTarget


class ProdBoardSchedule:
    """Read the board calendar and setup plan without changing production data."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _connect(self) -> psycopg.Connection:
        dsn = self.settings.prodboard_database_url
        if not dsn:
            raise NextDaySheetError("PRODBOARD_DATABASE_URL is not configured")
        try:
            return psycopg.connect(
                dsn.get_secret_value(),
                connect_timeout=self.settings.db_connect_timeout,
                options="-c default_transaction_read_only=on -c statement_timeout=15000",
            )
        except (psycopg.Error, ValueError):
            raise NextDaySheetError("ProdBoard database connection failed") from None

    def find_target(self, today: date) -> SheetTarget | None:
        end = today + timedelta(days=self.settings.next_day_sheet_lookahead_days)
        with self._connect() as conn:
            breaks = {
                row[0]
                for row in conn.execute(
                    "SELECT day FROM public.cleaning_break WHERE day > %s AND day <= %s",
                    (today, end),
                )
            }
        day = today
        while day < end:
            day += timedelta(days=1)
            if day.weekday() < 5 and day not in breaks:
                # Keep the existing state format and a stable key across weekends.
                return SheetTarget(day, day.toordinal(), f"製造管理ボード {day}")
        return None

    def fetch_part_numbers(self, sheet_name: str, *, target_date: date) -> list[str]:
        if sheet_name != f"製造管理ボード {target_date}":
            raise NextDaySheetError(
                "ProdBoard target does not match the saved schedule"
            )
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT part_no FROM public.setup
                WHERE set_on = %s AND closed_on IS NULL AND status <> 'cancelled'
                ORDER BY machine, part_no
                """,
                (target_date,),
            )
            return list(
                dict.fromkeys(part.strip() for (part,) in rows if part and part.strip())
            )
