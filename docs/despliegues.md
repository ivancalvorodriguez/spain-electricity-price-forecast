# Despliegues

Qué se rompió en cada despliegue público y por qué. Se relee antes del
siguiente.

## Antes de desplegar

- `main` despliega sola: cualquier push que pase las comprobaciones llama
  al gancho de Render, también si solo cambia el README (el `Dockerfile`
  lo copia, así que la imagen cambia igual).
- Si el despliegue falla en Render, la CI sigue en verde: el gancho solo
  pide el despliegue y no espera a que termine. Hay que mirar *Deploys* en
  Render y abrir `/health` a mano.
- Si `/health` no responde en 15 minutos, Render da el despliegue por
  fallido y deja la versión anterior. El error está en el log del
  despliegue, en *Deploys*; el del servicio en marcha, en *Logs* (duran
  7 días).
- Las variables de entorno de Render llegan también al build como
  argumentos de Docker. No declarar nunca un `ARG` con un secreto.
- Para cambiar `DATABASE_URL`: *Environment* → *Save and deploy*.
  *Save only* no la aplica hasta el siguiente despliegue.

## 27/10/2026 · primer despliegue (`6fd5433`, PR #4)

**Qué se hizo.** Web Service `epf-spain` en Render (Docker, Frankfurt,
plan gratuito), con `DATABASE_URL` del *pooler* de Neon, *Health Check
Path* `/health` y *Auto-Deploy* en *Off*. La URL del gancho, en los
secrets de Actions como `RENDER_DEPLOY_HOOK_URL`. Al fusionar el PR, los
dos trabajos en verde y el gancho llamado con el commit comprobado.

**Qué se rompió.** Nada: el primer despliegue salió a la primera.

**Lo que podía haberse roto:**

- *Auto-Deploy* viene en *On Commit* al crear el servicio. Si se queda
  así, cada push despliega dos veces: una por Render y otra por el gancho.
- En el primer despliegue no hay versión anterior. Si `/health` hubiera
  fallado, el servicio se habría quedado sin nada.
- Al fusionar un PR con *squash*, GitHub propone como título el nombre de
  la rama («Ci/deploy (#4)»). Se corrige a mano antes de fusionar.
- Render pone `PORT=10000` y pide escuchar en `0.0.0.0`. `web.py` ya lo
  hacía, y se probó en local el 26/10 con la imagen de producción.

## 28/10/2026 · la URL desde fuera

**Qué se comprobó.** `https://epf-spain.onrender.com/health` desde el
móvil, con datos: responde `{"status":"ok"}`, con el certificado válido.
Por HTTP redirige a HTTPS (301). Con el servicio dormido, la primera
respuesta tarda alrededor de un minuto.

**Qué se rompió.** Nada.

## 02/11/2026 · el gancho, al entorno `production`

**Qué se hizo.** Entorno `production` en GitHub, con *Deployment
branches* limitado a `main`. `RENDER_DEPLOY_HOOK_URL` pasa del
repositorio al entorno, y el trabajo `desplegar` lo declara con la URL
del servicio. El paso del gancho falla si la URL llega vacía, en vez de
saltarse en verde.

**Qué se rompió.** Nada.

**Lo que podía haberse roto:**

- Un secreto no se puede volver a leer en GitHub: la URL del gancho se
  copia otra vez de Render (*Settings* → *Deploy Hook*).
- Si el repo pasara a privado, el plan gratuito deja de aplicar los
  entornos: `desplegar` se quedaría sin el gancho y ahora saldría en rojo.

## 04/11/2026 · el esquema, en Neon (migraciones 0001-0003)

**Qué se hizo.** Las tres primeras migraciones (`schema_migration`,
`source`, `indicator` y `observation`; las fuentes y los indicadores; la
vista `spot_price_hourly`), aplicadas en la rama `production` de Neon,
que estaba vacía, con el `psql` del contenedor `db` y la cadena directa
(`DATABASE_URL_DIRECT`, solo en el `.env` local). Antes, probadas desde
cero en el Postgres 18 del `compose`, con los datos del archivador del 1
al 5 de noviembre.

**Qué se rompió.** Nada: las tres entraron a la primera. Se aplicaron
15 segundos después de fusionar el PR #7, no antes como estaba previsto.
No tuvo efecto porque el servicio todavía no lee la base, pero en
adelante la migración va antes de fusionar: cuando el código use una
tabla nueva, desplegarlo sin ella rompe el servicio.

**Lo que podía haberse roto:**

- Por el *pooler* (el host con `-pooler`), las migraciones pueden fallar
  o quedarse a medias: va en modo *transaction* y no conserva el estado
  de sesión. Van siempre por la cadena directa.
- Sin `--single-transaction`, un error a mitad de fichero deja la base a
  medio migrar. Con él, `TABLE schema_migration;` dice exactamente qué
  ficheros han entrado.
- El servicio web no lee todavía la base: si el esquema estuviera mal,
  `/health` seguiría en verde. La comprobación es `TABLE schema_migration;`
  y `\dt` en Neon, no el despliegue.

## 10/11/2026 · el histórico, en Neon (migración 0004 y carga)

**Qué se hizo.** La `0004_history_omie_mibgas.sql` (los indicadores 6 y 7,
el precio de OMIE horario y cuartohorario, y el 8, el MIBGAS-ES Index; y la
vista `spot_price_hourly` con las dos fuentes), aplicada en la rama
`production` de Neon por la cadena directa, con `--single-transaction`.
Después, la carga del histórico con `cargar_historico.sql` (fuera del repo):
145.943 filas en 3 segundos, del 1 de enero de 2014 al 10 de noviembre de
2026 en precio y del 17 de diciembre de 2015 al 8 de noviembre de 2026 en
gas. Antes, lo mismo en una base local desde cero (`historico`, en el
`compose`). Esta vez la migración va **antes** de fusionar, como se apuntó
el 04/11: el PR de `feat/historical-load` todavía no existe.

**Qué se rompió.** Nada. En Neon salen los mismos recuentos que en local,
112.728 horas seguidas sin ninguna incompleta, ningún día de gas de menos
y la misma suma de control de todos los valores (10.417.389,20). La base
ocupa 22 MB.

**Lo que podía haberse roto:**

- La 0004 rehace la vista con `CREATE OR REPLACE VIEW`, que solo deja
  añadir columnas por detrás. Si se hubiera cambiado el nombre o el tipo
  de una columna de la 0003, la migración habría fallado entera (y, por
  la transacción, sin dejar nada a medias).
- El CSV de la carga se genera fuera del repo y no está versionado. Para
  repetir la carga hay que regenerarlo con `cargar_historico.py` desde
  `historico/`; si OMIE republica un día, saldría una versión distinta.
- En Neon no hay todavía nada de lo archivado de ESIOS: la vista sale
  entera de OMIE. Cuando entre lo archivado, la vista usa ESIOS solo para
  las horas que OMIE no tenga.

## 11/11/2026 · festivos, calendario e índice, en Neon (migraciones 0005 y 0006)

**Qué se hizo.** La `0005_holiday_calendar.sql` (la tabla `holiday`, con
las fiestas laborales de cada comunidad de 2014 a 2027 según el BOE y los
feriados obligatorios de Portugal, y la vista `calendar_day`) y la
`0006_observation_hour_index.sql` (el índice sobre
`date_trunc('hour', period_start, 'UTC')` para la vista del precio),
aplicadas a las 13:50 en la rama `production` de Neon por la cadena
directa, cada una con `--single-transaction`. Antes de fusionar el PR de
`feat/holiday-calendar`, como se apuntó el 04/11. Antes, probadas desde
cero (0001-0006) en una base aparte del `compose` y encima de la base
local `historico`.

**Qué se rompió.** Nada. En Neon salen los mismos números que en local:
3.366 filas en `holiday` (3.192 de España y 174 de Portugal), y 5.113
días en `calendar_day`, con 28 cambios de hora y 121 festivos nacionales.
La consulta de un día de precio usa el índice nuevo y tarda 2 ms. Son 96
filas de OMIE: en Neon no hay nada archivado de ESIOS. La base ocupa
25 MB (22 MB antes).

**Lo que podía haberse roto:**

- En `cmd`, el `sh -c` va con comillas dobles. `$DATABASE_URL_DIRECT` va
  sin comillas dentro del `sh`: la cadena lleva `&` (`sslmode=require&…`),
  pero al expandir una variable `sh` no vuelve a interpretar el `&`.
- La 0005 no se puede aplicar dos veces: falla en el `CREATE TABLE
  holiday` y, por la transacción, no deja nada a medias.
- Los festivos de 2028 no están. Hace falta una migración nueva en cuanto
  salga su BOE (hacia octubre de 2027), antes de que D+7 caiga en 2028.
  `calendar_day` termina el 31/12/2027 y no inventa días.

**Qué se rompió al fusionar: el gancho de Render, 27 minutos colgado.**
Al fusionar el PR #10 (`fe228db`), `comprobaciones` pasó en 16 s, pero en
`desplegar` el paso *Llamar al gancho de Render* empezó a las 13:54 y
terminó en rojo a las 14:21 (intento 1 de la ejecución 43024319754). El
error: `Process completed with exit code 22`, el código de `curl --fail`
cuando el servidor responde con un error HTTP. La línea del log:
`curl: (22) The requested URL returned error: 520`. El 520 no lo da
Render, sino Cloudflare, que va delante: significa que el servidor de
detrás devolvió algo que Cloudflare no entendió o cortó la conexión. La
respuesta llegó a los 27 minutos. Mientras,
el panel de Render se quedaba en *Loading* y su página de estado decía
*All Systems Operational*. Hacia las 14:20 volvió el panel. Con *Re-run
failed jobs* (intento 2), el gancho respondió en 1 s a las 14:27, y
`/health` dio 200. La base no se vio afectada: las migraciones ya estaban
en Neon desde las 13:50.

**Lo que podía haberse roto:**

- Ni el `curl` tenía `--max-time` ni el trabajo `timeout-minutes`. Si
  Render no hubiera contestado nunca, `desplegar` habría esperado hasta
  6 horas (el límite de GitHub) y, por el `concurrency`, los despliegues
  de detrás se habrían quedado en cola todo ese tiempo. Arreglado el
  16/11 (entrada de abajo).
- La página de estado de Render no sirve para saber si el fallo es suyo:
  decía que todo iba bien con el panel caído.

## 16/11/2026 · la CI, como mucho 5 minutos

**Qué se hizo.** `timeout-minutes: 5` en los dos trabajos de `ci.yml`
(hoy tardan 16 y 4 s) y, en el `curl` del gancho, `--max-time 60
--retry 2 --retry-all-errors`: un minuto por intento y dos reintentos.
Los tres intentos, con sus esperas, caben en los 5 minutos.
`--retry-all-errors` hace falta por el 520 del 11/11: `--retry` solo
reintenta si no hay respuesta o con un 408, 429, 500, 502, 503 o 504, y
probado en local contra un servidor que da 520, hace un solo intento.
Con la opción, hace los tres. Si el gancho vuelve a colgarse, el trabajo sale en rojo en
unos 3 minutos y se relanza a mano con *Re-run failed jobs*, como el
11/11.

**Qué se rompió.** Nada.

**Lo que podía haberse roto:**

- Si Render recibe la petición pero la respuesta no llega, `curl`
  reintenta y Render encola dos despliegues del mismo commit. No hace
  daño: el segundo despliega la misma imagen.
- Con `--retry-all-errors` también se reintenta un error que no se va a
  arreglar solo, como un 404 si la URL del gancho está mal. Cuesta 3 s
  de más (las esperas de 1 y 2 s) y el trabajo sale en rojo igual.
- Con el tope, un `docker build` lento (sin caché, con una dependencia
  nueva pesada) podría pasar de 5 minutos y poner `comprobaciones` en
  rojo sin que haya nada mal. Si pasa, se sube el tope de ese trabajo,
  no se quita.

## 18/11/2026 · días completos, en Neon (migración 0007)

**Qué se hizo.** La `0007_spot_price_day.sql` (la vista `spot_price_day`:
una fila por día de Madrid con las horas que tiene, 23, 24 o 25, las que
tienen precio y las completas, y `complete` solo si lo están todas; es la
regla 5, un día incompleto no se publica), aplicada el 18/11 en la rama
`production` de Neon por la cadena directa, con `--single-transaction`.
Antes de fusionar el PR de `test/dst-utc`, como la 0005 y la 0006. Antes,
probada en el Postgres de usar y tirar de los tests (72 en verde) y
encima de la base local `historico`, dentro de una transacción deshecha:
5 ms por día y 160 ms los doce años, con el índice de la 0006.

**Qué se rompió.** Nada. `schema_migration` llega a `0007`. Antes de hoy
hay 7 días incompletos, del 11/11 al 17/11: el precio cargado en Neon
llega hasta el 10/11. Del 1/1/2014 al 10/11/2026 no hay ninguno, igual
que en local.

**Lo que podía haberse roto:**

- La 0007 no se puede aplicar dos veces: falla en el `CREATE VIEW` y, por
  la transacción, no deja nada a medias.
- `spot_price_day` depende de `spot_price_hourly` y de `calendar_day`.
  Una migración futura que cambie una de las dos con `CREATE OR REPLACE
  VIEW` solo puede añadir columnas por detrás; para quitar o renombrar
  una, Postgres obliga a borrar y volver a crear también esta.
- `calendar_day` termina el 31/12/2027, y esta vista también: un día de
  2028 no tendría fila y no saldría como hueco. Se arregla con la
  migración de festivos de 2028.
- Mientras no se cargue el precio desde el 11/11, esos días salen
  incompletos. Es lo correcto: no hay precio. El servicio todavía no
  publica nada a partir de esta vista.

## 23/11/2026 · los tests, en la CI

**Qué se hizo.** `comprobaciones` instala el grupo `dev` del
`pyproject.toml` (`pip install -e ".[dev]"`, con la caché de pip de
`setup-python`), baja `postgres:18` en su propio paso y pasa `pytest -ra`
entre ruff y la imagen. Los 72 tests corren contra el Postgres de usar y
tirar de `tests/conftest.py`, con el Docker que ya trae el runner. Antes,
en local, 72 en verde en 3,4 s, y también en un clon limpio con un
entorno nuevo. Un test en rojo para el despliegue: `desplegar` necesita
`comprobaciones`.

**Qué se rompió.** Nada. En el PR #13, `comprobaciones` en verde en 54 s
(antes, 16 s): `pip install` 9 s, `docker pull postgres:18` 6 s, `pytest`
6 s (72 en verde en 4,1 s, Python 3.13.18) y la imagen 8 s. Era la primera
ejecución, sin caché de pip: al final la guardó (32 MB, 10 s). Muy lejos
del tope de 5 minutos.

**Lo que podía haberse roto:**

- Los tests dependen de Docker Hub: si no se puede bajar `postgres:18`,
  `comprobaciones` sale en rojo y no se despliega, aunque el código esté
  bien. Se relanza con *Re-run failed jobs*.
- `postgres:18` es una etiqueta que se mueve: cada versión menor nueva
  entra sola en los tests, igual que en el `compose`. Si un test rompe sin
  haber cambiado nada, mirar primero qué versión bajó el paso.
- En la CI, `zoneinfo` usa la base de zonas de Ubuntu; en Windows, el
  paquete `tzdata`. Si algún año cambian las reglas de Europe/Madrid,
  pueden no coincidir hasta que se actualicen las dos.
- La descarga de la imagen y la instalación alargan el trabajo. Con el
  tope de 5 minutos, si un día pasa de ahí sin estar colgado, se sube el
  tope, no se quita.

## 25/11/2026 · lo archivado de ESIOS, en Neon (`epf-ingest`, PR #14)

**Qué se hizo.** `epf-ingest ..\archivador_luz\datos`, con el código del
PR #14, en la rama `production` de Neon por la cadena directa, después de
`git pull` en el archivador (último commit, `e82d17c`, el de las 10:10
UTC del 25/11). Se cargó la carpeta entera, no solo desde el 11/11: en
Neon no había nada de ESIOS. **190 ficheros, 8.095 filas nuevas, ninguno
con error**; otra vez, 0 nuevas (26 s, una transacción por fichero). Luego
`comprobar_carga_neon.sql`, que hace el `ANALYZE observation`:

- Previsiones de demanda, eólica y solar: 1.129 filas cada una, del 11/10
  al 26/11, de 47 descargas. Precio cuartohorario: 4.708 filas, del 8/10
  al 25/11, de 49.
- `spot_price_day`, del 11/11 al 24/11: 14 días de 14 completos. Los 7
  incompletos del 18/11 (del 11 al 17) ya no lo son.
- Incompletos antes de hoy en todo el histórico: 0.

`/health`, 200 (12 s: el servicio estaba dormido).

**Qué se rompió.** Nada.

**Dónde corre cada día.** Hasta hoy, en ningún sitio: el Web Service
gratuito de Render solo sirve peticiones. Un paso más en el workflow del
archivador, `Cargar en Neon`, después de guardar en el repo: instala el
paquete desde `main` y pasa a `epf-ingest` los ficheros de los últimos
días (por el nombre, que es la fecha). Desde aquí, 19 ficheros en 3 s.
La cadena, en el secret `NEON_DATABASE_URL` del archivador.

**Lo que podía haberse roto:**

- Si Neon no responde, el paso sale en rojo, pero lo archivado ya está en
  el repo: la ejecución siguiente vuelve a pasar los ficheros de esos días
  y no duplica nada. Si pasan más de tres días, se relanza a mano sobre la
  carpeta entera.
- El paso instala lo que haya en `main`: un cambio que rompa `epf-ingest`
  se nota en el archivador, no en el despliegue. Los reintentos y la
  completitud del día son de la S9.
- Las ejecuciones del archivador ganan unos segundos (instalar el paquete
  y conectar): revisar a final de mes el gasto de Actions.

## 09/12/2026 · previsiones completas, en Neon (migración 0008), y `epf-check`

**Qué se hizo.** La `0008_forecast_day.sql` (la vista `forecast_day`: una
fila por día de Madrid y previsión, con las horas que tiene y las que trae
la mejor descarga anterior al cierre de las 12:00 del día anterior;
`complete` solo si las trae todas), aplicada el 09/12 en la rama
`production` de Neon por la cadena directa, en una sola transacción. Antes
de fusionar el PR, como la 0007. Antes, probada en el Postgres de usar y
tirar de los tests (131 en verde) y en otro con todo lo archivado
cargado (246 ficheros, 10.447 filas): 7 ms para siete días.

**Qué se rompió.** Nada. `schema_migration` llega a `0008`. Demanda,
eólica y solar, del 11/10 al 10/12: 61 días de 61 completos en cada una.
`epf-check` contra Neon y la carpeta del archivador a las 14:49: todo
completo, código 0.

**Lo que podía haberse roto:**

- La 0008 no se puede aplicar dos veces: falla en el `CREATE VIEW` y, por
  la transacción, no deja nada a medias.
- `forecast_day` depende de `calendar_day`, que termina el 31/12/2027:
  desde el 31/12/2027 a las 11:35, `epf-check` sale en rojo con «el día
  no está en calendar_day». Se arregla con la migración de festivos de
  2028.
- El paso `Comprobar` del archivador instala `epf-check` desde `main`: si
  se sube antes de fusionar este PR, sale en rojo en cada ejecución
  (`epf-check: command not found`).

## 15/12/2026 · v0.1.0: la previsión ingenua, publicada cada día (PR #16)

**Qué se hizo.** El PR #16, fusionado con *squash* (`b5a50aa`), con
`comprobaciones` y `desplegar` en verde. El secret `NEON_DATABASE_URL` (la
cadena del *pooler*, la misma de Render), en el entorno `production`,
porque `publicar` lo declara. Después, el archivador (`c727ca9`), que
desde aquí baja el `marginalpdbc` de OMIE cada día y lo carga con
`epf-ingest`: el bot guardó del 9 al 16 dic, los ocho días enteros
(`dff7098`). La primera publicación, a mano desde *Run workflow*
(`664039e`, a las 16:53): la previsión del jue 17 al mar 22, en la página
y en `/api/prevision`, y cuadra con el bruto de OMIE del 10 dic. La
etiqueta `v0.1.0` apunta a `b5a50aa`, y la *release* se publicó a las
17:07.

**Qué se rompió.** El despliegue, nada. El lanzamiento del día, sí: las
dos ejecuciones programadas de `publicar` del 15 (18:15 y 20:45) no
salieron a su hora. GitHub las lanzó el 16 a las 09:02 y a las 09:59,
con 13-15 h de retraso. Las dos salieron en verde: la primera escribió la
previsión del 16 (`8133979`) y la segunda no tenía nada nuevo. No se
perdió nada porque la del 15 ya estaba publicada a mano, y la previsión
del 16 es la misma a las 09:02 que a las 18:15 (solo usa precios ya
conocidos). Pero el error del día solo aparece cuando corre `publicar`
después de la carga de las 17:29. Y si una ejecución del día D llega
pasada la medianoche, la previsión de D se pierde: la del día siguiente
ya se escribe con fecha D+1.

**Por qué.** Es lo mismo que pasó con el archivador el 09/10: el
`schedule` de GitHub no garantiza la hora. Aquel día llegó con 5-7 h de
retraso, y por eso el archivador lo lanza cron-job.org. `publicar` se
dejó solo con el `schedule`. Puede que influyera que el `cron` se acababa
de añadir (el PR se fusionó a las 16:36). No llegó a saberse: el 16, la
ejecución de las 18:15 la lanzó cron-job.org (ver el arreglo), y a las
18:20 el `schedule` de esa hora aún no había salido. Para el arreglo da
igual.

**Arreglo.** Dos trabajos en cron-job.org, a las 18:15 y a las 20:45 de
Madrid, que lanzan `publicar` por la API, igual que el archivador. Los
`schedule` se quedan de respaldo. Dos lanzamientos seguidos no hacen daño:
la previsión se escribe una sola vez al día y `concurrency` las pone en
fila. Probado el 16: el trabajo de las 18:15 lanzó `publicar` a las
18:15:25, que salió en verde en 30 s, y el primer error se guardó a las
18:15:50 (`97c938f`).

**Lo que podía haberse roto:**

- **El orden:** primero el proyecto y luego el archivador. El paso
  `Cargar en Neon` del archivador instala `epf-ingest` desde `main`: sin
  el PR fusionado, no conoce OMIE y sale en rojo.
- **Cada publicación es un despliegue:** el bot guarda en `main` y llama
  al gancho de Render, hasta dos veces al día. Si el despliegue falla, la
  página se queda con la versión anterior. `publicar` sale en verde igual
  (el gancho no espera), así que hay que mirar *Deploys* en Render.
- **El bot escribe en `main`:** antes de crear una rama en local, toca
  hacer `git pull --ff-only`. Si no, el PR sale de un `main` atrasado.
- **Los festivos:** la ingenua semanal no los trata. El vie 25 dic copia
  el vie 18; el 1 ene copia el 25 dic; el mié 6 ene, el 30 dic; y el vie 8
  ene, el 1 ene. Saldrá un error grande esos días, y es lo que hace la
  referencia.

## 16/12/2026 · v0.2.0: la ingenua con calendario (PR #18)

**Qué se hizo.** El PR #18, fusionado con *squash* a las 16:06 (`0c7d27b`),
con la CI en verde. La primera publicación, a mano desde *Run workflow* a
las 16:07 (`7459d28`): `publicado/calendario/2026-12-16.json`, versión
0.2.0, del vie 18 al mié 23, los seis días con la regla semanal, porque no
hay festivos nacionales en esa semana. Sale igual que la semanal del 16,
que no se tocó. La página, en v0.2.0 y con «ingenua con calendario», y
`/api/ingenua` da la semanal. La etiqueta `v0.2.0` apunta a `0c7d27b`, y
la *release* se publicó a las 16:14. A las 18:15, cron-job.org lanzó
`publicar` y salió el primer error (`97c938f`): el jue 17, previsto el 15 a
dos días, con un MAE de 15,34 €/MWh y un rMAE de 1,000.

**Qué se rompió.** Nada.

**Lo que podía haberse roto:**

- **`errores.json` cambia de forma:** cada previsión lleva `metodo` y
  `mae_ingenua`, y el resumen lleva `mae_ingenua` y el rMAE con tres
  decimales. Solo lo lee la página, que cambió en el mismo PR. Quien lea
  `/api/errores` con la forma de la v0.1.0 se rompe.
- **Hasta el 24 dic, las dos dan lo mismo:** el rMAE sale 1,000 por
  construcción. La primera previsión que se separa de la semanal es la del
  vie 18 (el 25 dic, ×0,85 sobre el 18), y su error sale el 24 dic a las
  18:15.
- **Los festivos de 2028:** la migración 0005 llega hasta 2027. Sin la de
  2028, la previsión del 25 dic 2027 deja el 1 ene 2028 sin prever, con el
  motivo, y `publicar` sale en rojo.
- **La hora del bot:** entre las 18:10 y las 18:25 y entre las 20:40 y las
  20:55, el bot escribe en `main`. Si se fusiona a esas horas, una de las
  dos escrituras choca. Se fusionó a las 16:06.

## 16/12/2026 · v0.3.0: todo lo previsto contra lo real (PR #20)

**Qué se hizo.** El PR #20, fusionado con *squash* a las 19:06 (`4d5d9aa`),
con la CI y el despliegue en verde (de 19:07:02 a 19:08:03). La primera
publicación, a mano desde *Run workflow* a las 19:07:51 (`fed1c3f`):
`errores.json` con la forma nueva (con `semanas`, `versiones`, `peores` y
`meses`, y sin las horas) y el primer fichero del detalle,
`publicado/errores/2026-12.json`. En la página, en v0.3.0, las cuatro vistas
del histórico: la semana del 14 dic, el jue 17 hora a hora, el mapa de
diciembre y los peores días. `/api/errores/2026-12` da el detalle (lo
previsto para el 17 a las 00:00, 202,06, lo del 10 dic) y un mes con un
nombre raro da 404.

**Qué se rompió.** Nada. `publicar` se lanzó antes de que acabara el
despliegue de la CI, así que Render desplegó dos veces seguidas. La última
ya llevaba los datos.

**Lo que podía haberse roto:**

- **`/api/errores` cambia de forma otra vez:** los días ya no llevan las
  horas del precio real. Quien las lea tiene que ir a
  `/api/errores/AAAA-MM`.
- **La página nueva con el `errores.json` viejo:** entre el despliegue del
  PR y la primera publicación, el detalle del día no existía. La página lo
  dice («todavía no está publicado») en vez de romperse. Probado en local
  antes de subirlo.
- **El tamaño:** el mapa de calor son unas 750 casillas; la página va
  comprimida (`GZipMiddleware`). El fichero del mes en curso se reescribe
  cada día, y a principio de mes aparece uno nuevo.
- **Nada se recorta:** los errores se rehacen desde la primera previsión en
  cada ejecución. Si un día el cálculo tarda demasiado, la salida es
  guardar los meses cerrados, no recortar el histórico.

## 23/12/2026 · el refactor, una sola capa de acceso (PR #23)

**Qué se hizo.** El PR #23, fusionado con *squash* a las 10:24:51 (`3fab6c4`),
con la CI en verde, y el servicio *Live* en Render a las 10:25:53: 1 min 2 s de
la fusión al despliegue. Unos 5 minutos en total, con el cronómetro. Es un
refactor: la conexión y las consultas pasan a `db.py`, las series se describen
una vez en `series.py` y `errors_docs` se parte en dos. La versión sigue siendo
la 0.3.0, porque lo que se publica no cambia ni un byte. `/health` responde 200.
`publicar`, lanzado a mano a las 10:30, en verde y sin nada nuevo que escribir.
El archivador, con el código nuevo en las ejecuciones de las 11:10 y las 11:35,
las dos en verde.

**Qué se rompió.** Nada.

**Lo que podía haberse roto:**

- **El archivador instala `epf-spain` desde `main`:** el refactor le llega en
  su siguiente ejecución, sin pasar por Render. Se fusionó 45 minutos antes de
  la de las 11:10. Si la carga hubiera fallado, los datos del día no se
  perdían: se guardan en su repo antes de instalar el paquete.
- **Lanzar el archivador a mano antes de las 11:00** no pierde nada, pero
  apunta tres huecos falsos en su registro, porque ESIOS aún no ha publicado
  las previsiones de mañana. Por eso se esperó a la ejecución de las 11:10.
- **Sin probar todavía:** `publicar` no escribió una previsión nueva, porque la
  del 23 ya estaba. La primera con este código es la del 24.
