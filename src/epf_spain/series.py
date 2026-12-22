"""Las series del archivador, descritas una vez, y cómo se lee uno de sus ficheros.

Las usan `epf-ingest`, para saber a qué `indicator` va cada fichero, y `epf-check`,
para saber cómo es un día completo.
"""

import gzip
import json
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from epf_spain.madrid import HOUR, QUARTER
from epf_spain.omie import OMIE_15M


@dataclass(frozen=True)
class Series:
    """Una serie del archivador: su carpeta, su indicador y cómo es un día completo."""

    name: str  # la carpeta del archivador
    esios: int  # el indicador de ESIOS
    indicator_id: int  # indicator.id en la base
    indicator: str  # indicator.code en la base
    step: timedelta
    geo: str
    forecast: bool  # una previsión solo vale descargada antes del cierre


# El id y el code, los de migrations/0002_reference_data.sql. El 600 va al
# cuartohorario: el archivador empezó en octubre de 2026, un año después del paso del
# precio a cuartos de hora.
SERIES = (
    Series("demanda_prevista", 1775, 1, "demand_forecast", HOUR, "Península", True),
    Series("eolica_prevista", 1777, 2, "wind_forecast", HOUR, "Península", True),
    Series("solar_prevista", 1779, 3, "solar_forecast", HOUR, "Península", True),
    Series("precio_spot", 600, 4, "spot_price_15m", QUARTER, "España", False),
)
PRICE = SERIES[3]
# El precio de OMIE, del archivador desde el 15 dic 2026. Ni indicador de ESIOS ni
# geo_name: su fichero es un marginalpdbc (epf_spain.omie)
OMIE = Series(
    "precio_omie", 0, OMIE_15M, "omie_spot_price_15m", QUARTER, "", forecast=False
)


def read_json_gz(path: Path) -> Any:  # noqa: ANN401
    """El JSON de un `.json.gz` del archivador, con los decimales exactos."""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f, parse_float=Decimal)
