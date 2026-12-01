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

## API (`src/novapedidos/api.py`)

- **`def`, no `async def`**, en el endpoint: la llamada al LLM (`invoke`) bloquea; dentro de un
  `async def` congelaría el event loop y a todos los clientes. FastAPI corre los `def` en un pool de hilos.
- **Arranque único (`lifespan`)**: parquets, cliente del LLM + pipeline y MLflow, todo en `app.state.estado`.
  `inicializar()` nunca lanza: si falta la clave o los datos, el proceso arranca **degradado** y las
  solicitudes responden **503** (mejor que un contenedor que reinicia en bucle y sin pista en `/health`).
- **MLflow**: al arrancar solo `set_tracking_uri` (no abre conexión, no puede bloquear). El experimento
  y las corridas llegarán con el registro de métricas.
- **Errores**: cliente desconocido 404; entrada inválida 422 (`PedidoRequest` = `Solicitud`, con tope de
  20 mensajes de 2000 caracteres y sin mensajes en blanco, para acotar el gasto de tokens); servicio sin
  inicializar 503; resto 500 con texto genérico y `request_id` (el traceback va al log). Un fallo del LLM
  **no** es error HTTP: devuelve 200 con `requiere_revision` (decisión del pipeline).
- **`GET /health`** siempre 200: `{"estado":"ok"}` o `{"estado":"degradado","motivo":"..."}`. Revisa datos,
  que el LLM se haya podido configurar (la clave) y `GET {MLFLOW_TRACKING_URI}/health` con timeout de 1,5 s.
  Nunca llama a OpenRouter. Contra: con MLflow caído cada sondeo tarda hasta 1,5 s.
- **Log por solicitud**: `request_id`, método, ruta, status HTTP, `cliente`, `estado`, tokens y latencia.
  No se registran claves ni el texto de los mensajes. `X-Request-ID` entrante se respeta si es válido
  (`[A-Za-z0-9._-]{1,64}`); si no, se genera uno.
- **Arranque**: `uvicorn novapedidos.api:app --app-dir src --host 0.0.0.0 --port 8000`. El módulo es
  `novapedidos.api` (estructura de `CLAUDE.md`), no `app.api`; `--app-dir src` porque el paquete aún no
  se instala (`0.0.0.0`: `127.0.0.1` no es alcanzable desde fuera de un contenedor).

## Pruebas de la API sin LLM

- **API inyectable**: `crear_app(estado=...)`. `Estado` agrupa pipeline (datos, extractor, redactor), URI de
  MLflow y el verificador de MLflow (`verificar_mlflow`); con `estado` no se toca disco, red ni `.env`. Sin
  él, el `lifespan` inicializa todo (`inicializar`). `app = crear_app()` es el objeto que sirve uvicorn.
- **Dobles** (`tests/conftest.py`): `datos_falsos` (mini catálogo en memoria), `llm` (cadena falsa del
  `Extractor` REAL: así se ejercitan reintentos y trazabilidad), `mlflow` (vivo/caído) y los clientes `api`
  y `api_degradada`. Un fixture automático **prohíbe abrir conexiones de red** en toda prueba que no sea
  `@llm`: si algo intentara llamar a OpenRouter o MLflow, la prueba falla.
- **Marcas**: `datos` (parquets reales; se aplica sola a quien use el fixture `datos` o `cargar_datos`) y
  `llm` (LLM real; fuera por defecto con `addopts = -m 'not llm'`, se corre con `pytest -m llm`).
  Rápido y sin datos reales: `pytest -m "not datos"`.
- **Contrato cubierto** (`test_api_contrato.py`, `test_api_health.py`, `test_api_arranque.py`): 422 (13 entradas
  inválidas con su `loc`, campos faltantes, cuerpos que no son JSON-objeto), 404 sin gastar tokens, forma
  exacta de la respuesta (campos, tipos, fecha `AAAA-MM-DD`, sin metadatos internos), comportamiento
  (descuento, hora de corte, unidades, corrección, ambiguo, inexistente, agotado, crédito, contradicción
  del LLM), fallos (LLM caído = 200 en revisión; 500 genérico; 503 degradada) y `/health`.
- **Hallazgo**: con el servicio degradado, una entrada inválida responde 503 y no 422 (la dependencia del
  pipeline se resuelve antes de validar el cuerpo). Se acepta: sin servicio no tiene sentido validar.
- **Hallazgo**: `Estado.verificar_mlflow` por defecto se resuelve al llamar y no al definir la clase; si no,
  sustituir `mlflow_disponible` en pruebas no tenía efecto y se habría consultado la red.
- **CI** (`.github/workflows/tests.yml`): en cada push y PR, Python 3.10 y 3.12, `ruff check`, `ruff format
  --check` y pytest en dos pasos (sin datos reales; con los parquets del repo). Sin claves ni red.

## Trazas en MLflow (`trazas.py`, `precios.py`, `pipeline.py`)

- **Qué queda por solicitud**: un árbol `interpretar` -> `extraer` (con las llamadas de LangChain
  colgando: prompt, respuesta, modelo y tokens, vía `mlflow.langchain.autolog()`) -> `resolver` ->
  `calcular` -> `generar_mensaje`, cada uno con su duración.
- **Contexto de la raíz** (`mlflow.update_current_trace`, agrega la clave si no existe y la actualiza
  si existe): *tags* (para filtrar) `cliente_id`, `modelo`, `version_prompt`, `request_id`, `estado`,
  `extraccion_fallida`; *metadata* (números) tokens, intentos del LLM, latencia total y por etapa y
  `costo_usd`. Se anota al inicio (para que una solicitud que falla, p. ej. 404, igual diga de quién
  era) y al final. `request_id` también va como `client_request_id` para cruzar traza y log.
- **Costo** = tokens de entrada x precio de entrada + tokens de salida x precio de salida, con el precio
  por token que OpenRouter publica (`GET /models`, listado público) consultado UNA vez al arrancar
  (timeout 3 s). Si falla o el modelo no tiene precio fijo, no se registra costo y todo sigue igual. Los
  tokens de la cuenta son los del `Extractor` (suman reintentos), no los del autolog; coinciden.
- **Configuración por entorno**: `MLFLOW_TRACKING_URI` (en Docker `http://mlflow:5000`) y
  `MLFLOW_EXPERIMENT_NAME` (por omisión `novapedidos`); están en `.env.example`.
- **Tolerancia a fallos** (MLflow es observabilidad, no parte del pedido):
  - Arranque sin esperar: si MLflow no responde, el trazado queda desactivado (`mlflow.tracing.disable()`,
    los `@mlflow.trace` no hacen nada) y un hilo reintenta con espera creciente (2 s a 30 s) hasta crear el
    experimento; entonces activa el trazado solo. Si MLflow responde lento (la primera vez tardó más de
    3 s), pasa lo mismo y se recupera en el siguiente intento.
  - Límites cortos de MLflow: petición 3 s, 0 reintentos HTTP, 10 s de reintento al exportar (por omisión
    120 s, 7 reintentos y 500 s).
  - Exportación asíncrona con cola acotada: si MLflow cae con el servicio ya en marcha, las trazas de ese
    lapso **se pierden** (queda un aviso en el log) y ninguna solicitud espera ni falla. Se aceptó: una
    cola persistente sería más complejidad que valor para una traza.
  - `trazas.anotar` nunca lanza. `/health` sigue siendo `ok`/`degradado` según `GET /health` de MLflow.
- **Hallazgos**:
  - `mlflow.set_tracking_uri` reactiva el trazado: hay que desactivarlo DESPUÉS (un test lo detectó).
  - MLflow serializa los argumentos de cada función trazada y expande los `dataclass`: pasar `Datos` o
    `Dependencias` metía ~150 KB de catálogo en cada span. `Dependencias` ahora es una clase simple (se
    registra por su `repr`) y las etapas reciben `deps`, no `datos`. Un test fija el tamaño máximo.
  - `mlflow.tracing.enable()` crea un `mlflow.db` en la carpeta actual: las pruebas dejan el trazado
    desactivado salvo las marcadas `trazas` (sqlite temporal, sin red).
- **Privacidad**: la traza incluye el texto del cliente y el prompt (es lo que se pidió ver). MLflow debe
  quedar en una red interna; las claves nunca están en los spans (el cliente HTTP no las expone).
- **Validación en vivo** (MLflow local + API + LLM real): traza con 10 spans, 5764/496 tokens y costo
  `0.00015229` USD. Con MLflow apagado, 3 POST -> 200 y `/health` = `degradado`; al encenderlo, `/health` =
  `ok` y las trazas se reanudan (las 3 del apagón se perdieron, como se esperaba).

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
