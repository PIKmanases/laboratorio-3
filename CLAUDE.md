# CLAUDE.md

Guía para Claude Code en este repositorio.

## Proyecto

**NovaPedidos**: aplicación con LLMs que convierte mensajes informales de WhatsApp de tenderos guatemaltecos en pedidos estructurados, correctos y verificables para NovaDistribuidora (distribuidora mayorista; 40 tiendas; bebidas, abarrotes, golosinas, limpieza y cuidado personal). Es un **proyecto de aprendizaje**: prioriza claridad y evidencia sobre complejidad.

Estado: **entrega del Laboratorio 3**. Hay aplicación completa: extracción con LLM + reglas deterministas, API (FastAPI), trazas y evaluación con MLflow, comparación de modelos con evidencia y empaquetado con Docker. Modelo elegido: `inclusionai/ling-3.0-flash` con salida `json_schema` (ver `DECISIONES.md`, "Elección del modelo"). No construyas nada que no se pida explícitamente.

## Stack

LangChain (orquestación; modelos vía OpenRouter con `langchain-openai`, claves en `.env`), MLflow (experimentos/evaluación), FastAPI (API), Docker (despliegue). Python 3.10+.

## Reglas de dominio (no negociables)

- **Nunca inventar datos**: producto, cantidad, precio, dirección o crédito que no estén en el mensaje o en las fuentes de datos (catálogo, clientes) no se rellenan. Se pregunta o se escala a revisión humana.
- Toda salida del modelo es **estructurada y validada** (Pydantic) antes de usarse.
- Las **políticas de la empresa** (crédito disponible, unidades de venta como fardo/caja/unidad, disponibilidad) se aplican en código determinista, no se delegan al LLM.
- Los casos con ambigüedad ("lo de siempre" sin historial, producto que coincide con varios, cantidad poco clara) van a **revisión humana**.
- Entender el español informal de Guatemala: abreviaturas, faltas de ortografía, correcciones a mitad del mensaje ("mejor 3, no 2"), pedidos en varios mensajes, audios transcritos.
- **"Lo de siempre"** (`reglas.ultimo_pedido_entregado`, sin LLM): último pedido `entregado` por `fecha_entrega` (no por `pedido_id`); los cancelados no cuentan. Un sku del historial que ya no está en el catálogo va a pendientes (`producto_no_existe`), nunca se ignora en silencio. Quitar un producto que no estaba pedido no hace nada.
- Todo pedido debe ser **verificable**: cada línea conserva la referencia al fragmento del mensaje que la originó.

## Arquitectura

- `reglas.py`: **funciones puras** y dataclasses simples (`Producto`, `Cliente`, `Escala`, ...). Solo biblioteca estándar: nada de pandas, Pydantic, LLM ni FastAPI. Dinero en `Decimal`; días de visita como enteros 0-6. Un test lo verifica.
- `resolucion.py` (puro): mención -> `Resuelto`/`Ambiguo`/`NoExiste`. Cascada: sinónimo exacto -> difuso -> candidatos del LLM, más salvaguarda de ambigüedad; quitar/corregir buscan primero entre los skus ya pedidos; opciones ordenadas, con agotados, sin filtrar por categoría. Orden del pipeline en `pedido.py`: resolver -> convertir unidades (si resuelto) -> consolidar -> disponibilidad/sustitutos -> descuentos -> totales -> crédito -> fecha -> estado.
- `mensaje.py`: `mensaje_cliente` híbrido. Plantilla por defecto (saludo, líneas con nombre de catálogo y unidad de venta, sustituciones, pendientes/crédito, fecha en español con diccionarios, cierre); `MENSAJE_LLM=true` en `.env` deja que el LLM la reescriba, pero `problemas_del_mensaje` valida contra el pedido (productos, cantidades, fecha, montos, asesor) y, si falla, se usa la plantilla.
- `pedido.py`: ensambla el `Pedido` con las reglas. `datos.py`: único lugar que usa pandas. `schemas.py`: contrato Pydantic. `extractor.py`: cadena LangChain mensajes -> `Extraccion` (el LLM solo interpreta; el esquema NO tiene precio, descuento, total, fecha ni estado; `extra="forbid"`), con validación, reintentos y fallback a revisión humana. `prompts/extraccion_vN.md` (+ `_ejemplos.json`): prompt versionado; al cambiarlo crea una versión nueva. `Extractor` se crea una vez al arrancar. `servicio.procesar`: LLM + reglas, con respaldo a revisión humana. `pipeline.py`: `interpretar(solicitud, deps)` orquesta sin reglas propias (etapas `extraer`/`resolver`/`calcular`/`generar_mensaje`; metadatos aparte). `trazas.py`/`precios.py`: trazas de MLflow (autolog + `@mlflow.trace`, tolerantes a fallos) y costo por token (OpenRouter). `api.py`: FastAPI (lifespan, `POST /v1/pedidos/interpretar`, `GET /health`); solo traduce a HTTP. `scripts/validar_extraccion.py`: valida el prompt con el LLM real (no es un test de pytest). `ejemplos/extracciones_dev.jsonl`: extracciones escritas a mano (gold) de 10 casos. `eval/casos_propios.jsonl` (+ `scripts/construir_casos_propios.py`, `eval/README.md`): casos E001-E068 con esperado independiente del sistema; **solo para medir, no para ajustar el prompt** (el dev set `ejemplos/mensajes_dev.jsonl` es el que se usa para iterar). `eval/evaluar.py` + `evaluacion_mlflow.py`: evaluación con `mlflow.genai.evaluate` (scorers de código, juez LLM solo para el mensaje, variabilidad); `eval/analizar_errores.py` clasifica los fallos mirando la traza. Primero analizar errores, luego cambiar. `eval/comparar.py` + `evidencia/`: comparación de modelos/métodos con el criterio de decisión escrito antes; `eval/casos_reserva.jsonl` es la reserva (R001-R043): ya se corrió UNA vez (`evidencia/reserva.json`); no se vuelve a usar para decidir.

## Convenciones

- Idioma: código (identificadores) en inglés o español de forma consistente dentro del módulo; documentación, comentarios y mensajes al cliente en español.
- Estructura: `src/novapedidos/`, `datos/` (parquets sintéticos), `eval/`, `ejemplos/`, `scripts/`, `tests/`, `evidencia/`; empaquetado en `Dockerfile` y `docker-compose.yml` en la raíz.
- Datos **solo sintéticos**. Nunca commitear mensajes reales, claves o `.env`.
- Dependencias: las de ejecución en `requirements-api.txt` (las que instala el Dockerfile); `requirements.txt` las incluye con `-r` y agrega las de desarrollo (pytest, ruff). Agregar solo lo que se use.
- Pruebas con `pytest`; formato/lint con `ruff`.
- Cada cambio en prompts o modelos se evalúa con el conjunto de `eval/` y se registra en MLflow (parámetros: modelo, versión de prompt; métricas: exactitud de producto, exactitud de cantidad, tasa de escalamiento correcto, tasa de datos inventados).

## Comandos

```bash
pip install -r requirements.txt
pytest                                     # sin LLM real; `-m llm` lo incluye (cuesta dinero)
ruff check .
uvicorn novapedidos.api:app --app-dir src --host 0.0.0.0 --port 8000   # API (--reload en desarrollo)
mlflow ui                                  # seguimiento de experimentos
docker compose up --build                  # API (:8000) + MLflow (:5000); Dockerfile con base fija, .dockerignore, MLflow ghcr.io/mlflow/mlflow:v3.18.0
```

## Docker

- `Dockerfile`: dos etapas, `python:3.12.16-slim-bookworm`, usuario sin root; solo copia `src/` y `datos/` (`datos.py` busca `datos/` junto a `src/`). `.dockerignore` deja fuera `.env`, `eval/` (almacén MLflow local de cientos de MB), `tests/`, `evidencia/`.
- `docker-compose.yml`: `mlflow` (imagen oficial con versión fija, misma serie `3.18` que el cliente de `requirements-api.txt`) y `api` (`MLFLOW_TRACKING_URI=http://mlflow:5000`, secretos desde `.env`). MLflow 3 devuelve 403 a un `Host` que no conozca: por eso `--allowed-hosts`. MLflow tarda 1-2 min en arrancar (`start_period: 120s`). Si cambias la versión de MLflow, cámbiala en la imagen **y** en `requirements-api.txt`.

## Git

- Rama principal: `main`, **protegida**: no se hace commit ni push directo. Todo cambio entra por una rama (`feat/...`, `fix/...`, `docs/...`) y un Pull Request.
- Los hooks versionados viven en `.githooks/`; activarlos tras clonar con `git config core.hooksPath .githooks`.
- Commits pequeños y descriptivos, en español.
- No hacer commit ni push sin que el usuario lo pida.
