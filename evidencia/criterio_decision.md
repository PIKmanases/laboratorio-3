# Criterio de decisión (escrito ANTES de correr la comparación)

Este archivo se versiona en un commit anterior a cualquier resultado. Si el criterio hubiera que
cambiarlo después de ver los números, el cambio se documentaría aparte, con su motivo.

## 1. Qué se compara

Base: `inclusionai/ling-3.0-flash` · prompt `v1` · salida estructurada por `function_calling` ·
temperatura 0 · 3 intentos de extracción. **Un solo factor cambia por vez:**

| Factor | Configuraciones |
|---|---|
| **Modelo** (todo lo demás igual a la base) | `inclusionai/ling-3.0-flash` (base) · `deepseek/deepseek-v4.1-flash-1017` · `mistralai/mistral-nemo` · `z-ai/glm-5.3-flash` · `google/gemini-2.5-flash-lite` |
| **Método de salida estructurada** (modelo base) | `function_calling` (base) · `json_schema` |

Seis configuraciones en total. No se combinan factores (p. ej. otro modelo con `json_schema`): no se
probó y no se va a afirmar nada sobre esa combinación.

## 2. Cómo se eligieron los modelos (OpenRouter, listado público `GET /models`, 1 dic 2026)

Requisitos indispensables: admiten **tool calling o structured outputs** (`supported_parameters`),
entrada y salida **≤ US$ 0.50 por millón de tokens**, texto, contexto ≥ 32 k (el prompt pesa ~6 k
tokens), sin sufijo `:free` (límites de tasa que falsean la latencia) ni `:batch` (diferido). Pasan 96
modelos. Prioridad a los ya elegidos en el proyecto: `ling-3.0-flash` (base) y `deepseek-v4.1-flash`
(el "mayor" del README). El resto, por precio bajo y variedad de familias: `mistral-nemo` (el más barato
de uso general), `glm-5.3-flash` (otra familia, barato) y `gemini-2.5-flash-lite` (el extremo caro del
presupuesto: comprueba si pagar ~5x más compra calidad). Se descartó `qwen3.7-flash` (sin structured
outputs) y los `:batch`/`contributor`. Precio publicado (USD por millón, entrada/salida): ling 0.021/0.063 ·
deepseek 0.020/0.200 · nemo 0.029/0.030 · glm 0.036/0.082 · gemini-lite 0.100/0.400.

## 3. Condiciones iguales

Mismo commit; mismos conjuntos (`dev` 84 + `propios` 68 = 152 casos, con su hash registrado); mismo
prompt (hash registrado); temperatura 0; mismos 8 casos en paralelo; `MENSAJE_LLM=false`; sin juez
(el mensaje sale de la plantilla determinista y es idéntico entre modelos para un mismo pedido, así que
el juez no discrimina entre ellos). **3 repeticiones** por configuración e conjunto, **intercaladas**
(ronda 1: todas las configuraciones; ronda 2: en orden inverso; ronda 3: en el orden original) para que
la hora del día y la carga de los proveedores no favorezcan siempre a la misma.

## 4. Qué se mide en cada eje

- **Calidad.** Principal: `pedido_exacto` (estado, líneas, total, fecha, sustituciones, pendientes y
  motivos, todo exacto) sobre los 152 casos, promedio de las 3 repeticiones. Diferencia contra la base
  con **intervalo de confianza 95 % por bootstrap pareado por caso** (10 000 remuestreos, semilla 0).
  De seguridad (no se compensan con la principal): `confirmacion_erronea` (confirmó un pedido que debía
  ir a revisión o no era pedido), `sin_datos_inventados`, `extraccion_valida` (el LLM produjo una
  salida estructurada válida sin caer al respaldo).
- **Latencia.** Por solicitud, de punta a punta (`latencia_total_s` de la traza). **Mediana y p95** sobre
  las 456 mediciones (152 x 3), no promedio de promedios; se reporta también la parte del LLM (`extraer`).
- **Costo.** USD por solicitud = tokens de entrada x precio de entrada + tokens de salida x precio de
  salida, con el precio publicado de ese modelo el día de la corrida (incluye los reintentos). Se
  reporta por 1 000 solicitudes y por **pedido correcto** (costo total / pedidos exactos). No incluye
  descuentos por caché ni facturación mínima del proveedor.

## 5. Regla de decisión (en este orden)

1. **Puertas** (quien no las pasa queda fuera): `extraccion_valida` ≥ 0.99; `confirmacion_erronea` ≤ 1.0 %
   de las solicitudes; `sin_datos_inventados` ≥ 0.97; latencia p95 ≤ 20 s (el cliente del LLM corta a
   los 30 s).
2. **Equivalencia de calidad.** Entre las que pasan, son equivalentes a la mejor las que están a **≤ 2.0
   puntos** de su `pedido_exacto`. (2.0 sale de la variabilidad medida entre corridas idénticas: desv.
   0.7–1.7 puntos; menos que eso no se distingue del ruido.)
3. **Entre las equivalentes gana la de menor costo por solicitud.** Si dos difieren en menos de 20 %
   de costo, gana la de menor latencia p95.
4. **No se cambia la base por poco.** Un reemplazo se adopta solo si (a) ahorra ≥ 20 % de costo por
   solicitud con calidad equivalente, o (b) mejora `pedido_exacto` con un IC 95 % que excluye 0. Si no,
   se queda la base.
5. El método `json_schema` compite con la misma regla.

## 6. Conjunto de reserva

`eval/casos_reserva.jsonl` (ids `R...`) se escribió ANTES de la comparación, con esperado independiente
del sistema, y no se usa para decidir. **Se corre UNA sola vez, con la configuración ganadora, después de
decidir.** Su resultado se reporta tal cual y no cambia la decisión. Alarma: si queda más de 5 puntos
por debajo del resultado combinado de dev+propios, se documenta como optimismo/sobreajuste de la
selección.

---

## Enmienda 1 (1 dic 2026, tras la prueba de humo y ANTES de medir calidad)

La prueba de humo (`humo.md`) mostró que `google/gemini-2.5-flash-lite` responde HTTP 400 a toda solicitud
con nuestro esquema, con `function_calling` y con `json_schema`. Es un fallo de compatibilidad, no de
calidad, y no se medió ningún resultado. Se sustituye por `anthropic/claude-haiku-5.5` (entrada 0.100 /
salida 0.500 USD por millón; cumple ≤ 0.50) en el mismo lugar: representar el extremo caro del
presupuesto. El resto del criterio no cambia. Configuraciones finales: `ling-fc` (base), `deepseek-fc`,
`nemo-fc`, `glm-fc`, `haiku-fc` y `ling-json`.
