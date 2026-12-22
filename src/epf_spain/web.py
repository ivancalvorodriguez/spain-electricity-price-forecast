"""La página: la última previsión publicada y todo lo previsto contra lo real, desde
`publicado/`.

La previsión publicada es la ingenua con calendario (`calendario/`) desde la v0.2.0 y,
para los días de emisión anteriores, la ingenua semanal (`previsiones/`), que sigue
siendo la referencia.

El error se ve entero, desde la primera previsión: semana a semana, un día cualquiera
hora a hora (`?dia=AAAA-MM-DD&h=2`), un mes en un mapa de calor (`?mes=AAAA-MM`) y
las peores previsiones. Los días malos no se esconden ni se recortan.

No consulta la base ni ninguna API: sirve los ficheros que escribe `epf-publish` en
la CI, que van dentro de la imagen. La carpeta, la de `EPF_PUBLICADO` (por defecto,
`publicado` en la carpeta de trabajo: `/app/publicado` en la imagen).
"""

import calendar
import json
import math
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse

from epf_spain import __version__
from epf_spain.madrid import MADRID
from epf_spain.naive import HORIZONS

REPO = "https://github.com/ivancalvorodriguez/spain-electricity-price-forecast"
WEEKDAYS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
MONTHS = (
    "ene", "feb", "mar", "abr", "may", "jun",
    "jul", "ago", "sep", "oct", "nov", "dic",
)  # fmt: skip
MONTH_NAMES = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
    "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)  # fmt: skip
MONTH = re.compile(r"\d{4}-\d{2}")

app = FastAPI(title="spain-electricity-price-forecast", version=__version__)
# El mapa de calor son cientos de casillas: comprimido, la página pesa poco
app.add_middleware(GZipMiddleware, minimum_size=1000)


def folder() -> Path:
    return Path(os.environ.get("EPF_PUBLICADO", "publicado"))


def latest_naive(base: Path) -> dict[str, Any] | None:
    """La última ingenua semanal, la referencia."""
    files = sorted((base / "previsiones").glob("*.json"))
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


def latest_forecast(base: Path) -> dict[str, Any] | None:
    """La última previsión publicada: la de calendario si la hay para el último día
    de emisión y, si no, la ingenua semanal."""
    naive = latest_naive(base)
    files = sorted((base / "calendario").glob("*.json"))
    model = json.loads(files[-1].read_text(encoding="utf-8")) if files else None
    if model is None or (naive is not None and naive["emitida"] > model["emitida"]):
        return naive
    return model


def read_errors(base: Path) -> dict[str, Any] | None:
    path = base / "errores.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def read_month(base: Path, month: str) -> dict[str, Any] | None:
    """El detalle hora a hora de un mes. Solo nombres AAAA-MM: nada de rutas."""
    if not MONTH.fullmatch(month):
        return None
    path = base / "errores" / f"{month}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


# --- Formato ----------------------------------------------------------------------


def num(value: float | None, decimals: int = 2) -> str:
    """En español: coma decimal y punto de miles; sin dato, una raya."""
    if value is None:
        return "—"
    text = f"{value:,.{decimals}f}"
    return text.replace(",", " ").replace(".", ",").replace(" ", ".")


def signed(value: float | None) -> str:
    """Con su signo: +51,66 si previó de más; −3,20 si se quedó corto."""
    if value is None:
        return "—"
    if round(value, 2) == 0:
        return "0,00"
    return ("+" if value > 0 else "−") + num(abs(value))


def day_name(iso: str, year: bool = False) -> str:
    d = date.fromisoformat(iso)
    text = f"{WEEKDAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}"
    return f"{text} {d.year}" if year else text


def month_name(month: str) -> str:
    year, number = month.split("-")
    return f"{MONTH_NAMES[int(number) - 1]} {year}"


def issued_at(doc: dict[str, Any]) -> str:
    moment = datetime.fromisoformat(doc["emitida_en"]).astimezone(MADRID)
    return f"{day_name(doc['emitida'], year=True)}, a las {moment:%H:%M}"


def href(
    dia: str | None = None, mes: str | None = None, h: int = 2, to: str = ""
) -> str:
    """El enlace a una vista de la página, ya escapado para un atributo."""
    params = {"dia": dia, "mes": mes, "h": h if h != 2 else None}
    query = urlencode({k: v for k, v in params.items() if v is not None})
    return escape(f"/?{query}" + (f"#{to}" if to else ""))


# --- Las gráficas de líneas ---------------------------------------------------------

WIDTH, HEIGHT = 720, 260
LEFT, RIGHT, TOP, BOTTOM = 48, 12, 16, 40
PLOT_W, PLOT_H = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM


def ticks(low: float, high: float, count: int = 4) -> list[float]:
    """Marcas redondas del eje: 1, 2, 2,5 o 5 por una potencia de 10."""
    raw = max(high - low, 1.0) / count
    power = 10 ** math.floor(math.log10(raw))
    step = next(m * power for m in (1, 2, 2.5, 5, 10) if m * power >= raw)
    out = [(low // step) * step]
    while out[-1] < high:
        out.append(out[-1] + step)
    return [round(v, 2) for v in out]


class Scale:
    """El eje vertical de una gráfica de líneas, con sus marcas."""

    def __init__(self, values: list[float]) -> None:
        self.marks = ticks(min(0.0, min(values)), max(values))
        self.low, self.high = self.marks[0], self.marks[-1]

    def y(self, v: float) -> float:
        return TOP + PLOT_H * (self.high - v) / (self.high - self.low)

    def grid(self) -> str:
        return "".join(
            f'<line class="grid" x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{self.y(v):.1f}"'
            f' y2="{self.y(v):.1f}"/><text class="tick" x="{LEFT - 6}"'
            f' y="{self.y(v) + 4:.1f}" text-anchor="end">{num(v, 0)}</text>'
            for v in self.marks
        )


def x_at(n: int, count: int) -> float:
    return LEFT + PLOT_W * (n + 0.5) / count


def path(points: list[tuple[float, float] | None], css: str) -> str:
    """Una línea que se corta donde falta el dato: el hueco se ve."""
    d, pen = [], "M"
    for p in points:
        if p is None:
            pen = "M"
            continue
        d.append(f"{pen}{p[0]:.1f},{p[1]:.1f}")
        pen = "L"
    return f'<path class="{css}" d="{" ".join(d)}"/>' if d else ""


def x_label(x: float, text: str) -> str:
    return (
        f'<text class="tick" x="{x:.1f}" y="{HEIGHT - BOTTOM + 18}"'
        f' text-anchor="middle">{escape(text)}</text>'
    )


def figure(
    parts: list[str], label: str, data: list[Any], dots: list[str], legend: str = ""
) -> str:
    """Una gráfica de líneas con cruceta: cada punto de `data` es [x, [y de cada
    serie o null], texto del aviso]; `dots`, la clase del punto de cada serie."""
    return (
        f'<figure class="chart">{legend}<svg viewBox="0 0 {WIDTH} {HEIGHT}" role="img"'
        f' aria-label="{escape(label)}"'
        f" data-points='{escape(json.dumps(data, ensure_ascii=False))}'>"
        f'<text class="unit" x="{LEFT}" y="10">€/MWh</text>'
        + "".join(parts)
        + f'<line class="cross" x1="0" x2="0" y1="{TOP}" y2="{HEIGHT - BOTTOM}"/>'
        + "".join(f'<circle class="dot {c}" r="4" cx="0" cy="0"/>' for c in dots)
        + f'<rect class="hit" x="{LEFT}" y="0" width="{PLOT_W}" height="{HEIGHT}"/>'
        '</svg><div class="tip" role="status"></div></figure>'
    )


def legend(items: list[tuple[str, str]]) -> str:
    """La leyenda, encima de la gráfica: (clase de la línea, nombre)."""
    keys = "".join(
        f'<span><svg width="22" height="8" aria-hidden="true"><line class="{css}"'
        f' x1="1" x2="21" y1="4" y2="4"/></svg>{escape(name)}</span>'
        for css, name in items
    )
    return f'<div class="legend">{keys}</div>'


def chart(doc: dict[str, Any]) -> str:
    """La línea de la previsión, D+2 a D+7, con una cruceta al pasar por encima.

    Una sola serie: sin leyenda. Los días sin previsión dejan el hueco a la vista.
    """
    points: list[tuple[int, dict[str, Any] | None, str]] = []  # (día, hora, nombre)
    for i, entry in enumerate(doc["dias"]):
        for hour in entry["horas"] or [None] * 24:
            points.append((i, hour, entry["dia"]))
    prices = [h["precio"] for _, h, _ in points if h]
    if not prices:
        return ""
    scale = Scale(prices)
    count = len(points)
    parts = [scale.grid()]
    start = 0
    for i, entry in enumerate(doc["dias"]):
        size = sum(1 for d, _, _ in points if d == i)
        x0 = LEFT + PLOT_W * start / count
        if i:
            parts.append(
                f'<line class="grid" x1="{x0:.1f}" x2="{x0:.1f}" y1="{TOP}"'
                f' y2="{HEIGHT - BOTTOM}"/>'
            )
        mid = x0 + PLOT_W * size / count / 2
        parts.append(x_label(mid, day_name(entry["dia"])))
        if entry["horas"] is None:
            parts.append(
                f'<text class="gap" x="{mid:.1f}" y="{TOP + PLOT_H / 2:.1f}"'
                ' text-anchor="middle">sin previsión</text>'
            )
        start += size
    parts.append(
        path(
            [
                (x_at(n, count), scale.y(h["precio"])) if h else None
                for n, (_, h, _) in enumerate(points)
            ],
            "line",
        )
    )
    data = [
        [
            round(x_at(n, count), 1),
            [round(scale.y(h["precio"]), 1)],
            f"{day_name(dia)}, {h['hora']} · {num(h['precio'])} €/MWh",
        ]
        if h
        else None
        for n, (_, h, dia) in enumerate(points)
    ]
    return figure(
        parts,
        "Precio previsto hora a hora, de D+2 a D+7, en euros por MWh."
        " Los valores están en la tabla de debajo.",
        data,
        ["s1"],
    )


def weekly_chart(errors: dict[str, Any]) -> str:
    """El MAE de cada semana: la publicada contra la ingenua semanal, con una marca
    donde empieza cada versión."""
    weeks = errors.get("semanas") or []
    values = [w[k] for w in weeks for k in ("mae", "mae_ingenua") if w[k] is not None]
    if not values:
        return ""
    scale = Scale(values)
    count = len(weeks)
    parts = [scale.grid()]
    step = max(1, math.ceil(count / 8))
    for i, w in enumerate(weeks):
        if i % step == 0:
            d = date.fromisoformat(w["desde"])
            parts.append(x_label(x_at(i, count), f"{d.day} {MONTHS[d.month - 1]}"))
    # Cada versión, en la semana de su primer día previsto (dos días después de
    # emitirla). La primera no: es el principio de la gráfica.
    marks: dict[int, list[str]] = {}
    for v in (errors.get("versiones") or [])[1:]:
        first = date.fromisoformat(v["desde"]) + timedelta(days=2)
        for i, w in enumerate(weeks):
            monday = date.fromisoformat(w["desde"])
            if monday <= first <= monday + timedelta(days=6):
                marks.setdefault(i, []).append(f"v{v['version']}")
    for i, names in marks.items():
        x = x_at(i, count) - PLOT_W / count / 2
        parts.append(
            f'<line class="version" x1="{x:.1f}" x2="{x:.1f}" y1="{TOP}"'
            f' y2="{HEIGHT - BOTTOM}"/><text class="tick" x="{x + 4:.1f}"'
            f' y="{TOP + 10}">{escape(" · ".join(names))}</text>'
        )

    def points(key: str) -> list[tuple[float, float] | None]:
        return [
            (x_at(i, count), scale.y(w[key])) if w[key] is not None else None
            for i, w in enumerate(weeks)
        ]

    parts.append(path(points("mae_ingenua"), "ref"))
    parts.append(path(points("mae"), "line"))
    if count <= 26:  # con pocas semanas, cada una con su punto
        parts += [
            f'<circle class="mark" r="4" cx="{p[0]:.1f}" cy="{p[1]:.1f}"/>'
            for p in points("mae")
            if p
        ]
    data = []
    for i, w in enumerate(weeks):
        d = date.fromisoformat(w["desde"])
        text = f"Semana del {d.day} {MONTHS[d.month - 1]} {d.year}"
        if w["mae"] is None:
            text += "\nsin errores"
        else:
            text += (
                f"\npublicada {num(w['mae'])} · ingenua {num(w['mae_ingenua'])}"
                f"\nrMAE {num(w['rmae'], 3)} · {w['previsiones']} previsiones"
            )
        data.append(
            [
                round(x_at(i, count), 1),
                [
                    round(scale.y(w[k]), 1) if w[k] is not None else None
                    for k in ("mae_ingenua", "mae")  # la publicada, encima
                ],
                text,
            ]
        )
    return figure(
        parts,
        "MAE de cada semana, en euros por MWh: la previsión publicada y la ingenua"
        " semanal. Los valores están en la tabla de debajo.",
        data,
        ["s0", "s1"],
        legend([("line", "publicada"), ("ref", "ingenua semanal (referencia)")]),
    )


def day_chart(day: dict[str, Any], item: dict[str, Any]) -> str:
    """Un día, hora a hora: el precio real, el previsto y, entre los dos, el error.
    La ingenua semanal, si previó otra cosa."""
    real = day["real"]
    predicted = item["precios"]
    naive = item.get("ingenua")
    values = [h["precio"] for h in real] + [v for v in predicted if v is not None]
    values += [v for v in naive or [] if v is not None]
    scale = Scale(values)
    count = len(real)
    parts = [scale.grid()]
    for n, h in enumerate(real):
        if n % 3 == 0:
            parts.append(x_label(x_at(n, count), h["hora"][:5]))
    # La zona entre lo real y lo previsto, por tramos sin huecos
    run: list[int] = []
    for n in [*range(count), None]:
        if n is not None and predicted[n] is not None:
            run.append(n)
            continue
        if len(run) > 1:
            top = [f"{x_at(i, count):.1f},{scale.y(predicted[i]):.1f}" for i in run]
            bottom = [
                f"{x_at(i, count):.1f},{scale.y(real[i]['precio']):.1f}"
                for i in reversed(run)
            ]
            parts.append(f'<polygon class="area" points="{" ".join(top + bottom)}"/>')
        run = []
    if naive:
        parts.append(
            path(
                [
                    (x_at(n, count), scale.y(v)) if v is not None else None
                    for n, v in enumerate(naive)
                ],
                "ref",
            )
        )
    parts.append(
        path(
            [(x_at(n, count), scale.y(h["precio"])) for n, h in enumerate(real)],
            "real",
        )
    )
    parts.append(
        path(
            [
                (x_at(n, count), scale.y(v)) if v is not None else None
                for n, v in enumerate(predicted)
            ],
            "line",
        )
    )
    data = []
    for n, h in enumerate(real):
        p = predicted[n]
        text = f"{h['hora']} · real {num(h['precio'])}"
        if p is not None:
            text += f"\nprevisto {num(p)} ({signed(p - h['precio'])})"
        if naive and naive[n] is not None:
            text += f"\ningenua {num(naive[n])} ({signed(naive[n] - h['precio'])})"
        ys = [
            round(scale.y(p), 1) if p is not None else None,
            round(scale.y(h["precio"]), 1),
        ]
        data.append([round(x_at(n, count), 1), ys, text])
    keys = [("line", f"previsto (D+{item['horizonte']})"), ("real", "real")]
    if naive:
        keys.append(("ref", "ingenua semanal"))
    return figure(
        parts,
        f"Precio real y previsto del {day_name(day['dia'], year=True)}, hora a hora,"
        " en euros por MWh. Los valores están en la tabla de debajo.",
        data,
        ["s1", "s2"],
        legend(keys),
    )


# --- El mapa de calor ---------------------------------------------------------------

STEPS = (5, 15, 30, 60)  # los tramos del error, en €/MWh
CELL_H = 9
HEAT_TOP, HEAT_BOTTOM = 8, 28


def tone(error: float) -> str:
    """La clase del color: h0 cerca de cero; hp1-hp4 si previó de más, hn1-hn4 si
    previó de menos."""
    level = sum(abs(error) >= s for s in STEPS)
    if level == 0:
        return "h0"
    return f"h{'p' if error > 0 else 'n'}{level}"


def hour_errors(day: dict[str, Any], h: int) -> dict[int, float] | None:
    """El error con signo (previsto − real) de cada hora del día, a D+h. Las dos
    02:00 del día de 25 horas, en una casilla: su media."""
    item = next((p for p in day.get("previsiones") or [] if p["horizonte"] == h), None)
    if day.get("real") is None or item is None:
        return None
    rows: dict[int, list[float]] = {}
    for real, p in zip(day["real"], item["precios"], strict=True):
        if p is not None:
            rows.setdefault(int(real["hora"][:2]), []).append(p - real["precio"])
    return {row: sum(v) / len(v) for row, v in rows.items()}


def heatmap(month: dict[str, Any], h: int, selected: str | None) -> str:
    """El mes en casillas: una columna por día y una fila por hora, del color del
    error. A la derecha, la media de cada hora en el mes. Cada columna lleva a su
    día."""
    year, number = (int(v) for v in month["mes"].split("-"))
    length = calendar.monthrange(year, number)[1]
    by_day = {d["dia"]: d for d in month["dias"]}
    width = (WIDTH - LEFT - RIGHT - 10) / (length + 1)
    height = HEAT_TOP + 24 * CELL_H + HEAT_BOTTOM
    parts = []
    for row in range(0, 24, 3):
        y = HEAT_TOP + row * CELL_H + CELL_H - 1
        parts.append(
            f'<text class="tick" x="{LEFT - 6}" y="{y:.1f}" text-anchor="end">'
            f"{row:02d}:00</text>"
        )
    sums: dict[int, list[float]] = {}
    for n in range(1, length + 1):
        iso = date(year, number, n).isoformat()
        x = LEFT + (n - 1) * width
        parts.append(
            f'<text class="tick small" x="{x + width / 2:.1f}"'
            f' y="{HEAT_TOP + 24 * CELL_H + 14}" text-anchor="middle">{n}</text>'
        )
        errors = hour_errors(by_day.get(iso, {}), h)
        if errors is None:
            continue
        day = by_day[iso]
        cells = []
        for row, error in sorted(errors.items()):
            sums.setdefault(row, []).append(error)
            real = [r for r in day["real"] if int(r["hora"][:2]) == row]
            cells.append(
                f'<rect class="{tone(error)}" x="{x:.1f}"'
                f' y="{HEAT_TOP + row * CELL_H}" width="{width - 1:.1f}"'
                f' height="{CELL_H - 1}" data-tip="{escape(day_name(iso))},'
                f" {row:02d}:00 (D+{h})&#10;real {num(real[0]['precio'])}"
                f' · error {signed(error)} €/MWh"/>'
            )
        mae = next(p["mae"] for p in day["previsiones"] if p["horizonte"] == h)
        if iso == selected:  # el día que se ve arriba, recuadrado
            parts.append(
                f'<rect class="selbox" x="{x - 1.5:.1f}" y="{HEAT_TOP - 1.5}"'
                f' width="{width + 2:.1f}" height="{24 * CELL_H + 2}" rx="2"/>'
            )
        parts.append(
            f'<a class="col" href="{href(iso, month["mes"], h, "dia")}"'
            f' aria-label="{escape(day_name(iso))}, D+{h}: MAE {num(mae)} €/MWh">'
            + "".join(cells)
            + "</a>"
        )
    x = LEFT + length * width + 10
    parts.append(
        f'<text class="tick small" x="{x + width / 2:.1f}"'
        f' y="{HEAT_TOP + 24 * CELL_H + 14}" text-anchor="middle">media</text>'
    )
    for row, values in sorted(sums.items()):
        mean = sum(values) / len(values)
        parts.append(
            f'<rect class="{tone(mean)}" x="{x:.1f}" y="{HEAT_TOP + row * CELL_H}"'
            f' width="{width - 1:.1f}" height="{CELL_H - 1}"'
            f' data-tip="Media de {escape(month_name(month["mes"]))}, {row:02d}:00'
            f' (D+{h})&#10;{signed(mean)} €/MWh, {len(values)} días"/>'
        )
    if not sums:
        return f'<p class="empty">Ningún día de este mes tiene previsión a D+{h}.</p>'
    steps = [
        ("hn4", f"−{STEPS[3]} o menos"),
        ("hn3", f"−{STEPS[2]} a −{STEPS[3]}"),
        ("hn2", f"−{STEPS[1]} a −{STEPS[2]}"),
        ("hn1", f"−{STEPS[0]} a −{STEPS[1]}"),
        ("h0", f"±{STEPS[0]}"),
        ("hp1", f"+{STEPS[0]} a +{STEPS[1]}"),
        ("hp2", f"+{STEPS[1]} a +{STEPS[2]}"),
        ("hp3", f"+{STEPS[2]} a +{STEPS[3]}"),
        ("hp4", f"+{STEPS[3]} o más"),
    ]
    key = "".join(
        f'<span><svg width="14" height="14" aria-hidden="true"><rect class="{c}"'
        f' width="14" height="14" rx="2"/></svg>{escape(t)}</span>'
        for c, t in steps
    )
    return (
        f'<figure class="heat"><svg viewBox="0 0 {WIDTH} {height}" role="img"'
        f' aria-label="Error de cada hora de {escape(month_name(month["mes"]))} a'
        f" D+{h}, en euros por MWh. Los errores de cada día están en la tabla de"
        ' debajo.">' + "".join(parts) + "</svg>"
        '<div class="tip" role="status"></div>'
        '<figcaption><div class="key">' + key + "</div>"
        "Error = previsto − real, en €/MWh. En azul, previó más barato de lo que"
        " fue; en rojo, más caro. Cada columna es un día: púlsala para verlo hora a"
        " hora.</figcaption></figure>"
    )


# --- Las secciones ------------------------------------------------------------------


def forecast_table(doc: dict[str, Any]) -> str:
    days = doc["dias"]
    head = "".join(
        f'<th scope="col">{escape(day_name(d["dia"]))}<br>'
        f'<span class="sub">D+{d["horizonte"]}</span></th>'
        for d in days
    )
    labels: list[str] = []
    for d in days:
        for h in d["horas"] or []:
            if h["hora"] not in labels:
                labels.append(h["hora"])
    labels.sort()
    rows = []
    for hour in labels:
        cells = []
        for d in days:
            match = [h for h in d["horas"] or [] if h["hora"] == hour]
            if not match:
                cells.append('<td class="none">—</td>')
            elif hour in d.get("baratas", []):
                cells.append(f'<td class="cheap">{num(match[0]["precio"])} •</td>')
            else:
                cells.append(f"<td>{num(match[0]['precio'])}</td>")
        rows.append(f'<tr><th scope="row">{escape(hour)}</th>{"".join(cells)}</tr>')
    means = "".join(f"<td>{num(d.get('media'))}</td>" for d in days)
    return (
        '<div class="scroll"><table class="grid-table"><caption>Precio previsto,'
        " en €/MWh, por hora de Madrid. Con • y en negrita, las seis horas más"
        " baratas de cada día.</caption>"
        f'<thead><tr><th scope="col">Hora</th>{head}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody>"
        f'<tfoot><tr><th scope="row">Media</th>{means}</tr></tfoot></table></div>'
    )


def rules_note(doc: dict[str, Any]) -> str:
    """Los días que la ingenua con calendario no prevé con la semanal, y por qué."""
    special = [d for d in doc["dias"] if d.get("regla", "semanal") != "semanal"]
    if not special:
        return ""
    items = "".join(
        f"<li>{escape(day_name(d['dia']))}: {escape(d['regla'])}"
        f" (copia el {escape(day_name(d['copia']))}).</li>"
        for d in special
    )
    return (
        '<div class="note"><p><strong>Días con festivos.</strong> No se prevén con'
        f" la semanal:</p><ul>{items}</ul></div>"
    )


def gaps_note(doc: dict[str, Any]) -> str:
    gaps = [d for d in doc["dias"] if d["horas"] is None]
    if not gaps:
        return ""
    items = "".join(
        f"<li>{escape(day_name(d['dia']))}: {escape(d['motivo'])}.</li>" for d in gaps
    )
    return (
        '<div class="note"><p><strong>Días sin previsión.</strong> Un día que copia'
        " otro incompleto no se rellena (regla 5):</p>"
        f"<ul>{items}</ul></div>"
    )


def error_cell(item: dict[str, Any] | None, link: str = "") -> str:
    """El MAE de la publicada y, si la ingenua semanal se equivocó otra cosa (un día
    con festivos), el suyo debajo. Con enlace a ese día, si se da."""
    if item is None:
        return "<td>—</td>"
    value = num(item["mae"])
    if link:
        value = f'<a href="{link}">{value}</a>'
    naive = item.get("mae_ingenua")
    if naive is None or naive == item["mae"]:
        return f"<td>{value}</td>"
    return f'<td>{value}<br><span class="sub">ingenua {num(naive)}</span></td>'


@dataclass
class View:
    """Lo que se ve del histórico: un día, un horizonte y un mes, con el detalle hora
    a hora del mes del día y del mes del mapa."""

    dia: str | None
    mes: str | None
    h: int = 2
    day_month: dict[str, Any] | None = None
    month: dict[str, Any] | None = None


def choose(
    errors: dict[str, Any] | None, mes: str | None, dia: str | None, h: int
) -> tuple[str | None, str | None, int]:
    """El día, el mes y el horizonte que se ven. Lo que no existe se cambia por lo
    último: el último día con error y su mes, a D+2."""
    if h not in HORIZONS:
        h = 2
    if not errors:
        return None, None, h
    days = [d["dia"] for d in errors["dias"]]
    scored = [d["dia"] for d in errors["dias"] if d.get("previsiones")]
    if dia not in days:
        dia = scored[-1] if scored else (days[-1] if days else None)
    months = errors.get("meses") or sorted({d[:7] for d in days})
    if mes not in months:
        mes = dia[:7] if dia else (months[-1] if months else None)
    return dia, mes, h


def horizon_links(available: list[int], h: int, dia: str | None, mes: str | None,
                  to: str) -> str:  # fmt: skip
    links = []
    for k in HORIZONS:
        if k == h:
            links.append(f'<span class="pill on" aria-current="true">D+{k}</span>')
        elif k in available:
            links.append(f'<a class="pill" href="{href(dia, mes, k, to)}">D+{k}</a>')
        else:
            links.append(f'<span class="pill off">D+{k}</span>')
    return f'<p class="pills">Previsión emitida con {"".join(links)} de antelación</p>'


def weeks_section(errors: dict[str, Any]) -> str:
    weeks = errors.get("semanas") or []
    if not weeks:
        return ""
    rows = "".join(
        f'<tr><th scope="row">{escape(day_name(w["desde"], year=True))}</th>'
        f"<td>{w['previsiones']}</td><td>{num(w['mae'])}</td>"
        f"<td>{num(w['mae_ingenua'])}</td><td>{num(w['rmae'], 3)}</td></tr>"
        for w in reversed(weeks)
    )
    note = ""
    if len(weeks) == 1:
        note = (
            '<p class="meta">De momento hay una sola semana: la evolución se verá en'
            " cuanto haya más.</p>"
        )
    return (
        '<h3 id="semanas">Semana a semana</h3>'
        '<p class="meta">El MAE medio de las previsiones publicadas para los días de'
        " cada semana y, en gris, el de la ingenua semanal sobre las mismas"
        " previsiones. Las líneas verticales marcan desde cuándo se publica cada"
        " versión.</p>"
        + weekly_chart(errors)
        + note
        + "<details><summary>Ver la tabla, semana a semana</summary>"
        '<div class="scroll">'
        '<table class="grid-table"><caption>MAE de cada semana, en €/MWh, de la'
        " publicada y de la ingenua semanal, y su cociente (rMAE). Las últimas,"
        " primero.</caption><thead><tr>"
        '<th scope="col">Semana del</th><th scope="col">Previsiones</th>'
        '<th scope="col">MAE</th><th scope="col">Ingenua</th>'
        f'<th scope="col">rMAE</th></tr></thead><tbody>{rows}</tbody></table></div>'
        "</details>"
    )


def day_section(errors: dict[str, Any], view: View) -> str:
    days = [d["dia"] for d in errors["dias"]]
    if view.dia is None:
        return ""
    i = days.index(view.dia)
    nav = []
    if i > 0:
        nav.append(
            f'<a href="{href(days[i - 1], view.mes, view.h, "dia")}">'
            f"← {escape(day_name(days[i - 1]))}</a>"
        )
    nav.append(
        f'<form method="get" action="/#dia"><label>Día <input type="date"'
        f' name="dia" value="{view.dia}" min="{days[0]}" max="{days[-1]}"></label>'
        '<label>Antelación <select name="h">'
        + "".join(
            f'<option value="{k}"{" selected" if k == view.h else ""}>D+{k}</option>'
            for k in HORIZONS
        )
        + '</select></label><button type="submit">Ver</button></form>'
    )
    if i < len(days) - 1:
        nav.append(
            f'<a href="{href(days[i + 1], view.mes, view.h, "dia")}">'
            f"{escape(day_name(days[i + 1]))} →</a>"
        )
    out = (
        '<h3 id="dia">Un día, hora a hora: '
        f"{escape(day_name(view.dia, year=True))}</h3>"
        f'<div class="nav">{"".join(nav)}</div>'
    )
    detail = next(
        (d for d in (view.day_month or {}).get("dias", []) if d["dia"] == view.dia),
        None,
    )
    if detail is None:
        return out + (
            '<p class="empty">El detalle hora a hora de este día todavía no está'
            " publicado: sale con la próxima publicación.</p>"
        )
    if detail.get("real") is None:
        return out + (
            '<p class="empty">Sin precio real completo:'
            f" {escape(detail['motivo'])}.</p>"
        )
    available = [p["horizonte"] for p in detail["previsiones"]]
    out += horizon_links(available, view.h, view.dia, view.mes, "dia")
    item = next((p for p in detail["previsiones"] if p["horizonte"] == view.h), None)
    if item is None:
        return out + (
            f'<p class="empty">Para este día no hay previsión publicada a D+{view.h}:'
            " un hueco del sistema, o un día anterior a la primera previsión.</p>"
        )
    pairs = [
        (p - r["precio"], r["hora"])
        for p, r in zip(item["precios"], detail["real"], strict=True)
        if p is not None
    ]
    bias = sum(e for e, _ in pairs) / len(pairs)
    worst = max(pairs, key=lambda e: abs(e[0]))
    stats = (
        f'<p class="meta">Emitida el {escape(day_name(item["emitida"]))} con la'
        f" v{escape(item['version'])} ({escape(item['metodo'])}). MAE"
        f" <strong>{num(item['mae'])} €/MWh</strong>"
        + (
            f" (la ingenua semanal, {num(item['mae_ingenua'])})"
            if item["mae_ingenua"] not in (None, item["mae"])
            else ""
        )
        + f"; de media, {signed(bias)} €/MWh"
        + (" (previó más caro)" if bias > 0 else " (previó más barato)" if bias else "")
        + f"; la peor hora, las {escape(worst[1])}, con {signed(worst[0])}.</p>"
    )
    rows = []
    for n, r in enumerate(detail["real"]):
        p = item["precios"][n]
        cells = f"<td>{num(r['precio'])}</td><td>{num(p)}</td>"
        cells += f"<td>{signed(p - r['precio']) if p is not None else '—'}</td>"
        if item.get("ingenua"):
            cells += f"<td>{num(item['ingenua'][n])}</td>"
        rows.append(f'<tr><th scope="row">{escape(r["hora"])}</th>{cells}</tr>')
    naive_head = '<th scope="col">Ingenua</th>' if item.get("ingenua") else ""
    return (
        out
        + stats
        + day_chart(detail, item)
        + '<details><summary>Ver la tabla, hora a hora</summary><div class="scroll">'
        '<table class="grid-table"><caption>Precio real y previsto, en €/MWh, por'
        " hora de Madrid, y el error (previsto − real).</caption><thead><tr>"
        '<th scope="col">Hora</th><th scope="col">Real</th>'
        f'<th scope="col">Previsto</th><th scope="col">Error</th>{naive_head}'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div></details>"
    )


def month_section(errors: dict[str, Any], view: View) -> str:
    if view.mes is None:
        return ""
    months = errors.get("meses") or sorted({d["dia"][:7] for d in errors["dias"]})
    i = months.index(view.mes) if view.mes in months else len(months) - 1
    nav = []
    if i > 0:
        nav.append(
            f'<a href="{href(view.dia, months[i - 1], view.h, "mes")}">'
            f"← {escape(month_name(months[i - 1]))}</a>"
        )
    if i < len(months) - 1:
        nav.append(
            f'<a href="{href(view.dia, months[i + 1], view.h, "mes")}">'
            f"{escape(month_name(months[i + 1]))} →</a>"
        )
    out = (
        f'<h3 id="mes">El mes, hora a hora: {escape(month_name(view.mes))}</h3>'
        + (f'<div class="nav">{"".join(nav)}</div>' if nav else "")
        + horizon_links(list(HORIZONS), view.h, view.dia, view.mes, "mes")
    )
    if view.month is not None:
        out += heatmap(view.month, view.h, view.dia)
    rows = []
    for d in errors["dias"]:
        if d["dia"][:7] != view.mes:
            continue
        if d.get("media_real") is None:
            cells = f'<td colspan="7" class="none">{escape(d["motivo"])}</td>'
        elif not d.get("previsiones"):
            cells = (
                f"<td>{num(d['media_real'])}</td>"
                '<td colspan="6" class="none">sin previsión: hueco del sistema</td>'
            )
        else:
            by_k = {p["horizonte"]: p for p in d["previsiones"]}
            cells = f"<td>{num(d['media_real'])}</td>" + "".join(
                error_cell(by_k.get(k), href(d["dia"], view.mes, k, "dia"))
                for k in HORIZONS
            )
        rows.append(
            f'<tr><th scope="row"><a href="{href(d["dia"], view.mes, view.h, "dia")}">'
            f"{escape(day_name(d['dia']))}</a></th>{cells}</tr>"
        )
    head = "".join(f'<th scope="col">D+{k}</th>' for k in HORIZONS)
    return out + (
        '<div class="scroll"><table class="grid-table"><caption>Error absoluto'
        " medio (MAE) de cada día del mes, en €/MWh, según con cuántos días de"
        " antelación se emitió la previsión. Debajo, el de la ingenua semanal cuando"
        " no es el mismo. Cada cifra lleva a ese día, hora a hora.</caption>"
        '<thead><tr><th scope="col">Día</th><th scope="col">Precio medio real</th>'
        f"{head}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )


def worst_section(errors: dict[str, Any], view: View) -> str:
    worst = errors.get("peores") or []
    if not worst:
        return ""
    rows = "".join(
        f'<tr><td>{n}</td><th scope="row"><a href="'
        f'{href(w["dia"], w["dia"][:7], w["horizonte"], "dia")}">'
        f"{escape(day_name(w['dia'], year=True))}</a></th>"
        f"<td>D+{w['horizonte']}</td><td>{escape(day_name(w['emitida']))}</td>"
        f"<td>v{escape(w['version'])}</td><td>{num(w['mae'])}</td>"
        f"<td>{num(w['mae_ingenua'])}</td></tr>"
        for n, w in enumerate(worst, 1)
    )
    return (
        '<h3 id="peores">Los peores días</h3>'
        '<div class="scroll"><table class="grid-table"><caption>Los días con más'
        " error de todo el histórico, de cualquier versión, con la peor previsión"
        " publicada de cada uno. Se quedan aquí aunque las versiones nuevas acierten"
        " más.</caption><thead><tr>"
        '<th scope="col">#</th><th scope="col">Día</th><th scope="col">Antelación</th>'
        '<th scope="col">Emitida</th><th scope="col">Versión</th>'
        '<th scope="col">MAE</th><th scope="col">Ingenua</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></div>"
    )


def errors_section(errors: dict[str, Any] | None, view: View | None = None) -> str:
    if not errors or not errors["dias"]:
        return (
            '<p class="empty">Todavía no hay ningún día previsto con su precio real.'
            " El primer error sale en cuanto OMIE publica el precio del primer día"
            " previsto, la tarde anterior a ese día.</p>"
        )
    if view is None:
        view = View(*choose(errors, None, None, 2))
    summary = errors["resumen"]
    tiles = (
        '<div class="tiles">'
        f'<div class="tile"><span class="big">{num(summary["mae"])}</span>'
        "<span>MAE medio, €/MWh</span></div>"
        f'<div class="tile"><span class="big">{num(summary["rmae"], 3)}</span>'
        "<span>rMAE frente a la ingenua semanal</span></div>"
        f'<div class="tile"><span class="big">{summary["dias_con_error"]}</span>'
        f"<span>días con error ({summary['previsiones_evaluadas']} previsiones)"
        "</span></div></div>"
    )
    return (
        tiles
        + weeks_section(errors)
        + day_section(errors, view)
        + month_section(errors, view)
        + worst_section(errors, view)
    )


STYLE = """
:root { color-scheme: light; --surface: #ffffff; --surface-2: #f5f5f4;
  --text: #191919; --text-2: #666666; --grid: #e4e4e2; --series: #257de0;
  --accent-bg: #eaf2fc; --area: rgb(37 125 224 / .12);
  --hn4: #0f4a96; --hn3: #2370cd; --hn2: #6aabf1; --hn1: #b6d5f8; --h0: #efefef;
  --hp1: #f8c9c9; --hp2: #f08a8a; --hp3: #e04546; --hp4: #a51d20; }
@media (prefers-color-scheme: dark) { :root { color-scheme: dark;
  --surface: #191919; --surface-2: #232323; --text: #efefef; --text-2: #9c9c9c;
  --grid: #333333; --series: #338ced; --accent-bg: #1c2a3a;
  --area: rgb(51 140 237 / .18);
  --hn4: #84b9f3; --hn3: #338ced; --hn2: #1b64be; --hn1: #183a63; --h0: #383838;
  --hp1: #5c2526; --hp2: #a8312f; --hp3: #eb6263; --hp4: #f5a9a9; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--surface); color: var(--text);
  font: 16px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 52rem; margin: 0 auto; padding: 2rem 1.25rem 3rem; }
h1 { font-size: 1.6rem; line-height: 1.25; margin: 0 0 .5rem; }
h2 { font-size: 1.2rem; margin: 2.5rem 0 .5rem; }
h3 { font-size: 1.05rem; margin: 2rem 0 .25rem; }
p { margin: .5rem 0; }
a { color: var(--series); }
.lead { color: var(--text-2); }
.badge { display: inline-block; font-size: .8rem; padding: .1rem .5rem;
  border: 1px solid var(--grid); border-radius: 999px; color: var(--text-2); }
.meta { color: var(--text-2); font-size: .9rem; }
.chart, .heat { position: relative; margin: 1rem 0; }
.chart > svg, .heat > svg { width: 100%; height: auto; display: block; }
.grid { stroke: var(--grid); stroke-width: 1; }
.tick, .unit { fill: var(--text-2); font-size: 12px; }
.tick.small { font-size: 10px; }
.gap { fill: var(--text-2); font-size: 13px; font-style: italic; }
.line, .real, .ref { fill: none; stroke-width: 2; stroke-linejoin: round;
  stroke-linecap: round; }
.line { stroke: var(--series); }
.real { stroke: var(--text); }
.ref { stroke: var(--text-2); stroke-width: 1.5; stroke-dasharray: 6 4; }
.area { fill: var(--area); stroke: none; }
.version { stroke: var(--text-2); stroke-width: 1; stroke-dasharray: 2 3; }
.mark { fill: var(--series); stroke: var(--surface); stroke-width: 2; }
.cross { stroke: var(--text-2); stroke-width: 1; visibility: hidden; }
.dot { stroke: var(--surface); stroke-width: 2; visibility: hidden; }
.dot.s1 { fill: var(--series); }
.dot.s2 { fill: var(--text); }
.dot.s0 { fill: var(--text-2); }
.hit { fill: transparent; cursor: crosshair; }
.tip { position: absolute; pointer-events: none; visibility: hidden;
  background: var(--surface); color: var(--text); border: 1px solid var(--grid);
  border-radius: 6px; padding: .3rem .5rem; font-size: .85rem; white-space: pre;
  box-shadow: 0 2px 8px rgb(0 0 0 / .12); }
.legend, .key { display: flex; flex-wrap: wrap; gap: .25rem 1rem;
  color: var(--text-2); font-size: .85rem; margin: .25rem 0; }
.legend span, .key span { display: inline-flex; align-items: center; gap: .35rem; }
.key { gap: .25rem .75rem; }
.heat figcaption { color: var(--text-2); font-size: .85rem; }
.heat rect { cursor: pointer; }
.heat rect.on, .heat a:focus rect { stroke: var(--text); stroke-width: 1.5; }
.heat .selbox { fill: none; stroke: var(--text); stroke-width: 1.5;
  pointer-events: none; }
.hn4 { fill: var(--hn4); } .hn3 { fill: var(--hn3); } .hn2 { fill: var(--hn2); }
.hn1 { fill: var(--hn1); } .h0 { fill: var(--h0); } .hp1 { fill: var(--hp1); }
.hp2 { fill: var(--hp2); } .hp3 { fill: var(--hp3); } .hp4 { fill: var(--hp4); }
.nav { display: flex; flex-wrap: wrap; gap: .5rem 1rem; align-items: center;
  margin: .5rem 0; font-size: .9rem; }
.nav form { display: flex; flex-wrap: wrap; gap: .5rem; align-items: center; }
.nav input, .nav select, .nav button { font: inherit; color: var(--text);
  background: var(--surface); border: 1px solid var(--grid); border-radius: 6px;
  padding: .15rem .4rem; }
.nav button { cursor: pointer; }
.pills { font-size: .9rem; color: var(--text-2); }
.pill { display: inline-block; padding: 0 .45rem; margin: 0 .1rem;
  border: 1px solid var(--grid); border-radius: 999px; text-decoration: none; }
.pill.on { background: var(--series); border-color: var(--series); color: #fff; }
.pill.off { opacity: .45; }
.scroll { overflow-x: auto; }
.grid-table { border-collapse: collapse; font-size: .85rem;
  font-variant-numeric: tabular-nums; width: 100%; margin: .5rem 0; }
.grid-table caption { text-align: left; color: var(--text-2); padding: .25rem 0; }
.grid-table th, .grid-table td { padding: .2rem .5rem; text-align: right;
  border-bottom: 1px solid var(--grid); }
.grid-table th[scope=row] { text-align: left; font-weight: 500; white-space: nowrap; }
.grid-table thead th { vertical-align: bottom; }
.grid-table tfoot th, .grid-table tfoot td { font-weight: 600; border-bottom: 0; }
.sub { color: var(--text-2); font-weight: 400; }
.cheap { font-weight: 700; background: var(--accent-bg); }
.none { color: var(--text-2); text-align: center !important; }
.tiles { display: flex; gap: 1rem; flex-wrap: wrap; margin: 1rem 0; }
.tile { flex: 1 1 10rem; background: var(--surface-2); border-radius: 8px;
  padding: .75rem 1rem; display: flex; flex-direction: column; }
.tile span:last-child { color: var(--text-2); font-size: .85rem; }
.big { font-size: 1.6rem; font-weight: 600; font-variant-numeric: tabular-nums; }
.note, .empty { background: var(--surface-2); border-radius: 8px;
  padding: .75rem 1rem; }
details { margin: .5rem 0; }
summary { cursor: pointer; color: var(--series); }
footer { margin-top: 3rem; border-top: 1px solid var(--grid); padding-top: 1rem;
  color: var(--text-2); font-size: .85rem; }
"""

SCRIPT = """
function place(fig, tip, x, y) {
  var left = x + 12;
  if (left + tip.offsetWidth > fig.clientWidth) { left = x - 12 - tip.offsetWidth; }
  tip.style.left = Math.max(0, left) + 'px';
  tip.style.top = Math.max(0, y - tip.offsetHeight - 8) + 'px';
}
document.querySelectorAll('.chart').forEach(function (fig) {
  var svg = fig.querySelector('svg[data-points]');
  if (!svg) { return; }
  var pts = JSON.parse(svg.dataset.points);
  var cross = svg.querySelector('.cross'), dots = svg.querySelectorAll('.dot');
  var tip = fig.querySelector('.tip'), hit = svg.querySelector('.hit');
  function hide() {
    [cross, tip].concat(Array.from(dots)).forEach(function (e) {
      e.style.visibility = 'hidden'; });
  }
  hit.addEventListener('pointermove', function (ev) {
    var m = svg.getScreenCTM().inverse(), p = svg.createSVGPoint();
    p.x = ev.clientX; p.y = ev.clientY; p = p.matrixTransform(m);
    var best = null, dist = Infinity;
    pts.forEach(function (q) { if (q && Math.abs(q[0] - p.x) < dist) {
      dist = Math.abs(q[0] - p.x); best = q; } });
    if (!best) { hide(); return; }
    cross.setAttribute('x1', best[0]); cross.setAttribute('x2', best[0]);
    cross.style.visibility = 'visible';
    var top = Infinity;
    dots.forEach(function (d, i) {
      var y = best[1][i];
      if (y === null || y === undefined) { d.style.visibility = 'hidden'; return; }
      d.setAttribute('cx', best[0]); d.setAttribute('cy', y);
      d.style.visibility = 'visible'; top = Math.min(top, y);
    });
    if (top === Infinity) { top = p.y; }
    tip.textContent = best[2];
    tip.style.visibility = 'visible';
    var scale = svg.getBoundingClientRect().width / svg.viewBox.baseVal.width;
    var off = svg.getBoundingClientRect().top - fig.getBoundingClientRect().top;
    place(fig, tip, best[0] * scale, top * scale + off);
  });
  hit.addEventListener('pointerleave', hide);
});
document.querySelectorAll('.heat').forEach(function (fig) {
  var tip = fig.querySelector('.tip'), on = null;
  function show(el) {
    if (on) { on.classList.remove('on'); }
    on = el; el.classList.add('on');
    tip.textContent = el.dataset.tip; tip.style.visibility = 'visible';
    var r = el.getBoundingClientRect(), f = fig.getBoundingClientRect();
    place(fig, tip, r.right - f.left, r.top - f.top);
  }
  function hide() {
    if (on) { on.classList.remove('on'); on = null; }
    tip.style.visibility = 'hidden';
  }
  fig.addEventListener('pointerover', function (ev) {
    var el = ev.target.closest('[data-tip]');
    if (el) { show(el); } else { hide(); }
  });
  fig.addEventListener('pointerleave', hide);
});
"""


def render_page(
    forecast: dict[str, Any] | None,
    errors: dict[str, Any] | None,
    version: str = __version__,
    view: View | None = None,
) -> str:
    if forecast is None:
        body = (
            '<p class="empty">Todavía no hay ninguna previsión publicada. La primera'
            " sale la tarde en que arranca la publicación diaria.</p>"
        )
    else:
        body = (
            f'<p class="meta">Emitida el {escape(issued_at(forecast))} (hora de'
            f" Madrid), para los días {escape(day_name(forecast['dias'][0]['dia']))}"
            f" a {escape(day_name(forecast['dias'][-1]['dia']))}.</p>"
            + chart(forecast)
            + rules_note(forecast)
            + gaps_note(forecast)
            + "<details><summary>Ver la tabla, hora a hora</summary>"
            + forecast_table(forecast)
            + "</details>"
        )
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Previsión del precio de la luz en España, de D+2 a D+7</title>
<meta name="description" content="Previsión diaria del precio horario del mercado
eléctrico español para los días 2 a 7, con su error real publicado cada día.">
<style>{STYLE}</style>
</head>
<body>
<main>
<header>
<p><span class="badge">v{escape(version)}</span></p>
<h1>Previsión del precio de la luz en España, de D+2 a D+7</h1>
<p class="lead">Cada tarde, el precio horario previsto del mercado diario para los
próximos días 2 a 7, y cada día, cuánto se equivocó la previsión con el precio real.
Sin esconder los días malos.</p>
</header>

<section>
<h2>La previsión vigente</h2>
<p>Es la <strong>ingenua con calendario</strong>: cada hora vale lo que valió la
misma hora del mismo día de la semana anterior, salvo con los festivos nacionales.
Si el día previsto es festivo y el de hace una semana no, ese precio por 0,85; si el
de hace una semana fue festivo y el previsto no, el del mismo día de hace dos
semanas. La referencia sigue siendo la <strong>ingenua semanal</strong>, sin tratar
los festivos: es la del campo, y el listón que tienen que batir los modelos.</p>
{body}
</section>

<section>
<h2 id="errores">Lo previsto contra lo real</h2>
<p>Todo el histórico, desde la primera previsión publicada, con la versión que hizo
cada una. Lo que salió mal se queda a la vista aunque las versiones nuevas acierten
más.</p>
{errors_section(errors, view)}
<p class="meta">El rMAE divide el MAE de la previsión publicada entre el de la
ingenua semanal emitida el mismo día, sobre las mismas previsiones. Por debajo de 1,
la publicada se equivoca menos. Antes de la v0.2.0 la publicada era la ingenua
semanal (1 por construcción), y la de calendario solo cambia los días con festivos:
el rMAE se aleja de 1 poco a poco.</p>
</section>

<section>
<h2>Cómo se hace</h2>
<ul>
<li>Solo se usa información que existía antes del cierre de la subasta de cada día
previsto (las 12:00 del día anterior).</li>
<li>Las horas se emparejan por hora de Madrid, también los días del cambio de hora,
de 23 y 25 horas.</li>
<li>Un día incompleto no se publica: si falta el precio de alguna hora, el hueco se
marca en vez de rellenarlo.</li>
<li>Cada previsión se guarda una sola vez, el día que se emite, y no se toca más:
el historial del repositorio dice cuándo se publicó cada una.</li>
<li>Los festivos nacionales, los de las 15 comunidades peninsulares, salen del
BOE.</li>
<li>Los datos, en JSON: <a href="/api/prevision">la previsión vigente</a>,
<a href="/api/ingenua">la ingenua semanal del mismo día</a>,
<a href="/api/errores">el resumen de los errores</a> y el detalle hora a hora de
cada mes, en <code>/api/errores/AAAA-MM</code>.</li>
</ul>
</section>

<footer>
<p>Fuente del precio: <a href="https://www.omie.es">OMIE</a>, precio marginal del
mercado diario en el sistema español. Las previsiones y los errores son elaboración
propia.</p>
<p>Código: <a href="{REPO}">spain-electricity-price-forecast</a>, con licencia MIT ·
versión {escape(version)}</p>
</footer>
</main>
<script>{SCRIPT}</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def index(mes: str | None = None, dia: str | None = None, h: int = 2) -> str:
    base = folder()
    errors = read_errors(base)
    dia, mes, h = choose(errors, mes, dia, h)
    view = View(
        dia,
        mes,
        h,
        read_month(base, dia[:7]) if dia else None,
        read_month(base, mes) if mes else None,
    )
    return render_page(latest_forecast(base), errors, view=view)


@app.get("/api/prevision")
def api_forecast() -> dict[str, Any]:
    doc = latest_forecast(folder())
    if doc is None:
        raise HTTPException(404, "Todavía no hay ninguna previsión publicada")
    return doc


@app.get("/api/ingenua")
def api_naive() -> dict[str, Any]:
    doc = latest_naive(folder())
    if doc is None:
        raise HTTPException(404, "Todavía no hay ninguna previsión publicada")
    return doc


@app.get("/api/errores")
def api_errors() -> dict[str, Any]:
    doc = read_errors(folder())
    if doc is None:
        raise HTTPException(404, "Todavía no hay errores publicados")
    return doc


@app.get("/api/errores/{mes}")
def api_month(mes: str) -> dict[str, Any]:
    doc = read_month(folder(), mes)
    if doc is None:
        raise HTTPException(404, f"No hay errores publicados de {mes}")
    return doc


# no consulta la base: Render la llama a menudo y despertaría a Neon en cada llamada
@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def main() -> None:
    # Render fija el puerto en PORT; en local, 8000
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
