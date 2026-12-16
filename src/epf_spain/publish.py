"""Publica cada día la previsión de D+2 a D+7 y el error de lo ya previsto.

Lee el precio de OMIE de la base (la de `DATABASE_URL`) y escribe ficheros estáticos
en una carpeta, la `publicado/` del repo, que sirve la página:

- `previsiones/<D>.json`: la ingenua semanal emitida el día D (hora de Madrid), para
  D+2 a D+7: la referencia. **Se escribe una sola vez y no se toca nunca más**: si
  ya existe, no se vuelve a calcular. Así lo publicado es lo que se previó, y el
  historial del repo dice cuándo se publicó. Un día previsto cuyo día de copia está
  incompleto va sin horas y con el motivo (regla 5).
- `calendario/<D>.json`: la ingenua con calendario emitida el día D, la previsión
  publicada desde la v0.2.0, con la misma regla de una sola vez. Cada
  día dice qué copia y por qué.
- `errores.json`: el resumen de todo el histórico. Para cada día previsto cuyo
  precio ya se conoce, su precio medio real y el error de cada previsión publicada
  que lo cubría (MAE, en €/MWh), con su versión, y el de la ingenua semanal emitida
  el mismo día. Además, el resumen con el rMAE, el error de cada semana, cuándo
  empezó cada versión y los peores días (de cada uno, su peor previsión). La
  publicada es la de `calendario/` si existe para ese día de emisión y, si no (antes
  de la v0.2.0), la ingenua semanal.
- `errores/<AAAA-MM>.json`: el detalle de cada mes, hora a hora: el precio real y lo
  que previó cada previsión publicada (y la ingenua semanal, si previó otra cosa).
  Desde la v0.3.0. Un fichero por mes para que el resumen no crezca sin fin: solo
  cambia el del mes en curso.

Los errores se rehacen enteros en cada ejecución a partir de las previsiones
guardadas, y un fichero solo se escribe si cambia. **Todo el histórico se queda a la
vista, también los días malos**: nada de lo publicado se borra ni se reescribe.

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
    calendar_plan,
    cents,
    cheapest,
    day_prices,
    mae,
    naive_calendar,
    naive_weekly,
    source_day,
)

CONNECT_TIMEOUT = 30  # segundos: Neon dormido tarda unos segundos en despertar
METHOD = "ingenua semanal"
MODEL = "ingenua con calendario"
SOURCE = "OMIE (omie.es), precio marginal del mercado diario, sistema español"
UNIT = "EUR/MWh"
FORECASTS = "previsiones"
MODELS = "calendario"
ERRORS = "errores.json"
ERRORS_BY_MONTH = "errores"
WORST = 10  # los peores días del histórico, en el resumen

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


def _forecast_entry(
    target: date, k: int, copied: date, forecast: Day | None
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "dia": target.isoformat(),
        "horizonte": k,
        "copia": copied.isoformat(),
    }
    if forecast is None:
        entry["horas"] = None
        entry["motivo"] = (
            f"el precio de OMIE del {copied.isoformat()},"
            " el día que copia, está incompleto"
        )
    else:
        entry["horas"] = _hours(forecast)
        entry["baratas"] = [label(m) for m in cheapest(forecast)]
        entry["media"] = float(cents(sum(p for _, p in forecast) / len(forecast)))
    return entry


def _doc(today: date, now: datetime, method: str, days: list) -> dict[str, Any]:
    return {
        "emitida": today.isoformat(),
        "emitida_en": _utc(now),
        "metodo": method,
        "version": __version__,
        "fuente": SOURCE,
        "unidad": UNIT,
        "dias": days,
    }


def forecast_doc(today: date, now: datetime, hourly: Hourly) -> dict[str, Any]:
    """La ingenua semanal emitida `today`, para D+2 a D+7, lista para escribir."""
    days = []
    for k in HORIZONS:
        target = today + timedelta(days=k)
        days.append(
            _forecast_entry(target, k, source_day(target), naive_weekly(target, hourly))
        )
    return _doc(today, now, METHOD, days)


def model_doc(
    today: date, now: datetime, hourly: Hourly, holidays: dict[date, bool]
) -> dict[str, Any]:
    """La ingenua con calendario emitida `today`, para D+2 a D+7.

    Un día cuyo calendario no está cargado (el año sin su migración de festivos) va
    sin horas y con el motivo, como un día que copia otro incompleto.
    """
    days = []
    for k in HORIZONS:
        target = today + timedelta(days=k)
        try:
            plan = calendar_plan(target, lambda d: holidays[d])
        except KeyError as e:
            days.append(
                {
                    "dia": target.isoformat(),
                    "horizonte": k,
                    "horas": None,
                    "motivo": f"falta el calendario de festivos de {e.args[0].year}",
                }
            )
            continue
        entry = _forecast_entry(
            target, k, plan.copied, naive_calendar(target, plan, hourly)
        )
        entry["regla"] = plan.rule
        days.append(entry)
    return _doc(today, now, MODEL, days)


def _day_from(hours: list[dict[str, Any]]) -> Day:
    return [
        (datetime.fromisoformat(h["inicio"]), Decimal(str(h["precio"]))) for h in hours
    ]


def _by_issue(docs: list[dict[str, Any]]) -> dict[tuple[str, int], tuple[str, dict]]:
    """Cada día previsto de unas previsiones, por (día de emisión, horizonte), con la
    versión que lo previó."""
    return {
        (doc["emitida"], e["horizonte"]): (doc.get("version", ""), e)
        for doc in docs
        for e in doc["dias"]
    }


def _aligned(forecast: Day, actual: Day) -> list[float | None]:
    """Lo previsto para cada hora del día real, en su orden."""
    by_moment = dict(forecast)
    return [float(cents(by_moment[m])) if m in by_moment else None for m, _ in actual]


@dataclass
class Scored:
    """Una previsión publicada con su error."""

    day: date
    issued: str
    k: int
    method: str
    version: str
    error: Decimal
    naive_error: Decimal | None


def _mean(values: list[Decimal]) -> float | None:
    return float(cents(sum(values, Decimal()) / len(values))) if values else None


def _naive_errors(pairs: list[Scored]) -> list[Decimal]:
    return [s.naive_error for s in pairs if s.naive_error is not None]


def _ratio(pairs: list[Scored]) -> float | None:
    """El rMAE: el cociente de las sumas, sobre las mismas previsiones."""
    published = sum((s.error for s in pairs), Decimal())
    reference = sum((s.naive_error or Decimal() for s in pairs), Decimal())
    return (
        float((published / reference).quantize(Decimal("0.001"))) if reference else None
    )


def _meta(s: Scored) -> dict[str, Any]:
    return {
        "emitida": s.issued,
        "horizonte": s.k,
        "metodo": s.method,
        "version": s.version,
        "mae": float(cents(s.error)),
        "mae_ingenua": (
            float(cents(s.naive_error)) if s.naive_error is not None else None
        ),
    }


def _weeks(scored: list[Scored], first: date, last: date) -> list[dict[str, Any]]:
    """El error de cada semana (de lunes a domingo, la del día previsto), de la primera
    a la última, también las que no tienen ninguno: el hueco se ve."""
    out = []
    monday = first - timedelta(days=first.weekday())
    while monday <= last:
        sunday = monday + timedelta(days=6)
        week = [s for s in scored if monday <= s.day <= sunday]
        pairs = [s for s in week if s.naive_error is not None]
        year, number, _ = monday.isocalendar()
        out.append(
            {
                "semana": f"{year}-W{number:02d}",
                "desde": monday.isoformat(),
                "previsiones": len(week),
                "mae": _mean([s.error for s in week]),
                "mae_ingenua": _mean(_naive_errors(pairs)),
                "rmae": _ratio(pairs),
            }
        )
        monday += timedelta(days=7)
    return out


def _versions(
    forecasts: list[dict[str, Any]], models: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """Desde qué día de emisión se publicó cada versión."""
    published = {d["emitida"]: d for d in forecasts} | {d["emitida"]: d for d in models}
    out: list[dict[str, str]] = []
    for issued in sorted(published):
        version = published[issued].get("version", "")
        if version and (not out or out[-1]["version"] != version):
            out.append({"version": version, "desde": issued})
    return out


def errors_docs(
    forecasts: list[dict[str, Any]],
    hourly: Hourly,
    last: date,
    models: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """El error de cada día previsto, desde el primero hasta `last`: el resumen
    (`errores.json`) y el detalle hora a hora de cada mes (`errores/<AAAA-MM>.json`).

    `forecasts` son las ingenuas semanales; `models`, las ingenuas con calendario. La
    publicada de cada día de emisión es la de `models` si la hay y, si no, la ingenua.
    Un día aparece aunque no tenga previsión (un hueco del sistema, que también se
    publica) o aunque su precio real esté incompleto (sin error, con el motivo).
    """
    models = models or []
    naive = _by_issue(forecasts)
    model = _by_issue(models)
    issued_models = {doc["emitida"] for doc in models}
    by_day: dict[date, list[tuple[str, int, str, str, Day, Day | None]]] = {}
    for (issued, k), (version, entry) in naive.items():
        method = METHOD
        if issued in issued_models:
            method = MODEL
            version, entry = model[issued, k]
        if entry["horas"] is None:
            continue
        reference = naive[issued, k][1]["horas"]
        by_day.setdefault(date.fromisoformat(entry["dia"]), []).append(
            (
                issued,
                k,
                method,
                version,
                _day_from(entry["horas"]),
                _day_from(reference) if reference is not None else None,
            )
        )
    covered = [date.fromisoformat(e["dia"]) for _, e in naive.values()]
    summary_days: list[dict[str, Any]] = []
    detail: dict[str, list[dict[str, Any]]] = {}
    scored: list[Scored] = []
    first = min(covered) if covered else last + timedelta(days=1)
    day = first
    while day <= last:
        actual = day_prices(hourly, day)
        if actual is None:
            motive = "el precio de OMIE de ese día está incompleto"
            summary_days.append(
                {"dia": day.isoformat(), "media_real": None, "motivo": motive}
            )
            detail.setdefault(day.isoformat()[:7], []).append(
                {"dia": day.isoformat(), "real": None, "motivo": motive}
            )
            day += timedelta(days=1)
            continue
        mean_real = float(cents(sum(p for _, p in actual) / len(actual)))
        items, full = [], []
        for issued, k, method, version, forecast, reference in sorted(
            by_day.get(day, []), key=lambda f: f[1]
        ):
            s = Scored(
                day,
                issued,
                k,
                method,
                version,
                mae(forecast, actual),
                mae(reference, actual) if reference is not None else None,
            )
            scored.append(s)
            items.append(_meta(s))
            prices = _aligned(forecast, actual)
            weekly = _aligned(reference, actual) if reference is not None else None
            full.append(
                _meta(s)
                | {"precios": prices, "ingenua": weekly if weekly != prices else None}
            )
        summary_days.append(
            {"dia": day.isoformat(), "media_real": mean_real, "previsiones": items}
        )
        detail.setdefault(day.isoformat()[:7], []).append(
            {
                "dia": day.isoformat(),
                "real": _hours(actual),
                "media_real": mean_real,
                "previsiones": full,
            }
        )
        day += timedelta(days=1)

    pairs = [s for s in scored if s.naive_error is not None]
    summary = {
        "dias_con_error": sum(1 for d in summary_days if d.get("previsiones")),
        "previsiones_evaluadas": len(scored),
        "mae": _mean([s.error for s in scored]),
        # Sobre las mismas previsiones, la publicada y la ingenua semanal emitida el
        # mismo día: el MAE de la ingenua y el rMAE, su cociente. Antes de la v0.2.0 la
        # publicada era la ingenua (1 por construcción); con calendario, solo cambia
        # en los días con festivos. Es el listón de LEAR.
        "mae_ingenua": _mean(_naive_errors(pairs)),
        "rmae": _ratio(pairs),
        "mae_por_horizonte": {
            str(k): _mean([s.error for s in scored if s.k == k]) for k in HORIZONS
        },
    }
    head = {"metodo": MODEL, "referencia": METHOD, "fuente": SOURCE, "unidad": UNIT}
    # Los peores días: de cada uno, su peor previsión (la ingenua prevé igual a D+2
    # que a D+7, y si no, la lista sería el mismo día seis veces)
    by_worst: dict[date, Scored] = {}
    for s in scored:
        if s.day not in by_worst or s.error > by_worst[s.day].error:
            by_worst[s.day] = s
    worst = sorted(by_worst.values(), key=lambda s: (-s.error, s.day))[:WORST]
    errors = head | {
        "hasta": last.isoformat(),
        "resumen": summary,
        "semanas": _weeks(scored, first, last) if scored else [],
        "versiones": _versions(forecasts, models),
        "peores": [{"dia": s.day.isoformat()} | _meta(s) for s in worst],
        "meses": sorted(detail),
        "dias": summary_days,
    }
    months = {
        month: head | {"mes": month, "dias": entries}
        for month, entries in detail.items()
    }
    return errors, months


def errors_doc(
    forecasts: list[dict[str, Any]],
    hourly: Hourly,
    last: date,
    models: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Solo el resumen de `errors_docs`."""
    return errors_docs(forecasts, hourly, last, models)[0]


def write_json(path: Path, doc: dict[str, Any]) -> bool:
    """Escribe el JSON si cambia. Devuelve si lo ha escrito."""
    text = json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return True


def read_forecasts(folder: Path, kind: str = FORECASTS) -> list[dict[str, Any]]:
    return [
        json.loads(p.read_text(encoding="utf-8"))
        for p in sorted((folder / kind).glob("*.json"))
    ]


@dataclass
class Result:
    written: list[Path]
    gaps: list[str]  # días de la previsión de hoy que no se han podido prever


def publish(conn: psycopg.Connection, folder: Path, now: datetime) -> Result:
    today = now.astimezone(MADRID).date()
    tomorrow = today + timedelta(days=1)
    forecasts = read_forecasts(folder)
    models = read_forecasts(folder, MODELS)

    # Lo más antiguo que puede copiar hoy la ingenua con calendario: D+2 menos cuatro
    # semanas. Y para los errores, el primer día previsto que haya guardado.
    first = min(
        [today + timedelta(days=2) - timedelta(weeks=4)]
        + [date.fromisoformat(d["emitida"]) + timedelta(days=2) for d in forecasts]
    )
    hourly = read_hourly(conn, first, tomorrow)

    written: list[Path] = []
    gaps: list[str] = []
    # Una sola vez al día cada una: lo publicado no se rehace
    path = folder / FORECASTS / f"{today.isoformat()}.json"
    if not path.exists():
        doc = forecast_doc(today, now, hourly)
        write_json(path, doc)
        written.append(path)
        gaps += [
            f"{d['dia']} ({METHOD}): {d['motivo']}"
            for d in doc["dias"]
            if d["horas"] is None
        ]
        forecasts.append(doc)
    path = folder / MODELS / f"{today.isoformat()}.json"
    if not path.exists():
        holidays = read_holidays(conn, first, today + timedelta(days=max(HORIZONS)))
        doc = model_doc(today, now, hourly, holidays)
        write_json(path, doc)
        written.append(path)
        gaps += [
            f"{d['dia']} ({MODEL}): {d['motivo']}"
            for d in doc["dias"]
            if d["horas"] is None
        ]
        models.append(doc)

    # Hasta el último día con el precio completo: mañana, si ya está, u hoy
    last = tomorrow if day_prices(hourly, tomorrow) is not None else today
    errors, months = errors_docs(forecasts, hourly, last, models)
    if write_json(folder / ERRORS, errors):
        written.append(folder / ERRORS)
    for month, doc in sorted(months.items()):
        path = folder / ERRORS_BY_MONTH / f"{month}.json"
        if write_json(path, doc):
            written.append(path)
    return Result(written, gaps)


def main(argv: Sequence[str] | None = None, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="epf-publish",
        description="Publica las previsiones de hoy (D+2 a D+7), la ingenua semanal y "
        "la ingenua con calendario, y el error de lo ya previsto, con el precio de "
        "OMIE de la base de DATABASE_URL.",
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
