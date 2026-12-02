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

## Casos de evaluación propios (`eval/casos_propios.jsonl`)

- **Dos conjuntos separados**: dev (`D...`, para iterar el prompt) y propios (`E...`, solo para medir).
  Cada vez que se ajusta algo mirando un conjunto, ese conjunto pierde valor como medida; por eso el
  propio no se toca para ajustar y, si se hace, se escriben casos nuevos. Detalle en `eval/README.md`.
- **Esperado sin trampa**: el script generador no importa `novapedidos`. Lo semántico lo decidí a mano
  leyendo `politicas.md`; lo aritmético lo calcula con su propia implementación y **verifica** mis
  declaraciones (crédito, sustituciones, agotados). Detectó un error mío: un caso declaraba un
  pendiente por agotado sin haber pedido el producto, y el script lo detuvo.
- **Clientes elegidos tras revisar los parquets**: poco margen de crédito (C025 300, C034 300, C020 400,
  C006 400, C008 700), pedido más reciente cancelado (C024, C019), rutas de 1, 2 y 3 días (incluida solo
  sábado). Los cinco clientes que el dev set no usaba (C004, C006, C008, C024, C025) están cubiertos.
- **Casos que la política no define y que SÍ incluí** (tipo `interpretacion`):
  - E014 — pedir a la vez el agotado y su sustituto ("2 de kola de 3 L y 3 de kola de litro y medio"): una
    sola línea del sustituto con las cantidades sumadas (5), porque el esquema no admite skus repetidos; la
    sustitución informa solo las 2 unidades que se sustituyeron.
  - E059 — pedir algo y quitarlo todo: sin líneas y sin pendientes no hay qué entregar ni qué revisar, así
    que `fuera_de_alcance` (§8 no define el caso; es la decisión ya tomada en el pipeline).
- **Convenciones de campos que la política no fija** (el medidor solo compara motivo y opciones, no el
  `texto`): `opciones` = todos los productos posibles ordenados por sku, **incluidos los agotados**
  (ambiguo); `[sku]` (agotado sin sustituto y `cantidad_no_convertible`); `[]` (no existe). El `texto` es
  el nombre del catálogo (agotado) o la mención del cliente (resto).
- **Decisiones de lectura de la política**: saldo + total **igual** al límite NO excede (§6 dice
  "supera"; E001); "coca" es Kola Norte (el ejemplo de §1 lo trata como ambiguo "sin presentación", así
  que con presentación —"cocas de litro y medio"— se resuelve, E042); quitar un producto que no estaba
  pedido no hace nada (E026, E036); la fecha usa "posterior" estricto: un pedido recibido en día de visita
  sale en la visita siguiente (E062, E063).
- **Casos que evité** porque la política no los define: "lo de siempre pero doble", "lo de siempre pero
  3 de X" (¿reemplaza o suma?), "unas cuantas", "un par de", "una corrección de algo que no se había
  pedido". Tampoco hay `sin_historial` (los 40 clientes tienen pedidos entregados) ni
  `extraccion_fallida` (no depende del mensaje).
- **Validación automática** (`tests/test_casos_eval.py`, sobre ambos conjuntos): formato; entrada válida
  como `PedidoRequest`; esperado válido como `PedidoResponse` sin el mensaje; skus y clientes existen en
  los parquets; total = suma de subtotales; estado coherente con motivos; y cruces entre implementaciones
  independientes (precio, descuento, subtotal, fecha y crédito contra `reglas.py`), más separación de
  conjuntos (sin ids ni mensajes repetidos, ni en los ejemplos del prompt) y reproducibilidad del
  `.jsonl` desde el script. Se comprobó que las pruebas fallan al corromper un caso a propósito.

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

### Primera medición sobre los casos propios (una sola corrida, sin ajustar nada)

Mismo pipeline, modelo (`inclusionai/ling-3.0-flash`) y prompt `v1` que el dev set. Detalle en
`eval/pipeline_casos_propios_v1.json`.

| Métrica | dev (84) | propios (68) |
|---|---|---|
| Estado correcto | 100.0 % | 97.1 % (66/68) |
| Total correcto | 100.0 % | 95.6 % (65/68) |
| Totalmente correctos | 98.8 % | **95.6 % (65/68)** |
| Latencia promedio | 6.93 s | 5.52 s |

Tres fallos, todos del lado del LLM/resolución y no de las reglas (las reglas de `reglas.py` coinciden con
el esperado independiente en los 152 casos, ver `tests/test_casos_eval.py`):

- **E019 y E020 ("un quintal de arroz la ceiba", "5 quintales de arroz la ceiba")**: el sistema los marca
  `producto_ambiguo` (A01/A02). Un quintal solo puede ser `A02` (presentación de 100 lb, unidad de venta
  "quintal"): el sistema no usa la unidad de venta para desambiguar. Falso positivo de ambigüedad (envía
  a revisión humana un pedido claro), no un dato inventado. Pendiente para el prompt v2 o para el
  resolutor; **no se ajustó nada en este PR**.
- **E055 (audio, "una de manías")**: eligió `S04` (chicharritos) en vez de `S06` (maní La Finca). Error de
  extracción del LLM.

El dev set sobreestimaba (98.8 %): el conjunto propio, más duro y no usado para iterar, baja a 95.6 %.
Con solo 68 casos y una corrida, la diferencia de ~3 puntos son 2-3 casos: es una señal, no una medida fina.

## Evaluación con MLflow (`eval/evaluar.py`, `evaluacion_mlflow.py`)

**CI roto en el PR anterior.** Los parquets sí están en el repositorio y no son grandes (44 KB en total,
datos sintéticos): CI los lee bien. El fallo era `if p.sustituto_sku` en `construir_casos_propios.py`: con
pandas 3 (CI) un valor ausente llega como `NaN`, que en Python es verdadero, y el script hacía
`PRODUCTOS.loc[nan]` -> `KeyError`; con pandas 2 (local) llegaba `None` y pasaba. Se reprodujo simulando
`NaN` y se corrigió con `pd.notna`. No hizo falta cambiar el workflow. El cargador de producción
(`datos.py`) ya normaliza los ausentes a `None`.

- **Datos** (`a_formato_mlflow`): cada caso -> `inputs` {cliente_id, fecha_hora, mensaje, mensajes, caso_id,
  tipo} y `expectations` = el esperado completo. `mensaje` es el texto unido (para leer y para el juez);
  `mensajes` conserva la lista que recibe el pipeline (varios mensajes cuentan distinto que uno).
  MLflow rechaza valores `None` en `expectations`: `fecha_entrega: null` se omite y "ausente" significa
  `null` en los scorers. `caso_id` y `tipo` viajan en `inputs` porque MLflow no admite otras columnas.
- **`predict_fn`**: llama al pipeline directamente (`interpretar_con_metadatos`), no a la API HTTP; recibe
  `ConfigEval(modelo, prompt, arquitectura)`; devuelve la respuesta como `dict`; si el pipeline lanza una
  excepción la captura y devuelve `estado="error"` con el texto del error, para que cuente como fallo del
  caso en vez de tumbar la corrida. `arquitectura` solo tiene hoy un valor (`extraccion_reglas`: el LLM
  interpreta y las reglas calculan); queda como parámetro para comparar otras más adelante.
- **Scorers de código** (`@scorer`): `sin_error`, `estado_correcto`, `total_correcto`, `lineas_correctas`,
  `fecha_correcta`, `sustituciones_correctas`, `pendientes_correctos`, `motivos_correctos`,
  `exactitud_de_producto` (Jaccard de skus), `exactitud_de_cantidad`, `escalamiento_correcto`,
  `sin_datos_inventados`, `pedido_exacto` (todo a la vez, sin el mensaje) y, leyendo la TRAZA (tags y
  metadata que ya escribe el pipeline), `extraccion_valida`, `tokens_total`, `costo_usd`, `latencia_s`.
  Cada uno devuelve un `Feedback` con la razón ("obtuvo X, esperaba Y") para poder leerlo en la UI.
  La comparación es una función pura (`comparar`) con pruebas sin MLflow. Una prueba encontró un error en
  `datos_inventados` (justificaba un sku por la sustitución OBTENIDA, no por la esperada).
- **Juez LLM solo para `mensaje_cliente`** (lo único sin respuesta exacta), con `Guidelines` de MLflow:
  cuatro criterios separados (`juez_tono`, `juez_sin_promesas`, `juez_montos_fieles`, `juez_asesor`) para
  saber QUÉ falla. **Modelo del juez: `deepseek/deepseek-v4.1-flash-1017`** (`LLM_MODEL_MAYOR`), distinto
  del que se evalúa (`inclusionai/ling-3.0-flash`) para que un modelo no califique su propio estilo, con
  `temperature=0`. Cómo apuntarlo a OpenRouter (revisado en el código de MLflow 3.18): `model` acepta
  `<proveedor>:/<modelo>` y `openrouter` es un proveedor nativo de su gateway, que lee `OPENROUTER_API_KEY`
  del entorno: se escribe `openrouter:/deepseek/deepseek-v4.1-flash-1017`, sin LiteLLM ni `base_url`.
  El juez recibe la respuesta completa (el pedido es la verdad de referencia) más `nombres_de_producto`
  (sku -> nombre), porque la respuesta solo trae skus y el mensaje habla de nombres.
- **Validación del juez** (`eval/validar_juez.py`, `eval/casos_juez.jsonl`, 31 mensajes y 113 pares
  mensaje-criterio etiquetados a mano; mide aciertos, FALSOS APROBADOS —el error peligroso— y falsos
  rechazos, y la consistencia entre dos repeticiones). Tres iteraciones, en orden:

  | Versión de las guías | Exactitud | Falsos aprobados | Falsos rechazos |
  |---|---|---|---|
  | 1. criterios mezclados | 0.790 (147/186) | 0 | 39 |
  | 2. + "califica solo este criterio" + nombres de producto | 0.978 (182/186) | 0 | 4 |
  | 3. + permite nombres de pendientes y citas del cliente (tras verlo fallar en una evaluación real) | **0.973 (220/226)** | **3** | 3 |

  La v1 reprobaba por defectos AJENOS al criterio (un total mal hacía fallar el tono) y por no ver nombres.
  La v3 salió de una corrida real: el juez reprobaba mensajes correctos con varios pendientes. Cuidado: las
  guías se ajustaron mirando este mismo conjunto de validación, así que 0.973 es optimista. Los 3 falsos
  aprobados son de `juez_montos_fieles` en mensajes que prometen un producto agotado o ambiguo, y esos
  mismos mensajes SÍ los reprueba `juez_sin_promesas` (1.00): los criterios se cubren entre sí. Ruido del
  juez: 2 de 113 pares cambian entre repeticiones; en la evaluación real hubo veredictos que contradicen
  su propia explicación (p. ej. D069 y D035 en una corrida de dev). Con `Guidelines`, "no más de 10 líneas"
  penaliza pedidos largos aunque estén bien (D044: 11 líneas); es una guía, no un defecto del sistema.
- **Reproducibilidad**: cada repetición es una corrida de MLflow con parámetros: conjunto, archivo y hash,
  casos, modelo, versión y hash del prompt, arquitectura, temperatura, juez, `MENSAJE_LLM`, commit (con
  `+cambios` si el árbol está sucio), versión de MLflow y repeticiones. `evaluar.py` usa el servidor de
  `MLFLOW_TRACKING_URI` si responde y, si no, un sqlite local en `eval/.mlflow/` (ignorado por git). Los
  resúmenes quedan en `eval/resultados/`. Límite: el LLM no es determinista aunque la temperatura sea 0.
- **Conjunto `reserva`**: `eval/casos_reserva.jsonl` (R001–R043) es para la evaluación final: se corre UNA
  vez, con la configuración ya elegida (resultado en "Elección del modelo").

### Variabilidad (3 corridas idénticas por conjunto; `ling-3.0-flash`, prompt `v1`)

| Métrica | dev (84) media ± desv. | propios (68) media ± desv. |
|---|---|---|
| `pedido_exacto` | 0.980 ± 0.007 (0.976–0.988) | 0.936 ± 0.017 (0.926–0.956) |
| `estado_correcto` | 0.992 ± 0.007 | 0.951 ± 0.017 |
| `lineas_correctas` | 1.000 ± 0.000 | 0.941 ± 0.015 |
| `total_correcto` | 1.000 ± 0.000 | 0.941 ± 0.015 |
| Tokens por solicitud | 6 607 | 6 392 |
| Costo por solicitud (USD) | 0.000173 | 0.000160 |
| Latencia media | 7.3 ± 0.4 s | 5.9 ± 0.3 s |

La desviación entre corridas idénticas es de **0.7 a 1.7 puntos** en `pedido_exacto` (1–2 casos de 68-84).
Regla práctica: una mejora de menos de ~2-3 puntos entre dos prompts o modelos NO se distingue del ruido
con estos conjuntos; hay que repetir y mirar casos, no promedios. Casos inestables (cambian de resultado
entre corridas): D045 (2 de 3 fallan) y, en propios, E019, E020, E025, E056 y E059. Fallan siempre: D064,
E042 y E055. Los jueces de código son estables; los de LLM, casi (0.99–1.00).

### Análisis de errores (leyendo la traza de cada caso, ANTES de cambiar nada)

La lógica determinista ya está probada, así que cada caso fallido se clasificó mirando el span `extraer`
(lo que extrajo el LLM) contra el esperado (`eval/analizar_errores.py`; informes completos en
`eval/resultados/analisis_errores_*.md`). 9 casos distintos fallan en algún momento (de 152):

| Causa | Casos | Evidencia en la traza |
|---|---|---|
| **Resolución: pregunta de más ("falso ambiguo")** | E019, E020, E025, E042, E056, E059 | El LLM propuso UN candidato correcto (`candidatos=['A02']`, `['L04']`, `['B02']`...) pero el texto `producto` que normalizó perdió lo que distingue ("quintal", "de 4", "litro y medio", "600"), y el paso 2 de `resolucion.resolver` (coincidencia difusa) devuelve `Ambiguo` ANTES de consultar los candidatos del LLM. |
| **LLM: no propuso candidatos** | D064 ("cocas") | `candidatos=[]` -> `producto_no_existe` en vez de `producto_ambiguo` (kola B01-B03). El prompt no dice que "coca" es kola; con presentación el LLM sí propone el candidato (E042: ahí falla la resolución). |
| **LLM: omitió una mención** | D045 ("recargas de q50"), intermitente | El LLM no extrajo la operación del producto que no se vende: el pedido sale `confirmado` sin avisar. El caso más delicado (viola "nunca ignorar en silencio"), aunque hoy solo ocurre 2 de 3 veces en 1 de 152 casos. |
| **LLM: producto equivocado** | E055 ("una de manías") | Eligió `S04` (chicharritos) en vez de `S06` (maní). Error semántico, estable. |

Hallazgo principal: **6 de 9 fallos no son del LLM sino del orden de la cascada de resolución**: el LLM
acertó y el resolutor lo descartó. Además, la inestabilidad entre corridas (E019, E020, E025, E056, E059)
viene casi toda de que a veces el LLM conserva la palabra que distingue en `producto` y a veces no.
Nada de esto se cambió en este PR. Siguiente paso propuesto, para probarlo con el mismo protocolo:
(1) resolver con el `texto` citado por el LLM además de `producto` (ahí sigue "quintal" o "de 4"), o aceptar
el candidato único del LLM cuando cae dentro de las opciones difusas; (2) en el prompt, "coca" = kola y no
omitir menciones de productos que parecen no existir. Medir en `dev` (con 3 repeticiones, por el ruido de
arriba) y confirmar UNA vez en `propios`; `reserva` solo al final.

## Elección del modelo

Evidencia completa en `evidencia/` (`criterio_decision.md`, `humo.md`, `resumen.md`, `resultados.json`,
`costo_vs_calidad.png`, `corridas/`, `precios.json`). El criterio se escribió y versionó ANTES de correr nada
(commit `921edaf`); `eval/comparar.py` lo aplica literalmente.

**Qué se comparó** (un factor por vez, base `ling-3.0-flash` + prompt `v1` + `function_calling`): el
**modelo** (`deepseek-v4.1-flash-1017`, `mistral-nemo`, `glm-5.3-flash`, `claude-haiku-5.5`) y el **método de
salida estructurada** (`json_schema` en el modelo base). Modelos elegidos del listado público de OpenRouter:
admiten tool calling o structured outputs, entrada y salida ≤ US$ 0.50/M, prioridad a los ya usados en el
proyecto y luego a los más baratos de otras familias. **Enmienda previa a medir:** `gemini-2.5-flash-lite`
respondió HTTP 400 a toda solicitud con nuestro esquema (ambos métodos), así que se sustituyó por
`claude-haiku-5.5`; "soporta tool calling" en el listado NO garantiza que acepte nuestro JSON Schema.

**Condiciones iguales:** mismo commit, conjuntos (`dev` 84 + `propios` 68), prompt, temperatura 0, 8 casos en
paralelo, sin juez (el mensaje es de plantilla y no discrimina entre modelos), rondas intercaladas con el
orden invertido en las pares.

| Configuración | `pedido_exacto` [Δ vs base, IC 95 %] | Extracción válida | p50 / p95 (s) | USD por 1 000 | USD por pedido correcto |
|---|---|---|---|---|---|
| `ling-fc` (base) | 0.976 | 1.000 | 5.4 / 16.3 | 0.167 | 0.000171 |
| `deepseek-fc` | 0.993 [+1.8, −0.2 a +4.2] | 1.000 | 3.5 / 8.8 | 0.194 | 0.000195 |
| `nemo-fc` | 0.757 [−21.9, −27.9 a −16.2] | **0.928** | 5.0 / 15.2 | 0.190 | 0.000250 |
| `glm-fc` | 0.961 [−1.5, −3.5 a +0.4] | 0.998 | 3.6 / 15.9 | 0.282 | 0.000294 |
| `haiku-fc` | 0.954 [−2.2, −5.5 a +1.1] | 1.000 | 3.7 / 8.4 | 0.935 | 0.000980 |
| **`ling-json`** | **0.980 [+0.4, −1.8 a +3.0]** | 1.000 | 4.9 / 18.5 | **0.131** | **0.000133** |

Costo = tokens de la traza x precio publicado el 1 dic 2026 (incluye reintentos; sin descuentos por caché).
Latencia: de punta a punta por solicitud, sobre todas las llamadas. Ninguna configuración confirmó un pedido
que debía ir a revisión (0.00 % de `confirmacion_erronea` en las seis).

**Decisión (regla aplicada paso a paso):** (1) puertas: `mistral-nemo` queda fuera (`extraccion_valida`
0.928 y `sin_datos_inventados` 0.963); (2) equivalentes a la mejor (≤ 2 puntos): `ling-fc`, `deepseek-fc`,
`ling-json`; (3-4) para cambiar la base hacía falta ahorrar ≥ 20 % o mejorar con IC que excluyera 0:
`deepseek-fc` cuesta 16 % MÁS y su IC incluye 0; `ling-json` ahorra 22 % con calidad equivalente.
**Ganador: `inclusionai/ling-3.0-flash` con salida `json_schema`.** El modelo no cambia; cambia el método.
`.env.example` queda con `LLM_MODEL_BASICO=inclusionai/ling-3.0-flash` y `LLM_METODO_SALIDA=json_schema`
(`Extractor.crear` lo lee de `.env`; por omisión sigue siendo `function_calling`).

**Qué NO dice la evidencia (léelo antes de fiarte del ganador):**
- `ling-json` es **equivalente** a la base en calidad (IC [−1.8, +3.0]), no mejor: lo que gana es **costo**.
  Usa ~26 % menos tokens por solicitud (4 832 contra 6 499); la causa no se investigó (hipótesis: no envía la
  definición de herramienta).
- Su **p95 de latencia es el peor** (18.5 s contra 16.3 s de la base; el límite era 20 s): la cola larga es de
  los proveedores de `ling`, no del método. Si la latencia importara más que el costo, la alternativa honesta
  es **`deepseek-v4.1-flash-1017`**: +1.8 puntos de calidad (IC 95 % de −0.2 a +4.2, en el borde), p95 de 8.8 s
  y solo US$ 0.027 más por 1 000 solicitudes. La regla escrita de antemano no la elige porque pedía ahorro o
  una mejora con IC que excluyera 0; es una decisión de negocio que conviene revisar.
- **`ling-json` tiene 2 de las 3 rondas**: la comparación se detuvo antes de su tercera ronda (por indicación,
  no por un fallo). Se comprobó que la decisión es la misma analizando solo las 2 rondas comunes a todas las
  configuraciones (`evidencia/resumen_2rondas.md`: `ling-json` 0.980, ahorro 21 %).
- Son 152 casos (84 + 68) que ya se habían usado para otras decisiones del proyecto, y los IC son por caso
  (no por llamada). `claude-haiku-5.5` cuesta 5.6x y no mejora (0.954).
- **Reserva, corrida UNA vez** (`evidencia/reserva.json`; 43 casos `R001–R043`, escritos antes de comparar, con
  esperado independiente; configuración ganadora `ling-3.0-flash` + `json_schema`, **sin juez** del mensaje
  por falta de crédito): `pedido_exacto` 43/43 (1.000), `extraccion_valida` 1.000, `sin_datos_inventados`
  1.000, costo 0.000126 USD por caso, latencia media 6.9 s, p95 12.7 s (máx. 33.2 s; cumple el p95 ≤ 20 s).
  Una sola repetición: no mide la variabilidad entre corridas (en dev/propios fue de 0.7–1.7 pts), y el 1.000
  es sobre solo 43 casos, así que no demuestra una exactitud perfecta; confirma que no hay una caída
  respecto de dev/propios (0.980). Los casos de la reserva los escribí yo antes de comparar, pero pueden ser
  más fáciles que los de `propios`. Tampoco se calificó `mensaje_cliente` con el juez en este conjunto.

