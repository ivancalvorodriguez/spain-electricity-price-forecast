"""El día de Madrid: sus límites en UTC, cuántas horas tiene y qué hora de reloj es.

El mercado diario casa días de Madrid, pero en la base todo va en UTC. Aquí está la
traducción, en un solo sitio, para la carga de OMIE, la comprobación de completitud y
la previsión.
"""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")
HOUR = timedelta(hours=1)
QUARTER = timedelta(minutes=15)


def madrid(day: date, at: time = time(0)) -> datetime:
    return datetime.combine(day, at, MADRID)


def day_start_end(day: date) -> tuple[datetime, datetime]:
    """Principio y fin del día de Madrid, en UTC.

    En UTC a propósito: dos horas de Madrid con la misma `tzinfo` se restan como
    horas de reloj, y el día del cambio de hora saldría de 24 horas.
    """
    return (
        madrid(day).astimezone(UTC),
        madrid(day + timedelta(days=1)).astimezone(UTC),
    )


def hours_in_day(day: date) -> int:
    """24, o 23 y 25 los días del cambio de hora."""
    start, end = day_start_end(day)
    return (end - start) // HOUR


def hours_of_day(day: date) -> list[datetime]:
    """El inicio de cada hora del día de Madrid, en UTC y en orden."""
    start, end = day_start_end(day)
    return [start + n * HOUR for n in range((end - start) // HOUR)]


def clock(moment: datetime) -> tuple[int, int]:
    """La hora de reloj en Madrid de un instante: (hora, fold).

    `fold` es 1 solo en la segunda 02:00 del día de 25 horas, la que se repite.
    """
    local = moment.astimezone(MADRID)
    return local.hour, local.fold
