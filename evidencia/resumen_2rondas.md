# Comparación de configuraciones (calidad, latencia, costo)

Generado 2026-12-01T10:46:58 · regla: `evidencia/criterio_decision.md` · 304 llamadas por configuración (152 casos x rondas)

## Calidad

| Configuración | pedido_exacto | desv. entre rondas | dev | propios | Δ vs base [IC 95 %] | extracción válida | sin inventar | confirmación errónea |
|---|---|---|---|---|---|---|---|---|
| ling-fc | 0.974 | 0.000 | 0.988 | 0.956 | — | 1.000 | 1.000 | 0.00% |
| deepseek-fc | 0.997 | 0.005 | 0.994 | 1.000 | +2.3 pts [+0.0, +4.9] | 1.000 | 1.000 | 0.00% |
| nemo-fc | 0.783 | 0.028 | 0.750 | 0.824 | -19.1 pts [-25.0, -13.5] | 0.944 | 0.967 | 0.00% |
| glm-fc | 0.964 | 0.005 | 0.958 | 0.971 | -1.0 pts [-3.6, +2.0] | 1.000 | 0.993 | 0.00% |
| haiku-fc | 0.951 | 0.005 | 0.964 | 0.934 | -2.3 pts [-5.9, +1.3] | 1.000 | 0.997 | 0.00% |
| ling-json | 0.980 | 0.009 | 0.970 | 0.993 | +0.7 pts [-1.6, +3.3] | 1.000 | 1.000 | 0.00% |

## Latencia (por solicitud, de punta a punta)

| Configuración | p50 (s) | p95 (s) | solo LLM p50 (s) | solo LLM p95 (s) |
|---|---|---|---|---|
| ling-fc | 5.38 | 15.31 | 5.21 | 15.07 |
| deepseek-fc | 3.53 | 8.23 | 3.10 | 7.32 |
| nemo-fc | 5.40 | 14.59 | 5.28 | 14.54 |
| glm-fc | 3.29 | 8.56 | 2.90 | 8.13 |
| haiku-fc | 3.22 | 6.45 | 2.74 | 5.54 |
| ling-json | 4.91 | 18.51 | 4.76 | 18.39 |

## Costo

| Configuración | USD/M entrada | USD/M salida | tokens/solicitud | USD por solicitud | USD por 1 000 | USD por pedido correcto |
|---|---|---|---|---|---|---|
| ling-fc | 0.021 | 0.063 | 6488 | 0.000166 | 0.166 | 0.000171 |
| deepseek-fc | 0.020 | 0.200 | 7016 | 0.000193 | 0.193 | 0.000194 |
| nemo-fc | 0.029 | 0.030 | 6408 | 0.000186 | 0.186 | 0.000238 |
| glm-fc | 0.036 | 0.081 | 7329 | 0.000283 | 0.283 | 0.000293 |
| haiku-fc | 0.100 | 0.500 | 8447 | 0.000941 | 0.941 | 0.000990 |
| ling-json | 0.021 | 0.063 | 4832 | 0.000131 | 0.131 | 0.000133 |

## Decisión (regla aplicada paso a paso)

- 1. Puertas: pasan ['ling-fc', 'deepseek-fc', 'glm-fc', 'haiku-fc', 'ling-json']; no pasan {'nemo-fc': ['extraccion_valida 0.944 < 0.99', 'sin_datos_inventados 0.967 < 0.97']}
- 2. Equivalencia: mejor pedido_exacto = 0.997; equivalentes a la mejor (≤ 2.0 puntos) = ['deepseek-fc', 'ling-json']
- 3-4. La base pasa las puertas; un reemplazo equivalente a la mejor exige ahorrar ≥ 20 % del costo sin ser peor que la base por más de 2 puntos (a), o mejorar con IC 95 % que excluya 0 (b). Evaluadas: [('deepseek-fc', 'ahorro -16%', '(a) False', '(b) mejora real False'), ('ling-json', 'ahorro 21%', '(a) True', '(b) mejora real False')]. Adoptables: ['ling-json']
-    Entre las adoptables, la más barata (a ≤ 20 % de ella, la de menor p95): ling-json

**Ganador: `ling-json`**

