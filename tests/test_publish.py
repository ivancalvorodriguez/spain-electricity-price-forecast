"""La ingenua semanal, su error y lo que publica `epf-publish`.

Con precios inventados: cada día X vale 10·(día del mes) + la hora del día, así que
se sabe de memoria qué tiene que salir.
"""

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from conftest import omie_text

from epf_spain.ingest import load_file
from epf_spain.madrid import MADRID, clock, hours_in_day, hours_of_day
from epf_spain.naive import Hourly, cheapest, mae, naive_weekly
from epf_spain.publish import errors_doc, forecast_doc, main
from epf_spain.web import num, render_page, ticks


def flat(day: date, price: Callable[[int], float]) -> Hourly:
    """Un día de precios horarios: la hora n del día (desde 0) vale price(n)."""
    return {h: Decimal(str(price(n))) for n, h in enumerate(hours_of_day(day))}


def by_clock(
    day: list[tuple[datetime, Decimal]],
) -> list[tuple[tuple[int, int], Decimal]]:
    return [(clock(m), p) for m, p in day]


# --- La ingenua -------------------------------------------------------------------


def test_a_normal_week() -> None:
    hourly = flat(date(2026, 12, 16), lambda n: 100 + n)
    forecast = naive_weekly(date(2026, 12, 23), hourly)
    assert forecast is not None
    assert [m for m, _ in forecast] == hours_of_day(date(2026, 12, 23))
    assert [p for _, p in forecast] == [Decimal(100 + n) for n in range(24)]


def test_the_25_hour_day_copies_its_0200_twice() -> None:
    hourly = flat(date(2026, 10, 18), lambda n: n)  # 24 horas
    forecast = naive_weekly(date(2026, 10, 25), hourly)
    assert len(forecast) == 25
    hours = by_clock(forecast)
    assert hours[2:4] == [((2, 0), Decimal(2)), ((2, 1), Decimal(2))]
    assert hours[4] == ((3, 0), Decimal(3))


def test_the_day_after_a_25_hour_day_copies_the_first_0200() -> None:
    hourly = flat(date(2026, 10, 25), lambda n: n)  # la 1.ª 02:00 es la 2, la 2.ª, la 3
    forecast = by_clock(naive_weekly(date(2026, 11, 1), hourly))
    assert len(forecast) == 24
    assert forecast[2] == ((2, 0), Decimal(2))
    assert forecast[3] == ((3, 0), Decimal(4))


def test_the_day_after_a_23_hour_day_copies_0100_into_0200() -> None:
    hourly = flat(date(2026, 3, 29), lambda n: n)  # sin 02:00: la 03:00 es la 2
    forecast = by_clock(naive_weekly(date(2026, 4, 5), hourly))
    assert forecast[1:4] == [
        ((1, 0), Decimal(1)),
        ((2, 0), Decimal(1)),
        ((3, 0), Decimal(2)),
    ]


def test_the_23_hour_day_has_no_0200() -> None:
    forecast = naive_weekly(date(2026, 3, 29), flat(date(2026, 3, 22), lambda n: n))
    assert len(forecast) == hours_in_day(date(2026, 3, 29)) == 23
    assert (2, 0) not in [c for c, _ in by_clock(forecast)]


def test_an_incomplete_source_is_not_forecast() -> None:
    hourly = flat(date(2026, 12, 16), lambda n: n)
    del hourly[hours_of_day(date(2026, 12, 16))[13]]
    assert naive_weekly(date(2026, 12, 23), hourly) is None


def test_cheapest_in_the_order_of_the_day() -> None:
    day = list(flat(date(2026, 12, 16), lambda n: abs(12 - n)).items())
    hours = [m.astimezone(MADRID).hour for m in cheapest(day)]
    # 12, 11, 13, 10 y 14; la 9 y la 15 empatan: a igual precio, la primera
    assert hours == [9, 10, 11, 12, 13, 14]


def test_mae() -> None:
    actual = list(flat(date(2026, 12, 16), lambda n: 100).items())
    forecast = list(flat(date(2026, 12, 16), lambda n: 100 + (n % 2) * 6).items())
    assert mae(forecast, actual) == Decimal(3)
    with pytest.raises(ValueError, match="no tienen las mismas horas"):
        mae(forecast[:-1], actual)


# --- epf-publish, de principio a fin ---------------------------------------------


def price_of(day: date) -> Callable[[int], float]:
    """El cuarto n del día: 10·día + la hora. La media de cada hora es la misma."""
    return lambda n: 10 * day.day + n // 4


@pytest.fixture
def load_days(
    committed_db_url: str, tmp_path: Path, write_omie: Callable[..., Path]
) -> Callable[..., None]:
    def load(*days: date) -> None:
        with psycopg.connect(committed_db_url) as conn:
            for day in days:
                text = omie_text(day, price_of(day))
                load_file(conn, write_omie(tmp_path / "datos", day, text))

    return load


@pytest.fixture
def published(
    committed_db_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    monkeypatch.setenv("DATABASE_URL", committed_db_url)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    folder = tmp_path / "publicado"
    folder.mkdir()
    return folder


def at(day: date, hour: int = 18, minute: int = 15) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=MADRID)


def days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_forecast_of_the_day(
    load_days: Callable[..., None],
    published: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    load_days(*days(date(2026, 12, 10), date(2026, 12, 16)))
    assert main([str(published)], now=at(date(2026, 12, 15))) == 0
    doc = read(published / "previsiones" / "2026-12-15.json")
    assert doc["emitida"] == "2026-12-15"
    assert doc["emitida_en"] == "2026-12-15T17:15:00Z"
    assert doc["metodo"] == "ingenua semanal"
    assert [d["dia"] for d in doc["dias"]] == [f"2026-12-{n}" for n in range(17, 23)]
    first = doc["dias"][0]
    assert (first["horizonte"], first["copia"]) == (2, "2026-12-10")
    assert first["horas"][0] == {
        "inicio": "2026-12-16T23:00:00Z",
        "hora": "00:00",
        "precio": 100.0,
    }
    assert first["horas"][23]["precio"] == 123.0
    assert first["baratas"] == ["00:00", "01:00", "02:00", "03:00", "04:00", "05:00"]
    assert first["media"] == 111.5
    assert doc["dias"][5]["horas"][0]["precio"] == 150.0  # el 22 copia el 15
    # Todavía no hay ningún día previsto con precio real
    assert read(published / "errores.json")["dias"] == []
    assert "Escrito" in capsys.readouterr().out


def test_a_forecast_is_written_once(
    load_days: Callable[..., None],
    published: Path,
    committed_db_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    load_days(*days(date(2026, 12, 10), date(2026, 12, 16)))
    assert main([str(published)], now=at(date(2026, 12, 15))) == 0
    path = published / "previsiones" / "2026-12-15.json"
    before = path.read_text(encoding="utf-8")
    with psycopg.connect(committed_db_url) as conn:
        conn.execute("UPDATE observation SET value = value + 1")
    capsys.readouterr()
    assert main([str(published)], now=at(date(2026, 12, 15), 20, 45)) == 0
    assert path.read_text(encoding="utf-8") == before
    assert capsys.readouterr().out == "Nada nuevo que publicar\n"


def test_the_error_once_the_real_price_is_known(
    load_days: Callable[..., None], published: Path
) -> None:
    load_days(*days(date(2026, 12, 10), date(2026, 12, 16)))
    assert main([str(published)], now=at(date(2026, 12, 15))) == 0
    # El 16 no se publica (un hueco); el 17, con el precio del 17 y del 18
    load_days(date(2026, 12, 17), date(2026, 12, 18))
    assert main([str(published)], now=at(date(2026, 12, 17))) == 0
    errors = read(published / "errores.json")
    assert errors["hasta"] == "2026-12-18"
    assert [d["dia"] for d in errors["dias"]] == ["2026-12-17", "2026-12-18"]
    day17, day18 = errors["dias"]
    # El 17 copió el 10: 100 + h frente a 170 + h, 70 €/MWh en cada hora
    assert day17["media_real"] == 181.5
    assert day17["previsiones"] == [
        {"emitida": "2026-12-15", "horizonte": 2, "mae": 70.0}
    ]
    assert day18["previsiones"] == [
        {"emitida": "2026-12-15", "horizonte": 3, "mae": 70.0}
    ]
    assert errors["resumen"] == {
        "dias_con_error": 2,
        "previsiones_evaluadas": 2,
        "mae": 70.0,
        "rmae": 1.0,
        "mae_por_horizonte": {
            "2": 70.0,
            "3": 70.0,
            "4": None,
            "5": None,
            "6": None,
            "7": None,
        },
    }
    assert sorted(p.name for p in (published / "previsiones").iterdir()) == [
        "2026-12-15.json",
        "2026-12-17.json",
    ]


def test_before_the_price_of_tomorrow_the_errors_stop_today(
    load_days: Callable[..., None], published: Path
) -> None:
    load_days(*days(date(2026, 12, 10), date(2026, 12, 16)))
    assert main([str(published)], now=at(date(2026, 12, 15))) == 0
    load_days(date(2026, 12, 17))  # el 18, todavía sin precio
    assert main([str(published)], now=at(date(2026, 12, 17), 13, 0)) == 0
    errors = read(published / "errores.json")
    assert errors["hasta"] == "2026-12-17"
    assert [d["dia"] for d in errors["dias"]] == ["2026-12-17"]


def test_a_day_copying_an_incomplete_day_is_a_gap(
    load_days: Callable[..., None],
    published: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    load_days(*[d for d in days(date(2026, 12, 10), date(2026, 12, 16)) if d.day != 13])
    assert main([str(published)], now=at(date(2026, 12, 15))) == 1
    doc = read(published / "previsiones" / "2026-12-15.json")
    gap = doc["dias"][3]
    assert gap == {
        "dia": "2026-12-20",
        "horizonte": 5,
        "copia": "2026-12-13",
        "horas": None,
        "motivo": "el precio de OMIE del 2026-12-13, el día que copia, está incompleto",
    }
    assert all(d["horas"] for i, d in enumerate(doc["dias"]) if i != 3)
    assert "ERROR Sin previsión para 2026-12-20" in capsys.readouterr().out


def test_without_database_url(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert main([str(tmp_path)]) == 2


def test_a_day_without_forecast_is_published_as_a_gap() -> None:
    day = date(2026, 12, 20)
    hourly = flat(day, lambda n: 50) | flat(date(2026, 12, 21), lambda n: 60)
    forecast = {
        "emitida": "2026-12-18",
        "dias": [
            {"dia": "2026-12-20", "horizonte": 2, "horas": None, "motivo": "x"},
            {
                "dia": "2026-12-21",
                "horizonte": 3,
                "horas": [
                    {"inicio": m.isoformat(), "hora": "", "precio": 66.0}
                    for m in hours_of_day(date(2026, 12, 21))
                ],
            },
        ],
    }
    errors = errors_doc([forecast], hourly, date(2026, 12, 22))
    gap, ok, unknown = errors["dias"]
    assert gap["previsiones"] == [] and gap["media_real"] == 50.0
    assert ok["previsiones"][0]["mae"] == 6.0
    assert unknown == {
        "dia": "2026-12-22",
        "real": None,
        "motivo": "el precio de OMIE de ese día está incompleto",
    }
    assert errors["resumen"]["dias_con_error"] == 1


# --- La página --------------------------------------------------------------------


def sample_forecast() -> dict:
    hourly: Hourly = {}
    for d in days(date(2026, 12, 10), date(2026, 12, 15)):
        hourly |= flat(d, lambda n, d=d: 10 * d.day + n)
    del hourly[hours_of_day(date(2026, 12, 13))[5]]  # el 20, sin previsión
    return forecast_doc(date(2026, 12, 15), at(date(2026, 12, 15)), hourly)


def test_the_page_without_anything_published() -> None:
    html = render_page(None, None, version="9.9.9")
    assert "Todavía no hay ninguna previsión publicada" in html
    assert "Todavía no hay ningún día previsto con su precio real" in html
    assert "v9.9.9" in html
    assert "OMIE" in html


def test_the_page_with_a_forecast() -> None:
    html = render_page(sample_forecast(), None)
    assert "Emitida el mar 15 dic 2026, a las 18:15" in html
    assert "<svg" in html and 'class="line"' in html
    # Cinco días previstos con sus seis horas más baratas, y el hueco a la vista
    assert html.count('class="cheap"') == 5 * 6
    assert "sin previsión" in html
    assert "el precio de OMIE del 2026-12-13, el día que copia, está incompleto" in html
    assert "esios" not in html.lower()


def test_the_page_with_errors() -> None:
    errors = {
        "resumen": {
            "dias_con_error": 1,
            "previsiones_evaluadas": 1,
            "mae": 12.346,
            "rmae": 1.0,
        },
        "dias": [
            {
                "dia": "2026-12-17",
                "real": [],
                "media_real": 1234.5,
                "previsiones": [{"emitida": "2026-12-15", "horizonte": 2, "mae": 7.0}],
            }
        ],
    }
    html = render_page(sample_forecast(), errors)
    assert "12,35" in html and "1.234,50" in html and "7,00" in html


def test_number_format_and_ticks() -> None:
    assert num(1234.5) == "1.234,50"
    assert num(-3.0, 0) == "-3"
    assert num(None) == "—"
    assert ticks(0, 230) == [0, 100, 200, 300]
    assert ticks(-12.3, 87) == [-25, 0, 25, 50, 75, 100]


def test_issued_time_is_madrid() -> None:
    doc = sample_forecast()
    assert doc["emitida_en"] == "2026-12-15T17:15:00Z"
    assert datetime.fromisoformat(doc["emitida_en"]).tzinfo == UTC
