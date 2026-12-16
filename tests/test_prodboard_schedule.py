from datetime import date
from unittest.mock import MagicMock

import pytest

from app.config import Settings
from app.services.next_day_sheet_service import NextDaySheetError
from app.services.prodboard_schedule import ProdBoardSchedule
from app.services.scheduled_operations_service import ScheduledOperationsService


def test_board_calendar_and_setup_refresh(monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr("app.services.prodboard_schedule.psycopg.connect", connect)
    execute = connect.return_value.__enter__.return_value.execute
    execute.side_effect = [
        [(date(2026, 12, 21),)],
        [(" A ",), ("A",), (" ",), (None,), ("B",)],
        [("C",)],
    ]
    settings = Settings(_env_file=None, prodboard_database_url="postgresql://test")
    schedule = ScheduledOperationsService(settings).gateway
    target = schedule.find_target(date(2026, 12, 18))
    assert target.target_date == date(2026, 12, 22)
    assert "default_transaction_read_only=on" in connect.call_args.kwargs["options"]
    for expected in (["A", "B"], ["C"]):
        assert schedule.fetch_part_numbers(
            target.sheet_name, target_date=target.target_date
        ) == expected
        sql, params = execute.call_args.args
        assert params == (target.target_date,)
        assert "set_on = %s" in sql
        assert "closed_on IS NULL" in sql and "status <> 'cancelled'" in sql


def test_missing_database_never_uses_google_or_old_target():
    settings = Settings(_env_file=None, prodboard_database_url=None)
    schedule = ProdBoardSchedule(settings)
    with pytest.raises(NextDaySheetError, match="PRODBOARD_DATABASE_URL"):
        schedule.find_target(date(2026, 12, 16))
    with pytest.raises(NextDaySheetError, match="saved schedule"):
        schedule.fetch_part_numbers("17S", target_date=date(2026, 12, 17))
