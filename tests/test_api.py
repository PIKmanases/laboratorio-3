"""API HTTP con TestClient. Sin red: el LLM es una cadena falsa y MLflow se simula."""

import logging

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda

from novapedidos import api
from novapedidos.extractor import ErrorConfiguracion, Extractor
from novapedidos.schemas import Extraccion, Operacion

CUERPO = {
    "cliente_id": "C002",  # martes,viernes
    "fecha_hora": "2026-12-01T09:00:00",  # martes
    "mensajes": ["mándeme 2 kola 600"],
}
PEDIDO = Extraccion(
    es_pedido=True,
    operaciones=[
        Operacion(texto="2 kola 600", producto="Kola Norte 600 ml", candidatos=["B01"], cantidad=2)
    ],
)


class LLMFalso:
    """Respuestas en orden; cada una puede ser una `Extraccion` o una excepción."""

    def __init__(self, *respuestas):
        self.respuestas = list(respuestas)
        self.llamadas = 0

    def __call__(self, _entrada):
        self.llamadas += 1
        r = self.respuestas.pop(0) if len(self.respuestas) > 1 else self.respuestas[0]
        if isinstance(r, BaseException):
            raise r
        return r


@pytest.fixture
def montar(monkeypatch):
    """Devuelve una función que arranca la app con un LLM falso (lifespan incluido)."""
    monkeypatch.setenv("MENSAJE_LLM", "false")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://mlflow.test:5000")
    monkeypatch.setattr(api, "configurar_mlflow", lambda uri: None)
    monkeypatch.setattr(api, "mlflow_disponible", lambda uri, timeout=0: True)
    abiertos = []

    def _montar(*respuestas, crear=None):
        llm = LLMFalso(*respuestas or (PEDIDO,))
        monkeypatch.setattr(
            api, "crear_extractor", crear or (lambda d: Extractor(RunnableLambda(llm)))
        )
        cliente = TestClient(api.app, raise_server_exceptions=False)
        cliente.__enter__()
        abiertos.append(cliente)
        cliente.llm = llm
        return cliente

    yield _montar
    for c in abiertos:
        c.__exit__(None, None, None)


# --------------------------------------------------------------------------- POST


def test_pedido_valido_devuelve_200_con_la_fecha_como_texto(montar):
    r = montar().post("/v1/pedidos/interpretar", json=CUERPO)
    assert r.status_code == 200
    j = r.json()
    assert j["estado"] == "confirmado"
    assert j["fecha_entrega"] == "2026-12-04"  # viernes, "AAAA-MM-DD"
    assert [(x["sku"], x["cantidad"]) for x in j["lineas"]] == [("B01", 2)]
    assert j["mensaje_cliente"]
    assert not {"tokens_entrada", "modelo", "latencias_s"} & set(j)  # metadatos no salen


def test_fuera_de_alcance_devuelve_200_con_fecha_null(montar):
    r = montar(Extraccion(es_pedido=False)).post("/v1/pedidos/interpretar", json=CUERPO)
    assert r.status_code == 200
    assert r.json()["estado"] == "fuera_de_alcance" and r.json()["fecha_entrega"] is None


def test_cliente_desconocido_es_404_y_no_gasta_tokens(montar):
    c = montar()
    r = c.post("/v1/pedidos/interpretar", json={**CUERPO, "cliente_id": "C999"})
    assert r.status_code == 404
    assert r.json()["detail"] == "Cliente no encontrado"
    assert c.llm.llamadas == 0


@pytest.mark.parametrize(
    "cuerpo",
    [
        {**CUERPO, "mensajes": []},
        {**CUERPO, "mensajes": ["   "]},
        {**CUERPO, "mensajes": ["x" * 2001]},
        {**CUERPO, "mensajes": ["x"] * 21},
        {**CUERPO, "mensajes": "hola"},
        {**CUERPO, "fecha_hora": "mañana"},
        {**CUERPO, "cliente_id": ""},
        {**CUERPO, "extra": 1},
        {"cliente_id": "C002"},
    ],
    ids=[
        "vacío",
        "en-blanco",
        "muy-largo",
        "demasiados",
        "no-lista",
        "fecha",
        "sin-id",
        "extra",
        "falta",
    ],
)
def test_entrada_invalida_es_422_sin_llamar_al_llm(montar, cuerpo):
    c = montar()
    assert c.post("/v1/pedidos/interpretar", json=cuerpo).status_code == 422
    assert c.llm.llamadas == 0


def test_si_el_llm_falla_la_respuesta_es_200_en_revision_humana(montar):
    r = montar(ValueError("x"), RuntimeError("caído")).post("/v1/pedidos/interpretar", json=CUERPO)
    assert r.status_code == 200
    assert r.json()["estado"] == "requiere_revision"
    assert r.json()["motivos_revision"] == ["extraccion_fallida"]


def test_error_inesperado_es_500_sin_detalles_internos(montar, monkeypatch):
    def explota(*a, **k):
        raise RuntimeError("secreto-interno /ruta/privada")

    monkeypatch.setattr(api, "interpretar_con_metadatos", explota)
    r = montar().post("/v1/pedidos/interpretar", json=CUERPO)
    assert r.status_code == 500
    assert r.json()["detail"] == "Error interno"
    assert "secreto" not in r.text and r.json()["request_id"] == r.headers["X-Request-ID"]


def test_la_respuesta_inconsistente_falla_en_el_servidor_con_500(montar, monkeypatch):
    from novapedidos.pipeline import Resultado
    from novapedidos.schemas import Estado, Pedido

    real = api.interpretar_con_metadatos

    def corrompe(sol, deps):
        r = real(sol, deps)
        roto = Pedido.model_construct(estado=Estado.CONFIRMADO, lineas=[], total=0.0)
        return Resultado(roto.model_copy(), r.metadatos)  # pierde fecha_entrega y líneas

    monkeypatch.setattr(api, "interpretar_con_metadatos", corrompe)
    r = montar().post("/v1/pedidos/interpretar", json=CUERPO)
    assert r.status_code == 500


# --------------------------------------------------------------------------- arranque


def test_todo_se_inicializa_una_sola_vez(montar, monkeypatch):
    creados = []
    llm = LLMFalso(PEDIDO)

    def crear(datos):
        creados.append(datos)
        return Extractor(RunnableLambda(llm))

    c = montar(crear=crear)
    for _ in range(3):
        assert c.post("/v1/pedidos/interpretar", json=CUERPO).status_code == 200
    assert len(creados) == 1
    estado = c.app.state.estado
    assert estado.datos is creados[0] and estado.deps.extractor is not None


def test_mlflow_se_configura_al_arrancar(montar, monkeypatch):
    uris = []
    montar()
    monkeypatch.setattr(api, "configurar_mlflow", uris.append)
    with TestClient(api.app):
        pass
    assert uris == ["http://mlflow.test:5000"]


def test_sin_clave_del_llm_arranca_degradado_y_responde_503(montar):
    def sin_clave(datos):
        raise ErrorConfiguracion("Falta OPENROUTER_API_KEY")

    c = montar(crear=sin_clave)
    assert c.post("/v1/pedidos/interpretar", json=CUERPO).status_code == 503
    h = c.get("/health")
    assert h.status_code == 200 and h.json()["estado"] == "degradado"
    assert "LLM" in h.json()["motivo"]


def test_sin_datos_arranca_degradado(montar, monkeypatch):
    def falla():
        raise FileNotFoundError("datos")

    monkeypatch.setattr(api, "cargar_datos", falla)
    c = montar()
    assert c.get("/health").json() == {"estado": "degradado", "motivo": "Datos no cargados"}
    assert c.post("/v1/pedidos/interpretar", json=CUERPO).status_code == 503


# --------------------------------------------------------------------------- /health


def test_health_ok(montar):
    c = montar()
    r = c.get("/health")
    assert r.status_code == 200 and r.json() == {"estado": "ok"}
    assert c.llm.llamadas == 0  # nunca llama al LLM


def test_health_con_mlflow_caido_sigue_siendo_200(montar, monkeypatch):
    c = montar()
    monkeypatch.setattr(api, "mlflow_disponible", lambda uri, timeout=0: False)
    r = c.get("/health")
    assert r.status_code == 200
    assert r.json() == {"estado": "degradado", "motivo": "MLflow no disponible"}


def test_mlflow_disponible_usa_timeout_corto_y_tolera_errores(monkeypatch):
    vistos = {}

    def get(url, timeout):
        vistos.update(url=url, timeout=timeout)
        raise httpx.ConnectTimeout("lento")

    monkeypatch.setattr(api.httpx, "get", get)
    assert api.mlflow_disponible("http://m:5000/") is False
    assert vistos == {"url": "http://m:5000/health", "timeout": api.TIMEOUT_MLFLOW_S}
    assert 1 <= api.TIMEOUT_MLFLOW_S <= 2
    assert api.mlflow_disponible(None) is False

    monkeypatch.setattr(api.httpx, "get", lambda url, timeout: httpx.Response(200))
    assert api.mlflow_disponible("http://m:5000") is True
    monkeypatch.setattr(api.httpx, "get", lambda url, timeout: httpx.Response(503))
    assert api.mlflow_disponible("http://m:5000") is False


# --------------------------------------------------------------------------- request id y log


def test_request_id_se_respeta_si_es_valido_y_se_genera_si_no(montar):
    c = montar()
    r = c.get("/health", headers={"X-Request-ID": "abc-123"})
    assert r.headers["X-Request-ID"] == "abc-123"
    r = c.get("/health", headers={"X-Request-ID": "id con espacios<script>"})
    assert len(r.headers["X-Request-ID"]) == 32


def test_un_log_por_solicitud_sin_claves_ni_mensajes(montar, monkeypatch, caplog):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-SECRETA")
    c = montar()
    with caplog.at_level(logging.INFO, logger="novapedidos.api"):
        c.post("/v1/pedidos/interpretar", json=CUERPO, headers={"X-Request-ID": "rid-1"})
    lineas = [m for m in caplog.messages if "rid-1" in m]
    assert len(lineas) == 1
    linea = lineas[0]
    assert "cliente=C002" in linea and "estado=confirmado" in linea
    assert "http=200" in linea and "latencia_ms=" in linea
    assert "SECRETA" not in caplog.text and "kola" not in caplog.text
