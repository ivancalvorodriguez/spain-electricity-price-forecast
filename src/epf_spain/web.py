"""La página: la última previsión publicada y el error de cada día, desde `publicado/`.

La previsión publicada es la ingenua con calendario (`calendario/`) desde la v0.2.0 y,
para los días de emisión anteriores, la ingenua semanal (`previsiones/`), que sigue
siendo la referencia.

No consulta la base ni ninguna API: sirve los ficheros que escribe `epf-publish` en
la CI, que van dentro de la imagen. La carpeta, la de `EPF_PUBLICADO` (por defecto,
`publicado` en la carpeta de trabajo: `/app/publicado` en la imagen).
"""

import json
import math
import os
from datetime import date, datetime
from html import escape
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from epf_spain import __version__
from epf_spain.madrid import MADRID

REPO = "https://github.com/ivancalvorodriguez/spain-electricity-price-forecast"
WEEKDAYS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
MONTHS = (
    "ene", "feb", "mar", "abr", "may", "jun",
    "jul", "ago", "sep", "oct", "nov", "dic",
)  # fmt: skip
ERROR_DAYS = 14  # los días de la tabla de errores

app = FastAPI(title="spain-electricity-price-forecast", version=__version__)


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


# --- Formato ----------------------------------------------------------------------


def num(value: float | None, decimals: int = 2) -> str:
    """En español: coma decimal y punto de miles; sin dato, una raya."""
    if value is None:
        return "—"
    text = f"{value:,.{decimals}f}"
    return text.replace(",", " ").replace(".", ",").replace(" ", ".")


def day_name(iso: str, year: bool = False) -> str:
    d = date.fromisoformat(iso)
    text = f"{WEEKDAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}"
    return f"{text} {d.year}" if year else text


def issued_at(doc: dict[str, Any]) -> str:
    moment = datetime.fromisoformat(doc["emitida_en"]).astimezone(MADRID)
    return f"{day_name(doc['emitida'], year=True)}, a las {moment:%H:%M}"


# --- La gráfica -------------------------------------------------------------------

WIDTH, HEIGHT = 720, 260
LEFT, RIGHT, TOP, BOTTOM = 48, 12, 16, 40


def ticks(low: float, high: float, count: int = 4) -> list[float]:
    """Marcas redondas del eje: 1, 2, 2,5 o 5 por una potencia de 10."""
    raw = max(high - low, 1.0) / count
    power = 10 ** math.floor(math.log10(raw))
    step = next(m * power for m in (1, 2, 2.5, 5, 10) if m * power >= raw)
    out = [(low // step) * step]
    while out[-1] < high:
        out.append(out[-1] + step)
    return [round(v, 2) for v in out]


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
    marks = ticks(min(0.0, min(prices)), max(prices))
    low, high = marks[0], marks[-1]
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM

    def x(n: int) -> float:
        return LEFT + plot_w * (n + 0.5) / len(points)

    def y(v: float) -> float:
        return TOP + plot_h * (high - v) / (high - low)

    parts = []
    for v in marks:
        parts.append(
            f'<line class="grid" x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{y(v):.1f}"'
            f' y2="{y(v):.1f}"/><text class="tick" x="{LEFT - 6}" y="{y(v) + 4:.1f}"'
            f' text-anchor="end">{num(v, 0)}</text>'
        )
    start = 0
    for i, entry in enumerate(doc["dias"]):
        size = sum(1 for d, _, _ in points if d == i)
        x0 = LEFT + plot_w * start / len(points)
        if i:
            parts.append(
                f'<line class="grid" x1="{x0:.1f}" x2="{x0:.1f}" y1="{TOP}"'
                f' y2="{HEIGHT - BOTTOM}"/>'
            )
        mid = x0 + plot_w * size / len(points) / 2
        parts.append(
            f'<text class="tick" x="{mid:.1f}" y="{HEIGHT - BOTTOM + 18}"'
            f' text-anchor="middle">{escape(day_name(entry["dia"]))}</text>'
        )
        if entry["horas"] is None:
            parts.append(
                f'<text class="gap" x="{mid:.1f}" y="{TOP + plot_h / 2:.1f}"'
                ' text-anchor="middle">sin previsión</text>'
            )
        start += size
    path, pen = [], "M"
    for n, (_, hour, _) in enumerate(points):
        if hour is None:
            pen = "M"
            continue
        path.append(f"{pen}{x(n):.1f},{y(hour['precio']):.1f}")
        pen = "L"
    parts.append(f'<path class="line" d="{" ".join(path)}"/>')
    data = [
        [
            round(x(n), 1),
            round(y(h["precio"]), 1),
            day_name(dia),
            h["hora"],
            h["precio"],
        ]
        if h
        else None
        for n, (_, h, dia) in enumerate(points)
    ]
    return (
        f'<figure class="chart"><svg viewBox="0 0 {WIDTH} {HEIGHT}" role="img"'
        ' aria-label="Precio previsto hora a hora, de D+2 a D+7, en euros por MWh.'
        ' Los valores están en la tabla de debajo."'
        f" data-points='{escape(json.dumps(data, ensure_ascii=False))}'>"
        f'<text class="unit" x="{LEFT}" y="10">€/MWh</text>'
        + "".join(parts)
        + f'<line class="cross" x1="0" x2="0" y1="{TOP}" y2="{HEIGHT - BOTTOM}"/>'
        '<circle class="dot" r="4" cx="0" cy="0"/>'
        f'<rect class="hit" x="{LEFT}" y="0" width="{plot_w}" height="{HEIGHT}"/>'
        '</svg><div class="tip" role="status"></div></figure>'
    )


# --- La página --------------------------------------------------------------------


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


def error_cell(item: dict[str, Any] | None) -> str:
    """El MAE de la publicada y, si la ingenua semanal se equivocó otra cosa (un día
    con festivos), el suyo debajo."""
    if item is None:
        return "<td>—</td>"
    naive = item.get("mae_ingenua")
    if naive is None or naive == item["mae"]:
        return f"<td>{num(item['mae'])}</td>"
    return (
        f'<td>{num(item["mae"])}<br><span class="sub">ingenua {num(naive)}</span></td>'
    )


def errors_section(errors: dict[str, Any] | None) -> str:
    if not errors or not errors["dias"]:
        return (
            '<p class="empty">Todavía no hay ningún día previsto con su precio real.'
            " El primer error sale en cuanto OMIE publica el precio del primer día"
            " previsto, la tarde anterior a ese día.</p>"
        )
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
    rows = []
    for d in reversed(errors["dias"][-ERROR_DAYS:]):
        by_k = {p["horizonte"]: p for p in d.get("previsiones", [])}
        if d["real"] is None:
            cells = f'<td colspan="7" class="none">{escape(d["motivo"])}</td>'
        elif not by_k:
            cells = (
                f"<td>{num(d['media_real'])}</td>"
                '<td colspan="6" class="none">sin previsión: hueco del sistema</td>'
            )
        else:
            cells = f"<td>{num(d['media_real'])}</td>" + "".join(
                error_cell(by_k.get(k)) for k in range(2, 8)
            )
        rows.append(
            f'<tr><th scope="row">{escape(day_name(d["dia"]))}</th>{cells}</tr>'
        )
    head = "".join(f'<th scope="col">D+{k}</th>' for k in range(2, 8))
    return (
        tiles + '<div class="scroll"><table class="grid-table"><caption>Error absoluto'
        " medio (MAE) de cada día, en €/MWh, según con cuántos días de antelación"
        " se emitió la previsión. Debajo, el de la ingenua semanal cuando no es el"
        " mismo. Los últimos días, primero.</caption>"
        '<thead><tr><th scope="col">Día</th><th scope="col">Precio medio real</th>'
        f"{head}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )


STYLE = """
:root { color-scheme: light; --surface: #ffffff; --surface-2: #f5f5f4;
  --text: #191919; --text-2: #666666; --grid: #e4e4e2; --series: #257de0;
  --accent-bg: #eaf2fc; }
@media (prefers-color-scheme: dark) { :root { color-scheme: dark;
  --surface: #191919; --surface-2: #232323; --text: #efefef; --text-2: #9c9c9c;
  --grid: #333333; --series: #338ced; --accent-bg: #1c2a3a; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--surface); color: var(--text);
  font: 16px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 52rem; margin: 0 auto; padding: 2rem 1.25rem 3rem; }
h1 { font-size: 1.6rem; line-height: 1.25; margin: 0 0 .5rem; }
h2 { font-size: 1.2rem; margin: 2.5rem 0 .5rem; }
p { margin: .5rem 0; }
a { color: var(--series); }
.lead { color: var(--text-2); }
.badge { display: inline-block; font-size: .8rem; padding: .1rem .5rem;
  border: 1px solid var(--grid); border-radius: 999px; color: var(--text-2); }
.meta { color: var(--text-2); font-size: .9rem; }
.chart { position: relative; margin: 1rem 0; }
.chart svg { width: 100%; height: auto; display: block; }
.grid { stroke: var(--grid); stroke-width: 1; }
.tick, .unit { fill: var(--text-2); font-size: 12px; }
.gap { fill: var(--text-2); font-size: 13px; font-style: italic; }
.line { fill: none; stroke: var(--series); stroke-width: 2;
  stroke-linejoin: round; stroke-linecap: round; }
.cross { stroke: var(--text-2); stroke-width: 1; visibility: hidden; }
.dot { fill: var(--series); stroke: var(--surface); stroke-width: 2;
  visibility: hidden; }
.hit { fill: transparent; cursor: crosshair; }
.tip { position: absolute; pointer-events: none; visibility: hidden;
  background: var(--surface); color: var(--text); border: 1px solid var(--grid);
  border-radius: 6px; padding: .3rem .5rem; font-size: .85rem; white-space: nowrap;
  box-shadow: 0 2px 8px rgb(0 0 0 / .12); }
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
document.querySelectorAll('.chart').forEach(function (fig) {
  var svg = fig.querySelector('svg');
  var pts = JSON.parse(svg.dataset.points);
  var cross = svg.querySelector('.cross'), dot = svg.querySelector('.dot');
  var tip = fig.querySelector('.tip'), hit = svg.querySelector('.hit');
  var fmt = new Intl.NumberFormat('es-ES', {minimumFractionDigits: 2,
    maximumFractionDigits: 2});
  function hide() { [cross, dot, tip].forEach(function (e) {
    e.style.visibility = 'hidden'; }); }
  hit.addEventListener('pointermove', function (ev) {
    var m = svg.getScreenCTM().inverse(), p = svg.createSVGPoint();
    p.x = ev.clientX; p.y = ev.clientY; p = p.matrixTransform(m);
    var best = null, dist = Infinity;
    pts.forEach(function (q) { if (q && Math.abs(q[0] - p.x) < dist) {
      dist = Math.abs(q[0] - p.x); best = q; } });
    if (!best) { hide(); return; }
    cross.setAttribute('x1', best[0]); cross.setAttribute('x2', best[0]);
    dot.setAttribute('cx', best[0]); dot.setAttribute('cy', best[1]);
    tip.textContent = best[2] + ', ' + best[3] + ' · ' + fmt.format(best[4]) +
      ' €/MWh';
    var scale = svg.getBoundingClientRect().width / svg.viewBox.baseVal.width;
    var left = best[0] * scale + 12;
    if (left + 220 > fig.clientWidth) { left = best[0] * scale - 220; }
    tip.style.left = Math.max(0, left) + 'px';
    tip.style.top = Math.max(0, best[1] * scale - 40) + 'px';
    [cross, dot, tip].forEach(function (e) { e.style.visibility = 'visible'; });
  });
  hit.addEventListener('pointerleave', hide);
});
"""


def render_page(
    forecast: dict[str, Any] | None,
    errors: dict[str, Any] | None,
    version: str = __version__,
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
<h2>El error de cada día</h2>
{errors_section(errors)}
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
<a href="/api/ingenua">la ingenua semanal del mismo día</a> y
<a href="/api/errores">los errores</a>.</li>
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
def index() -> str:
    base = folder()
    return render_page(latest_forecast(base), read_errors(base))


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


# no consulta la base: Render la llama a menudo y despertaría a Neon en cada llamada
@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def main() -> None:
    # Render fija el puerto en PORT; en local, 8000
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
