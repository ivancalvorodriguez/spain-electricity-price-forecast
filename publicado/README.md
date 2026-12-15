# Lo publicado

Lo que sirve la página, tal como lo escribe `epf-publish` cada tarde en el
workflow `publicar`. No se edita a mano.

- `previsiones/<D>.json`: la previsión emitida el día D (hora de Madrid) para
  D+2 a D+7. Se escribe una sola vez y no se toca más: el commit que la añadió
  dice cuándo se publicó. Cada día lleva sus horas (`inicio` en UTC, `hora` de
  Madrid y `precio` en €/MWh), las seis horas más baratas (`baratas`) y la
  media; o, si no se pudo prever, `horas: null` y el `motivo`.
- `errores.json`: para cada día previsto con su precio real ya conocido, el
  precio real hora a hora y el error (MAE, en €/MWh) de cada previsión que lo
  cubría, con su horizonte; arriba, el resumen y el rMAE frente a la ingenua.
  Se rehace en cada ejecución a partir de las previsiones guardadas.

**Fuente del precio:** OMIE ([omie.es](https://www.omie.es)), precio marginal
del mercado diario en el sistema español. Su aviso legal permite usar la
información pública citando la fuente. Las previsiones y los errores son
elaboración propia. No hay aquí ningún dato de ESIOS.
