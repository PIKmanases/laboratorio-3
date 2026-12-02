# NovaPedidos

Asistente basado en modelos de lenguaje que convierte los mensajes informales de WhatsApp de los tenderos de **NovaDistribuidora** en **pedidos estructurados, correctos y verificables**, y mide con evidencia qué tan bien lo hace.

> Proyecto de aprendizaje (Laboratorio 3). Todos los datos son **sintéticos**.

## Qué es el producto

NovaDistribuidora es una distribuidora mayorista guatemalteca que surte a 40 tiendas de barrio con bebidas, abarrotes, golosinas y productos de limpieza y cuidado personal. Los pedidos llegan por WhatsApp, escritos como habla el cliente: nombres informales, faltas de ortografía, unidades sueltas en lugar de fardos o cajas, correcciones a mitad del mensaje ("mejor 3, no 2"), varios mensajes y expresiones como "lo de siempre". Hoy dos personas los digitan a mano, con errores de producto, de cantidad y de crédito.

NovaPedidos recibe uno o varios mensajes de un cliente y devuelve:

- el **pedido** (líneas con SKU, cantidad, precio, descuento y subtotal, más total, sustituciones y fecha de entrega);
- los **pendientes** que no pudo resolver (producto ambiguo o inexistente, cantidad poco clara, crédito excedido…), que pasan a **revisión humana**;
- el **mensaje de confirmación** para el cliente, en español.

Cómo lo logra, en una frase: **el LLM solo interpreta; las reglas las aplica el código**.

```
mensajes ─► extraer (LLM, salida validada con Pydantic) ─► resolver productos ─► calcular (unidades,
            disponibilidad, descuentos, crédito, fecha) ─► generar mensaje ─► respuesta
                          reglas deterministas, sin LLM  ◄───────────────────────────────┘
```

Cada solicitud es **verificable**: su traza en MLflow guarda lo que extrajo el LLM, cómo se resolvió cada producto y qué calculó el código.

Reglas no negociables: nunca inventa un dato (producto, cantidad, precio, dirección o crédito que no estén en el mensaje o en las fuentes se preguntan o se escalan), y la ambigüedad va a revisión humana. Las políticas de la empresa están en [`politicas.md`](politicas.md); las decisiones de diseño y la elección del modelo, en [`DECISIONES.md`](DECISIONES.md).

| Pieza | Rol |
|---|---|
| **OpenRouter** | Un solo API key para los modelos, vía `langchain-openai`. Elegido con evidencia: `inclusionai/ling-3.0-flash` con salida `json_schema` |
| **LangChain** | Extracción estructurada del pedido |
| **MLflow** | Trazas de cada solicitud, experimentos y evaluación |
| **FastAPI** | API que recibe los mensajes y devuelve el pedido |
| **Docker** | Empaquetado de la API y del servidor MLflow |

## Requisitos previos

- **Python 3.10 o superior** (la imagen Docker usa 3.12).
- **Docker** con Docker Compose v2, para `docker compose up`.
- Una **clave de OpenRouter** (`OPENROUTER_API_KEY`) para llamar al LLM. Sin clave la API arranca, pero `/health` responde `degradado` y las solicitudes terminan en revisión humana. Las pruebas automáticas **no** la necesitan.
- Git. Opcional: activar los hooks que impiden commits y pushes directos a `main` con `git config core.hooksPath .githooks`.

## Dónde poner los datos

Los datos maestros viven en **`datos/`**, como cinco archivos Parquet que ya vienen en el repositorio (son sintéticos y pequeños, 44 KB):

| Archivo | Contenido |
|---|---|
| `productos.parquet` | 44 productos: `sku`, nombre, marca, categoría, presentación, unidad de venta, precio, disponibilidad y sustituto |
| `clientes.parquet` | 40 tiendas: días de visita, límite de crédito y saldo pendiente |
| `historial_pedidos.parquet` | Pedidos anteriores (para "lo de siempre") |
| `precios_escala.parquet` | Descuentos por cantidad y categoría |
| `sinonimos.parquet` | Alias conocidos de cada producto |

Para usar otros datos, reemplaza esos archivos **conservando los mismos nombres y columnas**. La aplicación los busca en `datos/`, junto a `src/` (en Docker se copian a `/app/datos`). Nunca subas mensajes reales de clientes, claves ni el archivo `.env`.

## Cómo configurar `.env`

```bash
cp .env.example .env
```

Edita `.env` (no se sube a git) y completa al menos la clave:

| Variable | Para qué sirve |
|---|---|
| `OPENROUTER_API_KEY` | Clave de OpenRouter. **Obligatoria** para el LLM real |
| `OPENROUTER_BASE_URL` | Por omisión `https://openrouter.ai/api/v1` |
| `LLM_MODEL_BASICO` | Modelo que interpreta los mensajes. Por omisión `inclusionai/ling-3.0-flash` |
| `LLM_METODO_SALIDA` | Cómo se fuerza la salida estructurada: `function_calling`, `json_schema` (el elegido) o `json_mode` |
| `LLM_MODEL_MAYOR` | Modelo del juez que califica el mensaje en la evaluación (opcional; solo para `eval/`) |
| `MLFLOW_TRACKING_URI` | `http://localhost:5000` en local; Docker Compose lo reemplaza por `http://mlflow:5000` |
| `MLFLOW_EXPERIMENT_NAME` | Experimento de MLflow donde se guardan las trazas (`novapedidos`) |
| `MENSAJE_LLM` | `false` (plantilla fija, por omisión) o `true` (el LLM reescribe el mensaje y el código lo valida) |

Si el servidor MLflow no responde, la API arranca igual y reintenta en segundo plano.

## Levantar con Docker

```bash
cp .env.example .env              # y completar OPENROUTER_API_KEY
docker compose up --build
```

- **API**: http://localhost:8000 (documentación interactiva en `/docs`).
- **MLflow**: http://localhost:5000. La primera vez tarda 1 a 2 minutos en estar listo; Compose espera a que esté sano antes de arrancar la API.
- Para apagar: `docker compose down` (los datos de MLflow quedan en el volumen `mlflow-datos`; `down -v` también los borra).

La imagen de la API usa `python:3.12.16-slim-bookworm`, corre sin root y solo lleva `src/` y `datos/`; `.env` nunca entra a la imagen. MLflow es la imagen oficial `ghcr.io/mlflow/mlflow:v3.18.0` con versión fija. Capturas del despliegue funcionando: [`evidencia/README.md`](evidencia/README.md).

Sin Docker: `pip install -r requirements.txt` y
`uvicorn novapedidos.api:app --app-dir src --host 0.0.0.0 --port 8000` (con `mlflow server` aparte si quieres trazas).

## Cómo probar (curl)

Comprobar que está viva (siempre responde 200; `degradado` indica qué falta):

```bash
curl -s localhost:8000/health
# {"estado":"ok"}
```

Interpretar un pedido. `cliente_id` debe existir en `clientes.parquet` (C001–C040):

```bash
curl -s -X POST localhost:8000/v1/pedidos/interpretar \
  -H 'content-type: application/json' \
  -d '{
        "cliente_id": "C001",
        "fecha_hora": "2026-12-01T10:00:00",
        "mensajes": ["quiero 2 fardos de kola de litro y medio", "mejor 3, no 2"]
      }'
```

La respuesta incluye `estado` (`confirmado`, `requiere_revision` o `fuera_de_alcance`), `lineas`, `total`, `fecha_entrega`, `sustituciones`, `pendientes`, `motivos_revision` y `mensaje_cliente`. Con ese ejemplo el pedido queda en **3 fardos de Kola Norte 1.5 L**. Otros mensajes para probar: `"me manda pasta por favor"` (producto ambiguo → revisión humana) y `"4 cajas de unicornio dorado"` (no existe → revisión humana). Cada solicitud llama al LLM real y cuesta una fracción de centavo.

Después abre MLflow en http://localhost:5000, experimento `novapedidos`, pestaña **Traces**: cada solicitud queda como una traza con sus etapas (`extraer`, `resolver`, `calcular`, `generar_mensaje`).

## Cómo correr las pruebas

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest                     # sin LLM real, sin red: ~2 700 pruebas, unos 30 s
ruff check . && ruff format --check .
```

`pytest` no gasta dinero: el LLM y MLflow se reemplazan por dobles. La marca `-m llm` incluye las pruebas que llaman al LLM real (cuestan). El CI de GitHub Actions corre estas mismas pruebas y `ruff` en Python 3.10 y 3.12.

## Cómo correr la evaluación

La evaluación **llama al LLM real** (cuesta dinero) y registra todo en MLflow. Usa tres conjuntos con propósitos distintos (detalle en [`eval/README.md`](eval/README.md)):

| Conjunto | Archivo | Uso |
|---|---|---|
| `dev` | `ejemplos/mensajes_dev.jsonl` (84 casos) | Iterar prompts y reglas |
| `propios` | `eval/casos_propios.jsonl` (68) | Solo medir; no se ajusta el prompt mirando sus fallos |
| `reserva` | `eval/casos_reserva.jsonl` (43) | Evaluación final: se corre **una sola vez** |

```bash
python eval/evaluar.py --dataset propios --prompt v1                 # una medición
python eval/evaluar.py --dataset dev --repeticiones 3                # mide la variabilidad
python eval/evaluar.py --dataset propios --sin-juez                  # sin gastar en el juez LLM
python eval/analizar_errores.py --dataset propios --grupo <grupo>    # clasifica los fallos mirando la traza
python eval/comparar.py --solo-analisis                              # re-analiza la comparación de modelos sin llamar al LLM
```

Mide exactitud de producto y de cantidad, escalamiento correcto, datos inventados, tokens, costo y latencia. Los resultados quedan en `eval/resultados/` y en el experimento `novapedidos-evaluacion` de MLflow (`mlflow ui` o el servidor de Docker). La comparación de modelos y su evidencia están en [`evidencia/`](evidencia/) y en la sección "Elección del modelo" de [`DECISIONES.md`](DECISIONES.md).

## Estructura del repositorio

```
.
├── README.md  CLAUDE.md  DECISIONES.md   # documentación y guía para Claude Code
├── politicas.md  catalogo_problemas.md   # reglas de negocio y catálogo de casos difíciles
├── Dockerfile  docker-compose.yml  .dockerignore
├── requirements.txt                      # desarrollo (incluye requirements-api.txt)
├── requirements-api.txt                  # dependencias de ejecución de la API
├── pyproject.toml  .env.example
├── src/novapedidos/
│   ├── api.py            # FastAPI: solo traduce a HTTP
│   ├── pipeline.py       # orquesta extraer → resolver → calcular → generar_mensaje
│   ├── extractor.py      # cadena LangChain: mensajes → Extraccion (validada)
│   ├── resolucion.py     # mención → SKU (sinónimo, difuso, LLM); puro
│   ├── reglas.py         # políticas como funciones puras (solo biblioteca estándar)
│   ├── pedido.py         # ensambla el pedido con las reglas
│   ├── mensaje.py        # mensaje al cliente (plantilla; LLM opcional y validado)
│   ├── schemas.py        # contrato Pydantic
│   ├── datos.py          # carga de los parquets (único lugar con pandas)
│   ├── servicio.py  trazas.py  precios.py
│   ├── evaluacion.py  evaluacion_mlflow.py
│   └── prompts/          # prompts versionados (extraccion_v1.md, ...)
├── datos/                # parquets sintéticos
├── ejemplos/             # mensajes de desarrollo (dev) y extracciones a mano
├── eval/                 # evaluar.py, comparar.py, analizar_errores.py y los conjuntos propios/reserva
├── scripts/              # constructores de casos y validaciones con el LLM real
├── tests/                # pruebas (sin LLM real)
├── evidencia/            # comparación de modelos y capturas del despliegue
└── .github/workflows/    # CI: pytest (3.10 y 3.12) y ruff
```

## Datos y privacidad

Todos los datos del repositorio son **sintéticos**. No se suben mensajes reales de clientes ni claves de API (`.env` está en `.gitignore` y fuera de la imagen Docker).
