"""El precio del gas: el MIBGAS-ES Index de un día, como lo guarda el archivador.

`gas_mibgas/<día>.json.gz` trae `fuente: mibgas`, `fichero`, `dia`, `publicado_en` (la
hora de descarga) y `valor`, en EUR/MWh. El índice de un día de gas se cierra al acabar
ese día: uno descargado antes podría cambiar todavía, y no se carga.
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from epf_spain.madrid import day_start_end

# indicator.id de migrations/0004_history_omie_mibgas.sql
GAS = 8


class MibgasError(ValueError):
    """Un índice de gas que no es un número o que se descargó antes de cerrarse."""


def parse_index(
    value: object, day: date, published_at: datetime
) -> list[tuple[datetime, Decimal]]:
    """El índice de `day`: una sola fila, con el inicio del día de Madrid en UTC."""
    try:
        price = Decimal(str(value))
    except InvalidOperation as e:
        raise MibgasError(f"el índice no es un número: {value!r}") from e
    if not price.is_finite():
        raise MibgasError(f"el índice no es un número: {value!r}")
    start, end = day_start_end(day)
    if published_at < end:
        raise MibgasError(f"descargado antes de acabar el {day.isoformat()}")
    return [(start, price)]
