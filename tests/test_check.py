"""La comprobación de completitud: `forecast_day` (migración 0008) y `epf-check`.

Solo con ficheros sintéticos, generados aquí con las funciones de
`tests/fixtures/esios/build.py`: nada de ESIOS real en el repo, que es público. Un
archivo de prueba es una carpeta `datos/` en `tmp_path` con un fichero por serie y
día, como la del archivador.
"""

import gzip
import importlib.util
import json
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
import pytest

from epf_spain import check
from epf_spain.check import (
    PRICE,
    SERIES,
    Series,
    check_file,
    main,
    required,
)
from epf_spain.ingest import load_file
from epf_spain.madrid import hours_in_day

MADRID = ZoneInfo("Europe/Madrid")
DEMAND, WIND, SOLAR = SERIES[:3]
INDICATOR_ID = {"demanda_prevista": 1, "eolica_prevista": 2, "solar_prevista": 3}

_spec = importlib.util.spec_from_file_location(
    "build", Path(__file__).parent / "fixtures" / "esios" / "build.py"
)
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)

# Miércoles 28 oct 2026 a las 18:00: mañana es el 29, y la ventana de siete días
# (del 22 al 28) lleva dentro el 25 oct, el día de 25 horas
NOW = datetime(2026, 10, 28, 18, 0, tzinfo=MADRID)
WINDOW = [date(2026, 10, 22) + timedelta(days=n) for n in range(8)]  # 22 al 29
OCT_25 = date(2026, 10, 25)


def madrid(day: date, hour: int = 0, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), MADRID)


def doc(series: Series, day: date, published: datetime | None = None) -> dict:
    """Lo que guardaría el archivador: valores inventados, como en `build.py`."""
    start = madrid(day).astimezone(UTC)
    end = madrid(day + timedelta(days=1)).astimezone(UTC)
    if series is PRICE:
        geo, base = build.SPAIN, build.PRICE[1]
        published = published or madrid(day - timedelta(days=1), 17, 29)
    else:
        geo, base = build.PENINSULA, build.FORECASTS[series.name][1]
        published = published or madrid(day - timedelta(days=1), 11, 10)
    return {
        "indicador": series.esios,
        "dia": day.isoformat(),
        "publicado_en": published.astimezone(UTC).isoformat(timespec="seconds"),
        "valores": build.series_values(start, end, series.step, base, geo),
    }


def write(data: Path, series: Series, day: date, content: dict) -> Path:
    path = data / series.name / f"{day.isoformat()}.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(json.dumps(content, ensure_ascii=False).encode()))
    return path


def archive(data: Path, days: Iterable[date]) -> list[Path]:
    """Un archivo completo: las cuatro series de cada día."""
    return [write(data, s, day, doc(s, day)) for day in days for s in SERIES]


def changed(series: Series, day: date, change: Callable[[dict], None]) -> dict:
    content = doc(series, day)
    change(content)
    return content


# --- Las horas del día y qué se exige a cada hora -----------------------------


@pytest.mark.parametrize(
    ("day", "hours"),
    [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25), (date(2026, 12, 9), 24)],
)
def test_hours_in_day_follow_madrid(day: date, hours: int) -> None:
    assert hours_in_day(day) == hours


def wanted_at(hour: int, minute: int) -> set[tuple[date, str]]:
    now = madrid(date(2026, 12, 9), hour, minute)
    return {(day, s.name) for day, s in required(now)}


def test_the_seven_days_before_tomorrow_are_always_required() -> None:
    wanted = wanted_at(11, 10)
    days = {day for day, _ in wanted}
    assert days == {date(2026, 12, 3) + timedelta(days=n) for n in range(7)}
    assert len(wanted) == 7 * 4  # sin nada de mañana


def test_tomorrow_forecasts_from_11_35_and_price_from_17_29() -> None:
    tomorrow = date(2026, 12, 10)
    forecasts = {(tomorrow, s.name) for s in (DEMAND, WIND, SOLAR)}
    price = {(tomorrow, PRICE.name)}
    assert not (forecasts | price) & wanted_at(11, 34)
    assert wanted_at(11, 35) - wanted_at(11, 34) == forecasts
    assert not price & wanted_at(17, 28)
    assert wanted_at(17, 29) - wanted_at(17, 28) == price


def test_a_late_run_after_midnight_moves_the_window() -> None:
    # Un respaldo de GitHub retrasado hasta las 00:46: mañana ya es otro día
    now = madrid(date(2026, 12, 8), 0, 46)
    days = {day for day, _ in required(now)}
    assert max(days) == date(2026, 12, 8)
    assert min(days) == date(2026, 12, 2)


# --- El fichero del archivador -------------------------------------------------


@pytest.mark.parametrize("series", SERIES, ids=lambda s: s.name)
@pytest.mark.parametrize("day", [date(2026, 11, 4), OCT_25, date(2026, 3, 29)])
def test_a_complete_file_has_no_problems(
    tmp_path: Path, series: Series, day: date
) -> None:
    path = write(tmp_path, series, day, doc(series, day))
    assert check_file(path, series, day) == []


def test_no_file(tmp_path: Path) -> None:
    path = tmp_path / "precio_spot" / "2026-11-04.json.gz"
    assert check_file(path, PRICE, date(2026, 11, 4)) == ["no hay fichero"]


def test_a_file_that_is_not_gzip(tmp_path: Path) -> None:
    path = tmp_path / "x.json.gz"
    path.write_text("no es gzip")
    [problem] = check_file(path, PRICE, date(2026, 11, 4))
    assert problem.startswith("no se puede leer")


def test_24_hours_on_the_25_hour_day_is_incomplete(tmp_path: Path) -> None:
    """El fallo de suponer 24: el 25 oct tiene dos 02:00."""
    day = OCT_25
    # la primera 02:00, la de +02:00
    content = changed(WIND, day, lambda d: d["valores"].pop(2))
    path = write(tmp_path, WIND, day, content)
    assert check_file(path, WIND, day) == [
        "faltan 1 de 25 horas (el primero, las 02:00)"
    ]


def test_a_missing_quarter_in_the_middle(tmp_path: Path) -> None:
    """Lo que no veía `completo()` del archivador: el último cuarto sí está."""
    day = date(2026, 11, 4)
    content = changed(PRICE, day, lambda d: d["valores"].pop(81))  # las 20:15
    path = write(tmp_path, PRICE, day, content)
    assert check_file(path, PRICE, day) == [
        "faltan 1 de 96 cuartos (el primero, las 20:15)"
    ]


def test_nulls_geo_and_repeated_instants(tmp_path: Path) -> None:
    day = date(2026, 11, 4)

    def spoil(d: dict) -> None:
        d["valores"][0]["value"] = None
        d["valores"][1]["geo_name"] = "Portugal"
        d["valores"].append(d["valores"][5])

    path = write(tmp_path, PRICE, day, changed(PRICE, day, spoil))
    assert check_file(path, PRICE, day) == [
        "1 valores nulos",
        "geo_name distinto de España: Portugal",
        "1 instantes repetidos",
    ]


def test_an_instant_outside_the_day(tmp_path: Path) -> None:
    day = date(2026, 11, 4)

    def shift(d: dict) -> None:
        d["valores"][-1]["datetime_utc"] = "2026-11-04T23:00:00Z"  # 00:00 del 5

    path = write(tmp_path, DEMAND, day, changed(DEMAND, day, shift))
    assert check_file(path, DEMAND, day) == [
        "faltan 1 de 24 horas (el primero, las 23:00)",
        "1 instantes fuera del día o sueltos",
    ]


def test_a_forecast_downloaded_after_the_close_is_not_valid(tmp_path: Path) -> None:
    day = date(2026, 11, 4)
    late = madrid(date(2026, 11, 3), 12, 0)  # justo al cierre
    path = write(tmp_path, SOLAR, day, doc(SOLAR, day, published=late))
    assert check_file(path, SOLAR, day) == [
        "descargada el 2026-11-03 a las 12:00, después del cierre de las 12:00"
        " del día anterior"
    ]


def test_the_price_has_no_close(tmp_path: Path) -> None:
    day = date(2026, 11, 4)
    late = madrid(date(2026, 11, 8), 17, 29)  # recuperado cuatro días después
    path = write(tmp_path, PRICE, day, doc(PRICE, day, published=late))
    assert check_file(path, PRICE, day) == []


# --- forecast_day, en la base ------------------------------------------------------


def forecast_day(
    db: psycopg.Connection, day: date, indicator: str = "wind_forecast"
) -> tuple:
    return db.execute(
        "SELECT hours, hours_present, complete, published_at"
        " FROM forecast_day WHERE day = %s AND indicator = %s",
        (day, indicator),
    ).fetchone()


def insert(db: psycopg.Connection, path: Path) -> None:
    load_file(db, path)


def test_forecast_day_complete_with_dst(
    db: psycopg.Connection, load_esios: Callable[[str, str], int]
) -> None:
    load_esios("eolica_prevista", "2026-10-25")
    load_esios("eolica_prevista", "2026-11-04")
    hours, present, complete, published = forecast_day(db, OCT_25)
    assert (hours, present, complete) == (25, 25, True)
    assert published == madrid(date(2026, 10, 24), 11, 10)
    assert forecast_day(db, date(2026, 11, 4))[:3] == (24, 24, True)


def test_forecast_day_without_data_is_an_incomplete_row(
    db: psycopg.Connection,
) -> None:
    assert forecast_day(db, date(2026, 11, 4), "demand_forecast") == (
        24,
        0,
        False,
        None,
    )


def test_forecast_day_with_a_missing_hour(
    db: psycopg.Connection, load_esios: Callable[[str, str], int]
) -> None:
    load_esios("eolica_prevista", "2026-11-04")
    db.execute(
        "DELETE FROM observation WHERE indicator_id = 2 AND period_start = %s",
        (madrid(date(2026, 11, 4), 20),),
    )
    assert forecast_day(db, date(2026, 11, 4))[:3] == (24, 23, False)


def test_forecast_day_ignores_versions_after_the_close(
    db: psycopg.Connection, tmp_path: Path
) -> None:
    day = date(2026, 11, 4)
    late = madrid(date(2026, 11, 3), 12, 30)
    insert(db, write(tmp_path, WIND, day, doc(WIND, day, published=late)))
    assert forecast_day(db, day)[:3] == (24, 0, False)


def test_forecast_day_does_not_mix_versions(
    db: psycopg.Connection, tmp_path: Path
) -> None:
    """Dos descargas a medias antes del cierre no hacen un día completo."""
    day = date(2026, 11, 4)
    first = changed(WIND, day, lambda d: d.update(valores=d["valores"][:12]))
    second = doc(WIND, day, published=madrid(date(2026, 11, 3), 11, 35))
    second["valores"] = second["valores"][12:]
    insert(db, write(tmp_path / "a", WIND, day, first))
    insert(db, write(tmp_path / "b", WIND, day, second))
    hours, present, complete, published = forecast_day(db, day)
    assert (hours, present, complete) == (24, 12, False)
    assert published == madrid(date(2026, 11, 3), 11, 35)  # empate: la última

    # Y si llega una entera antes del cierre, esa es la que cuenta
    whole = doc(WIND, day, published=madrid(date(2026, 11, 3), 11, 50))
    insert(db, write(tmp_path / "c", WIND, day, whole))
    assert forecast_day(db, day)[:3] == (24, 24, True)


# --- epf-check, de principio a fin ---------------------------------------------


@pytest.fixture
def loaded(
    committed_db_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    """Un archivo completo del 22 al 29 oct, cargado en la base y confirmado."""
    data = tmp_path / "datos"
    paths = archive(data, WINDOW)
    with psycopg.connect(committed_db_url) as conn:
        for path in paths:
            load_file(conn, path)
    monkeypatch.setenv("DATABASE_URL", committed_db_url)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    return data


def delete_day(url: str, indicator_id: int, day: date) -> None:
    with psycopg.connect(url) as conn:
        conn.execute(
            "DELETE FROM observation WHERE indicator_id = %s"
            " AND period_start >= %s AND period_start < %s",
            (indicator_id, madrid(day), madrid(day + timedelta(days=1))),
        )


def test_everything_complete(loaded: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(loaded)], now=NOW) == 0
    out = capsys.readouterr().out
    assert "Comprobados 32 días y series, del 2026-10-22 al 2026-10-29" in out
    assert out.endswith("Todo completo\n")


def test_before_11_35_tomorrow_is_not_required(
    loaded: Path, committed_db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    for indicator_id in (1, 2, 3, 4):
        delete_day(committed_db_url, indicator_id, date(2026, 10, 29))
    for path in loaded.glob("*/2026-10-29.json.gz"):
        path.unlink()
    assert main([str(loaded), "--ahora", "2026-10-28T11:10"]) == 0
    out = capsys.readouterr().out
    assert "De mañana se exigirán las previsiones, desde las 11:35" in out


def test_a_failed_load_says_to_run_epf_ingest_again(
    loaded: Path, committed_db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    delete_day(committed_db_url, 4, OCT_25)
    assert main([str(loaded)], now=NOW) == 1
    out = capsys.readouterr().out
    assert (
        "ERROR 2026-10-25 precio_spot: en la base, 0 de 25 horas completas;"
        " falló la carga: el fichero está bien → epf-ingest "
    ) in out
    assert out.rstrip().endswith("datos/precio_spot/2026-10-25.json.gz")


def test_a_lost_forecast(
    loaded: Path, committed_db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    delete_day(committed_db_url, INDICATOR_ID["solar_prevista"], date(2026, 10, 27))
    (loaded / "solar_prevista" / "2026-10-27.json.gz").unlink()
    assert main([str(loaded)], now=NOW) == 1
    assert (
        "ERROR 2026-10-27 solar_prevista: en la base, 0 de 24 horas antes del cierre;"
        " en el fichero, no hay fichero; falló la descarga: previsión perdida,"
        " ya no se puede bajar"
    ) in capsys.readouterr().out


def test_tomorrow_forecast_missing_before_noon_can_still_be_fetched(
    loaded: Path, committed_db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    delete_day(committed_db_url, INDICATOR_ID["eolica_prevista"], date(2026, 10, 29))
    (loaded / "eolica_prevista" / "2026-10-29.json.gz").unlink()
    assert main([str(loaded), "--ahora", "2026-10-28T11:35"]) == 1
    assert "hasta las 12:00 se puede lanzar el archivador a mano" in (
        capsys.readouterr().out
    )


def test_a_missing_price_is_retried_by_the_archiver(
    loaded: Path, committed_db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    delete_day(committed_db_url, 4, date(2026, 10, 23))
    (loaded / "precio_spot" / "2026-10-23.json.gz").unlink()
    assert main([str(loaded)], now=NOW) == 1
    assert "el archivador lo vuelve a pedir por la tarde durante 7 días" in (
        capsys.readouterr().out
    )


def test_in_github_actions_problems_are_annotations(
    loaded: Path,
    committed_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    delete_day(committed_db_url, 1, date(2026, 10, 22))
    assert main([str(loaded)], now=NOW) == 1
    out, err = capsys.readouterr()
    assert "::error::2026-10-22 demanda_prevista: en la base" in out
    assert err == "Problemas: 1\n"


def test_without_the_database_only_the_files(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    # El puerto 1 no escucha; Windows reintenta hasta el tope: aquí, 1 s
    monkeypatch.setattr(check, "CONNECT_TIMEOUT", 1)
    monkeypatch.setenv("DATABASE_URL", "postgresql://nadie@127.0.0.1:1/nada")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    data = tmp_path / "datos"
    archive(data, WINDOW)
    (data / "demanda_prevista" / "2026-10-24.json.gz").unlink()

    assert main([str(data)], now=NOW) == 1
    out = capsys.readouterr().out
    problems = [line for line in out.splitlines() if line.startswith("ERROR")]
    assert len(problems) == 2
    assert problems[0].startswith("ERROR La base no responde")
    assert problems[1] == (
        "ERROR 2026-10-24 demanda_prevista: no hay fichero;"
        " falló la descarga: previsión perdida, ya no se puede bajar"
    )


def test_a_day_outside_the_calendar(
    committed_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Los festivos llegan hasta 2027: en 2028 hace falta su migración."""
    monkeypatch.setenv("DATABASE_URL", committed_db_url)
    (tmp_path / "datos").mkdir()
    now = madrid(date(2028, 1, 3), 9)
    assert main([str(tmp_path / "datos")], now=now) == 1
    assert "el día no está en calendar_day; falta la migración de festivos" in (
        capsys.readouterr().out
    )


def test_without_database_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert main([str(tmp_path)]) == 2
    assert "DATABASE_URL" in capsys.readouterr().err


def test_a_folder_that_does_not_exist(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://nadie@127.0.0.1:1/nada")
    assert main([str(tmp_path / "no_existe")]) == 2
    assert "no es una carpeta" in capsys.readouterr().err
