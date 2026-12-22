"""La base de datos: la conexión, en un solo sitio.

La usan `epf-ingest`, `epf-check` y `epf-publish`. La cadena de conexión sale siempre
de la variable de entorno `DATABASE_URL`.
"""

import os
import sys

import psycopg

# Segundos. Neon dormido tarda unos segundos en despertar; sin tope, una URL mal
# escrita espera minutos
CONNECT_TIMEOUT = 30


def database_url(prog: str) -> str | None:
    """La cadena de conexión. Si falta, lo dice en nombre de `prog` y devuelve None."""
    url = os.environ.get("DATABASE_URL")
    if not url:
        print(f"{prog}: falta la variable de entorno DATABASE_URL", file=sys.stderr)
        return None
    return url


def connect(url: str) -> psycopg.Connection:
    return psycopg.connect(url, connect_timeout=CONNECT_TIMEOUT)
