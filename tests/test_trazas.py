"""Trazas de MLflow: forma del árbol, contexto (tags, metadata, costo) y tolerancia a fallos.

Se usa un almacén sqlite temporal (sin servidor ni red) y un modelo de chat falso con tokens.
"""

import json
import os
import threading
import time
import uuid
from datetime import datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import mlflow
import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.output_parsers import PydanticOutputParser
from mlflow.tracing.provider import is_tracing_enabled

from conftest import KOLA600, extraccion, pide
from novapedidos import trazas
from novapedidos.extractor import Extractor, construir_prompt
from novapedidos.mensaje import Redactor
from novapedidos.pipeline import (
    ClienteNoEncontrado,
    Dependencias,
    interpretar,
    interpretar_con_metadatos,
)
from novapedidos.precios import PrecioModelo, costo_usd
from novapedidos.schemas import Extraccion, Solicitud

pytestmark = pytest.mark.trazas

USO = {"input_tokens": 1000, "output_tokens": 50, "total_tokens": 1050}
PRECIO = PrecioModelo(entrada=Decimal("0.000000021"), salida=Decimal("0.000000063"))
ETAPAS = ["extraer", "resolver", "calcular", "generar_mensaje"]
SOLICITUD = Solicitud(
    cliente_id="C001", fecha_hora=datetime(2026, 12, 1, 9, 0), mensajes=["mándeme 2 kola 600"]
)


@pytest.fixture(scope="session")
def _sqlite_de_sesion(tmp_path_factory):
    """Crear el esquema de sqlite cuesta ~5 s: se hace una sola vez por sesión."""
    previo = mlflow.get_tracking_uri()
    carpeta = tmp_path_factory.mktemp("mlflow")
    mlflow.set_tracking_uri(f"sqlite:///{carpeta / 'mlflow.db'}")
    yield carpeta
    mlflow.set_tracking_uri(previo)


@pytest.fixture
def almacen(_sqlite_de_sesion):
    """MLflow real sobre sqlite, con un experimento propio por prueba."""
    nombre = f"pruebas-{uuid.uuid4().hex[:8]}"
    # artifact_location propio: por omisión sqlite escribiría en ./mlruns
    mlflow.create_experiment(nombre, artifact_location=str(_sqlite_de_sesion / nombre))
    experimento = mlflow.set_experiment(nombre)
    mlflow.tracing.enable()
    mlflow.langchain.autolog()
    yield experimento.experiment_id
    mlflow.langchain.autolog(disable=True)


def deps_con_llm_falso(datos_falsos, *contenidos, precio=PRECIO):
    """Cadena REAL (prompt -> modelo -> parser); el modelo es falso pero reporta tokens."""
    modelo = GenericFakeChatModel(
        messages=iter(
            [
                AIMessage(
                    content=c, usage_metadata=USO, response_metadata={"model_name": "falso/m"}
                )
                for c in contenidos
            ]
        )
    )
    prompt = construir_prompt(datos_falsos.productos, datos_falsos.sinonimos)
    cadena = prompt | modelo | PydanticOutputParser(pydantic_object=Extraccion)
    extractor = Extractor(cadena, max_intentos=2, modelo="falso/m")
    return Dependencias(datos_falsos, extractor, Redactor(datos_falsos.productos), precio)


PEDIDO_JSON = extraccion(pide("2 kola 600", cantidad=2, **KOLA600)).model_dump_json()


def ultima_traza():
    """La traza de la prueba. La exportación es asíncrona: se espera (hasta 10 s) a que llegue."""
    experimento = _actual()
    limite = time.monotonic() + 10
    while True:
        mlflow.flush_trace_async_logging()
        encontradas = mlflow.search_traces(locations=[experimento], return_type="list")
        if encontradas or time.monotonic() > limite:
            break
        time.sleep(0.2)
    assert len(encontradas) == 1, f"se esperaba exactamente una traza, hay {len(encontradas)}"
    return encontradas[0]


def _actual() -> str:
    from mlflow.tracking.fluent import _get_experiment_id

    return _get_experiment_id()


def spans(traza):
    return {s.name: s for s in traza.data.spans}


# --------------------------------------------------------------------------- árbol


def test_cada_solicitud_deja_un_arbol_con_las_cuatro_etapas(almacen, datos_falsos):
    interpretar(SOLICITUD, deps_con_llm_falso(datos_falsos, PEDIDO_JSON))
    por_nombre = spans(ultima_traza())

    raiz = por_nombre["interpretar"]
    assert raiz.parent_id is None
    for etapa in ETAPAS:
        assert por_nombre[etapa].parent_id == raiz.span_id, etapa
        assert por_nombre[etapa].end_time_ns >= por_nombre[etapa].start_time_ns  # duración
    orden = sorted(ETAPAS, key=lambda e: por_nombre[e].start_time_ns)
    assert orden == ETAPAS


def test_el_autolog_cuelga_la_llamada_al_llm_de_extraer_con_prompt_respuesta_y_tokens(
    almacen, datos_falsos
):
    interpretar(SOLICITUD, deps_con_llm_falso(datos_falsos, PEDIDO_JSON))
    traza = ultima_traza()
    por_id = {s.span_id: s for s in traza.data.spans}
    extraer = spans(traza)["extraer"]

    llm = [s for s in traza.data.spans if s.span_type == "CHAT_MODEL"]
    assert len(llm) == 1
    # el span del modelo es descendiente de `extraer`
    padre = por_id[llm[0].parent_id]
    while padre.name != "extraer":
        padre = por_id[padre.parent_id]
    assert padre.span_id == extraer.span_id
    # prompt (entrada) y respuesta (salida) quedan registrados
    assert "mándeme 2 kola 600" in json.dumps(llm[0].inputs, ensure_ascii=False)
    assert "operaciones" in json.dumps(llm[0].outputs, ensure_ascii=False)
    # tokens, capturados por el autolog
    uso = json.loads(traza.info.trace_metadata["mlflow.trace.tokenUsage"])
    assert (uso["input_tokens"], uso["output_tokens"]) == (1000, 50)


def test_las_entradas_de_los_spans_no_arrastran_el_catalogo(almacen, datos_falsos):
    interpretar(SOLICITUD, deps_con_llm_falso(datos_falsos, PEDIDO_JSON))
    for s in ultima_traza().data.spans:
        if s.name in {"interpretar", *ETAPAS}:
            assert len(json.dumps(s.inputs, default=str)) < 5000, s.name
            assert "Arroz La Ceiba" not in json.dumps(s.inputs, default=str)


# --------------------------------------------------------------------------- contexto


def test_la_raiz_agrega_tags_metadata_y_costo(almacen, datos_falsos):
    deps = deps_con_llm_falso(datos_falsos, PEDIDO_JSON)
    r = interpretar_con_metadatos(SOLICITUD, deps, request_id="rid-77")
    info = ultima_traza().info

    assert info.tags["cliente_id"] == "C001"
    assert info.tags["estado"] == "confirmado"
    assert info.tags["modelo"] == "falso/m" and info.tags["version_prompt"] == "v1"
    assert info.tags["request_id"] == "rid-77" and info.client_request_id == "rid-77"
    assert info.tags["extraccion_fallida"] == "false"

    m = info.trace_metadata
    assert (m["tokens_entrada"], m["tokens_salida"], m["tokens_total"]) == ("1000", "50", "1050")
    esperado = costo_usd(PRECIO, 1000, 50)  # 1000 x 0.000000021 + 50 x 0.000000063
    assert esperado == Decimal("0.00002415")
    assert Decimal(m["costo_usd"]) == esperado
    assert r.metadatos.costo_usd == pytest.approx(float(esperado))
    assert float(m["latencia_extraer_s"]) >= 0 and "latencia_total_s" in m


def test_sin_precio_el_costo_se_omite_sin_fallar(almacen, datos_falsos):
    interpretar(SOLICITUD, deps_con_llm_falso(datos_falsos, PEDIDO_JSON, precio=None))
    assert "costo_usd" not in ultima_traza().info.trace_metadata


def test_anotar_agrega_si_no_existe_y_actualiza_si_existe(almacen):
    @mlflow.trace(name="raiz")
    def raiz():
        trazas.anotar(tags={"a": "1"}, metadata={"n": 1})
        trazas.anotar(tags={"a": "2", "b": "x"}, metadata={"n": 2})

    raiz()
    info = ultima_traza().info
    assert (info.tags["a"], info.tags["b"], info.trace_metadata["n"]) == ("2", "x", "2")


def test_el_fallo_del_llm_queda_marcado_en_la_traza(almacen, datos_falsos):
    interpretar(SOLICITUD, deps_con_llm_falso(datos_falsos, "{roto", "{roto"))
    info = ultima_traza().info
    assert info.tags["extraccion_fallida"] == "true"
    assert info.tags["estado"] == "requiere_revision"
    assert info.trace_metadata["intentos_llm"] == "2"


def test_cliente_inexistente_deja_traza_con_error_y_sin_etapa_de_llm(almacen, datos_falsos):
    solicitud = SOLICITUD.model_copy(update={"cliente_id": "C999"})
    with pytest.raises(ClienteNoEncontrado):
        interpretar(solicitud, deps_con_llm_falso(datos_falsos, PEDIDO_JSON))
    traza = ultima_traza()
    assert traza.info.state.value == "ERROR"
    assert traza.info.tags["cliente_id"] == "C999"
    assert "extraer" not in spans(traza)


# --------------------------------------------------------------------------- tolerancia


def test_anotar_nunca_lanza_aunque_no_haya_traza_activa_ni_mlflow(monkeypatch):
    trazas.anotar(tags={"a": "1"}, metadata={"b": 2}, request_id="x")  # sin traza activa

    def explota(**kwargs):
        raise RuntimeError("mlflow caído")

    monkeypatch.setattr(mlflow, "update_current_trace", explota)
    trazas.anotar(tags={"a": "1"})


def test_los_spans_no_alteran_el_resultado_si_mlflow_falla(datos_falsos, monkeypatch):
    # Con el trazado activo pero el servidor inalcanzable, la respuesta es la misma.
    with mock.patch.dict(os.environ, {"MLFLOW_HTTP_REQUEST_MAX_RETRIES": "0"}):
        mlflow.set_tracking_uri("http://127.0.0.1:9")  # nadie escucha
        mlflow.tracing.enable()
        try:
            r = interpretar(SOLICITUD, deps_con_llm_falso(datos_falsos, PEDIDO_JSON))
        finally:
            mlflow.tracing.disable()
            mlflow.set_tracking_uri("sqlite:///:memory:")
    assert r.estado.value == "confirmado"


class _MLflowFalso(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()

    def log_message(self, *args):
        pass


def _puerto_libre() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def entorno_limpio():
    with mock.patch.dict(os.environ):
        previo = mlflow.get_tracking_uri()
        yield
        mlflow.langchain.autolog(disable=True)
        mlflow.set_tracking_uri(previo)


def test_con_mlflow_caido_el_arranque_no_espera_y_queda_reintentando(entorno_limpio, monkeypatch):
    monkeypatch.setattr(trazas, "ESPERA_INICIAL_S", 0.05)
    uri = f"http://127.0.0.1:{_puerto_libre()}"
    t = trazas.configurar(uri, "pruebas")
    try:
        assert t.activo is False and t._hilo.is_alive()
        assert not is_tracing_enabled()  # sin destino confirmado no se traza
    finally:
        t.detener()
    assert not t._hilo.is_alive()


def test_cuando_mlflow_vuelve_el_trazado_se_activa_solo(entorno_limpio, monkeypatch):
    monkeypatch.setattr(trazas, "ESPERA_INICIAL_S", 0.05)
    experimentos = []
    monkeypatch.setattr(mlflow, "set_experiment", experimentos.append)
    puerto = _puerto_libre()
    t = trazas.configurar(f"http://127.0.0.1:{puerto}", "pruebas")
    try:
        assert t.activo is False
        servidor = HTTPServer(("127.0.0.1", puerto), _MLflowFalso)  # MLflow "vuelve"
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        t._hilo.join(timeout=5)
        assert t.activo is True and experimentos == ["pruebas"]
        servidor.shutdown()
    finally:
        t.detener()


def test_sin_uri_no_hay_trazas_ni_hilo(entorno_limpio, monkeypatch):
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    t = trazas.configurar()
    assert t.activo is False and t._hilo is None


def test_el_experimento_sale_de_las_variables_de_entorno(entorno_limpio, monkeypatch):
    monkeypatch.setenv("MLFLOW_EXPERIMENT_NAME", "mi-experimento")
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    assert trazas.configurar().experimento == "mi-experimento"
    monkeypatch.delenv("MLFLOW_EXPERIMENT_NAME")
    assert trazas.configurar().experimento == trazas.EXPERIMENTO_POR_OMISION


def test_un_fallo_al_preparar_el_experimento_no_se_propaga(entorno_limpio, monkeypatch):
    puerto = _puerto_libre()
    servidor = HTTPServer(("127.0.0.1", puerto), _MLflowFalso)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    monkeypatch.setattr(trazas, "ESPERA_INICIAL_S", 60)

    def rota(nombre):
        raise RuntimeError("experimento roto")

    monkeypatch.setattr(mlflow, "set_experiment", rota)
    t = trazas.configurar(f"http://127.0.0.1:{puerto}", "x")
    try:
        assert t.activo is False
    finally:
        t.detener()
        servidor.shutdown()
