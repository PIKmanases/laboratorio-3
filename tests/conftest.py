"""Fixtures y dobles de prueba.

Dobles para probar la API sin LLM, sin MLflow y sin disco:
  * `datos_falsos`: catálogo y clientes mínimos en memoria (no lee los parquets).
  * `llm`: respuestas programables para el extractor (el `Extractor` es el real; solo su cadena
    es falsa), con conteo de llamadas.
  * `mlflow`: verificador de MLflow programable (vivo/caído), con conteo de consultas.
  * `api` / `api_degradada`: `TestClient` de `crear_app(estado=...)` con todo lo anterior.

Marcas (ver `pyproject.toml`): `datos` (usa los parquets reales; se aplica sola), `llm` (llama
al LLM real; no corre por defecto: `pytest -m llm`) y `trazas` (usa MLflow con un almacén local).
"""

import socket
from datetime import datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda

from novapedidos.api import Estado, crear_app
from novapedidos.datos import cargar_datos
from novapedidos.extractor import Extractor
from novapedidos.mensaje import Redactor
from novapedidos.pipeline import Dependencias
from novapedidos.reglas import Cliente, Datos, Escala, Producto
from novapedidos.resolucion import construir_indice
from novapedidos.schemas import Accion, Extraccion, Operacion

MLFLOW_URI = "http://mlflow.falso:5000"
KOLA600 = {"sku": "B01", "producto": "Kola Norte 600 ml"}  # para `pide(..., **KOLA600)`


# --------------------------------------------------------------------------- marcas y red


def pytest_collection_modifyitems(items):
    """Marca `datos` a toda prueba que use los parquets reales (fixture o `cargar_datos`)."""
    for item in items:
        if "datos" in item.fixturenames or hasattr(item.module, "cargar_datos"):
            item.add_marker(pytest.mark.datos)


LOCAL = {"127.0.0.1", "::1", "localhost"}


@pytest.fixture(autouse=True)
def sin_red(request, monkeypatch):
    """Ninguna prueba puede salir a la red (OpenRouter, MLflow real), salvo `@llm`. Las conexiones
    a esta misma máquina (127.0.0.1) sí se permiten: sirven para simular un MLflow caído o vivo."""
    if request.node.get_closest_marker("llm"):
        return
    conectar, conectar_ex = socket.socket.connect, socket.socket.connect_ex

    def vigilado(real):
        def _(self, direccion, *args, **kwargs):
            if isinstance(direccion, tuple) and direccion and direccion[0] in LOCAL:
                return real(self, direccion, *args, **kwargs)
            raise AssertionError(f"la prueba intentó salir a la red: {direccion}")

        return _

    monkeypatch.setattr(socket.socket, "connect", vigilado(conectar))
    monkeypatch.setattr(socket.socket, "connect_ex", vigilado(conectar_ex))


@pytest.fixture(autouse=True)
def sin_trazas(request):
    """MLflow desactivado en todas las pruebas (si no, los `@mlflow.trace` escribirían en un
    `mlruns/` local). Las pruebas marcadas `trazas` lo activan con su propio almacén."""
    import mlflow

    if request.node.get_closest_marker("trazas"):
        yield
        return
    mlflow.tracing.disable()
    yield
    # Sin `enable()` al final: reactivar el trazado crea un `mlflow.db` en la carpeta actual.


# --------------------------------------------------------------------------- datos


@pytest.fixture(scope="session")
def datos():
    """Datos REALES (parquets). Las pruebas que lo piden quedan marcadas `datos`."""
    return cargar_datos()


def _producto(sku, nombre, marca, presentacion, empaque, precio, disponible=True):
    return Producto(
        sku=sku,
        nombre=nombre,
        categoria="bebidas" if sku.startswith("B") else "abarrotes",
        unidades_por_empaque=empaque,
        precio=Decimal(precio),
        disponible=disponible,
        marca=marca,
        presentacion=presentacion,
        unidad_venta="fardo",
    )


@pytest.fixture(scope="session")
def datos_falsos() -> Datos:
    """Mini catálogo en memoria. B01/B02 vigentes; A01/A02 son 'arroz' ambiguo; A03 agotado."""
    productos = {
        p.sku: p
        for p in (
            _producto("B01", "Kola Norte 600 ml", "Kola Norte", "600 ml", 24, "120.00"),
            _producto("B02", "Kola Norte 1.5 L", "Kola Norte", "1.5 L", 12, "144.00"),
            _producto("A01", "Arroz La Ceiba 1 lb", "La Ceiba", "1 lb", 25, "125.00"),
            _producto("A02", "Arroz La Ceiba quintal", "La Ceiba", "100 lb", 1, "480.00"),
            _producto("A03", "Frijol Doña Rosa 1 lb", "Doña Rosa", "1 lb", 20, "90.00", False),
        )
    }
    clientes = {
        # martes y viernes; crédito holgado
        "C001": Cliente("C001", (1, 4), Decimal("12000"), Decimal("0")),
        # crédito agotado: cualquier pedido lo excede
        "C002": Cliente("C002", (1, 4), Decimal("100"), Decimal("100")),
    }
    sinonimos = {"B01": ("kola 600",), "B02": ("kola litro y medio",)}
    return Datos(
        productos=productos,
        clientes=clientes,
        escala=(Escala("bebidas", 10, 3),),
        historial=(),
        sinonimos=sinonimos,
        indice=construir_indice(productos, sinonimos),
    )


# --------------------------------------------------------------------------- dobles


def pide(texto, sku=None, cantidad=None, producto=None, accion=Accion.AGREGAR, **kw):
    """Una operación como la entregaría el LLM. `texto` debe estar en el mensaje enviado."""
    return Operacion(
        texto=texto,
        producto=producto or texto,
        candidatos=[sku] if sku else kw.pop("candidatos", []),
        cantidad=cantidad,
        accion=accion,
        **kw,
    )


def extraccion(*operaciones, usa_historial=False) -> Extraccion:
    return Extraccion(es_pedido=True, operaciones=list(operaciones), usa_historial=usa_historial)


class LLMFalso:
    """Cadena falsa del extractor. `responde(x)` programa la respuesta (una `Extraccion` o una
    excepción a lanzar); sin programar, falla la prueba: ningún LLM real."""

    def __init__(self):
        self.respuestas: list = []
        self.llamadas: list[dict] = []

    def responde(self, *respuestas):
        self.respuestas = list(respuestas)
        return self

    def __call__(self, entrada):
        self.llamadas.append(entrada)
        if not self.respuestas:
            raise AssertionError("el LLM falso no tiene respuesta programada")
        r = self.respuestas.pop(0) if len(self.respuestas) > 1 else self.respuestas[0]
        if isinstance(r, BaseException):
            raise r
        return r


class MLflowFalso:
    """Verificador de MLflow: `vivo` decide la respuesta; `consultas` guarda las URIs."""

    def __init__(self):
        self.vivo = True
        self.consultas: list[str | None] = []

    def __call__(self, uri):
        self.consultas.append(uri)
        return self.vivo


@pytest.fixture
def llm() -> LLMFalso:
    return LLMFalso()


@pytest.fixture
def mlflow() -> MLflowFalso:
    return MLflowFalso()


@pytest.fixture
def estado(datos_falsos, llm, mlflow) -> Estado:
    extractor = Extractor(RunnableLambda(llm), max_intentos=2, modelo="falso/modelo")
    return Estado(
        deps=Dependencias(datos_falsos, extractor, Redactor(datos_falsos.productos)),
        datos=datos_falsos,
        mlflow_uri=MLFLOW_URI,
        verificar_mlflow=mlflow,
    )


@pytest.fixture
def api(estado) -> TestClient:
    """API completa con LLM, datos y MLflow falsos. Los errores no relanzan: se ven como 500."""
    with TestClient(crear_app(estado), raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def api_degradada(mlflow) -> TestClient:
    """API que arrancó sin LLM ni datos (p. ej. falta la clave): viva pero degradada."""
    estado = Estado(
        mlflow_uri=MLFLOW_URI,
        problemas=["Datos no cargados", "LLM sin configurar (falta la clave o el modelo)"],
        verificar_mlflow=mlflow,
    )
    with TestClient(crear_app(estado), raise_server_exceptions=False) as c:
        yield c


# Un cuerpo válido para reutilizar en las pruebas (martes 09:00, recibido antes de las 14:00).
CUERPO = {
    "cliente_id": "C001",
    "fecha_hora": datetime(2026, 12, 1, 9, 0).isoformat(),
    "mensajes": ["mándeme 2 kola 600"],
}


@pytest.fixture
def cuerpo() -> dict:
    return {**CUERPO, "mensajes": list(CUERPO["mensajes"])}
