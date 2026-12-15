"""Comprobación de completitud: ¿está entero cada día en la base y, si no, por qué?

Corre al final de cada ejecución del archivador (el repo privado `archivador_luz`),
después de `epf-ingest`. Primero mira la base: las previsiones en `forecast_day`
(migración 0008) y el precio en `spot_price_day` (0007). Si a un día le falta algo,
mira el fichero del archivador para decir si falló la descarga (no hay fichero, o
está incompleto) o la carga (el fichero está bien: hay que relanzar `epf-ingest`).
Si la base no responde, mira solo los ficheros.

Qué días se exigen, con la hora de Madrid:

- siempre, los siete días anteriores a mañana, en las cuatro series;
- las previsiones de mañana, desde las 11:35, después del repaso del archivador;
- el precio de mañana, desde las 17:29.

El precio de OMIE (`precio_omie`), del que sale lo que se publica, se exige igual que
el de ESIOS, pero solo si el archivador tiene ya su carpeta: así esta versión se puede
subir antes que la del archivador que lo baja.

Un fichero está completo si tiene tantos valores como periodos tiene el día de
Madrid (24, 23 o 25 horas; el precio, cuatro por hora), con los instantes seguidos
del primero al último, sin nulos y con su `geo_name`, y, en las previsiones, con
`publicado_en` anterior a las 12:00 de Madrid del día anterior.

Desde la carpeta del archivador, con la cadena de conexión en `DATABASE_URL`:

    epf-check datos
    epf-check datos --ahora 2026-12-09T18:00    # como si fueran esa hora de Madrid

Sale con código 0 si todo está, 1 si falta algo o la base no responde, y 2 si falta
`DATABASE_URL` o la carpeta no existe. En GitHub Actions, cada problema sale además
como anotación de error, arriba en la página de la ejecución.
"""

import argparse
import gzip
import json
import os
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

import psycopg

from epf_spain.madrid import (
    HOUR,
    MADRID,
    QUARTER,
    day_start_end,
    madrid,
)
from epf_spain.omie import OmieError, parse_marginalpdbc

CLOSE = time(12)  # cierre del mercado diario: las previsiones valen si llegan antes
DAYS_BACK = 7  # los días anteriores a mañana que se exigen siempre
FORECASTS_FROM = time(11, 35)  # las previsiones de mañana, tras el repaso
PRICE_FROM = time(17, 29)  # el precio de mañana, tras su ejecución
CONNECT_TIMEOUT = 30  # segundos: Neon dormido tarda unos segundos en despertar


@dataclass(frozen=True)
class Series:
    """Una serie del archivador: su carpeta, su indicador y cómo es un día completo."""

    name: str  # la carpeta del archivador
    esios: int  # el indicador de ESIOS
    indicator: str  # indicator.code en la base
    step: timedelta
    geo: str
    forecast: bool  # una previsión solo vale descargada antes del cierre

    @property
    def per_hour(self) -> int:
        return HOUR // self.step


SERIES = (
    Series("demanda_prevista", 1775, "demand_forecast", HOUR, "Península", True),
    Series("eolica_prevista", 1777, "wind_forecast", HOUR, "Península", True),
    Series("solar_prevista", 1779, "solar_forecast", HOUR, "Península", True),
    Series("precio_spot", 600, "spot_price_15m", QUARTER, "España", False),
)
PRICE = SERIES[3]
# El precio de OMIE, del archivador desde el 15 dic 2026. Ni indicador de ESIOS ni
# geo_name: su fichero se mira con check_omie_file
OMIE = Series("precio_omie", 0, "omie_spot_price_15m", QUARTER, "", False)


def close_for(day: date) -> datetime:
    """Cierre del mercado que fija el precio de `day`: las 12:00 del día anterior."""
    return madrid(day - timedelta(days=1), CLOSE)


def required(now: datetime, omie: bool = False) -> list[tuple[date, Series]]:
    """Los días y series que tienen que estar a esta hora de Madrid.

    Con `omie`, también el precio de OMIE, con las mismas horas que el de ESIOS.
    """
    local = now.astimezone(MADRID)
    tomorrow = local.date() + timedelta(days=1)
    days = [tomorrow - timedelta(days=n) for n in range(DAYS_BACK, 0, -1)]
    series = SERIES + (OMIE,) if omie else SERIES
    wanted = [(day, s) for day in days for s in series]
    if local.time() >= FORECASTS_FROM:
        wanted += [(tomorrow, s) for s in SERIES if s.forecast]
    if local.time() >= PRICE_FROM:
        wanted += [(tomorrow, s) for s in series if not s.forecast]
    return wanted


def archive_path(data: Path, series: Series, day: date) -> Path:
    return data / series.name / f"{day.isoformat()}.json.gz"


def _hhmm(moment: datetime) -> str:
    return moment.astimezone(MADRID).strftime("%H:%M")


def check_file(path: Path, series: Series, day: date) -> list[str]:
    """Lo que le falta al fichero del archivador para estar completo (vacío: nada)."""
    if not path.exists():
        return ["no hay fichero"]
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            doc = json.load(f)
        values = doc["valores"]
        published = datetime.fromisoformat(doc["publicado_en"])
        moments = [datetime.fromisoformat(v["datetime_utc"]) for v in values]
    except (OSError, ValueError, KeyError, TypeError) as e:
        return [f"no se puede leer: {e!r}"]

    problems = []
    if doc.get("indicador") != series.esios:
        problems.append(f"indicador {doc.get('indicador')!r}, no {series.esios}")
    nulls = sum(v.get("value") is None for v in values)
    if nulls:
        problems.append(f"{nulls} valores nulos")
    geos = sorted({str(v.get("geo_name")) for v in values} - {series.geo})
    if geos:
        problems.append(f"geo_name distinto de {series.geo}: {', '.join(geos)}")

    start, end = day_start_end(day)
    expected = {start + n * series.step for n in range((end - start) // series.step)}
    unit = "cuartos" if series.step == QUARTER else "horas"
    if any(m.tzinfo is None for m in moments):
        problems.append("instantes sin zona horaria")
    else:
        got = set(moments)
        missing = sorted(expected - got)
        if missing:
            problems.append(
                f"faltan {len(missing)} de {len(expected)} {unit}"
                f" (el primero, las {_hhmm(missing[0])})"
            )
        if got - expected:
            problems.append(f"{len(got - expected)} instantes fuera del día o sueltos")
        if len(moments) > len(got):
            problems.append(f"{len(moments) - len(got)} instantes repetidos")

    if series.forecast and (published.tzinfo is None or published >= close_for(day)):
        problems.append(
            f"descargada el {published.date().isoformat()} a las {_hhmm(published)},"
            " después del cierre de las 12:00 del día anterior"
            if published.tzinfo
            else "publicado_en sin zona horaria"
        )
    return problems


def check_omie_file(path: Path, day: date) -> list[str]:
    """Lo que le falta al fichero de OMIE del archivador (vacío: nada)."""
    if not path.exists():
        return ["no hay fichero"]
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            doc = json.load(f)
        parse_marginalpdbc(doc["texto"], day)
    except OmieError as e:
        return [str(e)]
    except (OSError, ValueError, KeyError, TypeError) as e:
        return [f"no se puede leer: {e!r}"]
    return []


# Lo que dice la base de cada día: (completo, detalle para el mensaje)
DbState = dict[tuple[date, str], tuple[bool, str]]


def read_db(conn: psycopg.Connection, days: Iterable[date]) -> DbState:
    """El estado de cada día en `forecast_day` y `spot_price_day`, por serie."""
    days = sorted(set(days))
    state: DbState = {}
    by_indicator = {s.indicator: s for s in SERIES}
    rows = conn.execute(
        "SELECT day, indicator, hours, hours_present, complete"
        " FROM forecast_day WHERE day = ANY(%s)",
        (days,),
    ).fetchall()
    for day, indicator, hours, present, complete in rows:
        state[(day, by_indicator[indicator].name)] = (
            complete,
            f"{present} de {hours} horas antes del cierre",
        )
    rows = conn.execute(
        "SELECT day, hours, hours_complete, complete"
        " FROM spot_price_day WHERE day = ANY(%s)",
        (days,),
    ).fetchall()
    for day, hours, hours_complete, complete in rows:
        state[(day, PRICE.name)] = (
            complete,
            f"{hours_complete} de {hours} horas completas",
        )
    # OMIE aparte: spot_price_day da por bueno el día si lo completa ESIOS. Se
    # cuentan los cuartos de OMIE de cada día de calendar_day
    rows = conn.execute(
        "SELECT c.day, c.hours, count(DISTINCT o.period_start)"
        " FROM calendar_day c"
        " LEFT JOIN observation o"
        "   ON o.indicator_id = (SELECT id FROM indicator WHERE code = %s)"
        "  AND o.period_start >= c.day::timestamp AT TIME ZONE 'Europe/Madrid'"
        "  AND o.period_start < (c.day + 1)::timestamp AT TIME ZONE 'Europe/Madrid'"
        " WHERE c.day = ANY(%s)"
        " GROUP BY c.day, c.hours",
        (OMIE.indicator, days),
    ).fetchall()
    for day, hours, quarters in rows:
        state[(day, OMIE.name)] = (
            quarters == hours * 4,
            f"{quarters} de {hours * 4} cuartos",
        )
    return state


def diagnose(
    data: Path, series: Series, day: date, now: datetime
) -> tuple[list[str], str]:
    """Qué le pasa al fichero y qué hacer: (problemas del fichero, conclusión)."""
    path = archive_path(data, series, day)
    if series is OMIE:
        problems = check_omie_file(path, day)
    else:
        problems = check_file(path, series, day)
    if not problems:
        return [], (
            f"falló la carga: el fichero está bien → epf-ingest {path.as_posix()}"
        )
    if problems == ["no hay fichero"]:
        if series is OMIE:
            return problems, (
                "falló la descarga; el archivador lo vuelve a pedir en cada ejecución"
                f" durante {DAYS_BACK} días"
            )
        if not series.forecast:
            return problems, (
                "falló la descarga; el archivador lo vuelve a pedir por la tarde"
                f" durante {DAYS_BACK} días"
            )
        if now < close_for(day):
            return problems, (
                "falló la descarga; hasta las 12:00 se puede lanzar el archivador"
                " a mano"
            )
        return problems, "falló la descarga: previsión perdida, ya no se puede bajar"
    return problems, "falló la descarga: el fichero está incompleto"


@dataclass
class Report:
    info: list[str]  # qué se ha mirado y qué falta por exigir
    problems: list[str]  # lo que no está, con su diagnóstico


def check(data: Path, now: datetime, url: str) -> Report:
    wanted = required(now, omie=(data / OMIE.name).is_dir())
    problems: list[str] = []

    state: DbState | None = None
    try:
        with psycopg.connect(url, connect_timeout=CONNECT_TIMEOUT) as conn:
            state = read_db(conn, (day for day, _ in wanted))
    except psycopg.OperationalError as e:
        problems.append(f"La base no responde ({_one_line(e)}): solo los ficheros")
    except psycopg.Error as e:
        problems.append(
            f"La consulta a la base falló ({_one_line(e)}): solo los ficheros"
        )

    for day, series in wanted:
        where = f"{day.isoformat()} {series.name}"
        if state is None:
            in_file, verdict = diagnose(data, series, day, now)
            if in_file:
                problems.append(f"{where}: {'; '.join(in_file)}; {verdict}")
            continue
        if (day, series.name) not in state:
            problems.append(
                f"{where}: el día no está en calendar_day; falta la migración"
                " de festivos de ese año"
            )
            continue
        complete, detail = state[(day, series.name)]
        if complete:
            continue
        in_file, verdict = diagnose(data, series, day, now)
        found = f"; en el fichero, {'; '.join(in_file)}" if in_file else ""
        problems.append(f"{where}: en la base, {detail}{found}; {verdict}")

    local = now.astimezone(MADRID)
    days = sorted({day for day, _ in wanted})
    info = [
        f"Comprobados {len(wanted)} días y series, del {days[0].isoformat()}"
        f" al {days[-1].isoformat()} (hora de Madrid: {local:%Y-%m-%d %H:%M})"
    ]
    tomorrow = local.date() + timedelta(days=1)
    pending = []
    if not any(d == tomorrow and s.forecast for d, s in wanted):
        pending.append(f"las previsiones, desde las {FORECASTS_FROM:%H:%M}")
    if (tomorrow, PRICE) not in wanted:
        pending.append(f"el precio, desde las {PRICE_FROM:%H:%M}")
    if pending:
        info.append(f"De mañana se exigirán {' y '.join(pending)}")
    return Report(info, problems)


def _one_line(error: Exception) -> str:
    return " ".join(str(error).split())


def main(argv: Sequence[str] | None = None, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="epf-check",
        description="Comprueba que cada día está entero en la base (la de "
        "DATABASE_URL) y, si no, mira el fichero del archivador para decir por qué.",
    )
    parser.add_argument(
        "data", type=Path, metavar="DATOS", help="la carpeta datos/ del archivador"
    )
    parser.add_argument(
        "--ahora",
        type=datetime.fromisoformat,
        metavar="FECHA",
        help="comprobar como si fuera esa hora (de Madrid si no lleva zona)",
    )
    args = parser.parse_args(argv)

    url = os.environ.get("DATABASE_URL")
    if not url:
        print("epf-check: falta la variable de entorno DATABASE_URL", file=sys.stderr)
        return 2
    if not args.data.is_dir():
        print(f"epf-check: {args.data}: no es una carpeta", file=sys.stderr)
        return 2
    if args.ahora is not None:
        now = args.ahora if args.ahora.tzinfo else args.ahora.replace(tzinfo=MADRID)
    now = now or datetime.now(MADRID)

    report = check(args.data, now, url)
    for line in report.info:
        print(line)
    # En Actions, cada problema sale también arriba en la página de la ejecución
    prefix = "::error::" if os.environ.get("GITHUB_ACTIONS") == "true" else "ERROR "
    for line in report.problems:
        print(f"{prefix}{line}")
    if report.problems:
        print(f"Problemas: {len(report.problems)}", file=sys.stderr)
        return 1
    print("Todo completo")
    return 0
