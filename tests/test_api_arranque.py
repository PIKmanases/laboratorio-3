"""Arranque (lifespan), verificación de MLflow y registro por solicitud. Sin red ni LLM real."""

import logging

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda

from conftest import CUERPO, KOLA600, extraccion, pide
from novapedidos import api as api_mod
from novapedidos import trazas
from novapedidos.api import crear_app
from novapedidos.extractor import ErrorConfiguracion, Extractor

URL = "/v1/pedidos/interpretar"


@pytest.fixture
def arranque(monkeypatch, datos_falsos, llm):
    """Parchea las costuras del arranque real (disco, LLM, MLflow, .env) y registra su uso."""
    uso = {"datos": 0, "extractor": 0, "mlflow": []}

    def cargar():
        uso["datos"] += 1
        return datos_falsos

    def crear(datos):
        uso["extractor"] += 1
        return Extractor(RunnableLambda(llm), modelo="falso/modelo")

    monkeypatch.setattr(api_mod, "load_dotenv", lambda: None)
    monkeypatch.setenv("MENSAJE_LLM", "false")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://mlflow.falso:5000")
    monkeypatch.setattr(api_mod, "cargar_datos", cargar)
    monkeypatch.setattr(api_mod, "crear_extractor", crear)
    monkeypatch.setattr(api_mod, "configurar_mlflow", uso["mlflow"].append)
    monkeypatch.setattr(api_mod, "mlflow_disponible", lambda uri, timeout=0: True)
    return uso


def test_todo_se_inicializa_una_sola_vez_al_arrancar(arranque, llm):
    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    with TestClient(crear_app()) as c:
        for _ in range(3):
            assert c.post(URL, json=CUERPO).status_code == 200
        estado = c.app.state.estado
    assert (arranque["datos"], arranque["extractor"]) == (1, 1)
    assert arranque["mlflow"] == ["http://mlflow.falso:5000"]
    assert estado.deps is not None and estado.datos is not None and estado.problemas == []


def test_sin_clave_del_llm_arranca_degradada(arranque, monkeypatch):
    def sin_clave(datos):
        raise ErrorConfiguracion("Falta OPENROUTER_API_KEY")

    monkeypatch.setattr(api_mod, "crear_extractor", sin_clave)
    with TestClient(crear_app()) as c:
        assert c.post(URL, json=CUERPO).status_code == 503
        h = c.get("/health")
    assert h.status_code == 200 and "LLM sin configurar" in h.json()["motivo"]


def test_sin_datos_arranca_degradada_y_no_crea_el_llm(arranque, monkeypatch):
    def falla():
        raise FileNotFoundError("datos")

    monkeypatch.setattr(api_mod, "cargar_datos", falla)
    with TestClient(crear_app()) as c:
        assert c.get("/health").json() == {"estado": "degradado", "motivo": "Datos no cargados"}
        assert c.post(URL, json=CUERPO).status_code == 503
    assert arranque["extractor"] == 0


def test_un_fallo_al_configurar_mlflow_no_impide_arrancar(arranque, monkeypatch):
    def falla(uri):
        raise RuntimeError("mlflow roto")

    monkeypatch.setattr(api_mod, "configurar_mlflow", falla)
    with TestClient(crear_app()) as c:
        assert c.get("/health").status_code == 200


# --------------------------------------------------------------------------- MLflow


def test_mlflow_disponible_usa_timeout_corto_y_tolera_errores(monkeypatch):
    vistos = {}

    def get(url, timeout):
        vistos.update(url=url, timeout=timeout)
        raise httpx.ConnectTimeout("lento")

    monkeypatch.setattr(trazas.httpx, "get", get)
    assert trazas.mlflow_disponible("http://m:5000/") is False
    assert vistos == {"url": "http://m:5000/health", "timeout": trazas.TIMEOUT_MLFLOW_S}
    assert 1 <= trazas.TIMEOUT_MLFLOW_S <= 2
    assert trazas.mlflow_disponible(None) is False


@pytest.mark.parametrize(("status", "esperado"), [(200, True), (500, False), (503, False)])
def test_mlflow_disponible_segun_el_status(monkeypatch, status, esperado):
    monkeypatch.setattr(trazas.httpx, "get", lambda url, timeout: httpx.Response(status))
    assert trazas.mlflow_disponible("http://m:5000") is esperado


# --------------------------------------------------------------------------- request id y log


def test_request_id_valido_se_respeta_y_uno_invalido_se_reemplaza(api):
    assert (
        api.get("/health", headers={"X-Request-ID": "abc-123"}).headers["X-Request-ID"] == "abc-123"
    )
    r = api.get("/health", headers={"X-Request-ID": "con espacios<script>"})
    assert len(r.headers["X-Request-ID"]) == 32


def test_un_log_por_solicitud_con_los_datos_pedidos(api, llm, caplog):
    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    with caplog.at_level(logging.INFO, logger="novapedidos.api"):
        api.post(URL, json=CUERPO, headers={"X-Request-ID": "rid-1"})
    lineas = [m for m in caplog.messages if "rid-1" in m]
    assert len(lineas) == 1
    for dato in ("cliente=C001", "estado=confirmado", "http=200", "latencia_ms=", "tokens="):
        assert dato in lineas[0]


def test_los_errores_tambien_se_registran(api, caplog):
    with caplog.at_level(logging.INFO, logger="novapedidos.api"):
        api.post(URL, json={**CUERPO, "cliente_id": "C999"}, headers={"X-Request-ID": "rid-404"})
    assert any("rid-404" in m and "http=404" in m and "cliente=C999" in m for m in caplog.messages)


def test_el_log_nunca_trae_claves_ni_el_texto_de_los_mensajes(api, llm, monkeypatch, caplog):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-SECRETA")
    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    with caplog.at_level(logging.DEBUG):
        api.post(URL, json=CUERPO)
    assert "SECRETA" not in caplog.text and "sk-or" not in caplog.text
    assert "kola" not in caplog.text.lower()
