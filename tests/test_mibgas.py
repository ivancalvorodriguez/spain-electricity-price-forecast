"""El índice del gas de MIBGAS: `epf_spain.mibgas` y su carga con `epf-ingest`."""

import gzip
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from epf_spain.ingest import IngestError, load_file

DAY = date(2026, 12, 14)
PUBLISHED = "2026-12-15T10:10:00+00:00"  # las 11:10 de Madrid del día siguiente


def write(tmp_path: Path, **changes: object) -> Path:
    doc = {
        "fuente": "mibgas",
        "fichero": "MIBGAS_Data_2026.xlsx",
        "dia": DAY.isoformat(),
        "publicado_en": PUBLISHED,
        "valor": 64.25,
    } | changes
    path = tmp_path / "gas_mibgas" / f"{DAY}.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(json.dumps(doc).encode()))
    return path


def test_loads_one_row_at_the_start_of_the_madrid_day(
    db: psycopg.Connection, tmp_path: Path
) -> None:
    path = write(tmp_path)
    assert load_file(db, path) == (1, 1)
    assert load_file(db, path) == (0, 1)  # otra vez: nada nuevo
    row = db.execute(
        "SELECT i.code, o.period_start, o.published_at, o.value, o.estimated"
        " FROM observation o JOIN indicator i ON i.id = o.indicator_id"
    ).fetchall()
    assert row == [
        (
            "gas_mibgas_es_index",
            datetime(2026, 12, 13, 23, tzinfo=UTC),
            datetime.fromisoformat(PUBLISHED),
            Decimal("64.25"),
            False,
        )
    ]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        # las 23:59 de Madrid del propio día: todavía podía cambiar
        ({"publicado_en": "2026-12-14T22:59:00+00:00"}, "antes de acabar"),
        ({"valor": None}, "no es un número"),
        ({"valor": "NaN"}, "no es un número"),
        ({"publicado_en": "2026-12-15T11:10:00"}, "sin zona horaria"),
    ],
)
def test_a_bad_index_loads_nothing(
    db: psycopg.Connection, tmp_path: Path, changes: dict, message: str
) -> None:
    with pytest.raises(IngestError, match=message):
        load_file(db, write(tmp_path, **changes))
    assert db.execute("SELECT count(*) FROM observation").fetchone()[0] == 0
