"""API HTTP (FastAPI): recibe la solicitud, la valida, llama al pipeline y traduce a HTTP.

Sin reglas de negocio: todo el trabajo está en `pipeline.interpretar`. Esta capa solo hace:

  * **Arranque único** (`lifespan`): carga los parquets, crea el cliente del LLM y el pipeline,
    configura MLflow y lo guarda en `app.state`. Si algo falla (falta la clave, no hay datos) el
    proceso arranca igual, queda "degradado" en `/health` y las solicitudes responden 503: el
    servicio está vivo aunque una dependencia no lo esté.
  * **Validación**: `PedidoRequest` en la entrada y `response_model=PedidoResponse` en la salida
    (422 si la entrada es inválida; 500 si la respuesta llegara a ser inconsistente).
  * **Errores -> HTTP**: cliente desconocido 404; entrada inválida 422; servicio sin inicializar
    503; cualquier otro error 500 sin detalles internos (el detalle va al log con el request id).
    Un fallo del LLM NO es un error HTTP: el pipeline lo convierte en un pedido `requiere_revision`.
  * **Un log por solicitud** con request id, cliente, estado, latencia y tokens. Nunca se
    registran las claves ni el texto de los mensajes.

El endpoint es `def` (no `async def`) a propósito: la llamada al LLM (`invoke`) es bloqueante y,
dentro de un `async def`, congelaría el event loop y con él a todos los demás clientes. FastAPI
ejecuta los `def` en un pool de hilos.

Arranque:  uvicorn novapedidos.api:app --host 0.0.0.0 --port 8000
(0.0.0.0 y no 127.0.0.1: dentro de un contenedor, 127.0.0.1 no es alcanzable desde afuera).
"""

from __future__ import annotations

import logging
import os
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Annotated

from dotenv import load_dotenv
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from . import trazas
from .datos import cargar_datos
from .extractor import ErrorConfiguracion, Extractor
from .mensaje import Redactor
from .pipeline import ClienteNoEncontrado, Dependencias, interpretar_con_metadatos
from .precios import PrecioModelo, consultar_precio
from .reglas import Datos
from .schemas import PedidoRequest, PedidoResponse
from .trazas import Trazado, mlflow_disponible

log = logging.getLogger("novapedidos.api")

_ID_VALIDO = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
MOTIVO_MLFLOW = "MLflow no disponible"


# --------------------------------------------------------------------------- arranque


@dataclass
class Estado:
    """Lo que se inicializa una sola vez y vive en `app.state.estado`.

    Es el punto de inyección: `crear_app(estado=...)` permite a las pruebas pasar datos, un
    pipeline con LLM falso y un verificador de MLflow falso, sin red ni monkeypatch.
    """

    deps: Dependencias | None = None
    datos: Datos | None = None
    mlflow_uri: str | None = None
    problemas: list[str] = field(default_factory=list)  # fallos de arranque (texto fijo)
    trazado: Trazado | None = None  # trazas de MLflow (activas o reintentando en segundo plano)
    # Se resuelve al llamar (no al definir la clase), para poder sustituir `mlflow_disponible`.
    verificar_mlflow: Callable[[str | None], bool] = lambda uri: mlflow_disponible(uri)  # noqa: E731


def crear_extractor(datos: Datos) -> Extractor:
    """Cliente del LLM + prompt + cadena (un solo objeto para toda la vida del proceso)."""
    return Extractor.crear(datos)


def configurar_mlflow(uri: str | None) -> Trazado:
    """Trazas de MLflow (autolog de LangChain + experimento `MLFLOW_EXPERIMENT_NAME`). No bloquea
    ni lanza si MLflow está caído: reintenta en segundo plano (ver `trazas.py`)."""
    return trazas.configurar(uri)


def _precio_del_modelo(extractor: Extractor) -> PrecioModelo | None:
    base = os.environ.get("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1"
    return consultar_precio(extractor.modelo, base)


def inicializar() -> Estado:
    """Carga datos, crea el pipeline y configura MLflow. Nunca lanza: anota los problemas."""
    load_dotenv()
    estado = Estado(mlflow_uri=os.environ.get("MLFLOW_TRACKING_URI") or None)

    try:
        estado.datos = cargar_datos()
    except Exception:
        log.exception("no se pudieron cargar los datos")
        estado.problemas.append("Datos no cargados")

    if estado.datos is not None:
        try:
            extractor = crear_extractor(estado.datos)
            redactor = Redactor.desde_entorno(estado.datos.productos)
            estado.deps = Dependencias(
                estado.datos, extractor, redactor, _precio_del_modelo(extractor)
            )
        except ErrorConfiguracion as e:
            log.error("configuración del LLM incompleta: %s", e)
            estado.problemas.append("LLM sin configurar (falta la clave o el modelo)")
        except Exception:
            log.exception("no se pudo crear el cliente del LLM")
            estado.problemas.append("No se pudo crear el cliente del LLM")

    try:
        estado.trazado = configurar_mlflow(estado.mlflow_uri)
    except Exception:
        log.exception("no se pudo configurar MLflow")
    return estado


router = APIRouter()


def obtener_deps(request: Request) -> Dependencias:
    deps = getattr(request.app.state, "estado", None) and request.app.state.estado.deps
    if deps is None:
        raise ServicioNoDisponible
    return deps


class ServicioNoDisponible(Exception):
    """El servicio arrancó sin alguna dependencia imprescindible (datos o LLM)."""


# --------------------------------------------------------------------------- errores


def _respuesta_error(request: Request, status: int, detalle: str) -> JSONResponse:
    rid = getattr(request.state, "request_id", None)
    return JSONResponse(
        status_code=status,
        content={"detail": detalle, "request_id": rid},
        headers={"X-Request-ID": rid} if rid else None,
    )


async def _cliente_no_encontrado(request: Request, exc: ClienteNoEncontrado) -> JSONResponse:
    return _respuesta_error(request, 404, "Cliente no encontrado")


async def _servicio_no_disponible(request: Request, exc: ServicioNoDisponible) -> JSONResponse:
    return _respuesta_error(request, 503, "Servicio no disponible: ver /health")


async def _error_interno(request: Request, exc: Exception) -> JSONResponse:
    # Sin detalles al cliente (podrían revelar datos o rutas); el traceback va al log.
    log.error(
        "error interno request_id=%s",
        getattr(request.state, "request_id", "-"),
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return _respuesta_error(request, 500, "Error interno")


# --------------------------------------------------------------------------- request id y log


async def registrar_solicitud(request: Request, call_next):
    entrante = request.headers.get("x-request-id", "")
    rid = entrante if _ID_VALIDO.match(entrante) else uuid.uuid4().hex
    request.state.request_id = rid
    inicio = time.perf_counter()
    status = 500
    try:
        respuesta = await call_next(request)
        status = respuesta.status_code
        respuesta.headers["X-Request-ID"] = rid
        return respuesta
    finally:
        # Solo metadatos; nunca claves ni el texto de los mensajes.
        log.info(
            "request_id=%s %s %s http=%d cliente=%s estado=%s tokens=%s latencia_ms=%.0f",
            rid,
            request.method,
            request.url.path,
            status,
            getattr(request.state, "cliente_id", "-"),
            getattr(request.state, "estado_pedido", "-"),
            getattr(request.state, "tokens", "-"),
            (time.perf_counter() - inicio) * 1000,
        )


# --------------------------------------------------------------------------- endpoints


@router.post("/v1/pedidos/interpretar", response_model=PedidoResponse)
def interpretar_pedido(
    solicitud: PedidoRequest, request: Request, deps: Annotated[Dependencias, Depends(obtener_deps)]
) -> PedidoResponse:
    request.state.cliente_id = solicitud.cliente_id
    resultado = interpretar_con_metadatos(
        solicitud, deps, request.state.request_id
    )  # 404 si no existe
    request.state.estado_pedido = resultado.respuesta.estado.value
    request.state.tokens = resultado.metadatos.tokens_total
    return resultado.respuesta


def _mlflow_vivo(estado: Estado) -> bool:
    try:
        return bool(estado.verificar_mlflow(estado.mlflow_uri))
    except Exception:  # /health nunca debe fallar por una dependencia
        log.exception("fallo al verificar MLflow")
        return False


@router.get("/health")
def health(request: Request) -> dict:
    """Siempre 200: vivo aunque haya dependencias caídas. No llama a OpenRouter (costaría
    dinero y latencia); solo comprueba que los datos y la clave estén cargados, y MLflow."""
    estado: Estado | None = getattr(request.app.state, "estado", None)
    problemas = list(estado.problemas) if estado else ["Servicio inicializándose"]
    if estado and not _mlflow_vivo(estado):
        problemas.append(MOTIVO_MLFLOW)
    if problemas:
        return {"estado": "degradado", "motivo": "; ".join(problemas)}
    return {"estado": "ok"}


# --------------------------------------------------------------------------- fábrica


def crear_app(estado: Estado | None = None) -> FastAPI:
    """Crea la aplicación. Sin `estado`, el `lifespan` inicializa todo al arrancar (datos, LLM,
    MLflow). Con `estado`, se usa tal cual y no se toca disco, red ni `.env` (pruebas)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if estado is None:
            logging.basicConfig(
                level=os.environ.get("LOG_LEVEL", "INFO"),
                format="%(asctime)s %(levelname)s %(name)s %(message)s",
            )
            app.state.estado = inicializar()
        try:
            yield
        finally:
            trazado = getattr(app.state.estado, "trazado", None)
            if trazado is not None:
                trazado.detener()

    app = FastAPI(title="NovaPedidos", version="0.1.0", lifespan=lifespan)
    if estado is not None:
        app.state.estado = estado
    app.add_exception_handler(ClienteNoEncontrado, _cliente_no_encontrado)
    app.add_exception_handler(ServicioNoDisponible, _servicio_no_disponible)
    app.add_exception_handler(Exception, _error_interno)
    app.middleware("http")(registrar_solicitud)
    app.include_router(router)
    return app


app = crear_app()
