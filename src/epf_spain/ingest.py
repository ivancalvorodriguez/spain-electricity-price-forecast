"""Carga en `observation` lo que guarda el archivador: ESIOS, OMIE y MIBGAS.

El archivador (el repo privado `archivador_luz`) deja un fichero por serie y día,
`<serie>/<día>.json.gz`, con `indicador`, `dia`, `publicado_en` (la hora a la que lo
descargó, en UTC) y `valores`, tal como los devuelve ESIOS. Cada valor entra como
una fila de `observation`:

- `indicator_id`: el `id` de `indicator` que corresponde al indicador de ESIOS
  (`migrations/0002_reference_data.sql`). Un indicador que no está en el mapa es
  un error: una serie nueva es antes una migración nueva.
- `period_start`: el `datetime_utc` de ESIOS, nunca la hora local.
- `published_at`: el `publicado_en` del archivador. Una descarga posterior del
  mismo día es otra versión y entra como filas nuevas; la misma descarga dos
  veces no entra dos veces (`ON CONFLICT DO NOTHING` sobre la clave primaria).
- `value`: en `Decimal`, exacto desde el JSON (decisión 5 del esquema).

Los de OMIE (`precio_omie/<día>.json.gz`, con `fuente: omie`) traen en `texto` el
`marginalpdbc` del día tal cual: entran en `omie_spot_price_15m` (o en el horario, si
el fichero es de horas), con `published_at` también la hora de descarga
(`epf_spain.omie`). Un día de OMIE a medias es un error y no entra.

Los de MIBGAS (`gas_mibgas/<día>.json.gz`, con `fuente: mibgas`) traen el índice del
gas de un día ya cerrado: una fila en `gas_mibgas_es_index` (`epf_spain.mibgas`).

Cada fichero va en su propia transacción: o entra entero o no entra nada.

Desde la terminal, con la cadena de conexión en `DATABASE_URL`:

    epf-ingest datos/                       # todo lo que haya debajo
    epf-ingest datos/precio_spot/2026-11-24.json.gz

Si un fichero falla, sigue con los demás y termina con código 1.
"""

import argparse
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import psycopg

from epf_spain.db import connect, database_url
from epf_spain.mibgas import GAS, MibgasError, parse_index
from epf_spain.omie import OmieError, parse_marginalpdbc
from epf_spain.series import SERIES, read_json_gz

# indicador de ESIOS -> indicator.id
ESIOS_INDICATOR = {s.esios: s.indicator_id for s in SERIES}

INSERT = (
    "INSERT INTO observation (indicator_id, period_start, published_at, value)"
    " VALUES (%s, %s, %s, %s)"
    " ON CONFLICT DO NOTHING"
)


class IngestError(Exception):
    """Un fichero que no se puede cargar: no tiene el formato del archivador."""


@dataclass(frozen=True)
class Archived:
    """Un fichero del archivador, ya leído y listo para `observation`."""

    indicator_id: int
    published_at: datetime
    values: list[tuple[datetime, Decimal]]  # (period_start, value)


def _aware(text: str, what: str) -> datetime:
    """Una fecha con su desfase. Sin él, Postgres la leería en la zona de la sesión."""
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError(f"{what} sin zona horaria: {text!r}")
    return moment


def read_archived(path: Path) -> Archived:
    """Lee un `.json.gz` del archivador. No toca la base."""
    try:
        data = read_json_gz(path)
        if data.get("fuente") == "omie":
            indicator_id, values = parse_marginalpdbc(
                data["texto"], date.fromisoformat(data["dia"])
            )
            return Archived(
                indicator_id=indicator_id,
                published_at=_aware(data["publicado_en"], "publicado_en"),
                values=values,
            )
        if data.get("fuente") == "mibgas":
            published_at = _aware(data["publicado_en"], "publicado_en")
            day = date.fromisoformat(data["dia"])
            return Archived(
                indicator_id=GAS,
                published_at=published_at,
                values=parse_index(data["valor"], day, published_at),
            )
        indicator = data["indicador"]
        if indicator not in ESIOS_INDICATOR:
            raise IngestError(f"{path}: indicador de ESIOS desconocido: {indicator!r}")
        return Archived(
            indicator_id=ESIOS_INDICATOR[indicator],
            published_at=_aware(data["publicado_en"], "publicado_en"),
            values=[
                (_aware(v["datetime_utc"], "datetime_utc"), v["value"])
                for v in data["valores"]
            ],
        )
    except IngestError:
        raise
    except OmieError as e:
        raise IngestError(f"{path}: el fichero de OMIE no vale: {e}") from e
    except MibgasError as e:
        raise IngestError(f"{path}: el índice de MIBGAS no vale: {e}") from e
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise IngestError(f"{path}: no tiene el formato del archivador: {e!r}") from e


def load_file(conn: psycopg.Connection, path: Path) -> tuple[int, int]:
    """Carga un fichero en `observation`, en una sola transacción.

    Si la conexión ya está dentro de una transacción (la de un test, por ejemplo),
    va en un *savepoint*: un fallo deshace solo este fichero. Devuelve cuántas
    filas eran nuevas y cuántas traía el fichero.
    """
    archived = read_archived(path)
    rows = [
        (archived.indicator_id, start, archived.published_at, value)
        for start, value in archived.values
    ]
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(INSERT, rows)
        new = cur.rowcount if rows else 0
    return new, len(rows)


def find_files(paths: Iterable[Path]) -> list[Path]:
    """Los `.json.gz` de cada ruta: el fichero mismo o todos los de la carpeta."""
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.rglob("*.json.gz")))
        elif path.is_file():
            files.append(path)
        else:
            raise IngestError(f"{path}: no existe")
    return files


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="epf-ingest",
        description="Carga en observation los .json.gz del archivador (ESIOS, OMIE y "
        "MIBGAS). "
        "La base, la de la variable de entorno DATABASE_URL.",
    )
    parser.add_argument(
        "paths",
        nargs="+",
        type=Path,
        metavar="RUTA",
        help="ficheros .json.gz o carpetas, que se recorren enteras",
    )
    args = parser.parse_args(argv)

    url = database_url("epf-ingest")
    if url is None:
        return 2
    try:
        files = find_files(args.paths)
    except IngestError as e:
        print(f"epf-ingest: {e}", file=sys.stderr)
        return 2
    if not files:
        # una ruta equivocada no debe pasar por una carga vacía que salió bien
        print("epf-ingest: ningún fichero .json.gz en esas rutas", file=sys.stderr)
        return 2

    try:
        conn = connect(url)
    except psycopg.OperationalError as e:
        print(f"epf-ingest: no se puede conectar a la base: {e}", file=sys.stderr)
        return 2

    failed = 0
    total_new = 0
    with conn:
        for path in files:
            try:
                new, read = load_file(conn, path)
            except IngestError as e:  # el mensaje ya lleva la ruta
                failed += 1
                print(f"ERROR {e}", file=sys.stderr)
                continue
            except psycopg.Error as e:
                failed += 1
                print(f"ERROR {path}: {e}", file=sys.stderr)
                continue
            total_new += new
            print(f"{path}: {new} filas nuevas de {read}")

    print(
        f"{len(files)} ficheros, {total_new} filas nuevas"
        + (f", {failed} con error" if failed else "")
    )
    return 1 if failed else 0
