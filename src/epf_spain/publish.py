"""Publica cada día la previsión ingenua de D+2 a D+7 y el error de lo ya previsto.

Lee el precio de OMIE de la base (la de `DATABASE_URL`) y escribe ficheros estáticos
en una carpeta, la `publicado/` del repo, que sirve la página:

- `previsiones/<D>.json`: la previsión emitida el día D (hora de Madrid), para D+2 a
  D+7. **Se escribe una sola vez y no se toca nunca más**: si ya existe, no se
  vuelve a calcular. Así lo publicado es lo que se previó, y el historial del repo
  dice cuándo se publicó. Un día previsto cuyo día de copia está incompleto va sin
  horas y con el motivo (regla 5).
- `errores.json`: para cada día previsto cuyo precio ya se conoce, el precio real y
  el error de cada previsión que lo cubría (MAE, en €/MWh), con el resumen y el
  rMAE frente a la ingenua. Se rehace entero en cada ejecución a partir de las
  previsiones guardadas: solo cambia si hay algo nuevo.

Solo usa OMIE, que permite publicar su precio citando la fuente; nunca el precio de
ESIOS, que no se puede publicar en bruto (reglas 4 y 6). Y nada de la API: lo que
lee es lo que el archivador ya cargó.

Desde la raíz del repo:

    epf-publish publicado

Sale con código 0 si todo va bien; 1 si la previsión de hoy tiene días sin prever
(se escribe igual, con los huecos); 2 sin `DATABASE_URL`, sin conexión o si la
carpeta no existe.
"""

import argparse
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg

from epf_spain import __version__
from epf_spain.madrid import MADRID, clock, day_start_end
from epf_spain.naive import (
    HORIZONS,
    Day,
    Hourly,
    cents,
    cheapest,
    day_prices,
    mae,
    naive_weekly,
    source_day,
)

CONNECT_TIMEOUT = 30  # segundos: Neon dormido tarda unos segundos en despertar
METHOD = "ingenua semanal"
SOURCE = "OMIE (omie.es), precio marginal del mercado diario, sistema español"
UNIT = "EUR/MWh"
FORECASTS = "previsiones"
ERRORS = "errores.json"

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


# --- Lo que se escribe ------------------------------------------------------------


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def label(moment: datetime) -> str:
    """Hora de Madrid; La segunda 02:00 del día de 25 horas, «02:00 (2.ª)»."""
    hour, fold = clock(moment)
    return f"{hour:02d}:00" + (" (2.ª)" if fold else "")


def _hours(day: Day) -> list[dict[str, Any]]:
    return [
        {"inicio": _utc(moment), "hora": label(moment), "precio": float(cents(price))}
        for moment, price in day
    ]


def forecast_doc(today: date, now: datetime, hourly: Hourly) -> dict[str, Any]:
    """La previsión emitida `today`, para D+2 a D+7, lista para escribir."""
    days = []
    for k in HORIZONS:
        target = today + timedelta(days=k)
        entry: dict[str, Any] = {
            "dia": target.isoformat(),
            "horizonte": k,
            "copia": source_day(target).isoformat(),
        }
        forecast = naive_weekly(target, hourly)
        if forecast is None:
            entry["horas"] = None
            entry["motivo"] = (
                f"el precio de OMIE del {source_day(target).isoformat()},"
                " el día que copia, está incompleto"
            )
        else:
            entry["horas"] = _hours(forecast)
            entry["baratas"] = [label(m) for m in cheapest(forecast)]
            entry["media"] = float(cents(sum(p for _, p in forecast) / len(forecast)))
        days.append(entry)
    return {
        "emitida": today.isoformat(),
        "emitida_en": _utc(now),
        "metodo": METHOD,
        "version": __version__,
        "fuente": SOURCE,
        "unidad": UNIT,
        "dias": days,
    }


def _day_from(hours: list[dict[str, Any]]) -> Day:
    return [
        (datetime.fromisoformat(h["inicio"]), Decimal(str(h["precio"]))) for h in hours
    ]


def errors_doc(forecasts: list[dict[str, Any]], hourly: Hourly, last: date) -> dict:
    """El error de cada día previsto, desde el primero hasta `last`.

    Un día aparece aunque no tenga previsión (un hueco del sistema, que también se
    publica) o aunque su precio real esté incompleto (sin error, con el motivo).
    """
    by_day: dict[date, list[tuple[str, int, Day]]] = {}
    for doc in forecasts:
        for entry in doc["dias"]:
            if entry["horas"] is not None:
                by_day.setdefault(date.fromisoformat(entry["dia"]), []).append(
                    (doc["emitida"], entry["horizonte"], _day_from(entry["horas"]))
                )
    covered = [
        date.fromisoformat(entry["dia"]) for doc in forecasts for entry in doc["dias"]
    ]
    days: list[dict[str, Any]] = []
    errors: list[tuple[int, Decimal]] = []  # (horizonte, MAE) de cada día y previsión
    day = min(covered) if covered else last + timedelta(days=1)
    while day <= last:
        entry: dict[str, Any] = {"dia": day.isoformat()}
        actual = day_prices(hourly, day)
        if actual is None:
            entry["real"] = None
            entry["motivo"] = "el precio de OMIE de ese día está incompleto"
        else:
            entry["real"] = _hours(actual)
            entry["media_real"] = float(cents(sum(p for _, p in actual) / len(actual)))
            entry["previsiones"] = []
            for issued, k, forecast in sorted(by_day.get(day, []), key=lambda f: f[1]):
                error = mae(forecast, actual)
                errors.append((k, error))
                entry["previsiones"].append(
                    {"emitida": issued, "horizonte": k, "mae": float(cents(error))}
                )
        days.append(entry)
        day += timedelta(days=1)

    def mean(values: list[Decimal]) -> float | None:
        return float(cents(sum(values, Decimal()) / len(values))) if values else None

    overall = mean([e for _, e in errors])
    summary = {
        "dias_con_error": sum(1 for d in days if d.get("previsiones")),
        "previsiones_evaluadas": len(errors),
        "mae": overall,
        # rMAE frente a la ingenua sobre las mismas previsiones: el modelo publicado
        # es la ingenua, así que es 1 por construcción. Es el listón de LEAR.
        "rmae": 1.0 if overall else None,
        "mae_por_horizonte": {
            str(k): mean([e for h, e in errors if h == k]) for k in HORIZONS
        },
    }
    return {
        "metodo": METHOD,
        "fuente": SOURCE,
        "unidad": UNIT,
        "hasta": last.isoformat(),
        "resumen": summary,
        "dias": days,
    }


def write_json(path: Path, doc: dict[str, Any]) -> bool:
    """Escribe el JSON si cambia. Devuelve si lo ha escrito."""
    text = json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return True


def read_forecasts(folder: Path) -> list[dict[str, Any]]:
    return [
        json.loads(p.read_text(encoding="utf-8"))
        for p in sorted((folder / FORECASTS).glob("*.json"))
    ]


@dataclass
class Result:
    written: list[Path]
    gaps: list[str]  # días de la previsión de hoy que no se han podido prever


def publish(conn: psycopg.Connection, folder: Path, now: datetime) -> Result:
    today = now.astimezone(MADRID).date()
    tomorrow = today + timedelta(days=1)
    path = folder / FORECASTS / f"{today.isoformat()}.json"
    forecasts = read_forecasts(folder)

    first = min(
        [today - timedelta(days=5)]
        + [date.fromisoformat(d["emitida"]) + timedelta(days=2) for d in forecasts]
    )
    hourly = read_hourly(conn, first, tomorrow)

    written: list[Path] = []
    gaps: list[str] = []
    if not path.exists():  # una sola vez al día: lo publicado no se rehace
        doc = forecast_doc(today, now, hourly)
        write_json(path, doc)
        written.append(path)
        gaps = [f"{d['dia']}: {d['motivo']}" for d in doc["dias"] if d["horas"] is None]
        forecasts.append(doc)

    # Hasta el último día con el precio completo: mañana, si ya está, u hoy
    last = tomorrow if day_prices(hourly, tomorrow) is not None else today
    if write_json(folder / ERRORS, errors_doc(forecasts, hourly, last)):
        written.append(folder / ERRORS)
    return Result(written, gaps)


def main(argv: Sequence[str] | None = None, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="epf-publish",
        description="Publica la previsión ingenua de hoy (D+2 a D+7) y el error de lo "
        "ya previsto, con el precio de OMIE de la base de DATABASE_URL.",
    )
    parser.add_argument(
        "folder", type=Path, metavar="CARPETA", help="la carpeta publicado/ del repo"
    )
    args = parser.parse_args(argv)

    url = os.environ.get("DATABASE_URL")
    if not url:
        print("epf-publish: falta la variable de entorno DATABASE_URL", file=sys.stderr)
        return 2
    if not args.folder.is_dir():
        print(f"epf-publish: {args.folder}: no es una carpeta", file=sys.stderr)
        return 2
    now = now or datetime.now(UTC)
    try:
        with psycopg.connect(url, connect_timeout=CONNECT_TIMEOUT) as conn:
            result = publish(conn, args.folder, now)
    except psycopg.Error as e:
        print(
            f"epf-publish: la base falló: {' '.join(str(e).split())}", file=sys.stderr
        )
        return 2

    for path in result.written:
        print(f"Escrito {path.as_posix()}")
    if not result.written:
        print("Nada nuevo que publicar")
    prefix = "::error::" if os.environ.get("GITHUB_ACTIONS") == "true" else "ERROR "
    for gap in result.gaps:
        print(f"{prefix}Sin previsión para {gap}")
    return 1 if result.gaps else 0
