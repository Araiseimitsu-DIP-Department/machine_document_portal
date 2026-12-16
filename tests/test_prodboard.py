import httpx
import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from app.config import PROJECT_ROOT, Settings, get_settings
from app.routers import pages
from app.services.google_sheets_memory_sync_service import GoogleSheetsMemorySyncService
from app.services.memory_store import MemoryDashboardStore
from app.services.spreadsheet_service import (
    GoogleSheetsService,
    ProductionRecord,
    SpreadsheetFetchError,
    production_gateway,
)


def test_board_mapping(monkeypatch):
    def get(url, **kwargs):
        assert url == "http://board/api/day"
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={
                "machines": [
                    dict(
                        code=" A-1 ",
                        part_no=" AB ",
                        part_name="部品",
                        run_status="停止中",
                    ),
                    dict(code="B-1", part_no="", part_name=None, run_status=None),
                ]
            },
        )

    monkeypatch.setattr(httpx, "get", get)
    gateway = production_gateway(Settings(prodboard_url="http://board/"))
    assert gateway.fetch_current_productions() == [
        ProductionRecord("A-1", " AB ", "部品", "停止中"),
        ProductionRecord("B-1", None, None, None),
    ]
    assert isinstance(
        production_gateway(Settings(prodboard_url="")), GoogleSheetsService
    )


def test_setup_switches_product_and_document_search(monkeypatch, tmp_path):
    settings = Settings(
        _env_file=None,
        prodboard_url="http://board",
        use_sample_data=False,
        dashboard_snapshot_path=tmp_path / "snapshot.json",
    )
    store = MemoryDashboardStore(settings)
    service = GoogleSheetsMemorySyncService(settings, store)
    machine = dict(
        code="E-2",
        part_no="KS4NS-M4",
        part_name="旧製品",
        run_status="稼働中",
        next_part_no="KS5NS-M4",
        next_part_name="新製品",
        next_from="2026-12-17",
    )

    def get(url, **kwargs):
        return httpx.Response(
            200, request=httpx.Request("GET", url), json={"machines": [machine]}
        )

    monkeypatch.setattr(httpx, "get", get)
    inspections, numeric, drawings = [], [], []
    monkeypatch.setattr(
        service.inspection_service,
        "search_many",
        lambda parts: inspections.append(parts) or {},
    )
    monkeypatch.setattr(
        service.numeric_inspection_service,
        "search_many",
        lambda parts: numeric.append(parts) or {},
    )
    monkeypatch.setattr(service.drawing_service, "find_pdf", drawings.append)

    def check_product(status, number, name):
        machine["run_status"] = status
        assert service.sync_changed().ok
        row = store.get_dashboard().machines[0]
        assert (row.part_number, row.product_name) == (number, name)

    check_product("稼働中", "KS4NS-M4", "旧製品")
    check_product("生産終了", "KS4NS-M4", "旧製品")
    check_product("セット中", "KS5NS-M4", "新製品")
    assert inspections == numeric == [("KS4NS-M4",), ("KS5NS-M4",)]
    assert drawings == ["KS4NS-M4", "KS5NS-M4"]
    machine["next_part_name"] = None
    check_product("セット中", "KS5NS-M4", None)
    machine["next_part_no"] = " "
    check_product("セット中", "KS4NS-M4", "旧製品")


@pytest.mark.parametrize("codes", [[], [" "], ["A", " A "], [None]])
def test_invalid_board(monkeypatch, codes):
    def get(url, **kwargs):
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={
                "machines": [
                    dict(code=c, part_no=None, part_name=None, run_status=None)
                    for c in codes
                ]
            },
        )

    monkeypatch.setattr(httpx, "get", get)
    with pytest.raises(SpreadsheetFetchError):
        production_gateway(
            Settings(prodboard_url="http://board")
        ).fetch_current_productions()


def test_board_status_only_changes_dashboard_badge(monkeypatch, tmp_path):
    settings = Settings(
        _env_file=None,
        prodboard_url="http://board",
        use_sample_data=False,
        dashboard_snapshot_path=tmp_path / "snapshot.json",
    )
    store = MemoryDashboardStore(settings)
    service = GoogleSheetsMemorySyncService(settings, store)
    machine = dict(code="A-1", part_no="AB", part_name="製品", run_status="稼働中")

    def get(url, **kwargs):
        return httpx.Response(
            200, request=httpx.Request("GET", url), json={"machines": [machine]}
        )

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(pages, "get_memory_store", lambda: store)
    app = FastAPI()
    app.mount(
        "/static", StaticFiles(directory=PROJECT_ROOT / "app/static"), name="static"
    )
    app.include_router(pages.router)
    app.dependency_overrides[get_settings] = lambda: settings
    for lookup in (service.inspection_service, service.numeric_inspection_service):
        monkeypatch.setattr(lookup, "search_many", lambda parts: {})
    monkeypatch.setattr(service.drawing_service, "find_pdf", lambda part: None)
    client = TestClient(app)
    for status, style in [
        ("稼働中", "running"),
        ("停止中", "stopped"),
        ("生産終了", "finished"),
        ("セット中", "setup"),
        (None, "neutral"),
    ]:
        machine["run_status"] = status
        assert service.sync_changed().ok
        html = client.get("/").text
        assert f'class="badge badge-{style}">{status or "未設定"}</span>' in html


def test_board_recovery(monkeypatch, tmp_path):
    settings = Settings(
        prodboard_url="http://board",
        use_sample_data=False,
        dashboard_snapshot_path=tmp_path / "snapshot.json",
    )
    store = MemoryDashboardStore(settings)
    service = GoogleSheetsMemorySyncService(settings, store)
    statuses = iter([200, 503, 200])

    def get(url, **kwargs):
        return httpx.Response(
            next(statuses),
            request=httpx.Request("GET", url),
            json={
                "machines": [
                    dict(code="A-1", part_no="AB", part_name=None, run_status="稼働中")
                ]
            },
        )

    monkeypatch.setattr(httpx, "get", get)
    calls = []
    monkeypatch.setattr(
        service.inspection_service,
        "search_many",
        lambda parts: calls.append(parts) or {},
    )
    monkeypatch.setattr(
        service.numeric_inspection_service, "search_many", lambda parts: {}
    )
    monkeypatch.setattr(service.drawing_service, "find_pdf", lambda part: None)
    assert service.sync().ok
    assert not service.sync_changed().ok
    assert store.get_dashboard().degraded
    assert store.get_dashboard().machines[0].part_number == "AB"
    assert service.sync_changed().ok
    assert not store.get_dashboard().degraded
    assert calls == [("AB",), ("AB",)]
