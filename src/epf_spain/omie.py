"""El precio del mercado diario según OMIE: el fichero `marginalpdbc` de un día.

OMIE publica cada día, hacia las 13:00, el precio marginal de la subasta del día
siguiente en `marginalpdbc_aaaammdd.1`: una fila por periodo con año, mes, día,
número de periodo (desde 1), precio de Portugal y precio de España, separados por
`;`. Desde el 1 de octubre de 2025 los periodos son cuartos de hora (92, 96 o 100);
antes, horas (23, 24 o 25). Es el mismo número que el indicador 600 de ESIOS, pero
OMIE permite usarlo y publicarlo citando la fuente: el precio que se publica sale de
aquí, nunca de ESIOS (reglas 4 y 6).

El archivador guarda el texto tal cual, dentro de un `.json.gz` con `fuente: omie`,
`fichero`, `dia`, `publicado_en` (la hora a la que lo descargó) y `texto`.
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from epf_spain.madrid import HOUR, QUARTER, day_start_end, hours_in_day

# indicator.id de migrations/0004_history_omie_mibgas.sql
OMIE_1H = 6
OMIE_15M = 7


Prices = list[tuple[datetime, Decimal]]  # (inicio del periodo en UTC, precio)


class OmieError(ValueError):
    """Un `marginalpdbc` que no es el día pedido o no está completo."""


def parse_marginalpdbc(text: str, day: date) -> tuple[int, Prices]:
    """El precio de España de un `marginalpdbc`: (indicator.id, [(inicio UTC, precio)]).

    Exige que todas las filas sean de `day`, con los periodos seguidos desde el 1, y
    tantos como tiene el día de Madrid en horas o en cuartos. Si no, `OmieError`:
    un día a medias no se carga (regla 5).
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or not lines[0].upper().startswith("MARGINALPDBC"):
        raise OmieError("no empieza por MARGINALPDBC: no es un fichero de precios")
    prices: list[Decimal] = []
    for line in lines[1:]:
        if line == "*":  # la última línea del fichero
            break
        cells = line.split(";")
        try:
            row_day = date(int(cells[0]), int(cells[1]), int(cells[2]))
            period = int(cells[3])
            price = Decimal(cells[5].strip().replace(",", "."))
        except (IndexError, ValueError, InvalidOperation) as e:
            raise OmieError(f"fila ilegible: {line!r}") from e
        if row_day != day:
            raise OmieError(f"fila del {row_day.isoformat()}, no del {day.isoformat()}")
        if period != len(prices) + 1:
            raise OmieError(f"periodo {period} fuera de orden")
        prices.append(price)

    hours = hours_in_day(day)
    if len(prices) == hours * 4:
        indicator, step = OMIE_15M, QUARTER
    elif len(prices) == hours:
        indicator, step = OMIE_1H, HOUR
    else:
        raise OmieError(
            f"{len(prices)} periodos; el día tiene {hours} horas"
            f" ({hours} o {hours * 4} periodos)"
        )
    start, _ = day_start_end(day)
    return indicator, [(start + n * step, p) for n, p in enumerate(prices)]
