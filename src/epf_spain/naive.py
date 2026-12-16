"""La previsión ingenua semanal y su error: funciones puras, sin base ni ficheros.

La ingenua semanal es la referencia del campo para el mercado diario: el precio de
cada hora es el de la misma hora del mismo día de la semana anterior. Es el listón
que tiene que bajar cualquier modelo (rMAE < 1).

Para D+2 a D+7, emitida el día D: el día D+k copia D+k-7, que cae entre D-5 y D. El
precio de D se conoce desde la subasta del día anterior, así que todo lo que usa
existía antes del cierre de la subasta de cada día previsto.

Se empareja por hora de reloj de Madrid, no por UTC, para que el día del cambio de
hora copie bien:

- el día que copia es de 25 horas (dos 02:00) y el previsto no: la primera 02:00;
- el previsto es de 25 horas: cada 02:00 copia la suya si el otro día también las
  tiene y, si no, las dos copian la única;
- el que copia es de 23 horas (sin 02:00): la 02:00 copia la 01:00.

Un día que copia otro incompleto no se prevé: queda como hueco, sin rellenar
(regla 5).

La ingenua con calendario (v0.2.0) es la misma copia con los festivos nacionales (los
de las 15 comunidades peninsulares) tratados:

- el día previsto es festivo y el que copia no: el precio de hace una semana, ×0,85;
- el que copia fue festivo y el previsto no: copia el mismo día de hace dos semanas
  (o de tres o cuatro, si también fueron festivos);
- los dos festivos, o el previsto en domingo: la semanal, tal cual.

Medido con OMIE de 2014 a 2026: en un festivo el precio medio es una mediana de 0,85
veces el del día que copia (con 2014-2022 solo, el factor que minimiza el MAE es 0,89),
y copiar el de hace dos semanas baja el MAE de los días que copian un festivo de 24,8
a 18,2 €/MWh. La semanal pura sigue siendo la referencia del rMAE.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from epf_spain.madrid import clock, hours_of_day

Hourly = dict[datetime, Decimal]  # inicio de la hora en UTC -> precio de esa hora
Day = list[tuple[datetime, Decimal]]  # las horas de un día de Madrid, en orden

HORIZONS = range(2, 8)  # D+2 a D+7
CHEAPEST = 6  # las seis horas más baratas de cada día
CENT = Decimal("0.01")
HOLIDAY_FACTOR = Decimal("0.85")  # el festivo, frente al laborable que copia
WEEKS_BACK = (2, 3, 4)  # si el día que copia fue festivo, el primero que no lo fue


def day_prices(hourly: Hourly, day: date) -> Day | None:
    """Las horas de `day` si están todas; si falta alguna, None (regla 5)."""
    hours = hours_of_day(day)
    if any(h not in hourly for h in hours):
        return None
    return [(h, hourly[h]) for h in hours]


def source_day(target: date) -> date:
    """El día que copia la ingenua semanal: el mismo día de la semana anterior."""
    return target - timedelta(days=7)


def naive_weekly(target: date, hourly: Hourly) -> Day | None:
    """La ingenua semanal de `target`, o None si el día que copia está incompleto."""
    return copy_day(target, source_day(target), hourly)


def copy_day(target: date, copied: date, hourly: Hourly) -> Day | None:
    """El precio de `copied` en las horas de `target`, emparejado por hora de Madrid.

    None si `copied` está incompleto.
    """
    source = day_prices(hourly, copied)
    if source is None:
        return None
    by_clock: dict[tuple[int, int], Decimal] = {}
    for moment, price in source:
        by_clock.setdefault(clock(moment), price)
    forecast: Day = []
    for moment in hours_of_day(target):
        hour, fold = clock(moment)
        for key in ((hour, fold), (hour, 0), (hour - 1, 0)):
            if key in by_clock:
                forecast.append((moment, by_clock[key]))
                break
        else:  # no pasa: a un día completo solo le puede faltar la 02:00
            raise AssertionError(f"{target}: sin hora que copiar para las {hour}:00")
    return forecast


@dataclass(frozen=True)
class Plan:
    """Cómo prevé un día la ingenua con calendario: qué día copia y por cuánto."""

    copied: date
    factor: Decimal
    rule: str  # en palabras, para publicarlo junto al día


def calendar_plan(target: date, is_holiday: Callable[[date], bool]) -> Plan:
    """Qué copia la ingenua con calendario para `target`.

    Todos los días que puede copiar son de hace al menos una semana, así que para
    D+2 a D+7 ya se conocen el día D.
    """
    week = source_day(target)
    if target.isoweekday() != 7:  # el domingo copia un domingo: nada que tratar
        holiday, copied_holiday = is_holiday(target), is_holiday(week)
        if holiday and not copied_holiday:
            return Plan(
                week, HOLIDAY_FACTOR, "festivo nacional: el de hace una semana ×0,85"
            )
        if copied_holiday and not holiday:
            for weeks in WEEKS_BACK:
                earlier = target - timedelta(weeks=weeks)
                if not is_holiday(earlier):
                    return Plan(
                        earlier,
                        Decimal(1),
                        f"hace una semana fue festivo: el de hace {weeks} semanas",
                    )
    return Plan(week, Decimal(1), "semanal")


def naive_calendar(target: date, plan: Plan, hourly: Hourly) -> Day | None:
    """La ingenua con calendario; None si el día que copia está incompleto."""
    copied = copy_day(target, plan.copied, hourly)
    if copied is None or plan.factor == 1:
        return copied
    return [(moment, price * plan.factor) for moment, price in copied]


def cheapest(day: Day, n: int = CHEAPEST) -> list[datetime]:
    """Las `n` horas más baratas, en el orden del día. A igual precio, la primera."""
    ranked = sorted(range(len(day)), key=lambda i: (day[i][1], i))[:n]
    return [day[i][0] for i in sorted(ranked)]


def mae(forecast: Day, actual: Day) -> Decimal:
    """Error absoluto medio, hora a hora, en €/MWh. Las dos con las mismas horas."""
    predicted = dict(forecast)
    if set(predicted) != {moment for moment, _ in actual}:
        raise ValueError("la previsión y el precio real no tienen las mismas horas")
    total = sum((abs(predicted[moment] - price) for moment, price in actual), Decimal())
    return total / len(actual)


def cents(value: Decimal) -> Decimal:
    """Redondeado al céntimo, como publica OMIE."""
    return value.quantize(CENT, rounding=ROUND_HALF_EVEN)
