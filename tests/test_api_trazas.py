"""La API sigue respondiendo cuando MLflow no está: las trazas nunca bloquean ni rompen un pedido.

Usa el arranque REAL (`crear_app()` sin estado) con el extractor, los datos y el precio falsos, y
`MLFLOW_TRACKING_URI` apuntando a un puerto donde no escucha nadie.
"""

import os
import socket
import time
from unittest import mock

import mlflow
import pytest
from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda

from conftest import CUERPO, KOLA600, extraccion, pide
from novapedidos import api as api_mod
from novapedidos.api import crear_app
from novapedidos.extractor import Extractor

URL = "/v1/pedidos/interpretar"
LIMITE_S = 2.0


def puerto_sin_servidor() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def app_con_mlflow_caido(monkeypatch, datos_falsos, llm):
    """Arranque real, salvo datos/LLM/precio falsos. MLflow: URI a un puerto sin servidor."""
    with mock.patch.dict(os.environ):  # `configurar` fija límites de MLflow en el entorno
        previo = mlflow.get_tracking_uri()
        monkeypatch.setattr(api_mod, "load_dotenv", lambda: None)
        monkeypatch.setenv("MLFLOW_TRACKING_URI", f"http://127.0.0.1:{puerto_sin_servidor()}")
        monkeypatch.setenv("MLFLOW_EXPERIMENT_NAME", "pruebas")
        monkeypatch.setenv("MENSAJE_LLM", "false")
        monkeypatch.setattr(api_mod, "cargar_datos", lambda: datos_falsos)
        monkeypatch.setattr(
            api_mod,
            "crear_extractor",
            lambda datos: Extractor(RunnableLambda(llm), modelo="falso/m"),
        )
        monkeypatch.setattr(api_mod, "consultar_precio", lambda modelo, base: None)
        llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
        yield crear_app()
        mlflow.langchain.autolog(disable=True)
        mlflow.set_tracking_uri(previo)


def test_con_mlflow_caido_el_post_responde_200_en_menos_de_2_segundos(app_con_mlflow_caido):
    t0 = time.perf_counter()
    with TestClient(app_con_mlflow_caido) as c:
        arranque = time.perf_counter() - t0
        t1 = time.perf_counter()
        r = c.post(URL, json=CUERPO)
        duracion = time.perf_counter() - t1
        trazado = c.app.state.estado.trazado
        salud = c.get("/health")

    assert r.status_code == 200 and r.json()["estado"] == "confirmado"
    assert duracion < LIMITE_S, f"el POST tardó {duracion:.2f} s con MLflow caído"
    assert arranque < LIMITE_S, f"el arranque tardó {arranque:.2f} s con MLflow caído"
    assert trazado is not None and trazado.activo is False  # reintentando en segundo plano
    assert salud.status_code == 200
    assert salud.json() == {"estado": "degradado", "motivo": "MLflow no disponible"}


def test_con_mlflow_caido_varias_solicitudes_seguidas_siguen_rapidas(app_con_mlflow_caido, llm):
    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    with TestClient(app_con_mlflow_caido) as c:
        t0 = time.perf_counter()
        codigos = [c.post(URL, json=CUERPO).status_code for _ in range(5)]
        total = time.perf_counter() - t0
    assert codigos == [200] * 5 and total < LIMITE_S
