"""El precio de OMIE del archivador: leerlo, cargarlo y comprobar que está entero.

Dos ficheros reales de OMIE en `tests/fixtures/omie/` (el 25 oct 2026, de 25 horas,
y el 10 nov 2026), que se pueden publicar citando la fuente; los demás días, con
precios inventados (`omie_text` del conftest).
"""

from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from conftest import FIXTURES, omie_text
from test_check import archive

from epf_spain.check import OMIE, PRICE, SERIES, check_omie_file, main, required
from epf_spain.ingest import IngestError, load_file, read_archived
from epf_spain.madrid import MADRID, madrid
from epf_spain.omie import OMIE_1H, OMIE_15M, OmieError, parse_marginalpdbc

OCT_25 = date(2026, 10, 25)
NOV_10 = date(2026, 11, 10)


def real(day: date) -> str:
    return (FIXTURES / "omie" / f"marginalpdbc_{day:%Y%m%d}.1").read_text("latin-1")


# --- El fichero -------------------------------------------------------------------


def test_a_normal_day_in_quarters() -> None:
    indicator, values = parse_marginalpdbc(real(NOV_10), NOV_10)
    assert indicator == OMIE_15M
    assert len(values) == 96
    assert values[0] == (datetime(2026, 11, 9, 23, tzinfo=UTC), Decimal("184"))
    assert values[-1][0] == datetime(2026, 11, 10, 22, 45, tzinfo=UTC)


def test_the_25_hour_day_has_100_quarters() -> None:
    indicator, values = parse_marginalpdbc(real(OCT_25), OCT_25)
    assert (indicator, len(values)) == (OMIE_15M, 100)
    assert values[0][0] == datetime(2026, 10, 24, 22, tzinfo=UTC)
    assert values[-1] == (datetime(2026, 10, 25, 22, 45, tzinfo=UTC), Decimal("225"))
    # Seguidos, cada 15 minutos, también al pasar por la 02:00 repetida
    steps = {b[0] - a[0] for a, b in zip(values, values[1:], strict=False)}
    assert steps == {timedelta(minutes=15)}


def test_a_day_in_hours_goes_to_the_hourly_indicator() -> None:
    day = date(2025, 9, 30)
    text = "MARGINALPDBC;\n" + "".join(
        f"2025;09;30;{n};{50 + n};{50 + n};\n" for n in range(1, 25)
    )
    indicator, values = parse_marginalpdbc(text + "*\n", day)
    assert (indicator, len(values)) == (OMIE_1H, 24)
    assert values[1] == (datetime(2025, 9, 29, 23, tzinfo=UTC), Decimal("52"))


def test_another_day_is_an_error() -> None:
    with pytest.raises(OmieError, match="fila del 2026-11-10, no del 2026-11-11"):
        parse_marginalpdbc(real(NOV_10), date(2026, 11, 11))


def test_a_missing_quarter_is_an_error() -> None:
    lines = real(NOV_10).splitlines()
    del lines[40]
    with pytest.raises(OmieError, match="periodo 41 fuera de orden"):
        parse_marginalpdbc("\n".join(lines), NOV_10)


def test_half_a_day_is_an_error() -> None:
    text = "\n".join(real(NOV_10).splitlines()[:49])
    with pytest.raises(OmieError, match="48 periodos; el día tiene 24 horas"):
        parse_marginalpdbc(text, NOV_10)


def test_a_web_page_is_not_a_price_file() -> None:
    with pytest.raises(OmieError, match="no es un fichero de precios"):
        parse_marginalpdbc("<!DOCTYPE html><html>…</html>", NOV_10)


def test_a_comma_as_decimal_separator() -> None:
    text = omie_text(NOV_10, lambda n: 12.5).replace("12.5", "12,5")
    assert parse_marginalpdbc(text, NOV_10)[1][0][1] == Decimal("12.5")


# --- La carga ---------------------------------------------------------------------


def test_ingest_reads_the_archived_omie_file(
    tmp_path: Path, write_omie: Callable[..., Path]
) -> None:
    path = write_omie(tmp_path, NOV_10, real(NOV_10))
    archived = read_archived(path)
    assert archived.indicator_id == OMIE_15M
    assert archived.published_at == madrid(date(2026, 11, 9), time(17, 29))
    assert len(archived.values) == 96


def test_ingest_refuses_half_a_day(
    tmp_path: Path, write_omie: Callable[..., Path]
) -> None:
    half = "\n".join(real(NOV_10).splitlines()[:49])
    path = write_omie(tmp_path, NOV_10, half)
    with pytest.raises(IngestError, match="el fichero de OMIE no vale: 48 periodos"):
        read_archived(path)


def test_loaded_omie_is_the_hourly_price(
    db: psycopg.Connection, tmp_path: Path, write_omie: Callable[..., Path]
) -> None:
    new, read = load_file(db, write_omie(tmp_path, OCT_25, real(OCT_25)))
    assert (new, read) == (100, 100)
    rows = db.execute(
        "SELECT count(*), bool_and(NOT estimated), min(published_at)"
        " FROM observation WHERE indicator_id = %s",
        (OMIE_15M,),
    ).fetchone()
    assert rows == (100, True, madrid(date(2026, 10, 24), time(17, 29)))
    # La vista horaria lo toma de OMIE, con el día de 25 horas entero
    day = db.execute(
        "SELECT hours, hours_complete, complete FROM spot_price_day WHERE day = %s",
        (OCT_25,),
    ).fetchone()
    assert day == (25, 25, True)
    first = db.execute(
        "SELECT value, source FROM spot_price_hourly WHERE period_start = %s",
        (datetime(2026, 10, 24, 22, tzinfo=UTC),),
    ).fetchone()
    _, values = parse_marginalpdbc(real(OCT_25), OCT_25)
    assert first == (sum(v for _, v in values[:4]) / 4, "omie")


# --- La comprobación --------------------------------------------------------------


def test_omie_is_required_only_when_the_archiver_has_it() -> None:
    now = datetime(2026, 12, 15, 18, 0, tzinfo=MADRID)
    assert all(s is not OMIE for _, s in required(now))
    wanted = required(now, omie=True)
    omie_days = [d for d, s in wanted if s is OMIE]
    assert omie_days == [date(2026, 12, 9) + timedelta(days=n) for n in range(8)]
    # Por la mañana, el de mañana todavía no
    morning = required(datetime(2026, 12, 15, 11, 35, tzinfo=MADRID), omie=True)
    assert date(2026, 12, 16) not in [d for d, s in morning if s is OMIE]
    assert len(wanted) == len(required(now)) + 8


def test_check_omie_file(tmp_path: Path, write_omie: Callable[..., Path]) -> None:
    assert check_omie_file(tmp_path / "no.json.gz", NOV_10) == ["no hay fichero"]
    assert check_omie_file(write_omie(tmp_path, NOV_10, real(NOV_10)), NOV_10) == []
    text = "\n".join(real(NOV_10).splitlines()[:9])
    assert check_omie_file(write_omie(tmp_path / "b", NOV_10, text), NOV_10) == [
        "8 periodos; el día tiene 24 horas (24 o 96 periodos)"
    ]


@pytest.fixture
def archive_with_omie(
    committed_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    write_omie: Callable[..., Path],
) -> Path:
    """Un archivo completo del 9 al 16 dic: ESIOS sintético y OMIE, cargados."""
    data = tmp_path / "datos"
    days = [date(2026, 12, 9) + timedelta(days=n) for n in range(8)]
    paths = archive(data, days) + [write_omie(data, d) for d in days]
    with psycopg.connect(committed_db_url) as conn:
        for path in paths:
            load_file(conn, path)
    monkeypatch.setenv("DATABASE_URL", committed_db_url)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    return data


NOW = datetime(2026, 12, 15, 18, 0, tzinfo=MADRID)


def test_epf_check_with_omie_complete(
    archive_with_omie: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(archive_with_omie)], now=NOW) == 0
    out = capsys.readouterr().out
    assert "Comprobados 40 días y series" in out  # 8 días x 5 series
    assert out.endswith("Todo completo\n")


def test_epf_check_a_missing_omie_day(
    archive_with_omie: Path,
    committed_db_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    day = date(2026, 12, 12)
    with psycopg.connect(committed_db_url) as conn:
        conn.execute(
            "DELETE FROM observation WHERE indicator_id = %s"
            " AND period_start >= %s AND period_start < %s",
            (OMIE_15M, madrid(day), madrid(day + timedelta(days=1))),
        )
    (archive_with_omie / "precio_omie" / "2026-12-12.json.gz").unlink()
    assert main([str(archive_with_omie)], now=NOW) == 1
    out = capsys.readouterr().out
    assert (
        "2026-12-12 precio_omie: en la base, 0 de 96 cuartos; en el fichero, no hay"
        " fichero; falló la descarga; el archivador lo vuelve a pedir en cada"
        " ejecución durante 7 días"
    ) in out
    # El precio de ESIOS de ese día sigue completo: OMIE se mira aparte
    assert "2026-12-12 precio_spot" not in out


def test_epf_check_an_omie_file_not_loaded(
    archive_with_omie: Path,
    committed_db_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    day = date(2026, 12, 16)
    with psycopg.connect(committed_db_url) as conn:
        conn.execute(
            "DELETE FROM observation WHERE indicator_id = %s AND period_start >= %s",
            (OMIE_15M, madrid(day)),
        )
    assert main([str(archive_with_omie)], now=NOW) == 1
    assert (
        "falló la carga: el fichero está bien → epf-ingest"
        f" {(archive_with_omie / 'precio_omie' / '2026-12-16.json.gz').as_posix()}"
    ) in capsys.readouterr().out


def test_the_series_are_unchanged() -> None:
    # OMIE no entra en SERIES: lo que ya exigía epf-check sigue igual
    assert [s.name for s in SERIES] == [
        "demanda_prevista",
        "eolica_prevista",
        "solar_prevista",
        "precio_spot",
    ]
    assert PRICE.indicator == "spot_price_15m"
