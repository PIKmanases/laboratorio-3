# Comparación de configuraciones (calidad, latencia, costo)

Generado 2026-12-01T10:46:53 · regla: `evidencia/criterio_decision.md` · 456 llamadas por configuración (152 casos x rondas)

## Calidad

| Configuración | pedido_exacto | desv. entre rondas | dev | propios | Δ vs base [IC 95 %] | extracción válida | sin inventar | confirmación errónea |
|---|---|---|---|---|---|---|---|---|
| ling-fc | 0.976 | 0.004 | 0.988 | 0.961 | — | 1.000 | 1.000 | 0.00% |
| deepseek-fc | 0.993 | 0.007 | 0.992 | 0.995 | +1.8 pts [-0.2, +4.2] | 1.000 | 1.000 | 0.00% |
| nemo-fc | 0.757 | 0.050 | 0.722 | 0.799 | -21.9 pts [-27.9, -16.2] | 0.928 | 0.963 | 0.00% |
| glm-fc | 0.961 | 0.007 | 0.960 | 0.961 | -1.5 pts [-3.5, +0.4] | 0.998 | 0.996 | 0.00% |
| haiku-fc | 0.954 | 0.007 | 0.968 | 0.936 | -2.2 pts [-5.5, +1.1] | 1.000 | 0.998 | 0.00% |
| ling-json | 0.980 | 0.009 | 0.970 | 0.993 | +0.4 pts [-1.8, +3.0] | 1.000 | 1.000 | 0.00% |

## Latencia (por solicitud, de punta a punta)

| Configuración | p50 (s) | p95 (s) | solo LLM p50 (s) | solo LLM p95 (s) |
|---|---|---|---|---|
| ling-fc | 5.36 | 16.28 | 5.21 | 16.18 |
| deepseek-fc | 3.48 | 8.75 | 3.05 | 7.64 |
| nemo-fc | 5.00 | 15.18 | 4.93 | 15.13 |
| glm-fc | 3.56 | 15.93 | 3.31 | 12.18 |
| haiku-fc | 3.65 | 8.44 | 2.97 | 7.00 |
| ling-json | 4.91 | 18.51 | 4.76 | 18.39 |

## Costo

| Configuración | USD/M entrada | USD/M salida | tokens/solicitud | USD por solicitud | USD por 1 000 | USD por pedido correcto |
|---|---|---|---|---|---|---|
| ling-fc | 0.021 | 0.063 | 6499 | 0.000167 | 0.167 | 0.000171 |
| deepseek-fc | 0.020 | 0.200 | 7014 | 0.000194 | 0.194 | 0.000195 |
| nemo-fc | 0.029 | 0.030 | 6528 | 0.000190 | 0.190 | 0.000250 |
| glm-fc | 0.036 | 0.081 | 7333 | 0.000282 | 0.282 | 0.000294 |
| haiku-fc | 0.100 | 0.500 | 8400 | 0.000935 | 0.935 | 0.000980 |
| ling-json | 0.021 | 0.063 | 4832 | 0.000131 | 0.131 | 0.000133 |

## Decisión (regla aplicada paso a paso)

- 1. Puertas: pasan ['ling-fc', 'deepseek-fc', 'glm-fc', 'haiku-fc', 'ling-json']; no pasan {'nemo-fc': ['extraccion_valida 0.928 < 0.99', 'sin_datos_inventados 0.963 < 0.97']}
- 2. Equivalencia: mejor pedido_exacto = 0.993; equivalentes a la mejor (≤ 2.0 puntos) = ['ling-fc', 'deepseek-fc', 'ling-json']
- 3-4. La base pasa las puertas; un reemplazo equivalente a la mejor exige ahorrar ≥ 20 % del costo sin ser peor que la base por más de 2 puntos (a), o mejorar con IC 95 % que excluya 0 (b). Evaluadas: [('deepseek-fc', 'ahorro -16%', '(a) False', '(b) mejora real False'), ('ling-json', 'ahorro 22%', '(a) True', '(b) mejora real False')]. Adoptables: ['ling-json']
-    Entre las adoptables, la más barata (a ≤ 20 % de ella, la de menor p95): ling-json

**Ganador: `ling-json`**

