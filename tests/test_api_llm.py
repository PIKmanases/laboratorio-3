"""Humo de la API con el LLM REAL (OpenRouter). Cuesta dinero y necesita red y clave.

No corre por defecto ni en CI: `pytest -m llm`.
"""

import os

import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient

from novapedidos.api import crear_app

pytestmark = pytest.mark.llm

CUERPO = {
    "cliente_id": "C002",
    "fecha_hora": "2026-12-01T09:00:00",
    "mensajes": ["buenas, mándeme 2 de kola norte 600 por favor"],
}


@pytest.fixture
def api_real():
    load_dotenv()
    if not os.environ.get("OPENROUTER_API_KEY"):
        pytest.skip("falta OPENROUTER_API_KEY")
    with TestClient(crear_app(), raise_server_exceptions=False) as c:
        yield c


def test_un_pedido_simple_con_el_llm_real(api_real):
    r = api_real.post("/v1/pedidos/interpretar", json=CUERPO)
    assert r.status_code == 200
    j = r.json()
    assert j["estado"] == "confirmado"
    assert [(x["sku"], x["cantidad"]) for x in j["lineas"]] == [("B01", 2)]
    assert j["fecha_entrega"] == "2026-12-04"


def test_un_saludo_es_fuera_de_alcance_con_el_llm_real(api_real):
    cuerpo = {**CUERPO, "mensajes": ["gracias don, todo bien, saludos"]}
    r = api_real.post("/v1/pedidos/interpretar", json=cuerpo)
    assert r.status_code == 200 and r.json()["estado"] == "fuera_de_alcance"
