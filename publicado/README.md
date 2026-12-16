# Lo publicado

Lo que sirve la página, tal como lo escribe `epf-publish` cada tarde en el
workflow `publicar`. No se edita a mano.

- `previsiones/<D>.json`: la previsión emitida el día D (hora de Madrid) para
  D+2 a D+7. Se escribe una sola vez y no se toca más: el commit que la añadió
  dice cuándo se publicó. Cada día lleva sus horas (`inicio` en UTC, `hora` de
  Madrid y `precio` en €/MWh), las seis horas más baratas (`baratas`) y la
  media; o, si no se pudo prever, `horas: null` y el `motivo`.
- `calendario/<D>.json`: la ingenua con calendario emitida el día D, la
  previsión publicada desde la v0.2.0, con la misma forma y la `regla` de cada
  día. También se escribe una sola vez.
- `errores.json`: el resumen de todo el histórico. Para cada día previsto con
  su precio real ya conocido, su precio medio y el error (MAE, en €/MWh) de
  cada previsión publicada que lo cubría, con su horizonte y su versión, y el
  de la ingenua semanal; arriba, el resumen y el rMAE frente a la ingenua, el
  error de cada semana, desde cuándo se publica cada versión y los peores
  días.
- `errores/<AAAA-MM>.json`: el detalle de cada mes, hora a hora: el precio
  real y lo que previó cada previsión publicada.

Los errores se rehacen en cada ejecución a partir de las previsiones
guardadas, desde la primera: nada de lo publicado se borra ni se recorta.

**Fuente del precio:** OMIE ([omie.es](https://www.omie.es)), precio marginal
del mercado diario en el sistema español. Su aviso legal permite usar la
información pública citando la fuente. Las previsiones y los errores son
elaboración propia. No hay aquí ningún dato de ESIOS.
