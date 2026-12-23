"""La ingenua semanal, la de calendario, su error y lo que publica `epf-publish`.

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

from epf_spain import __version__
from epf_spain.ingest import load_file
from epf_spain.madrid import MADRID, clock, hours_in_day, hours_of_day
from epf_spain.naive import (
    Hourly,
    Plan,
    calendar_plan,
    cheapest,
    mae,
    naive_calendar,
    naive_weekly,
)
from epf_spain.publish import errors_doc, errors_docs, forecast_doc, main, model_doc
from epf_spain.web import (
    View,
    choose,
    hour_errors,
    latest_forecast,
    num,
    read_month,
    render_page,
    signed,
    ticks,
    tone,
)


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


# --- La ingenua con calendario -------------------------------------------------

# Los festivos nacionales de la Navidad de 2026-27 (los de la 0005)
CHRISTMAS = {date(2026, 12, 25), date(2027, 1, 1), date(2027, 1, 6)}


def christmas(day: date) -> bool:
    return day in CHRISTMAS


@pytest.mark.parametrize(
    ("target", "copied", "factor", "rule"),
    [
        # un día normal: la semanal
        (date(2026, 12, 23), date(2026, 12, 16), "1", "semanal"),
        # festivo que copia un laborable: ×0,85
        (date(2026, 12, 25), date(2026, 12, 18), "0.85", "festivo nacional"),
        (date(2027, 1, 6), date(2026, 12, 30), "0.85", "festivo nacional"),
        # festivo que copia otro festivo: la semanal
        (date(2027, 1, 1), date(2026, 12, 25), "1", "semanal"),
        # laborable que copia un festivo: el de hace dos semanas...
        (date(2027, 1, 13), date(2026, 12, 30), "1", "hace una semana fue festivo"),
        # ... o tres, si hace dos también fue festivo
        (date(2027, 1, 8), date(2026, 12, 18), "1", "hace una semana fue festivo"),
    ],
)
def test_the_calendar_plan(target: date, copied: date, factor: str, rule: str) -> None:
    plan = calendar_plan(target, christmas)
    assert (plan.copied, plan.factor) == (copied, Decimal(factor))
    assert plan.rule.startswith(rule)


def test_a_sunday_is_always_weekly() -> None:
    # Un domingo festivo (o que copia un domingo festivo) ya copia un domingo
    plan = calendar_plan(date(2027, 1, 3), lambda d: d == date(2027, 1, 3))
    assert plan == Plan(date(2026, 12, 27), Decimal(1), "semanal")


def test_the_calendar_naive_scales_the_copied_day() -> None:
    hourly = flat(date(2026, 12, 18), lambda n: 100 + n)
    plan = calendar_plan(date(2026, 12, 25), christmas)
    forecast = naive_calendar(date(2026, 12, 25), plan, hourly)
    assert [p for _, p in forecast] == [Decimal("0.85") * (100 + n) for n in range(24)]
    del hourly[hours_of_day(date(2026, 12, 18))[3]]
    assert naive_calendar(date(2026, 12, 25), plan, hourly) is None


def test_a_year_without_holidays_is_a_gap() -> None:
    hourly: Hourly = {}
    for d in days(date(2027, 12, 20), date(2027, 12, 26)):
        hourly |= flat(d, lambda n: 50)
    holidays = {d: False for d in days(date(2027, 12, 1), date(2027, 12, 31))}
    doc = model_doc(date(2027, 12, 27), at(date(2027, 12, 27)), hourly, holidays)
    # El 1 ene 2028 (D+5) y el 3 (D+7) caen en un año sin festivos cargados; el 2,
    # domingo, no necesita el calendario
    gaps = [d["horas"] is None for d in doc["dias"]]
    assert gaps == [False, False, False, True, False, True]
    assert doc["dias"][3]["motivo"] == "falta el calendario de festivos de 2028"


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


@pytest.mark.parametrize(("hour", "minute"), [(0, 5), (17, 28)])
def test_a_late_run_does_not_issue_the_forecast_of_the_new_day(
    load_days: Callable[..., None], published: Path, hour: int, minute: int
) -> None:
    """El `schedule` de las 20:45 que llega pasada la medianoche."""
    load_days(*days(date(2026, 12, 10), date(2026, 12, 17)))
    assert main([str(published)], now=at(date(2026, 12, 15))) == 0
    assert main([str(published)], now=at(date(2026, 12, 16), hour, minute)) == 0
    for kind in ("previsiones", "calendario"):
        assert [p.name for p in (published / kind).iterdir()] == ["2026-12-15.json"]
    # los errores sí se ponen al día
    assert [d["dia"] for d in read(published / "errores.json")["dias"]] == [
        "2026-12-17"
    ]
    # y a su hora, la escribe
    assert main([str(published)], now=at(date(2026, 12, 16), 17, 29)) == 0
    doc = read(published / "previsiones" / "2026-12-16.json")
    assert doc["emitida_en"] == "2026-12-16T16:29:00Z"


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
    # Sin festivos, la de calendario es la semanal: el mismo error
    assert day17["previsiones"] == [
        {
            "emitida": "2026-12-15",
            "horizonte": 2,
            "metodo": "ingenua con calendario",
            "version": __version__,
            "mae": 70.0,
            "mae_ingenua": 70.0,
        }
    ]
    assert day18["previsiones"][0]["mae"] == 70.0
    # El resumen ya no lleva las horas: van en el detalle del mes
    assert "real" not in day17
    assert errors["resumen"] == {
        "dias_con_error": 2,
        "previsiones_evaluadas": 2,
        "mae": 70.0,
        "mae_ingenua": 70.0,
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
    for kind in ("previsiones", "calendario"):
        assert sorted(p.name for p in (published / kind).iterdir()) == [
            "2026-12-15.json",
            "2026-12-17.json",
        ]
    assert errors["meses"] == ["2026-12"]
    assert errors["semanas"] == [
        {
            "semana": "2026-W51",
            "desde": "2026-12-14",
            "previsiones": 2,
            "mae": 70.0,
            "mae_ingenua": 70.0,
            "rmae": 1.0,
        }
    ]
    assert errors["versiones"] == [{"version": __version__, "desde": "2026-12-15"}]
    assert [(w["dia"], w["horizonte"]) for w in errors["peores"]] == [
        ("2026-12-17", 2),
        ("2026-12-18", 3),
    ]
    month = read(published / "errores" / "2026-12.json")
    assert month["mes"] == "2026-12"
    detail17 = month["dias"][0]
    assert detail17["real"][0] == {
        "inicio": "2026-12-16T23:00:00Z",
        "hora": "00:00",
        "precio": 170.0,
    }
    item = detail17["previsiones"][0]
    assert item["precios"][:2] == [100.0, 101.0] and len(item["precios"]) == 24
    assert item["ingenua"] is None  # la misma que la publicada: no se repite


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


def test_christmas_is_forecast_with_the_calendar(
    load_days: Callable[..., None], published: Path
) -> None:
    # El vie 18 dic, D+7 es el vie 25, Navidad: festivo que copia un laborable
    load_days(*days(date(2026, 12, 13), date(2026, 12, 19)))
    assert main([str(published)], now=at(date(2026, 12, 18))) == 0
    naive = read(published / "previsiones" / "2026-12-18.json")
    model = read(published / "calendario" / "2026-12-18.json")
    assert model["metodo"] == "ingenua con calendario"
    christmas_day = model["dias"][5]
    assert (christmas_day["dia"], christmas_day["copia"]) == (
        "2026-12-25",
        "2026-12-18",
    )
    assert christmas_day["regla"].startswith("festivo nacional")
    # El 18 vale 180 + h: la de calendario, ×0,85; la semanal, tal cual
    assert christmas_day["horas"][0]["precio"] == 153.0
    assert christmas_day["horas"][23]["precio"] == round(0.85 * 203, 2)
    assert naive["dias"][5]["horas"][0]["precio"] == 180.0
    # Los demás días, iguales
    for a, b in zip(naive["dias"][:5], model["dias"][:5], strict=True):
        assert a["horas"] == b["horas"] and b["regla"] == "semanal"


def day_hours(day: date, value: float) -> list[dict]:
    return [
        {"inicio": m.isoformat(), "hora": "", "precio": value}
        for m in hours_of_day(day)
    ]


def test_the_rmae_compares_the_published_with_the_weekly() -> None:
    day = date(2026, 12, 25)
    hourly = flat(day, lambda n: 100)

    def issue(issued: str, value: float, method: str) -> dict:
        return {
            "emitida": issued,
            "metodo": method,
            "dias": [
                {"dia": day.isoformat(), "horizonte": 7, "horas": day_hours(day, value)}
            ],
        }

    # Emitida el 18: la semanal falla 40 y la de calendario, 10. La del 19 (D+6) no
    # tiene de calendario (como las de antes de la v0.2.0): la publicada es la semanal
    weekly = [issue("2026-12-18", 140, "s"), issue("2026-12-19", 120, "s")]
    weekly[1]["dias"][0]["horizonte"] = 6
    models = [issue("2026-12-18", 110, "c")]
    errors = errors_doc(weekly, hourly, day, models)
    assert errors["dias"][0]["previsiones"] == [
        {
            "emitida": "2026-12-19",
            "horizonte": 6,
            "metodo": "ingenua semanal",
            "version": "",
            "mae": 20.0,
            "mae_ingenua": 20.0,
        },
        {
            "emitida": "2026-12-18",
            "horizonte": 7,
            "metodo": "ingenua con calendario",
            "version": "",
            "mae": 10.0,
            "mae_ingenua": 40.0,
        },
    ]
    summary = errors["resumen"]
    assert (summary["mae"], summary["mae_ingenua"]) == (15.0, 30.0)
    assert summary["rmae"] == 0.5
    assert (errors["metodo"], errors["referencia"]) == (
        "ingenua con calendario",
        "ingenua semanal",
    )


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
        "media_real": None,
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
                "media_real": 1234.5,
                "previsiones": [{"emitida": "2026-12-15", "horizonte": 2, "mae": 7.0}],
            }
        ],
    }
    html = render_page(sample_forecast(), errors)
    assert "12,35" in html and "1.234,50" in html and "7,00" in html


def test_the_page_says_which_days_have_holidays() -> None:
    hourly: Hourly = {}
    for d in days(date(2026, 12, 13), date(2026, 12, 18)):
        hourly |= flat(d, lambda n, d=d: 10 * d.day + n)
    holidays = {
        d: d == date(2026, 12, 25) for d in days(date(2026, 11, 1), date(2026, 12, 31))
    }
    doc = model_doc(date(2026, 12, 18), at(date(2026, 12, 18)), hourly, holidays)
    html = render_page(doc, None)
    assert "Días con festivos" in html
    assert "vie 25 dic: festivo nacional: el de hace una semana ×0,85" in html
    assert "(copia el vie 18 dic)" in html


def test_the_page_shows_the_weekly_error_when_it_differs() -> None:
    errors = {
        "resumen": {
            "dias_con_error": 1,
            "previsiones_evaluadas": 2,
            "mae": 15.0,
            "rmae": 0.5,
        },
        "dias": [
            {
                "dia": "2026-12-25",
                "media_real": 100.0,
                "previsiones": [
                    {
                        "emitida": "2026-12-19",
                        "horizonte": 6,
                        "mae": 20.0,
                        "mae_ingenua": 20.0,
                    },
                    {
                        "emitida": "2026-12-18",
                        "horizonte": 7,
                        "mae": 10.0,
                        "mae_ingenua": 40.0,
                    },
                ],
            }
        ],
    }
    html = render_page(None, errors)
    assert ">20,00</a></td>" in html  # la misma: una sola cifra
    assert "ingenua 40,00" in html
    assert "0,500" in html


def test_the_latest_published_forecast(tmp_path: Path) -> None:
    for kind, issued in (
        ("previsiones", "2026-12-16"),
        ("previsiones", "2026-12-17"),
        ("calendario", "2026-12-17"),
    ):
        (tmp_path / kind).mkdir(exist_ok=True)
        (tmp_path / kind / f"{issued}.json").write_text(
            json.dumps({"emitida": issued, "metodo": kind}), encoding="utf-8"
        )
    assert latest_forecast(tmp_path)["metodo"] == "calendario"
    (tmp_path / "previsiones" / "2026-12-18.json").write_text(
        json.dumps({"emitida": "2026-12-18", "metodo": "previsiones"}), encoding="utf-8"
    )
    # Si un día solo está la semanal, la vigente es la semanal (la más nueva)
    assert latest_forecast(tmp_path)["metodo"] == "previsiones"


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


# --- Todo el histórico, contra lo real (v0.3.0) -------------------------------------


def christmas_history() -> tuple[dict, dict]:
    """Emitida el 18 dic, de D+2 (el 20) a D+7 (el 25, festivo), con el precio real
    de todos esos días."""
    hourly: Hourly = {}
    for d in days(date(2026, 12, 11), date(2026, 12, 25)):
        hourly |= flat(d, lambda n, d=d: 10 * d.day + n)
    holidays = {
        d: d == date(2026, 12, 25) for d in days(date(2026, 11, 1), date(2026, 12, 31))
    }
    issued = date(2026, 12, 18)
    weekly = [forecast_doc(issued, at(issued), hourly)]
    models = [model_doc(issued, at(issued), hourly, holidays)]
    errors, months = errors_docs(weekly, hourly, date(2026, 12, 25), models)
    return errors, months["2026-12"]


def test_the_month_detail_keeps_every_hour() -> None:
    errors, month = christmas_history()
    assert errors["meses"] == ["2026-12"]
    by_day = {d["dia"]: d for d in month["dias"]}
    # El 20 copia el 13: 130 + h frente a 200 + h
    sunday = by_day["2026-12-20"]["previsiones"][0]
    assert sunday["horizonte"] == 2
    assert sunday["precios"][0] == 130.0 and sunday["ingenua"] is None
    # El 25, festivo: la publicada (×0,85) y la semanal no coinciden, y van las dos
    christmas_day = by_day["2026-12-25"]["previsiones"][0]
    assert christmas_day["precios"][0] == 153.0
    assert christmas_day["ingenua"][0] == 180.0
    assert by_day["2026-12-25"]["real"][0]["precio"] == 250.0
    # El peor día, Navidad, que se queda en la lista
    assert (errors["peores"][0]["dia"], errors["peores"][0]["horizonte"]) == (
        "2026-12-25",
        7,
    )
    assert errors["versiones"] == [{"version": __version__, "desde": "2026-12-18"}]


def test_an_empty_week_is_kept_as_a_gap() -> None:
    def issue(issued: str, day: date, version: str) -> dict:
        return {
            "emitida": issued,
            "version": version,
            "dias": [
                {"dia": day.isoformat(), "horizonte": 2, "horas": day_hours(day, 90)}
            ],
        }

    first, last = date(2026, 12, 1), date(2026, 12, 15)
    hourly = flat(first, lambda n: 100) | flat(last, lambda n: 100)
    weekly = [issue("2026-11-29", first, "0.1.0"), issue("2026-12-13", last, "0.2.0")]
    errors = errors_doc(weekly, hourly, last)
    assert [(w["semana"], w["previsiones"], w["mae"]) for w in errors["semanas"]] == [
        ("2026-W49", 1, 10.0),
        ("2026-W50", 0, None),
        ("2026-W51", 1, 10.0),
    ]
    assert errors["versiones"] == [
        {"version": "0.1.0", "desde": "2026-11-29"},
        {"version": "0.2.0", "desde": "2026-12-13"},
    ]
    html = render_page(None, errors)
    assert "Semana a semana" in html and 'class="version"' in html
    assert ">v0.2.0</text>" in html


def test_the_page_shows_any_day_and_the_month() -> None:
    errors, month = christmas_history()
    view = View("2026-12-25", "2026-12", 7, month, month)
    html = render_page(None, errors, view=view)
    # El día, con lo real, lo previsto, la zona entre los dos y la semanal
    assert "Un día, hora a hora: vie 25 dic 2026" in html
    assert 'class="area"' in html and 'class="real"' in html
    assert "ingenua semanal" in html and "la peor hora" in html
    assert 'aria-current="true">D+7' in html
    # El mes: el 25 a D+7 previó muy barato (153 + 0,85·h frente a 250 + h)
    assert 'class="heat"' in html and 'class="hn4"' in html
    assert "/?dia=2026-12-25&amp;mes=2026-12&amp;h=7#dia" in html
    # Los peores días, con su enlace a cada uno
    assert "Los peores días" in html
    assert "esios" not in html.lower()


def test_what_is_seen_falls_back_to_the_last_day() -> None:
    errors, _ = christmas_history()
    assert choose(errors, None, None, 2) == ("2026-12-25", "2026-12", 2)
    assert choose(errors, "../../etc", "2099-01-01", 9) == (
        "2026-12-25",
        "2026-12",
        2,
    )
    assert choose(errors, None, "2026-12-21", 3) == ("2026-12-21", "2026-12", 3)
    assert choose(None, "2026-12", "2026-12-21", 3) == (None, None, 3)


def test_a_month_is_only_read_by_its_name(tmp_path: Path) -> None:
    (tmp_path / "errores").mkdir()
    (tmp_path / "errores" / "2026-12.json").write_text('{"mes": "2026-12"}')
    assert read_month(tmp_path, "2026-12") == {"mes": "2026-12"}
    assert read_month(tmp_path, "2027-01") is None
    assert read_month(tmp_path, "../errores/2026-12") is None


def test_error_colours_and_signs() -> None:
    assert [tone(v) for v in (4.99, -4.99, 5, -14.9, 30, -60, 200)] == [
        "h0",
        "h0",
        "hp1",
        "hn1",
        "hp3",
        "hn4",
        "hp4",
    ]
    assert (signed(51.66), signed(-3.2), signed(0.001)) == ("+51,66", "−3,20", "0,00")
    # Las dos 02:00 del día de 25 horas, en una casilla: su media
    day = {
        "real": [
            {"hora": "01:00", "precio": 10.0},
            {"hora": "02:00", "precio": 10.0},
            {"hora": "02:00 (2.ª)", "precio": 20.0},
        ],
        "previsiones": [{"horizonte": 2, "precios": [10.0, 16.0, 20.0]}],
    }
    assert hour_errors(day, 2) == {1: 0.0, 2: 3.0}
    assert hour_errors(day, 3) is None
