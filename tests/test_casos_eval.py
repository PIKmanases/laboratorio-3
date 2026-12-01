"""Validación automática de los conjuntos de casos (dev y propios).

Tres conjuntos separados a propósito:
  * `ejemplos/mensajes_dev.jsonl` (ids D...): para iterar el prompt.
  * `eval/casos_propios.jsonl`    (ids E...): escritos aparte; NO se usan para ajustar nada.
  * `eval/casos_reserva.jsonl`    (ids R...): reserva; se corre UNA sola vez, con la configuración
    ya elegida. Estas pruebas solo validan el archivo, no ejecutan el sistema sobre él.

Estas pruebas no miden el sistema: comprueban que los ARCHIVOS estén bien formados y que el
esperado sea coherente con el esquema, con los parquets y con las políticas. Para el aritmético se
comparan dos implementaciones independientes (el generador `scripts/construir_casos_propios.py` y
las reglas de `reglas.py`); si discrepan, una de las dos está mal.
"""

import importlib
import json
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from novapedidos import reglas
from novapedidos.extractor import cargar_ejemplos
from novapedidos.schemas import (
    Estado,
    MotivoPendiente,
    MotivoRevision,
    PedidoRequest,
    PedidoResponse,
)

RAIZ = Path(__file__).resolve().parents[1]
CONJUNTOS = {
    "dev": RAIZ / "ejemplos" / "mensajes_dev.jsonl",
    "propios": RAIZ / "eval" / "casos_propios.jsonl",
    "reserva": RAIZ / "eval" / "casos_reserva.jsonl",
}
PREFIJO = {"dev": "D", "propios": "E", "reserva": "R"}


def leer(ruta: Path) -> list[dict]:
    return [json.loads(x) for x in ruta.read_text(encoding="utf-8").splitlines() if x.strip()]


CASOS = {nombre: leer(ruta) for nombre, ruta in CONJUNTOS.items()}
TODOS = [(nombre, c) for nombre, casos in CASOS.items() for c in casos]
PROPIOS = CASOS["propios"]


def por_caso(fn):
    """Parametriza una prueba sobre todos los casos de los dos conjuntos."""
    return pytest.mark.parametrize(
        ("conjunto", "caso"), TODOS, ids=[f"{n}-{c['id']}" for n, c in TODOS]
    )(fn)


# --------------------------------------------------------------------------- forma del archivo


@pytest.mark.parametrize("conjunto", CONJUNTOS)
def test_cada_linea_tiene_el_formato_del_dev_set(conjunto):
    for c in CASOS[conjunto]:
        assert list(c) == ["id", "tipo", "entrada", "esperado"], c["id"]
        assert list(c["entrada"]) == ["cliente_id", "fecha_hora", "mensajes"], c["id"]
        assert list(c["esperado"]) == [
            "estado",
            "lineas",
            "total",
            "fecha_entrega",
            "sustituciones",
            "pendientes",
            "motivos_revision",
        ], c["id"]


@pytest.mark.parametrize("conjunto", CONJUNTOS)
def test_los_archivos_estan_ordenados_y_sin_ids_repetidos(conjunto):
    ids = [c["id"] for c in CASOS[conjunto]]
    assert ids == sorted(ids) and len(ids) == len(set(ids))
    assert ids  # no vacío


# --------------------------------------------------------------------------- 1. entrada válida


@por_caso
def test_la_entrada_es_un_pedido_request_valido(conjunto, caso):
    PedidoRequest.model_validate(caso["entrada"])


# --------------------------------------------------------------------------- 2. esperado válido


@por_caso
def test_el_esperado_cumple_el_esquema_de_respuesta_salvo_el_mensaje(conjunto, caso):
    esperado = caso["esperado"]
    assert "mensaje_cliente" not in esperado  # el mensaje no forma parte del esperado
    respuesta = PedidoResponse.model_validate(esperado)  # valida también las invariantes
    assert respuesta.mensaje_cliente is None


# --------------------------------------------------------------------------- 3. skus y clientes


@por_caso
def test_clientes_y_skus_existen_en_los_parquets(conjunto, caso, datos):
    assert caso["entrada"]["cliente_id"] in datos.clientes
    e = caso["esperado"]
    skus = {ln["sku"] for ln in e["lineas"]}
    for s in e["sustituciones"]:
        skus |= {s["sku_solicitado"], s["sku_entregado"]}
    for p in e["pendientes"]:
        skus |= set(p["opciones"])
    assert skus <= set(datos.productos), skus - set(datos.productos)


# --------------------------------------------------------------------------- 4. coherencia


@por_caso
def test_el_total_es_la_suma_de_los_subtotales(conjunto, caso):
    e = caso["esperado"]
    suma = sum((Decimal(str(ln["subtotal"])) for ln in e["lineas"]), Decimal(0))
    assert Decimal(str(e["total"])) == suma


@por_caso
def test_el_estado_es_coherente_con_los_motivos(conjunto, caso):
    e = caso["esperado"]
    motivos = e["motivos_revision"]
    assert len(motivos) == len(set(motivos))
    # cada pendiente aporta su motivo; el único motivo sin pendiente es el crédito
    de_pendientes = {p["motivo"] for p in e["pendientes"]}
    assert set(motivos) - de_pendientes <= {"credito_excedido"}
    assert de_pendientes <= set(motivos)
    if e["estado"] == "confirmado":
        assert e["lineas"] and not motivos and not e["pendientes"]
    elif e["estado"] == "requiere_revision":
        assert motivos
    else:
        assert e["estado"] == "fuera_de_alcance"
        assert not (e["lineas"] or e["pendientes"] or motivos or e["sustituciones"])
        assert e["total"] == 0 and e["fecha_entrega"] is None
    if e["estado"] != "fuera_de_alcance":
        assert e["fecha_entrega"] is not None


@por_caso
def test_las_lineas_no_repiten_sku_y_las_sustituciones_tienen_linea(conjunto, caso):
    e = caso["esperado"]
    skus = [ln["sku"] for ln in e["lineas"]]
    assert len(skus) == len(set(skus))
    for s in e["sustituciones"]:
        assert s["sku_entregado"] in skus and s["sku_solicitado"] not in skus


# --------------------------------------------------------------------------- aritmética (cruzada)


@por_caso
def test_precios_descuentos_y_subtotales_siguen_las_politicas(conjunto, caso, datos):
    for ln in caso["esperado"]["lineas"]:
        p = datos.productos[ln["sku"]]
        assert ln["precio_unitario"] == float(p.precio), ln
        assert ln["descuento_pct"] == reglas.descuento_pct(
            p.categoria, ln["cantidad"], datos.escala
        )
        sub = reglas.subtotal(ln["cantidad"], p.precio, ln["descuento_pct"])
        assert Decimal(str(ln["subtotal"])) == sub, ln


@por_caso
def test_la_fecha_de_entrega_sigue_la_ruta_del_cliente(conjunto, caso, datos):
    e, entrada = caso["esperado"], caso["entrada"]
    if e["estado"] == "fuera_de_alcance":
        return
    cliente = datos.clientes[entrada["cliente_id"]]
    cuando = datetime.fromisoformat(entrada["fecha_hora"])
    assert e["fecha_entrega"] == reglas.fecha_entrega(cliente.dias_visita, cuando).isoformat()


@por_caso
def test_el_credito_excedido_coincide_con_el_saldo_y_el_limite(conjunto, caso, datos):
    e = caso["esperado"]
    cliente = datos.clientes[caso["entrada"]["cliente_id"]]
    excede = reglas.excede_credito(
        cliente.saldo_pendiente, Decimal(str(e["total"])), cliente.limite_credito
    )
    assert excede == ("credito_excedido" in e["motivos_revision"]), caso["id"]


@por_caso
def test_los_sustitutos_son_los_del_catalogo_y_estan_disponibles(conjunto, caso, datos):
    for s in caso["esperado"]["sustituciones"]:
        pedido, entregado = (
            datos.productos[s["sku_solicitado"]],
            datos.productos[s["sku_entregado"]],
        )
        assert not pedido.disponible and pedido.sustituto_sku == entregado.sku
        assert entregado.disponible


@por_caso
def test_los_agotados_sin_sustituto_realmente_no_tienen_alternativa(conjunto, caso, datos):
    for p in caso["esperado"]["pendientes"]:
        if p["motivo"] == "agotado_sin_sustituto":
            (sku,) = p["opciones"]
            producto = datos.productos[sku]
            assert reglas.sustituto_disponible(producto, datos.productos) is None


# --------------------------------------------------------------------------- separación


def test_los_conjuntos_no_comparten_ids_ni_mensajes():
    ids = {n: {c["id"] for c in cs} for n, cs in CASOS.items()}
    for nombre, conjunto in ids.items():
        assert all(i.startswith(PREFIJO[nombre]) for i in conjunto), nombre
    texto = {n: {" ".join(c["entrada"]["mensajes"]).lower() for c in cs} for n, cs in CASOS.items()}
    nombres = list(CASOS)
    for i, a in enumerate(nombres):
        for b in nombres[i + 1 :]:
            assert not ids[a] & ids[b], f"ids repetidos entre {a} y {b}"
            assert not texto[a] & texto[b], f"un mensaje de {b} repite uno de {a}"


@pytest.mark.parametrize("conjunto", ["propios", "reserva"])
def test_ningun_mensaje_de_evaluacion_esta_en_los_ejemplos_del_prompt(conjunto):
    """Si un caso de evaluación estuviera en el prompt, el modelo lo habría 'visto': trampa."""
    del_prompt = {m.lower() for e in cargar_ejemplos() for m in e["mensajes"]}
    mensajes = {m.lower() for c in CASOS[conjunto] for m in c["entrada"]["mensajes"]}
    assert not del_prompt & mensajes


# --------------------------------------------------------------------------- cobertura


def test_los_casos_propios_cubren_los_motivos_y_estados(datos):
    motivos = {m for c in PROPIOS for m in c["esperado"]["motivos_revision"]}
    # `sin_historial` y `extraccion_fallida` no se pueden provocar con un mensaje y estos datos
    esperados = {m.value for m in MotivoRevision} - {"sin_historial", "extraccion_fallida"}
    assert motivos == esperados
    assert {c["esperado"]["estado"] for c in PROPIOS} == {e.value for e in Estado}
    pendientes = {p["motivo"] for c in PROPIOS for p in c["esperado"]["pendientes"]}
    assert pendientes == {m.value for m in MotivoPendiente} - {
        "sin_historial",
        "extraccion_fallida",
    }


def test_los_casos_propios_usan_clientes_y_rutas_variadas(datos):
    clientes = {c["entrada"]["cliente_id"] for c in PROPIOS}
    rutas = {datos.clientes[c].dias_visita for c in clientes}
    assert len(rutas) >= 5  # varias combinaciones de días de visita, incluida la de solo sábado
    assert (5,) in rutas
    margen = {
        c: datos.clientes[c].limite_credito - datos.clientes[c].saldo_pendiente for c in clientes
    }
    assert min(margen.values()) <= 400  # clientes con poco margen para forzar el crédito


def test_hay_casos_de_lo_de_siempre_con_un_cancelado_al_final(datos):
    """Clientes cuyo pedido más reciente está cancelado: debe valer el último ENTREGADO."""
    cancelado_al_final = set()
    for cid in {c["entrada"]["cliente_id"] for c in PROPIOS}:
        h = [x for x in datos.historial if x.cliente_id == cid]
        if h and max(h, key=lambda x: x.fecha_entrega).estado == "cancelado":
            cancelado_al_final.add(cid)
    usados = {
        c["entrada"]["cliente_id"]
        for c in PROPIOS
        if c["tipo"] == "habitual" and c["entrada"]["cliente_id"] in cancelado_al_final
    }
    assert usados


# --------------------------------------------------------------------------- reproducibilidad


@pytest.mark.parametrize(
    ("conjunto", "script"),
    [("propios", "construir_casos_propios"), ("reserva", "construir_casos_reserva")],
)
def test_el_archivo_coincide_con_lo_que_genera_su_script(conjunto, script, datos):
    sys.path.insert(0, str(RAIZ / "scripts"))
    try:
        modulo = importlib.import_module(script)
        generado = importlib.import_module("construir_casos_propios").serializar(modulo.construir())
    finally:
        sys.path.remove(str(RAIZ / "scripts"))
    assert CONJUNTOS[conjunto].read_text(encoding="utf-8") == generado


def test_la_reserva_cubre_las_secciones_de_la_politica_sin_ser_un_calco(datos):
    reserva = CASOS["reserva"]
    assert len(reserva) >= 40
    estados = {c["esperado"]["estado"] for c in reserva}
    assert estados == {e.value for e in Estado}
    motivos = {m for c in reserva for m in c["esperado"]["motivos_revision"]}
    assert motivos == {m.value for m in MotivoRevision} - {"sin_historial", "extraccion_fallida"}
    clientes = {c["entrada"]["cliente_id"] for c in reserva}
    assert len(clientes) >= 20
