# Cambios

Versiones con [SemVer](https://semver.org/lang/es/). Mientras el número
empiece por 0, el sistema está en construcción: la 1.0 llegará cuando cumpla
entero el párrafo del README (bate a la ingenua, se compara con LEAR con
Diebold-Mariano y publica intervalos evaluados).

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
