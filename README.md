# NovaPedidos

Asistente basado en modelos de lenguaje que convierte los mensajes informales de WhatsApp de los tenderos de **NovaDistribuidora** en **pedidos estructurados, correctos y verificables**, y mide con evidencia qué tan bien lo hace.

> Proyecto de aprendizaje (Laboratorio 3). Estado actual: **solo definición de contexto**; todavía no hay código de la aplicación.

## Contexto del negocio

NovaDistribuidora es una distribuidora mayorista guatemalteca que surte a 40 tiendas de barrio del departamento de Guatemala con bebidas, abarrotes, golosinas y productos de limpieza y cuidado personal. Los pedidos llegan por WhatsApp y hoy dos personas los leen y los digitan en el sistema de bodega. El proceso es lento y propenso a errores:

- Productos equivocados.
- Cantidades mal interpretadas.
- Pedidos entregados a clientes sin crédito disponible.

Los mensajes se escriben como habla el cliente: nombres informales de productos, abreviaturas, faltas de ortografía, unidades sueltas en lugar de fardos o cajas, correcciones a mitad del mensaje, pedidos repartidos en varios mensajes, audios transcritos y expresiones como "lo de siempre".

## Objetivo

Un asistente que:

1. **Proponga el pedido completo** a partir de uno o varios mensajes informales.
2. **Aplique las políticas de la empresa** (crédito, unidades de venta, disponibilidad, etc.).
3. **Redacte la confirmación** para el cliente.
4. **Envíe a revisión humana** los casos que no puede resolver con certeza.
5. **Nunca invente un dato**: ante la duda, pregunta o escala.
6. **Demuestre con evidencia** su desempeño mediante un conjunto de evaluación y métricas reproducibles.

## Stack

| Pieza | Rol |
|---|---|
| **OpenRouter** | Un solo API key para los modelos a comparar (básico: Ling 3.0 Flash; mayor: DeepSeek V4.1 Flash), vía `langchain-openai` |
| **LangChain** | Orquestación del LLM: extracción estructurada, herramientas de consulta (catálogo, cliente, crédito), cadenas de validación |
| **MLflow** | Registro de experimentos, prompts, versiones, métricas y trazas de evaluación |
| **FastAPI** | API que recibe mensajes y devuelve el pedido estructurado, la confirmación o el envío a revisión |
| **Docker** | Empaquetado y ejecución reproducible (API + servidor MLflow) |

## Estructura prevista

```
.
├── CLAUDE.md            # Guía para Claude Code en este repo
├── README.md
├── requirements.txt
├── .env.example
├── src/novapedidos/     # (por construir) código de la aplicación
├── data/                # (por construir) catálogo, clientes y mensajes de ejemplo sintéticos
├── eval/                # (por construir) conjunto de evaluación y scripts de métricas
├── tests/
└── docker/
```

## Puesta en marcha (cuando exista el código)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # completar OPENROUTER_API_KEY y los IDs de modelo
```

## Docker

```bash
cp .env.example .env        # completar OPENROUTER_API_KEY y los modelos
docker compose up --build   # API en :8000, MLflow en :5000 (la 1.ª vez MLflow tarda 1-2 min)
```

La imagen de la API (`Dockerfile`) usa `python:3.12.16-slim-bookworm`, corre sin root y solo lleva `src/` y
`datos/`; `.env` nunca entra a la imagen. MLflow es la imagen oficial `ghcr.io/mlflow/mlflow:v3.18.0` y guarda
sus datos en el volumen `mlflow-datos`.

## Hoja de ruta

1. Datos sintéticos: catálogo, clientes, políticas y mensajes etiquetados.
2. Esquema del pedido (Pydantic) y extracción con LangChain.
3. Resolución de productos y unidades, aplicación de políticas, detección de ambigüedad.
4. Cola de revisión humana y redacción de confirmaciones.
5. API con FastAPI.
6. Evaluación y seguimiento con MLflow (exactitud de productos/cantidades, tasa de escalamiento correcto, alucinaciones = 0).
7. Dockerización.

## Datos y privacidad

Todos los datos del repositorio deben ser **sintéticos**. No se suben mensajes reales de clientes ni claves de API.
