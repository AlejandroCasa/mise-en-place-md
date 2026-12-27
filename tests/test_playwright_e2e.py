"""Headless Chromium Playwright E2E suite for Mise en Place MD.

Covers:
1. A4 @media print kitchen recipe sheet rendering (live 2x scaling, exploded sub-recipes, print visibility).
2. EU-14 allergen DAG badge rendering and exclude_allergen filtering.
3. Multi-course aisle-grouped shopping list and localStorage pantry persistence across page reload.

Runs cleanly via ``make test-e2e`` (MISE_REQUIRE_E2E=1) and skips gracefully in restricted
environments lacking Chromium binaries unless MISE_REQUIRE_E2E=1 is set.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Generator
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Browser, Page, Playwright, expect, sync_playwright
from sqlalchemy.orm import Session, sessionmaker

from app.database import Base, create_db_engine
from app.db_models import WineRecord


def _find_free_port() -> int:
    """Bind an ephemeral loopback port and return its port number."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _seed_e2e_wines(db_path: Path) -> None:
    """Pre-seed SQLite schema and sample wines so pairing endpoints return 200 OK during E2E."""
    engine = create_db_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(bind=engine)
    session_local = sessionmaker(
        bind=engine, autoflush=False, expire_on_commit=False, class_=Session
    )
    with session_local() as session:
        session.add_all(
            [
                WineRecord(
                    slug="ribera-e2e-crianza",
                    name="Ribera E2E Crianza",
                    winery="Bodega Atelier",
                    appellation="D.O. Ribera del Duero",
                    wine_type="Red",
                    vintage=2021,
                    price_eur=Decimal("24.00"),
                    serving_temp_c=Decimal("16.5"),
                    decant_minutes=20,
                    glass_type="Burdeos",
                    body=Decimal("8.50"),
                    acidity=Decimal("6.50"),
                    tannins=Decimal("7.50"),
                    fruit=Decimal("8.00"),
                    oak=Decimal("7.50"),
                    tasting_notes="Fruta negra y cacao.",
                    tagline="Equilibrio estructurado",
                ),
                WineRecord(
                    slug="albarino-e2e",
                    name="Albariño E2E",
                    winery="Bodega Atlántica",
                    appellation="D.O. Rías Baixas",
                    wine_type="White",
                    vintage=2023,
                    price_eur=Decimal("18.00"),
                    serving_temp_c=Decimal("9.0"),
                    decant_minutes=0,
                    glass_type="Borgoña",
                    body=Decimal("6.00"),
                    acidity=Decimal("8.50"),
                    tannins=Decimal("1.50"),
                    fruit=Decimal("8.00"),
                    oak=Decimal("2.00"),
                    tasting_notes="Salino y cítrico.",
                    tagline="Fresco atlántico",
                ),
            ]
        )
        session.commit()
    engine.dispose()


def _launch_chromium(pw: Playwright) -> Browser:
    """Launch headless Chromium or skip gracefully if browser binary is unavailable."""
    require_e2e = os.getenv("MISE_REQUIRE_E2E", "").strip() == "1"
    try:
        return pw.chromium.launch(headless=True)
    except Exception as exc:
        if require_e2e:
            raise
        pytest.skip(f"Playwright Chromium unavailable: {exc}")


@pytest.fixture(scope="module")
def e2e_server_url(tmp_path_factory: pytest.TempPathFactory) -> Generator[str, None, None]:
    """Start an isolated FastAPI Uvicorn server backed by a temp SQLite WAL database."""
    tmp_dir = tmp_path_factory.mktemp("e2e_app")
    db_path = tmp_dir / "e2e.db"
    _seed_e2e_wines(db_path)

    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = {
        **os.environ,
        "MISE_DATABASE_URL": f"sqlite:///{db_path}",
        "MISE_PORT": str(port),
    }

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )

    try:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                err_out = (
                    proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
                )
                raise RuntimeError(f"Uvicorn exited prematurely: {err_out}")
            try:
                resp = httpx.get(f"{base_url}/healthz", timeout=1.0)
                if resp.status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        else:
            raise RuntimeError("Timed out waiting for E2E FastAPI server /healthz")

        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        if proc.stderr is not None:
            proc.stderr.close()


@pytest.fixture(scope="module")
def playwright_browser() -> Generator[Browser, None, None]:
    """Provide a shared headless Chromium instance for the E2E module."""
    with sync_playwright() as pw:
        browser = _launch_chromium(pw)
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture()
def e2e_page(playwright_browser: Browser) -> Generator[tuple[Page, list[str]], None, None]:
    """Provide an isolated browser context/page tracking uncaught page errors."""
    context = playwright_browser.new_context(accept_downloads=True)
    page = context.new_page()
    page_errors: list[str] = []
    page.on("pageerror", lambda err: page_errors.append(str(err)))
    try:
        yield page, page_errors
    finally:
        context.close()


def test_e2e_a4_print_sheet_live_scaling_subrecipes_and_jsonld(
    e2e_server_url: str,
    e2e_page: tuple[Page, list[str]],
) -> None:
    """Verify A4 @media print sheet visibility, live 2x scaling, exploded sub-recipes, and JSON-LD download."""
    page, page_errors = e2e_page
    page.add_init_script("window.print = () => { window.__printCalled = true; };")

    page.goto(
        f"{e2e_server_url}/recipes/arroz-meloso-carrillera-setas", wait_until="domcontentloaded"
    )
    expect(page.locator(".screen-only-sheet .sheet-title")).to_contain_text(
        "Arroz Meloso de Carrillera"
    )

    print_sheet = page.locator(".a4-print-sheet.print-only-recipe")
    expect(print_sheet).to_be_hidden()

    # Scale live to 2x and verify screen UI updates immediately
    page.locator('button[data-action="set-scale-factor"][data-factor="2"]').click()
    expect(page.locator(".scaler-number-input")).to_have_value("8")
    expect(page.locator(".screen-only-sheet")).to_contain_text("640 g")

    # Verify JSON-LD export download works cleanly
    with page.expect_download() as download_info:
        page.locator('button[data-action="export-jsonld"]').click()
    download = download_info.value
    assert download.suggested_filename == "arroz-meloso-carrillera-setas.jsonld"

    # Trigger A4 print action and verify @media print layout rules in Chromium
    page.locator('button[data-action="print-sheet"]').click()
    assert page.evaluate("() => window.__printCalled === true")
    assert page.evaluate("() => document.body.dataset.printTarget === 'recipe'")

    page.emulate_media(media="print")
    expect(page.locator("header.atelier-header")).to_be_hidden()
    expect(page.locator(".recipe-rail")).to_be_hidden()
    expect(page.locator(".screen-only-sheet")).to_be_hidden()
    expect(print_sheet).to_be_visible()
    expect(print_sheet).to_contain_text("8 raciones (2x)")
    expect(print_sheet).to_contain_text("640 g")
    expect(print_sheet).to_contain_text("Sub-recetas Explotadas (1)")
    expect(print_sheet).to_contain_text("Fondo Oscuro de Ternera Tostado")
    expect(print_sheet).to_contain_text("Puntos Críticos de Control Térmico (CCP)")
    expect(print_sheet).to_contain_text("Cronograma Inverso de Servicio")

    page.emulate_media(media="screen")
    assert page_errors == []


def test_e2e_exclude_allergen_filter_and_badge_rendering(
    e2e_server_url: str,
    e2e_page: tuple[Page, list[str]],
) -> None:
    """Verify DAG EU-14 allergen badges and exclude_allergen filter interactions."""
    page, page_errors = e2e_page
    page.goto(
        f"{e2e_server_url}/recipes/arroz-meloso-carrillera-setas", wait_until="domcontentloaded"
    )

    allergens_box = page.locator(".screen-only-sheet .sheet-allergens")
    expect(allergens_box).to_be_visible()
    expect(allergens_box).to_contain_text("LAC · Lácteos")
    # Celery and sulphites propagate recursively via DAG from Fondo Oscuro
    expect(allergens_box.locator(".allergen-pill-dag", has_text="API · Apio")).to_be_visible()
    expect(allergens_box.locator(".allergen-pill-dag", has_text="SUL · Sulfitos")).to_be_visible()

    # Open advanced filters and exclude gluten
    page.locator("#advanced-filters-box summary").click()
    gluten_select = page.locator("#filter-exclude-allergen")
    expect(gluten_select).to_be_visible()

    with page.expect_response(
        lambda r: "/api/recipes" in r.url and "exclude_allergen=gluten" in r.url and r.status == 200
    ):
        gluten_select.select_option("gluten")

    expect(
        page.locator(
            'button[data-action="select-recipe"][data-recipe-id="hogaza-masa-madre-alta-hidratacion"]'
        )
    ).to_have_count(0)
    expect(
        page.locator('button[data-action="select-recipe"][data-recipe-id="paella-valenciana"]')
    ).to_have_count(1)
    expect(page.locator("#recipe-count-label")).to_contain_text(" de ")

    # Exclude milk -> Arroz Meloso disappears, Paella Valenciana remains allergen-free
    with page.expect_response(
        lambda r: "/api/recipes" in r.url and "exclude_allergen=milk" in r.url and r.status == 200
    ):
        gluten_select.select_option("milk")

    expect(
        page.locator(
            'button[data-action="select-recipe"][data-recipe-id="arroz-meloso-carrillera-setas"]'
        )
    ).to_have_count(0)
    safe_row = page.locator(
        'button[data-action="select-recipe"][data-recipe-id="paella-valenciana"]'
    )
    expect(safe_row).to_have_count(1)
    safe_row.click()
    expect(page.locator(".screen-only-sheet .allergen-pill-clear")).to_contain_text(
        "Sin alérgenos EU-14"
    )
    assert page_errors == []


def test_e2e_aisle_shopping_list_and_pantry_localstorage_reload(
    e2e_server_url: str,
    e2e_page: tuple[Page, list[str]],
) -> None:
    """Verify multi-course aisle shopping list and pantry checkbox persistence in localStorage across reload."""
    page, page_errors = e2e_page
    page.goto(f"{e2e_server_url}/", wait_until="domcontentloaded")
    expect(page.locator(".screen-only-sheet .sheet-title")).to_be_visible()

    # Open Menu Planner modal and compute plan
    page.locator('button[data-action="open-menu-planner"]').click()
    planner_modal = page.locator("#menu-planner-modal")
    expect(planner_modal).to_be_visible()

    with page.expect_response(lambda r: "/api/menu-plan" in r.url and r.status == 200):
        page.locator('button[data-action="run-menu-plan"]').click()

    aisles = planner_modal.locator(".aisle-list-wrap .aisle-group")
    expect(aisles.first).to_be_visible()
    assert aisles.count() >= 2
    expect(planner_modal.locator(".timeline-list .timeline-row").first).to_be_visible()

    # Check off first shopping ingredient as already in pantry
    first_item = planner_modal.locator(
        '.aisle-list-wrap li[data-action="toggle-pantry-item"]'
    ).first
    item_key = first_item.get_attribute("data-item-key")
    assert item_key is not None and item_key != ""
    first_item.click()

    toggled_row = planner_modal.locator(
        f'.aisle-list-wrap li[data-action="toggle-pantry-item"][data-item-key="{item_key}"]'
    )
    expect(toggled_row).to_have_class(r"ingredient-row is-checked")
    expect(toggled_row.locator('input[type="checkbox"]')).to_be_checked()
    expect(planner_modal.locator('button[data-action="clear-pantry-checked"]')).to_contain_text(
        "Despensa (1)"
    )

    stored = page.evaluate("() => localStorage.getItem('mise_pantry_checked_v1')")
    assert isinstance(stored, str) and item_key in stored

    # Full page reload and recompute menu plan: checked pantry state must persist
    page.reload(wait_until="domcontentloaded")
    expect(page.locator(".screen-only-sheet .sheet-title")).to_be_visible()
    page.locator('button[data-action="open-menu-planner"]').click()
    expect(planner_modal).to_be_visible()

    with page.expect_response(lambda r: "/api/menu-plan" in r.url and r.status == 200):
        page.locator('button[data-action="run-menu-plan"]').click()

    reloaded_row = planner_modal.locator(
        f'.aisle-list-wrap li[data-action="toggle-pantry-item"][data-item-key="{item_key}"]'
    )
    expect(reloaded_row).to_be_visible()
    expect(reloaded_row).to_have_class(r"ingredient-row is-checked")
    expect(reloaded_row.locator('input[type="checkbox"]')).to_be_checked()
    expect(planner_modal.locator('button[data-action="clear-pantry-checked"]')).to_contain_text(
        "Despensa (1)"
    )
    assert page_errors == []
