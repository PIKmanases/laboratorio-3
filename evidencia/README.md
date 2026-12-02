# Evidencia

Esta carpeta reúne la evidencia del proyecto. Hay dos tipos:

- **Comparación de modelos** (`criterio_decision.md`, `humo.md`, `resumen.md`, `resultados*.json`, `reserva.json`, `corridas/`, `costo_vs_calidad.png`): ver la sección "Elección del modelo" de `DECISIONES.md`.
- **Capturas del despliegue con Docker** (`capturas/`): demuestran que la API y MLflow corren juntos con `docker compose up` y que la API envía sus trazas al servidor. Se explican abajo.

## Capturas del despliegue (`capturas/`)

Se tomaron con `docker compose up --build` (PR de Docker): la API en `localhost:8000` y MLflow 3.18.0 en `localhost:5000`. Después se enviaron 4 solicitudes reales a `POST /v1/pedidos/interpretar` (un pedido normal, una corrección "mejor 3, no 2", una mención ambigua y un producto inexistente) para generar trazas.

### `capturas/evidencia1.png`: una traza en MLflow

![Traza de una solicitud en MLflow](capturas/evidencia1.png)

Abre la traza de la solicitud del cliente `C029` en el experimento `novapedidos` (pestaña **Traces**). Muestra que:

- La traza terminó en **Success**, con 8,74 s de latencia y 6,5 K tokens.
- Se ven las etapas del pipeline como spans anidados: `interpretar` → `extraer` (con `RunnableSequence`, `ChatPromptTemplate`, `ChatOpenAI`, `_check_refusal` y `PydanticToolsParser`) → `resolver` → `calcular` → `generar_mensaje`. Casi todo el tiempo está en la llamada al LLM (`ChatOpenAI`, 8,55 s); las reglas deterministas tardan milisegundos.
- Quedan registrados la **entrada** (cliente, fecha y mensaje original) y la **salida** (`estado: confirmado` y las líneas del pedido, por ejemplo `B07`, cantidad 3, precio 60, subtotal 180).

Es la evidencia de que el cliente de MLflow dentro del contenedor de la API (`MLFLOW_TRACKING_URI=http://mlflow:5000`) llega al servidor y de que cada pedido es verificable paso a paso.

### `capturas/evidencia2.png`: la API está sana

![Respuesta de /health](capturas/evidencia2.png)

El navegador en `localhost:8000/health` devuelve `{"estado":"ok"}`. La API arrancó dentro del contenedor, cargó los datos y el cliente del LLM, y ve al servidor MLflow.

### `capturas/evidencia3.png`: el dashboard del experimento

![Dashboard de MLflow](capturas/evidencia3.png)

Es la pestaña **Dashboard** del experimento `novapedidos` (últimos 7 días). Muestra:

- **Latencia**: 5,39 s de promedio, con las curvas p50, p90 y p99 subiendo solo en el último día, que es cuando se hicieron las solicitudes.
- **Errores**: 0 (tasa de error 0,0 %).

Confirma que las trazas se agregan y se consultan en MLflow, y que las solicitudes de la prueba no produjeron errores.

## Límites de esta evidencia

- Son **4 solicitudes de prueba**, no una medición de rendimiento: la latencia sale de muy pocas muestras y de una sola ejecución.
- La medición de calidad, latencia y costo de los modelos está en la comparación (`resumen.md`), no en estas capturas.
- Los datos son sintéticos (clientes y productos de ejemplo).
