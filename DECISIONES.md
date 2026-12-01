# Decisiones de diseño

Registro breve de decisiones que no se deducen del código. Cada una dice qué se decidió y por qué.

## Pipeline (`src/novapedidos/pipeline.py`)

`interpretar(solicitud, deps) -> PedidoResponse` solo conecta piezas, sin reglas de negocio.
Orden: buscar cliente -> `extraer` -> fuera de alcance -> `resolver` -> `calcular` ->
`generar_mensaje` -> `construir_respuesta`.

- **Dependencias inyectadas** (`Dependencias`: datos, extractor, redactor), creadas una vez al arrancar.
- **Cliente primero.** Un `cliente_id` desconocido lanza `ClienteNoEncontrado` (la API lo traducirá a 404)
  antes de llamar al LLM: no se gastan tokens. Tampoco se enmascara con el pedido de respaldo.
- **`Decimal` hasta el final.** `calcular` devuelve un `Calculo` con `Decimal`; `a_pedido` es el único
  punto que convierte a `float`, y `construir_respuesta` revalida con Pydantic: si algo quedó mal,
  falla en el servidor y no en el cliente.
- **Metadatos aparte.** `interpretar_con_metadatos` devuelve `Resultado(respuesta, metadatos)`.
  `Metadatos` (tokens de entrada/salida sumando reintentos, intentos, latencia total y por etapa,
  versión del prompt, modelo, `extraccion_fallida`) es para MLflow y logs; no está en la respuesta.
- **Preparado para MLflow.** Cada etapa es una función (`extraer`, `resolver`, `calcular`,
  `generar_mensaje`): bastará un `@mlflow.trace` por función. Aún no se agrega la dependencia en código.
- `PedidoResponse` es un alias de `Pedido` (misma forma que `esperado` del dev set).
- `servicio.procesar` se conserva y delega en el pipeline.

## Casos borde

1. **Pedido sin líneas ni pendientes** (p. ej. pidió y luego quitó todo, o lo de siempre menos lo único
   que había): estado `fuera_de_alcance`, sin líneas, total 0, `fecha_entrega` null y mensaje neutro.
   Se prefirió a confirmar un pedido vacío; el costo es que el cliente recibe el mensaje genérico.
2. **Corregir o quitar un producto que no se pudo resolver.**
   - *Quitar* algo que no existe o que no estaba pedido: **se ignora** (no hay nada que quitar).
   - *Quitar* algo ambiguo entre lo ya pedido: **pendiente** `producto_ambiguo` (no se adivina qué quitar).
   - *Corregir* algo que no se encuentra entre lo pedido: se intenta como alta; si tampoco existe en el
     catálogo o es ambiguo, **pendiente**. Ignorarlo dejaría la cantidad vieja sin avisar.
3. **El LLM falla incluso tras los reintentos** (JSON inválido, esquema, texto no trazable, o error de
   transporte ya reintentado por el cliente): el pedido queda `requiere_revision` con motivo
   `extraccion_fallida`, sin líneas ni total, con `fecha_entrega` calculada y el texto original en el
   pendiente. Nunca se pierde un mensaje que quizá era un pedido ni se inventa uno. Los tokens gastados
   en los intentos fallidos se registran igual en los metadatos (`ErrorExtraccion.uso`).
4. **El LLM se contradice** (`es_pedido=false` con operaciones o `usa_historial`): se trata como pedido
   (`Extraccion.es_pedido_efectivo`) para no perder un pedido real. Por eso el esquema dejó de rechazar
   esa combinación; sí sigue rechazando `es_pedido=true` sin operaciones ni historial.
5. **Fuera de alcance de verdad** (`es_pedido=false`, sin operaciones ni historial): respuesta inmediata
   con mensaje neutro; no corren resolver ni calcular.

## Primera medición real (dev set, 84 casos)

Pipeline completo con LLM real, modelo `inclusionai/ling-3.0-flash` (`LLM_MODEL_BASICO`), prompt `v1`,
mensaje por plantilla. Reproducir: `.venv/bin/python scripts/medir_pipeline.py`; detalle por caso en
`eval/pipeline_dev_v1.json`. "Correcto" compara la respuesta con `esperado` (estado, líneas con
cantidad y subtotal, total, fecha, sustituciones, pendientes con opciones y motivos).

| Métrica | Resultado |
|---|---|
| Estado correcto | 84/84 = 100.0 % |
| Total correcto | 84/84 = 100.0 % |
| Totalmente correctos | 83/84 = 98.8 % |
| Extracciones fallidas (respaldo) | 0 |
| Latencia promedio | 6.93 s (mediana 5.43 s, máx. 28.41 s) |
| Tokens promedio por caso | 6 655 |

Único error, **D064** ("…y cocas: 4"): el modelo no propuso candidatos, así que el pipeline lo marcó
`producto_no_existe` en vez de `producto_ambiguo` (B01/B02/B03). Estado y total coinciden de casualidad,
porque ambos caminos van a revisión humana y la línea ambigua no suma. Es un fallo de extracción
(prompt/modelo), no del pipeline.

Cautelas: es una sola corrida con temperatura 0, sobre el mismo conjunto con el que se afinó el prompt
(riesgo de sobreajuste); la latencia depende de OpenRouter y casi toda es la llamada al LLM; estos casos
no se han registrado aún en MLflow.
