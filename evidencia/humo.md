# Prueba de humo de los candidatos (1 dic 2026, antes de medir calidad)

Se probó cada candidato con unos pocos casos para comprobar que **funciona de verdad con nuestro
esquema de salida estructurada**: que figure en `supported_parameters` de OpenRouter no garantiza que el
proveedor acepte nuestro JSON Schema. No se miró la calidad (3 casos no la miden).

| Modelo | Método | Resultado |
|---|---|---|
| `inclusionai/ling-3.0-flash` | function_calling | OK |
| `deepseek/deepseek-v4.1-flash-1017` | function_calling | OK |
| `mistralai/mistral-nemo` | function_calling | OK |
| `z-ai/glm-5.3-flash` | function_calling | OK |
| `inclusionai/ling-3.0-flash` | json_schema | OK |
| `google/gemini-2.5-flash-lite` | function_calling | **FALLA: HTTP 400 "Provider returned error" en todas las solicitudes** |
| `google/gemini-2.5-flash-lite` | json_schema | **FALLA: HTTP 400** |
| `anthropic/claude-haiku-5.5` | function_calling | OK |
| `openai/gpt-oss-120b` | function_calling | FALLA: respuesta vacía (`NoneType`), 1 intento |
| `qwen/qwen3.8-flash` | function_calling | OK |

Consecuencia: `gemini-2.5-flash-lite` no es utilizable con este esquema (el 400 es del proveedor, no de
la calidad del modelo; probablemente rechaza algún elemento del JSON Schema como `additionalProperties`
o `pattern`, no se investigó más). Se reemplaza por `anthropic/claude-haiku-5.5` (USD 0.100 / 0.500 por
millón), que ocupa el mismo lugar —el extremo caro del presupuesto— ver la enmienda en
`criterio_decision.md`. `gpt-oss-120b` y `qwen3.8-flash` quedan como reservas no usadas.
