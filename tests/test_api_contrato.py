"""Contrato HTTP de `POST /v1/pedidos/interpretar`: validación, 404, forma de la respuesta,
comportamiento y fallos. Sin LLM real, sin MLflow y sin leer los parquets (ver `conftest.py`)."""

import json

import pytest
from langchain_core.exceptions import OutputParserException

from conftest import CUERPO, KOLA600, extraccion, pide
from novapedidos.pipeline import Dependencias
from novapedidos.schemas import Accion, Extraccion

URL = "/v1/pedidos/interpretar"

CAMPOS_PEDIDO = {
    "estado",
    "lineas",
    "total",
    "fecha_entrega",
    "sustituciones",
    "pendientes",
    "motivos_revision",
    "mensaje_cliente",
}
CAMPOS_LINEA = {"sku", "cantidad", "precio_unitario", "descuento_pct", "subtotal"}


def interpretar(api, cuerpo=None, **cambios):
    return api.post(URL, json={**(cuerpo or CUERPO), **cambios})


# --------------------------------------------------------------------------- 422: validación


@pytest.mark.parametrize(
    ("cambios", "loc"),
    [
        ({"mensajes": []}, ("body", "mensajes")),
        ({"mensajes": ["   ", ""]}, ("body",)),
        ({"mensajes": ["x" * 2001]}, ("body", "mensajes", 0)),
        ({"mensajes": ["hola"] * 21}, ("body", "mensajes")),
        ({"mensajes": "hola"}, ("body", "mensajes")),
        ({"mensajes": [123]}, ("body", "mensajes", 0)),
        ({"mensajes": None}, ("body", "mensajes")),
        ({"fecha_hora": "mañana"}, ("body", "fecha_hora")),
        ({"fecha_hora": None}, ("body", "fecha_hora")),
        ({"cliente_id": ""}, ("body", "cliente_id")),
        ({"cliente_id": "C" * 21}, ("body", "cliente_id")),
        ({"cliente_id": 7}, ("body", "cliente_id")),
        ({"es_pedido": True}, ("body", "es_pedido")),  # campos desconocidos se rechazan
    ],
    ids=[
        "mensajes-vacio",
        "mensajes-en-blanco",
        "mensaje-muy-largo",
        "demasiados-mensajes",
        "mensajes-no-es-lista",
        "mensaje-no-es-texto",
        "mensajes-null",
        "fecha-invalida",
        "fecha-null",
        "cliente-vacio",
        "cliente-muy-largo",
        "cliente-no-es-texto",
        "campo-extra",
    ],
)
def test_entrada_invalida_es_422_y_no_llega_al_llm(api, llm, cambios, loc):
    r = interpretar(api, **cambios)
    assert r.status_code == 422
    errores = r.json()["detail"]
    assert errores and tuple(errores[0]["loc"]) == loc
    assert llm.llamadas == []


@pytest.mark.parametrize("campo", ["cliente_id", "fecha_hora", "mensajes"])
def test_falta_un_campo_obligatorio_es_422(api, campo):
    cuerpo = {k: v for k, v in CUERPO.items() if k != campo}
    r = api.post(URL, json=cuerpo)
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"] == ["body", campo]


@pytest.mark.parametrize(
    "envio",
    [
        {"content": "no es json", "headers": {"content-type": "application/json"}},
        {"content": "", "headers": {"content-type": "application/json"}},
        {"content": "[]", "headers": {"content-type": "application/json"}},
        {"data": {"cliente_id": "C001"}},  # formulario, no JSON
    ],
    ids=["json-roto", "cuerpo-vacio", "lista-en-vez-de-objeto", "formulario"],
)
def test_cuerpo_que_no_es_un_objeto_json_es_422(api, llm, envio):
    assert api.post(URL, **envio).status_code == 422
    assert llm.llamadas == []


def test_metodo_o_ruta_incorrectos(api):
    assert api.get(URL).status_code == 405
    assert api.post("/v1/otra-cosa", json=CUERPO).status_code == 404


# --------------------------------------------------------------------------- 404: cliente


def test_cliente_inexistente_es_404_sin_gastar_tokens(api, llm):
    r = interpretar(api, cliente_id="C999")
    assert r.status_code == 404
    assert r.json() == {"detail": "Cliente no encontrado", "request_id": r.headers["X-Request-ID"]}
    assert llm.llamadas == []  # el cliente se verifica antes de llamar al LLM


# --------------------------------------------------------------------------- 200: contrato


def test_respuesta_tiene_exactamente_los_campos_del_contrato(api, llm):
    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    r = interpretar(api)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/json"
    j = r.json()
    assert set(j) == CAMPOS_PEDIDO  # y nada más: tokens, latencias y modelo no salen
    assert set(j["lineas"][0]) == CAMPOS_LINEA


def test_tipos_y_formato_de_los_campos(api, llm):
    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    j = interpretar(api).json()
    assert j["estado"] == "confirmado"
    assert j["fecha_entrega"] == "2026-12-04"  # texto AAAA-MM-DD, no timestamp
    ln = j["lineas"][0]
    assert isinstance(ln["sku"], str) and isinstance(ln["cantidad"], int)
    assert isinstance(ln["descuento_pct"], int)
    assert isinstance(ln["precio_unitario"], float) and isinstance(ln["subtotal"], float)
    assert isinstance(j["total"], float) and isinstance(j["mensaje_cliente"], str)
    assert j["sustituciones"] == [] and j["pendientes"] == [] and j["motivos_revision"] == []


def test_el_total_es_la_suma_de_los_subtotales(api, llm):
    llm.responde(
        extraccion(
            pide("2 kola 600", cantidad=2, **KOLA600),
            pide("3 kola litro y medio", "B02", 3, producto="Kola Norte 1.5 L"),
        )
    )
    j = interpretar(api, mensajes=["2 kola 600 y 3 kola litro y medio"]).json()
    assert [(x["sku"], x["subtotal"]) for x in j["lineas"]] == [("B01", 240.0), ("B02", 432.0)]
    assert j["total"] == sum(x["subtotal"] for x in j["lineas"]) == 672.0


def test_respuesta_en_encabezados(api, llm):
    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    r = interpretar(api)
    assert len(r.headers["X-Request-ID"]) == 32


def test_fuera_de_alcance_tiene_forma_propia(api, llm):
    llm.responde(Extraccion(es_pedido=False))
    j = interpretar(api, mensajes=["gracias don, ya llegó todo"]).json()
    assert set(j) == CAMPOS_PEDIDO
    assert (j["estado"], j["lineas"], j["total"], j["fecha_entrega"]) == (
        "fuera_de_alcance",
        [],
        0.0,
        None,
    )
    assert "Gracias por escribirnos" in j["mensaje_cliente"]


# --------------------------------------------------------------------------- 200: comportamiento


def test_pedido_confirmado_calcula_precio_total_y_fecha(api, llm):
    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    j = interpretar(api).json()
    assert j["lineas"] == [
        {
            "sku": "B01",
            "cantidad": 2,
            "precio_unitario": 120.0,
            "descuento_pct": 0,
            "subtotal": 240.0,
        }
    ]
    assert j["total"] == 240.0 and j["fecha_entrega"] == "2026-12-04"  # martes 09:00 -> viernes


def test_el_descuento_por_escala_lo_calcula_el_codigo(api, llm):
    llm.responde(extraccion(pide("10 kola 600", cantidad=10, **KOLA600)))
    ln = interpretar(api, mensajes=["10 kola 600"]).json()["lineas"][0]
    assert (ln["descuento_pct"], ln["subtotal"]) == (3, 1164.0)  # 10 x 120 x 0.97


def test_la_hora_de_corte_mueve_la_fecha_de_entrega(api, llm):
    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    antes = interpretar(api, fecha_hora="2026-12-03T13:00:00").json()  # jueves antes de las 14
    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    despues = interpretar(api, fecha_hora="2026-12-03T15:00:00").json()  # jueves después
    assert antes["fecha_entrega"] == "2026-12-04" and despues["fecha_entrega"] == "2026-12-08"


def test_unidades_sueltas_se_convierten_a_fardos(api, llm):
    llm.responde(extraccion(pide("48 kola 600", cantidad=48, unidad="unidades", **KOLA600)))
    ln = interpretar(api, mensajes=["48 kola 600"]).json()["lineas"][0]
    assert (ln["sku"], ln["cantidad"]) == ("B01", 2)


def test_la_correccion_reemplaza_la_cantidad(api, llm):
    llm.responde(
        extraccion(
            pide("2 kola 600", cantidad=2, **KOLA600),
            pide("mejor 3", cantidad=3, accion=Accion.CORREGIR, **KOLA600),
        )
    )
    j = interpretar(api, mensajes=["2 kola 600, mejor 3"]).json()
    assert [(x["sku"], x["cantidad"]) for x in j["lineas"]] == [("B01", 3)]


def test_producto_ambiguo_va_a_revision_y_lo_demas_sigue(api, llm):
    llm.responde(
        extraccion(
            pide("2 kola 600", cantidad=2, **KOLA600),
            pide("arroz", cantidad=1, producto="arroz", candidatos=["A01", "A02"]),
        )
    )
    j = interpretar(api, mensajes=["2 kola 600 y arroz"]).json()
    assert j["estado"] == "requiere_revision"
    assert j["motivos_revision"] == ["producto_ambiguo"]
    assert j["pendientes"] == [
        {"motivo": "producto_ambiguo", "texto": "arroz", "opciones": ["A01", "A02"]}
    ]
    assert [x["sku"] for x in j["lineas"]] == ["B01"]


def test_producto_inexistente_nunca_se_inventa(api, llm):
    llm.responde(extraccion(pide("velas", cantidad=2, producto="velas")))
    j = interpretar(api, mensajes=["2 velas"]).json()
    assert j["estado"] == "requiere_revision" and j["lineas"] == [] and j["total"] == 0.0
    assert [x["motivo"] for x in j["pendientes"]] == ["producto_no_existe"]


def test_agotado_sin_sustituto_queda_pendiente_con_el_nombre_del_catalogo(api, llm):
    llm.responde(extraccion(pide("frijol", "A03", 1, producto="Frijol Doña Rosa 1 lb")))
    j = interpretar(api, mensajes=["1 frijol"]).json()
    assert j["pendientes"] == [
        {"motivo": "agotado_sin_sustituto", "texto": "Frijol Doña Rosa 1 lb", "opciones": ["A03"]}
    ]


def test_credito_excedido_pide_revision_al_final_de_los_motivos(api, llm):
    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    j = interpretar(api, cliente_id="C002").json()
    assert j["estado"] == "requiere_revision"
    assert j["motivos_revision"] == ["credito_excedido"]
    assert [x["sku"] for x in j["lineas"]] == ["B01"]  # el pedido se arma; una persona decide


def test_varios_mensajes_se_tratan_como_un_solo_pedido(api, llm):
    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    interpretar(api, mensajes=["buenas", "2 kola 600", "eso es todo"])
    assert "Mensaje 3: eso es todo" in llm.llamadas[0]["mensajes"]


def test_lo_de_siempre_sin_historial_va_a_revision(api, llm):
    llm.responde(Extraccion(es_pedido=True, usa_historial=True))
    j = interpretar(api, mensajes=["lo de siempre"]).json()
    assert [x["motivo"] for x in j["pendientes"]] == ["sin_historial"]


def test_si_el_llm_se_contradice_se_trata_como_pedido(api, llm):
    llm.responde(
        Extraccion(es_pedido=False, operaciones=[pide("2 kola 600", cantidad=2, **KOLA600)])
    )
    assert interpretar(api).json()["estado"] == "confirmado"


def test_un_mensaje_invalido_del_llm_se_reintenta_y_se_recupera(api, llm):
    llm.responde(OutputParserException("JSON roto"), extraccion(pide("2 kola 600", "B01", 2)))
    r = interpretar(api)
    assert r.status_code == 200 and len(llm.llamadas) == 2
    assert "JSON roto" in llm.llamadas[1]["correccion"]


def test_el_texto_del_cliente_no_se_inventa(api, llm):
    # el LLM cita algo que el cliente no dijo: se rechaza, se reintenta y termina en revisión
    llm.responde(extraccion(pide("5 cajas de whisky", "B01", 5)))
    j = interpretar(api).json()
    assert j["motivos_revision"] == ["extraccion_fallida"] and j["lineas"] == []


# --------------------------------------------------------------------------- fallos


@pytest.mark.parametrize(
    "falla",
    [
        RuntimeError("OpenRouter caído"),
        TimeoutError("timeout"),
        OutputParserException("JSON roto"),
        ValueError("respuesta incoherente"),
    ],
    ids=["transporte", "timeout", "json-roto", "incoherente"],
)
def test_si_el_llm_falla_no_es_un_error_http_sino_revision_humana(api, llm, falla):
    llm.responde(falla)
    r = interpretar(api, mensajes=["mándeme 2 kola 600"])
    assert r.status_code == 200
    j = r.json()
    assert j["estado"] == "requiere_revision"
    assert j["motivos_revision"] == ["extraccion_fallida"]
    assert j["lineas"] == [] and j["total"] == 0.0
    assert j["pendientes"][0]["texto"] == "mándeme 2 kola 600"  # el mensaje no se pierde
    assert j["fecha_entrega"] == "2026-12-04" and j["mensaje_cliente"]
    assert "OpenRouter" not in json.dumps(j)  # la causa técnica no sale al cliente


def test_error_inesperado_es_500_sin_detalles_internos(api, estado):
    class RedactorRoto:
        def redactar(self, pedido, fecha_hora):
            raise RuntimeError("secreto-interno /ruta/privada sk-or-123")

    estado.deps = Dependencias(estado.datos, estado.deps.extractor, RedactorRoto())
    r = interpretar(api)
    assert r.status_code == 500
    assert r.json() == {"detail": "Error interno", "request_id": r.headers["X-Request-ID"]}
    assert "secreto" not in r.text and "sk-or" not in r.text


def test_respuesta_inconsistente_falla_en_el_servidor_no_en_el_cliente(api, llm, estado):
    class RedactorMalo:
        def redactar(self, pedido, fecha_hora):
            return 12345  # no es texto: el contrato lo rechaza al construir la respuesta

    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    estado.deps = Dependencias(estado.datos, estado.deps.extractor, RedactorMalo())
    r = interpretar(api)
    assert r.status_code == 500 and r.json()["detail"] == "Error interno"


def test_servicio_degradado_responde_503(api_degradada):
    r = interpretar(api_degradada)
    assert r.status_code == 503
    assert r.json()["detail"].startswith("Servicio no disponible")
    assert "request_id" in r.json()
