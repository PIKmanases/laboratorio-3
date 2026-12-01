"""Pipeline completo (`interpretar`) sin LLM real: el modelo es un `GenericFakeChatModel` que
responde la extracción dorada escrita a mano, dentro de la cadena REAL (prompt -> modelo ->
parser Pydantic) del `Extractor`."""

import json
from datetime import datetime
from pathlib import Path

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.runnables import RunnableLambda
from pydantic import ValidationError

from novapedidos.datos import cargar_datos
from novapedidos.extractor import Extractor, construir_prompt
from novapedidos.mensaje import Redactor
from novapedidos.pipeline import (
    ClienteNoEncontrado,
    Dependencias,
    construir_respuesta,
    interpretar,
    interpretar_con_metadatos,
)
from novapedidos.schemas import (
    Estado,
    Extraccion,
    MotivoPendiente,
    MotivoRevision,
    Operacion,
    Pedido,
    Solicitud,
)

RAIZ = Path(__file__).resolve().parents[1]
DEV = {
    c["id"]: c
    for c in map(json.loads, (RAIZ / "ejemplos" / "mensajes_dev.jsonl").read_text().splitlines())
}
GOLD = [
    json.loads(x) for x in (RAIZ / "ejemplos" / "extracciones_dev.jsonl").read_text().splitlines()
]
NOMBRES = {sku: p.nombre for sku, p in cargar_datos().productos.items()}
AHORA = datetime(2026, 12, 1, 9, 0)  # martes 09:00
USO = {"input_tokens": 1000, "output_tokens": 50, "total_tokens": 1050}


def solicitud(mensajes, cliente="C002"):
    return Solicitud(cliente_id=cliente, fecha_hora=AHORA, mensajes=mensajes)


def deps_con_modelo_falso(datos, *contenidos, max_intentos=3):
    """Cadena real del extractor; el modelo devuelve cada texto en orden, con uso de tokens."""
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
    prompt = construir_prompt(datos.productos, datos.sinonimos)
    cadena = prompt | modelo | PydanticOutputParser(pydantic_object=Extraccion)
    extractor = Extractor(cadena, max_intentos=max_intentos, modelo="falso/m")
    return Dependencias(datos, extractor, Redactor(datos.productos))


def deps_con(datos, *respuestas):
    """Extractor con cadena falsa (sin prompt) que devuelve/lanza cada respuesta en orden."""
    llamadas, pendientes = [], list(respuestas)

    def _invocar(entrada):
        llamadas.append(entrada)
        r = pendientes.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r

    extractor = Extractor(RunnableLambda(_invocar))
    extractor.llamadas = llamadas
    return Dependencias(datos, extractor, Redactor(datos.productos))


def op(texto, sku=None, cantidad=None, **kw):
    """Operación como la entregaría un LLM: `producto` es el nombre de catálogo si hay sku."""
    producto = NOMBRES.get(sku, texto)
    candidatos = [sku] if sku else []
    return Operacion(texto=texto, producto=producto, candidatos=candidatos, cantidad=cantidad, **kw)


# --------------------------------------------------------------------------- extremo a extremo


@pytest.mark.parametrize("caso", GOLD, ids=lambda c: c["id"])
def test_de_punta_a_punta_con_modelo_falso_produce_el_pedido_esperado(caso, datos):
    d = DEV[caso["id"]]
    e, esperado = d["entrada"], d["esperado"]
    deps = deps_con_modelo_falso(datos, json.dumps(caso["extraccion"]))

    r = interpretar_con_metadatos(Solicitud.model_validate(e), deps)
    obtenido = r.respuesta.model_dump(mode="json", exclude={"mensaje_cliente"})

    def por_sku(lineas):
        return sorted(lineas, key=lambda x: x["sku"])

    def clave(p):
        return (p["motivo"], p["opciones"], p["texto"])

    assert obtenido["estado"] == esperado["estado"]
    assert por_sku(obtenido["lineas"]) == por_sku(esperado["lineas"])
    assert obtenido["total"] == esperado["total"]
    assert obtenido["fecha_entrega"] == esperado["fecha_entrega"]
    assert obtenido["sustituciones"] == esperado["sustituciones"]
    assert sorted(obtenido["motivos_revision"]) == sorted(esperado["motivos_revision"])
    assert sorted(obtenido["pendientes"], key=clave) == sorted(esperado["pendientes"], key=clave)
    assert r.respuesta.mensaje_cliente  # siempre hay mensaje para el cliente


def test_los_metadatos_traen_tokens_modelo_prompt_y_latencias_aparte_de_la_respuesta(datos):
    caso = GOLD[0]
    deps = deps_con_modelo_falso(datos, json.dumps(caso["extraccion"]))
    r = interpretar_con_metadatos(Solicitud.model_validate(DEV[caso["id"]]["entrada"]), deps)

    m = r.metadatos
    assert (m.tokens_entrada, m.tokens_salida, m.tokens_total) == (1000, 50, 1050)
    assert (m.intentos_llm, m.modelo, m.version_prompt) == (1, "falso/m", "v1")
    assert not m.extraccion_fallida
    assert {"extraer", "resolver", "calcular", "generar_mensaje"} <= set(m.latencias_s)
    assert m.latencia_total_s >= sum(m.latencias_s.values()) > 0
    assert "latencia_extraer_s" in m.a_dict()
    # nada de eso viaja en la respuesta al cliente
    campos = set(r.respuesta.model_dump())
    assert not campos & {"tokens_entrada", "latencias_s", "modelo", "version_prompt"}


def test_los_tokens_de_los_reintentos_se_suman(datos):
    bueno = json.dumps(GOLD[0]["extraccion"])
    deps = deps_con_modelo_falso(datos, "{roto", bueno)
    r = interpretar_con_metadatos(Solicitud.model_validate(DEV[GOLD[0]["id"]]["entrada"]), deps)
    assert r.metadatos.intentos_llm == 2
    assert r.metadatos.tokens_entrada == 2000


def test_interpretar_devuelve_solo_la_respuesta(datos):
    caso = GOLD[0]
    deps = deps_con_modelo_falso(datos, json.dumps(caso["extraccion"]))
    r = interpretar(Solicitud.model_validate(DEV[caso["id"]]["entrada"]), deps)
    assert isinstance(r, Pedido) and r.estado.value == DEV[caso["id"]]["esperado"]["estado"]


# --------------------------------------------------------------------------- casos borde


def test_cliente_inexistente_falla_antes_de_llamar_al_llm(datos):
    deps = deps_con(datos, Extraccion(es_pedido=True, operaciones=[op("kola", "B01")]))
    with pytest.raises(ClienteNoEncontrado):
        interpretar(solicitud(["kola"], cliente="C999"), deps)
    assert deps.extractor.llamadas == []  # ni un token gastado


def test_fuera_de_alcance_responde_de_inmediato_con_mensaje_neutro(datos):
    deps = deps_con(datos, Extraccion(es_pedido=False))
    r = interpretar_con_metadatos(solicitud(["gracias don, todo bien"]), deps)
    p = r.respuesta
    assert p.estado is Estado.FUERA_DE_ALCANCE
    assert p.lineas == [] and p.total == 0 and p.fecha_entrega is None
    assert "Gracias por escribirnos" in p.mensaje_cliente
    assert "resolver" not in r.metadatos.latencias_s  # no corrió el resto del pipeline


def test_si_el_llm_se_contradice_se_trata_como_pedido(datos):
    contradictoria = Extraccion(es_pedido=False, operaciones=[op("2 kola", "B01", 2)])
    p = interpretar(solicitud(["2 kola"]), deps_con(datos, contradictoria))
    assert p.estado is Estado.CONFIRMADO
    assert [(ln.sku, ln.cantidad) for ln in p.lineas] == [("B01", 2)]


def test_si_el_llm_falla_tras_los_reintentos_va_a_revision_y_conserva_el_texto(datos):
    deps = deps_con_modelo_falso(datos, "{roto", "{roto", "{roto")
    r = interpretar_con_metadatos(solicitud(["mándeme 2 kola"]), deps)
    p = r.respuesta
    assert p.estado is Estado.REQUIERE_REVISION
    assert p.motivos_revision == [MotivoRevision.EXTRACCION_FALLIDA]
    assert p.pendientes[0].texto == "mándeme 2 kola"
    assert p.lineas == [] and p.total == 0
    assert r.metadatos.extraccion_fallida
    # el costo de los intentos fallidos no se pierde
    assert r.metadatos.intentos_llm == 3 and r.metadatos.tokens_entrada == 3000


def test_pedido_sin_lineas_ni_pendientes_es_fuera_de_alcance(datos):
    ext = Extraccion(
        es_pedido=True,
        operaciones=[op("2 kola", "B01", 2), op("sin kola", "B01", accion="quitar")],
    )
    p = interpretar(solicitud(["2 kola, no mejor sin kola"]), deps_con(datos, ext))
    assert p.estado is Estado.FUERA_DE_ALCANCE
    assert p.lineas == [] and p.pendientes == [] and p.fecha_entrega is None


def test_quitar_un_producto_que_no_existe_se_ignora(datos):
    ext = Extraccion(
        es_pedido=True,
        operaciones=[op("2 kola", "B01", 2), op("sin velas", accion="quitar")],
    )
    p = interpretar(solicitud(["2 kola, sin velas"]), deps_con(datos, ext))
    assert p.estado is Estado.CONFIRMADO and p.pendientes == []


def test_corregir_un_producto_que_no_existe_genera_pendiente(datos):
    ext = Extraccion(
        es_pedido=True,
        operaciones=[op("2 kola", "B01", 2), op("mejor 3 velas", cantidad=3, accion="corregir")],
    )
    p = interpretar(solicitud(["2 kola, mejor 3 velas"]), deps_con(datos, ext))
    assert p.estado is Estado.REQUIERE_REVISION
    assert [x.motivo for x in p.pendientes] == [MotivoPendiente.PRODUCTO_NO_EXISTE]
    assert [(ln.sku, ln.cantidad) for ln in p.lineas] == [("B01", 2)]  # lo demás sigue en pie


def test_construir_respuesta_rechaza_un_pedido_incoherente(datos):
    roto = Pedido.model_construct(estado=Estado.CONFIRMADO, lineas=[], total=0.0)  # sin validar
    with pytest.raises(ValidationError):
        construir_respuesta(roto, "hola")
