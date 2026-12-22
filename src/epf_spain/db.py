"""La base de datos, en un solo sitio: la conexión y las consultas.

La conexión la usan `epf-ingest`, `epf-check` y `epf-publish`, con la cadena que hay
en la variable de entorno `DATABASE_URL`. Las consultas devuelven tipos de Python: el
SQL de lectura no sale de aquí. La carga (el `INSERT`) está en `epf_spain.ingest`.
"""

import os
import sys
from datetime import UTC, date
from decimal import Decimal
from typing import NamedTuple

import psycopg

from epf_spain.madrid import day_start_end
from epf_spain.naive import Hourly

# Segundos. Neon dormido tarda unos segundos en despertar; sin tope, una URL mal
# escrita espera minutos
CONNECT_TIMEOUT = 30


def database_url(prog: str) -> str | None:
    """La cadena de conexión. Si falta, lo dice en nombre de `prog` y devuelve None."""
    url = os.environ.get("DATABASE_URL")
    if not url:
        print(f"{prog}: falta la variable de entorno DATABASE_URL", file=sys.stderr)
        return None
    return url


def connect(url: str) -> psycopg.Connection:
    return psycopg.connect(url, connect_timeout=CONNECT_TIMEOUT)


# --- Lo que lee la previsión -------------------------------------------------------

# El precio horario de OMIE: la media de los cuartos de cada hora UTC, con la última
# versión de cada cuarto, y solo las horas completas (cuatro cuartos, o el precio
# horario de antes del 1 oct 2025). Como Madrid está a horas enteras de UTC, los
# días de 23 y 25 horas salen bien.
HOURLY_OMIE = """
WITH latest AS (
    SELECT DISTINCT ON (o.indicator_id, o.period_start)
           o.indicator_id, o.period_start, o.value
    FROM observation o
    JOIN indicator i ON i.id = o.indicator_id
    WHERE i.code IN ('omie_spot_price_15m', 'omie_spot_price_1h')
      AND o.period_start >= %(start)s AND o.period_start < %(end)s
    ORDER BY o.indicator_id, o.period_start, o.published_at DESC
)
SELECT date_trunc('hour', l.period_start, 'UTC') AS hour, avg(l.value)
FROM latest l
JOIN indicator i ON i.id = l.indicator_id
GROUP BY 1, i.resolution
HAVING count(*) * i.resolution = interval '1 hour'
ORDER BY 1
"""


def read_hourly(conn: psycopg.Connection, first: date, last: date) -> Hourly:
    """El precio horario de OMIE de los días de Madrid de `first` a `last`."""
    start, _ = day_start_end(first)
    _, end = day_start_end(last)
    rows = conn.execute(HOURLY_OMIE, {"start": start, "end": end}).fetchall()
    return {hour.astimezone(UTC): Decimal(value) for hour, value in rows}


# Los festivos nacionales: los de las 15 comunidades peninsulares (migración 0005)
HOLIDAYS = """
SELECT day, national_holiday FROM calendar_day
WHERE day BETWEEN %(first)s AND %(last)s
"""


def read_holidays(
    conn: psycopg.Connection, first: date, last: date
) -> dict[date, bool]:
    """Si cada día de `first` a `last` es festivo nacional. Un año sin festivos
    cargados no sale: la vista no inventa nada."""
    rows = conn.execute(HOLIDAYS, {"first": first, "last": last}).fetchall()
    return dict(rows)


# --- Lo que lee la comprobación de completitud ------------------------------------


class ForecastDay(NamedTuple):
    """Un día de una previsión en `forecast_day` (migración 0008)."""

    day: date
    indicator: str  # indicator.code
    hours: int
    present: int
    complete: bool


class PriceDay(NamedTuple):
    """Un día del precio en `spot_price_day` (migración 0007)."""

    day: date
    hours: int
    hours_complete: int
    complete: bool


class OmieDay(NamedTuple):
    """Un día de `calendar_day`, con los cuartos de hora que hay de OMIE."""

    day: date
    hours: int
    quarters: int


def forecast_days(conn: psycopg.Connection, days: list[date]) -> list[ForecastDay]:
    rows = conn.execute(
        "SELECT day, indicator, hours, hours_present, complete"
        " FROM forecast_day WHERE day = ANY(%s)",
        (days,),
    ).fetchall()
    return [ForecastDay(*row) for row in rows]


def price_days(conn: psycopg.Connection, days: list[date]) -> list[PriceDay]:
    rows = conn.execute(
        "SELECT day, hours, hours_complete, complete"
        " FROM spot_price_day WHERE day = ANY(%s)",
        (days,),
    ).fetchall()
    return [PriceDay(*row) for row in rows]


def omie_days(
    conn: psycopg.Connection, days: list[date], indicator: str
) -> list[OmieDay]:
    """Los cuartos de `indicator` (el `code` del cuartohorario de OMIE) de cada día.

    Aparte de `price_days`: `spot_price_day` da por bueno el día si lo completa ESIOS.
    """
    rows = conn.execute(
        "SELECT c.day, c.hours, count(DISTINCT o.period_start)"
        " FROM calendar_day c"
        " LEFT JOIN observation o"
        "   ON o.indicator_id = (SELECT id FROM indicator WHERE code = %s)"
        "  AND o.period_start >= c.day::timestamp AT TIME ZONE 'Europe/Madrid'"
        "  AND o.period_start < (c.day + 1)::timestamp AT TIME ZONE 'Europe/Madrid'"
        " WHERE c.day = ANY(%s)"
        " GROUP BY c.day, c.hours",
        (indicator, days),
    ).fetchall()
    return [OmieDay(*row) for row in rows]
