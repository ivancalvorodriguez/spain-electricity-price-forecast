# spain-electricity-price-forecast
> Un sistema que cada día publica una previsión del precio horario del mercado eléctrico español para los días 2 a 7, con intervalo de incertidumbre y las seis horas más baratas de cada día, y que publica también su error real del día anterior. Solo usa información que existía antes del cierre de la subasta, y se valida con previsiones archivadas tal como se publicaron. Funciona si, en un periodo de prueba fijo, bate con claridad a la previsión ingenua, se compara contra LEAR con un test de Diebold-Mariano, y publica su error todos los días sin huecos.

## Estado

**v0.3.0**: en <https://epf-spain.onrender.com> se publica cada tarde la
**ingenua con calendario** de D+2 a D+7, con las seis horas más baratas de
cada día, y todo lo previsto contra lo real desde la primera previsión:
semana a semana, cualquier día hora a hora, cada mes en un mapa de calor y
los peores días, sin recortar los malos. La ingenua con calendario (desde la
v0.2.0) es la **ingenua semanal** (cada hora, el precio de la misma hora del
mismo día de la semana anterior) con los festivos nacionales tratados: un
festivo que copia un laborable vale ×0,85, y un laborable que copiaría un
festivo copia el de hace dos semanas. La ingenua semanal se sigue publicando
al lado y es la referencia del rMAE.
Lo que falta del párrafo de arriba (LEAR, el modelo con intervalos y el test
de Diebold-Mariano) llega en las versiones siguientes; la 1.0, cuando lo
cumpla entero. Los cambios de cada versión, en [`CHANGELOG.md`](CHANGELOG.md).

## Arranque local

Hace falta Docker con Compose (Docker Desktop en Windows y macOS).

1. Copia `.env.example` como `.env` y pon una contraseña en `POSTGRES_PASSWORD`.
   Vale cualquiera: es solo para la base local. Sin contraseña, Postgres no arranca.
2. Levanta todo: `docker compose up -d --build --wait`
3. Comprueba que responde: <http://127.0.0.1:8000/health> devuelve `{"status": "ok"}`.
   La página, en <http://127.0.0.1:8000/>, con lo que haya en `publicado/`.

Qué arranca:

- `db`: Postgres 18 con los datos en el volumen `pgdata`.
  Puerto 5432, solo en la máquina local.
- `web`: el servicio (FastAPI), en el puerto 8000. No arranca hasta que `db` está lista.

Para pararlo, `docker compose down`. Con `-v` se borran también los datos.

Sin Docker, solo el servicio web: `pip install -e .` y `epf-web`.

## Base de datos

Una tabla estrecha, `observation`: un valor, el inicio del periodo al que
se refiere (`period_start`) y cuándo se supo (`published_at`), las dos en
`timestamptz`. Con `published_at`, «la mejor previsión que existía antes
del cierre» es una consulta y no una reconstrucción. Cada serie es una fila
de `indicator` (fuente, código en la fuente, zona, unidad y resolución), y
cada fuente, una de `source`.

### Migraciones

Ficheros SQL numerados en [`migrations/`](migrations), aplicados en orden
con `psql`, cada uno en una sola transacción. Cada fichero termina
apuntándose en `schema_migration`: `TABLE schema_migration;` dice en qué
punto está una base. Si se aplica dos veces el mismo fichero, falla por
clave duplicada y no cambia nada.

- `0001_schema.sql`: `schema_migration`, `source`, `indicator` y
  `observation`.
- `0002_reference_data.sql`: las fuentes y los indicadores, con sus `id`.
  Los datos de referencia van en migraciones y no en la carga: la carga
  depende de esos `id`, y una base creada desde cero queda completa. Una
  serie nueva es una migración nueva.
- `0003_spot_price_hourly.sql`: la vista del precio horario.
- `0004_history_omie_mibgas.sql`: los indicadores del histórico (el precio
  de OMIE, horario y cuartohorario, y el índice diario de gas de MIBGAS) y
  la vista del precio horario con las dos fuentes.
- `0005_holiday_calendar.sql`: los festivos de España (por comunidad) y
  de Portugal de 2014 a 2027, y la vista `calendar_day`.
- `0006_observation_hour_index.sql`: el índice que usa la vista del
  precio horario al filtrar por fechas
  ([`docs/rendimiento.md`](docs/rendimiento.md)).
- `0007_spot_price_day.sql`: la vista `spot_price_day`, que dice qué días
  tienen el precio completo (regla 5).
- `0008_forecast_day.sql`: la vista `forecast_day`, lo mismo para las
  previsiones de demanda, eólica y solar, contando solo lo descargado antes
  del cierre de las 12:00 del día anterior.

En Windows no hace falta instalar `psql`: se usa el del contenedor `db`.
Para aplicarlas desde cero en una base local:

```sh
docker compose cp migrations db:/tmp/
docker compose exec -T db sh -c 'for f in /tmp/migrations/*.sql; do echo == $f; psql -U $POSTGRES_USER -d $POSTGRES_DB -v ON_ERROR_STOP=1 --single-transaction -q -f $f || exit 1; done'
```

Las variables las expande el `sh` del contenedor, no tu terminal. En `cmd`,
que no entiende las comillas simples, cámbialas por dobles.

En Neon, igual pero con `psql $DATABASE_URL_DIRECT` en lugar de `-U … -d …`.
Las migraciones van por la **cadena directa** (el host sin `-pooler`),
que está solo en el `.env` local: el *pooler* de Neon va en modo
*transaction* y no conserva el estado de sesión. El servicio web usa el
*pooler*.

### La carga: `epf-ingest`

Lo que guarda el archivador de ESIOS, un fichero por serie y día
(`<serie>/<día>.json.gz`), entra en `observation` con el comando
`epf-ingest`, contra la base de la variable `DATABASE_URL`:

```sh
epf-ingest datos/                                 # una carpeta, entera
epf-ingest datos/precio_spot/2026-11-24.json.gz   # o ficheros sueltos
```

- `period_start` es el `datetime_utc` de ESIOS, y `published_at`, la hora
  a la que el archivador lo descargó. Una fecha sin desfase horario es un
  error: no se adivina en qué zona está.
- Los valores, en `Decimal`, exactos desde el JSON.
- Se puede relanzar: una descarga ya cargada no entra dos veces
  (`ON CONFLICT DO NOTHING`). Una descarga posterior del mismo día es otra
  versión y entra con su propia `published_at`.
- Cada fichero va en su propia transacción: entra entero o no entra nada.
  Si uno falla, sigue con los demás y termina con código 1. Sin
  `DATABASE_URL`, sin ficheros o sin conexión, termina con código 2 sin
  cargar nada.
- Solo conoce los indicadores 1775, 1777, 1779 y 600 (el precio, en
  `spot_price_15m`). Otro indicador es un error: una serie nueva es antes
  una migración.
- El precio de OMIE del archivador (`precio_omie/<día>.json.gz`, con
  `fuente: omie` y el `marginalpdbc` del día tal cual en `texto`) entra en
  `omie_spot_price_15m`, con `published_at` también la hora de descarga
  (`epf_spain.omie`). Tiene que traer todos los cuartos del día de Madrid
  (92, 96 o 100), seguidos y del día que dice; si no, no entra nada.
- El gas del archivador (`gas_mibgas/<día>.json.gz`, con `fuente: mibgas` y
  el índice en `valor`) entra en `gas_mibgas_es_index`, con `published_at`
  la hora de descarga (`epf_spain.mibgas`). Uno descargado antes de acabar
  su día de gas es un error: el índice todavía podía cambiar.

Corre sola en cada ejecución del archivador, sobre los ficheros de los
últimos siete días (treinta para el gas). El histórico de OMIE y MIBGAS no pasa por aquí (ver
*El histórico*).

### La comprobación: `epf-check`

Después de la carga, el archivador comprueba que cada día que tiene que
estar está entero en la base:

```sh
epf-check datos/
epf-check datos/ --ahora 2026-12-09T18:00   # como si fuera esa hora de Madrid
```

- **Qué días:** los siete anteriores a mañana, siempre, en las cuatro
  series; las previsiones de mañana, desde las 11:35, y el precio de
  mañana, desde las 17:29 (hora de Madrid).
- **Primero la base:** `forecast_day` para las previsiones y
  `spot_price_day` para el precio. Si a un día le falta algo, mira el
  fichero del archivador para decir por qué: si el fichero está bien,
  falló la carga, y hay que relanzar `epf-ingest` con él; si no está o
  está incompleto, falló la descarga. Si la base no responde, mira solo
  los ficheros.
- **Un fichero completo:** tantos valores como periodos tiene el día de
  Madrid (24, 23 o 25 horas; el precio, cuatro por hora), con los
  instantes seguidos, sin nulos y con su `geo_name`; y en las previsiones,
  `publicado_en` antes de las 12:00 del día anterior.
- **El precio de OMIE** (`precio_omie`) se exige con las mismas horas que el
  de ESIOS, pero solo si el archivador tiene ya esa carpeta. En la base
  cuenta los cuartos de OMIE de cada día, aparte de `spot_price_day`, que da
  el día por completo también si lo completa ESIOS.
- Termina con código 0 si está todo, 1 si falta algo o la base no
  responde, y 2 sin `DATABASE_URL` o sin la carpeta. En GitHub Actions,
  cada problema sale también como anotación de error, arriba en la página
  de la ejecución, y el correo del fallo lo manda GitHub.

### La publicación: `epf-publish`

Cada tarde, el workflow `publicar` (a las 18:15 y, por si acaso, a las 20:45
de Madrid) lanza `epf-publish publicado` contra Neon, guarda en `main` lo que
haya cambiado en [`publicado/`](publicado) y llama al gancho de Render. La
página sirve esos ficheros: no consulta la base.

- **La referencia de hoy**, `publicado/previsiones/<D>.json`: la ingenua
  semanal de D+2 a D+7. El día D+k copia D+k-7, entre D-5 y D: todo existía
  antes del cierre de la subasta de cada día previsto. Se empareja por hora
  de reloj de Madrid: el día de 25 horas copia su 02:00 dos veces y el que
  copia uno de 23 horas pone en la 02:00 la 01:00 (`epf_spain.naive`).
- **La previsión de hoy**, `publicado/calendario/<D>.json`: la ingenua con
  calendario, la publicada desde la v0.2.0. Con los festivos
  nacionales (los de las 15 comunidades peninsulares, de `calendar_day`): si
  el día previsto es festivo y el que copia no, el precio de hace una semana
  ×0,85; si el que copia fue festivo y el previsto no, el mismo día de hace
  dos semanas (o tres o cuatro, si también fueron festivos); el domingo y los
  festivos que copian un festivo, la semanal. Cada día dice qué copia y por
  qué (`regla`). Medido con OMIE de 2014 a 2026: el festivo vale una mediana
  de 0,85 veces el día que copia, y copiar el de hace dos semanas baja el MAE
  de los días que copian un festivo de 24,8 a 18,2 €/MWh. Un año sin su
  migración de festivos deja esos días sin prever.
- **Se escribe una sola vez** cada una. Si el fichero de hoy ya existe, no se vuelve a
  calcular: lo publicado es lo que se previó, y el commit dice cuándo.
- **Nunca antes de las 17:29 de Madrid**, cuando ya está el precio de mañana.
  GitHub retrasa horas los `schedule` de respaldo: uno que llega pasada la
  medianoche solo actualiza los errores y no escribe la del día que empieza.
- **Un día que copia otro incompleto queda sin prever**, con el motivo
  (regla 5), y el comando termina con código 1: el workflow sale en rojo y
  llega el correo.
- **El error**, `publicado/errores.json`: para cada día previsto con el
  precio completo, el MAE de cada previsión publicada que lo cubría, por
  horizonte y con su versión, y el de la ingenua semanal emitida el mismo día
  (`mae_ingenua`). La publicada es la de calendario y, antes de la v0.2.0, la
  semanal. El resumen da el rMAE: el MAE de la publicada entre el de la
  semanal, sobre las mismas previsiones. También el error de cada semana
  (`semanas`), desde cuándo se publica cada versión (`versiones`) y los diez
  peores días (`peores`). Un día sin previsión sale como hueco del sistema.
- **El detalle hora a hora**, `publicado/errores/<AAAA-MM>.json` (desde la
  v0.3.0): el precio real de cada hora y lo que previó cada previsión
  publicada (`precios`), y la ingenua semanal si previó otra cosa
  (`ingenua`). Un fichero por mes, para que el resumen no crezca sin fin.
- **Nada se recorta:** los errores se rehacen enteros en cada ejecución, desde
  la primera previsión, y la página enseña todo el histórico.
- **Solo con el precio de OMIE**, que se puede publicar citando la fuente; el
  de ESIOS no se publica en bruto (reglas 4 y 6), así que no entra aquí.

Necesita el secret `NEON_DATABASE_URL` (la cadena del *pooler*) en el
entorno `production`, junto a `RENDER_DEPLOY_HOOK_URL`.

### El precio: de horario a cuartohorario

El mercado diario pasó a periodos de 15 minutos el 1 de octubre de 2025
(primer día de entrega; la subasta, el 30 de septiembre). El precio se
guarda tal como se publica, con un indicador por resolución
(`spot_price_1h` antes y `spot_price_15m` después), y la vista
`spot_price_hourly` da una serie horaria continua: la media de los cuatro
cuartos de cada hora y, antes de la frontera, el precio horario tal cual.
`source_resolution` dice de qué régimen sale cada hora, y `complete`
marca las horas a las que les falta algún cuarto. Se agrupa por hora UTC:
como Madrid está a horas enteras de UTC, los días de 23 y 25 horas salen
bien.

Un día incompleto no se publica (regla 5): la vista `spot_price_day` dice,
para cada día de Madrid, cuántas horas tiene (23, 24 o 25), cuántas tienen
precio y cuántas están completas, y `complete` solo si lo están todas. Las
horas sin ningún dato no se rellenan: no salen, y el día queda incompleto.

Para las previsiones, `forecast_day` hace lo mismo por día y previsión. Cada
descarga es una versión, y solo cuentan las anteriores al cierre de las
12:00 del día anterior: después, el dato ya no es *point-in-time*. El día
está completo si una de esas versiones trae todas sus horas; no se mezclan
horas de versiones distintas.

### El histórico: OMIE y MIBGAS

El precio desde el 1 de enero de 2014 sale de los ficheros públicos de
OMIE, sin token. No se pide a ESIOS: su token es de uso personal, y doce
años de precio pedidos a su API serían una descarga masiva. Es el mismo
número que el indicador 600 de ESIOS (coinciden cuarto a cuarto del 8 de
octubre al 10 de noviembre de 2026), pero va en indicadores propios,
`omie_spot_price_1h` y `omie_spot_price_15m`, con `source = omie`. De
2014 a 2017 llega en los ficheros `INT_PBC_EV_H`, y desde 2018, en
`marginalpdbc`. Si OMIE republicó un día (`.2`, `.3`), vale la versión
más alta.

La vista `spot_price_hourly` junta las dos fuentes: en cada hora, la
versión completa y, entre completas, la de OMIE. ESIOS cubre los días que
el histórico de OMIE todavía no tiene. La columna `source` dice de dónde
sale cada hora.

El gas es el **MIBGAS-ES Index** (en los ficheros de 2015-2017 y
2021-2022, «MIBGAS Index» con área ES): el precio medio de todo lo negociado para un día de gas en el
PVB, en EUR/MWh, en `gas_mibgas_es_index`. Es la única serie diaria sin
cortes desde que abrió el mercado; los índices *day-ahead* del PVB
empiezan en 2023.

**MIBGAS abrió el 16 de diciembre de 2015** (el primer día de gas con
índice es el 17). Antes no hay precio de gas ibérico, así que **2014 y
2015 solo sirven como rezagos del precio**: cualquier modelo con gas
empieza en 2016.

Nada del histórico tiene hora de descarga real, así que va con
`estimated = true` y una `published_at` nominal:

- **Precio:** D-1 a las 13:00 de Madrid, la hora de la casación.
- **Gas:** el final del día de gas, D+1 a las 00:00 de Madrid. MIBGAS
  calcula el índice con todas las sesiones ya cerradas para ese día y
  actualiza la tabla a las 21:30; se redondea hacia después para no usar
  nunca un valor antes de que existiera. Para la subasta de D+1, que se
  cierra a mediodía de D, el último índice disponible es el de D-1.

### Festivos y calendario

Lo único que se sabe de cada día antes de que llegue y que no se revisa
nunca: con el precio rezagado y el gas, es lo que puede entrar en el
backtest largo.

`holiday` tiene una fila por día y ámbito. El ámbito es el código ISO
3166-2 de cada comunidad (`ES-AN` … `ES-ML`, con Ceuta y Melilla) o `PT`
para Portugal: el mercado diario es ibérico. No hay fila «nacional»: un
festivo nacional es el que tienen todas las comunidades.

- **España**, de 2014 a 2027, de las resoluciones anuales del BOE con
  la relación de fiestas laborales, tal como se publicaron (el
  identificador de cada una está en la migración). Si una comunidad
  cambió después alguna fecha en su boletín, aquí no está. Las fiestas
  locales y las insulares de Canarias quedan fuera.
- **Portugal**, los feriados obligatorios del Código do Trabalho. De 2013
  a 2015 se suspendieron cuatro (Corpo de Deus, 5 de outubro, 1 de
  novembro y 1 de dezembro). El Carnaval no es feriado obligatorio.

La vista `calendar_day` da un día por fila, desde enero del primer año
con festivos hasta diciembre del último. Más allá no inventa nada: si un
año no tiene festivos cargados, no sale. Columnas: `isodow` (1, lunes),
`holiday_regions` (cuántas de las 15 comunidades peninsulares tienen
fiesta, porque las previsiones de ESIOS y el precio son del sistema
peninsular), `national_holiday` (fiesta en las 15), `pt_holiday` y
`hours` (23 o 25 el día del cambio de hora, en hora de Madrid).

**Cada año nuevo es una migración nueva**, en cuanto salga su BOE (hacia
octubre). La 2028 hace falta antes de que el modelo prevea días de 2028:
la última semana de diciembre de 2027 ya mira a D+7.

## Tests

```sh
pip install -e ".[dev]"
pytest
```

Hace falta Docker en marcha. Cada ejecución levanta un Postgres 18 aparte,
con los datos en memoria, le aplica `migrations/` y lo borra al terminar:
no toca la base del `compose` ni Neon. Cada test corre dentro de una
transacción que se deshace al acabar, así que lo que carga uno no lo ve el
siguiente. Los de los comandos `epf-ingest` y `epf-check`, que abren su
propia conexión y confirman, vacían `observation` al acabar. Los datos de prueba son días reales, en
[`tests/fixtures/`](tests/fixtures).

- `test_dst_and_utc.py`: los días de 23 y 25 horas y UTC frente a hora de
  Madrid, con el precio de OMIE de los ocho cambios de hora de 2023 a 2026
  y el 25 oct y el 4 nov de 2026 en el formato de ESIOS.
- `test_quarter_hours_and_gaps.py`: el paso de 24 precios a 96 cuartos el
  1 oct 2025, las horas a las que les falta algún cuarto y los días
  incompletos, que no se publican (regla 5).
- `test_ingest.py`: la carga con `epf-ingest`. Las filas de cada serie,
  los valores exactos y en UTC, que relanzar no duplica, que una descarga
  posterior es otra versión, que un fichero roto no deja nada a medias y
  el comando entero frente a los JSON leídos aparte.
- `test_omie.py`: el `marginalpdbc` (cuartos y horas, el día de 25 horas,
  filas de otro día, cuartos que faltan, una página web en vez del fichero),
  su carga y la comprobación de OMIE en `epf-check`.
- `test_mibgas.py`: el índice del gas, su carga y los que no valen.
- `test_publish.py`: la ingenua semanal en los cambios de hora, las horas más
  baratas, el MAE y `epf-publish` de principio a fin (la previsión, que se
  escribe una vez; el error, cuando llega el precio; los huecos), y la página.
- `test_check.py`: `forecast_day` (el cambio de hora, las versiones
  después del cierre, las que no se mezclan) y `epf-check`: qué días se
  exigen a cada hora, qué le falta a un fichero (una hora en medio, la
  segunda 02:00 del 25 oct, nulos, otra zona, descargado tarde) y el
  diagnóstico de cada caso, también sin base. Los archivos de prueba se
  generan en el test con las funciones de `build.py`.

La CI los pasa en cada PR y en cada push a `main`, después de ruff y antes
de construir la imagen: si un test falla, no se despliega.

Los datos de ESIOS no se publican (el token es de uso personal): los
ficheros de `tests/fixtures/esios/` tienen el formato de ESIOS, pero todos
los valores son inventados. Los genera `tests/fixtures/esios/build.py`. El
precio de `tests/fixtures/omie/` es de OMIE ([omie.es](https://www.omie.es)),
que permite usarlo citando la fuente. Los demás días de OMIE de los tests se
generan con precios inventados (`omie_text`, en `conftest.py`).

## Despliegue

Está en <https://epf-spain.onrender.com>, un Web Service gratuito de Render
en Frankfurt. La imagen es la del `Dockerfile` y la base de datos, Postgres
en Neon. Despliega la CI: cuando `main` pasa las comprobaciones (ruff, los
tests y la imagen), el workflow llama al gancho de Render con ese commit.

El plan gratuito tiene 512 MB de memoria y 0,1 CPU, y se apaga a los 15
minutos sin tráfico: la primera visita después tarda alrededor de un minuto.
Para una página que lee ficheros precalculados es asumible.

La página (`/`, con `?dia=AAAA-MM-DD`, `?mes=AAAA-MM` y `?h=2` a `7` para
moverse por el histórico) y sus datos (`/api/prevision`, `/api/ingenua`,
`/api/errores` y `/api/errores/AAAA-MM`) salen de
`publicado/`, que va dentro de la imagen: cada publicación diaria es también
un despliegue, que lanza el workflow `publicar`.

Lo que se rompió en cada despliegue, y por qué, está en
[`docs/despliegues.md`](docs/despliegues.md).

## Test de fuga: ¿revisa ESIOS las previsiones D+1?

**Pregunta.** Cuando se consulta la API días después, ¿devuelve la previsión
D+1 tal como se publicó o una versión revisada? Si la revisa, un backtest
con previsiones históricas usaría información del futuro.

**Método.** Se compararon las previsiones que un archivador propio guarda
cada día en el momento de su publicación (hacia las 11:10, hora de Madrid,
del día anterior) con las mismas series descargadas de nuevo dos veces, el
14/10/2026 y el 28/10/2026: demanda (1775), eólica (1777) y solar (1779),
para los días del 11 al 14/10/2026. En cada descarga, 3 indicadores × 4 días
× 24 h = 288 valores horarios, emparejados por hora.

**Resultado.** Ninguno de los 288 valores cambia, ni el 14/10/2026 (de 1 a
4 días después de publicarse) ni el 28/10/2026 (de 15 a 18 días después).

**Conclusión.** Las previsiones D+1 no se revisan después de publicarse: el
histórico de ESIOS es honesto y el modelo se puede validar también hacia
atrás. La muestra son cuatro días de octubre de 2026: no dice si ESIOS
revisaba las previsiones en años anteriores.

## Convención de ramas

- `main` siempre funciona: solo entra lo que está terminado.
- Una rama por trabajo, con el mismo prefijo que los commits: `feat/...`, `fix/...`, `docs/...`, `chore/...`.
- Cuando el trabajo está listo, se fusiona en `main` y se borra la rama.

## Licencia

MIT
