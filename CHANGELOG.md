# Cambios

Versiones con [SemVer](https://semver.org/lang/es/). Mientras el número
empiece por 0, el sistema está en construcción: la 1.0 llegará cuando cumpla
entero el párrafo del README (bate a la ingenua, se compara con LEAR con
Diebold-Mariano y publica intervalos evaluados).

## 0.3.0 · 16 dic 2026

Todo lo previsto contra lo real, desde la primera previsión: los días malos se
quedan a la vista aunque las versiones nuevas acierten más.

- **Semana a semana:** el MAE de cada semana, el de la publicada y el de la
  ingenua semanal, con una marca donde empieza cada versión.
- **Un día cualquiera, hora a hora** (`/?dia=AAAA-MM-DD&h=2`): el precio
  real, el previsto con la antelación que se elija (de D+2 a D+7) y la
  ingenua semanal si previó otra cosa, con la zona entre lo real y lo previsto
  sombreada. Debajo, el sesgo del día y la peor hora.
- **El mes en un mapa de calor** (`/?mes=AAAA-MM`): una columna por día y una
  fila por hora, en azul si previó más barato y en rojo si más caro, con la
  media de cada hora del mes. Cada columna lleva a su día. Y la tabla del
  error de cada día del mes (antes, solo los últimos 14 días).
- **Los peores días** de todo el histórico, con su versión.
- **`errores.json` se queda en resumen:** sin las horas, y con `version` en
  cada previsión, `semanas`, `versiones`, `peores` y `meses`. El detalle hora
  a hora, lo real y lo previsto, va en `publicado/errores/<AAAA-MM>.json`, un
  fichero por mes (`/api/errores/AAAA-MM`): así el resumen no crece sin fin y
  solo cambia el fichero del mes en curso.

## 0.2.0 · 16 dic 2026

La primera previsión que no es la referencia: la ingenua, pero no tanto.

- **La ingenua con calendario, publicada cada tarde** en `publicado/calendario/`
  y en la página. Es la ingenua semanal con los festivos nacionales tratados:
  un festivo que copia un laborable vale ×0,85, y un laborable que copiaría un
  festivo copia el mismo día de hace dos semanas (o tres, si también fue
  festivo). Cada día dice qué copia y por qué. Medido con OMIE de 2014 a 2026:
  en esos días el MAE baja de 23,2 a 21,4 €/MWh (festivos) y de 24,8 a 18,2
  (los que copian un festivo); en el año, muy poco, porque son unos 16 días.
- **La ingenua semanal se sigue publicando** en `publicado/previsiones/`, y es
  la referencia: el rMAE divide el MAE de la publicada entre el suyo, sobre las
  mismas previsiones. Se aleja de 1 solo en los días con festivos.
- **`errores.json` cambia de forma:** cada previsión lleva `metodo` y
  `mae_ingenua`, y el resumen, `mae_ingenua`. La página enseña el error de la
  semanal debajo cuando no es el mismo, y `/api/ingenua` sirve la última
  semanal.

## 0.1.0 · 15 dic 2026

La primera versión publicada: la página deja de ser solo `/health`.

- **La previsión ingenua semanal de D+2 a D+7, publicada cada tarde** en
  <https://epf-spain.onrender.com>, con las seis horas más baratas de cada
  día. Cada previsión se escribe una sola vez, el día que se emite, en
  `publicado/previsiones/` (`epf-publish` y el workflow `publicar`).
- **El error de cada día previsto**, en cuanto se conoce su precio: el MAE
  por horizonte y el rMAE frente a la ingenua (1 por construcción), en
  `publicado/errores.json`. Los días sin previsión salen como huecos.
- **El precio de OMIE, cada día:** `epf-ingest` carga el `marginalpdbc` que
  baja el archivador y `epf-check` comprueba que está entero. Es el precio que
  se publica, citando la fuente; el de ESIOS no sale del sistema.
- Lo que ya había: el archivador de previsiones de ESIOS con su test de fuga,
  el histórico de OMIE y MIBGAS desde 2014, el calendario de festivos, la
  carga y la comprobación de completitud con alerta por correo, los tests con
  un Postgres de usar y tirar, y el despliegue continuo en Render con Neon.
