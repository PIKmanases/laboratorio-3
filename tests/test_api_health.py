"""`GET /health`: siempre 200; vivo aunque una dependencia esté caída. Sin red ni LLM."""

import pytest

from conftest import MLFLOW_URI


def test_todo_en_orden(api, llm, mlflow):
    r = api.get("/health")
    assert r.status_code == 200 and r.json() == {"estado": "ok"}
    assert mlflow.consultas == [MLFLOW_URI]
    assert llm.llamadas == []  # nunca llama al LLM (costaría dinero y latencia)


def test_mlflow_caido_degrada_pero_sigue_siendo_200(api, mlflow):
    mlflow.vivo = False
    r = api.get("/health")
    assert r.status_code == 200
    assert r.json() == {"estado": "degradado", "motivo": "MLflow no disponible"}


def test_se_recupera_cuando_mlflow_vuelve(api, mlflow):
    mlflow.vivo = False
    assert api.get("/health").json()["estado"] == "degradado"
    mlflow.vivo = True
    assert api.get("/health").json() == {"estado": "ok"}


def test_si_el_verificador_de_mlflow_explota_sigue_siendo_200(api, estado):
    def explota(uri):
        raise RuntimeError("boom")

    estado.verificar_mlflow = explota
    r = api.get("/health")
    assert r.status_code == 200 and r.json()["motivo"] == "MLflow no disponible"


def test_mlflow_sin_configurar_cuenta_como_no_disponible(api, estado):
    estado.mlflow_uri = None
    estado.verificar_mlflow = lambda uri: bool(uri)  # sin URI no hay a quién preguntar
    assert api.get("/health").json() == {"estado": "degradado", "motivo": "MLflow no disponible"}


def test_datos_y_llm_sin_cargar_se_reportan_y_siguen_en_200(api_degradada):
    r = api_degradada.get("/health")
    assert r.status_code == 200
    j = r.json()
    assert j["estado"] == "degradado"
    assert "Datos no cargados" in j["motivo"] and "LLM sin configurar" in j["motivo"]


def test_todo_caido_a_la_vez_sigue_en_200(api_degradada, mlflow):
    mlflow.vivo = False
    r = api_degradada.get("/health")
    assert r.status_code == 200 and "MLflow no disponible" in r.json()["motivo"]


def test_no_expone_secretos_ni_detalles(api_degradada, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-SECRETA")
    texto = api_degradada.get("/health").text
    assert "SECRETA" not in texto and "sk-or" not in texto
    assert set(api_degradada.get("/health").json()) == {"estado", "motivo"}


@pytest.mark.parametrize("metodo", ["post", "put", "delete"])
def test_solo_acepta_get(api, metodo):
    assert getattr(api, metodo)("/health").status_code == 405
