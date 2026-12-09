-- Regla 5 para las previsiones D+1 (demanda, eólica y solar de ESIOS): lo mismo que
-- spot_price_day para el precio. Una fila por día de Madrid de calendar_day y por
-- previsión, también los días sin ningún dato (hours_present = 0): los huecos se
-- buscan con WHERE NOT complete.
--
-- Una previsión solo vale si se descargó antes del cierre del mercado diario, las
-- 12:00 de Madrid del día anterior: después, el dato ya no es point-in-time. Las
-- versiones posteriores no cuentan.
--
-- Cada descarga es una versión (published_at). El día está completo si alguna versión
-- anterior al cierre trae todas sus horas en punto (23, 24 o 25): la vista se queda
-- con la versión que más horas tiene y, si empatan, con la última. No mezcla horas de
-- versiones distintas. Los valores nulos no llegan aquí: observation.value es NOT NULL.
--
-- Como en la 0007, los límites del día se calculan con AT TIME ZONE 'Europe/Madrid',
-- que no depende de la zona de la sesión, y el LATERAL hace que cada día y previsión
-- lea solo sus filas, por la clave primaria (indicator_id, period_start, ...).
CREATE VIEW forecast_day AS
SELECT c.day,
       i.code                                AS indicator,
       c.hours,
       coalesce(v.hours_present, 0)          AS hours_present,
       coalesce(v.hours_present = c.hours, false) AS complete,
       v.published_at
FROM calendar_day c
CROSS JOIN indicator i
LEFT JOIN LATERAL (
    SELECT o.published_at,
           count(*) AS hours_present  -- distintas: published_at va en la clave
    FROM observation o
    WHERE o.indicator_id = i.id
      AND o.period_start >= c.day::timestamp AT TIME ZONE 'Europe/Madrid'
      AND o.period_start < (c.day + 1)::timestamp AT TIME ZONE 'Europe/Madrid'
      AND o.period_start = date_trunc('hour', o.period_start, 'UTC')
      AND o.published_at < (c.day - 1 + time '12:00') AT TIME ZONE 'Europe/Madrid'
    GROUP BY o.published_at
    ORDER BY count(*) DESC, o.published_at DESC
    LIMIT 1
) v ON true
WHERE i.code IN ('demand_forecast', 'wind_forecast', 'solar_forecast');

INSERT INTO schema_migration (version) VALUES ('0008');
