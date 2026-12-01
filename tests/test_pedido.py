import json
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import pytest

from novapedidos.pedido import ClienteDesconocido, construir_pedido
from novapedidos.reglas import (
    LineaHistorial,
    ultimo_pedido_entregado,
)
from novapedidos.schemas import (
    Accion,
    Estado,
    Extraccion,
    MotivoPendiente,
    MotivoRevision,
    Operacion,
    UnidadPedida,
)

EJEMPLOS = Path(__file__).resolve().parents[1] / "ejemplos" / "mensajes_dev.jsonl"
AHORA = datetime(2026, 12, 1, 9, 0)  # martes 09:00
C_MARTES_VIERNES = "C002"  # martes,viernes; límite 12000, saldo 2500


def item(texto, sku=None, cantidad=None, **kw):
    candidatos = kw.pop("candidatos", [sku] if sku else [])
    return Operacion(texto=texto, producto=texto, candidatos=candidatos, cantidad=cantidad, **kw)


def pedido(items, cliente=C_MARTES_VIERNES, cuando=AHORA, datos=None, **kw):
    return construir_pedido(
        cliente, cuando, Extraccion(es_pedido=True, operaciones=items, **kw), datos
    )


# --------------------------------------------------------------------------- cantidades §2


def test_sin_cantidad_es_una_unidad_de_venta(datos):
    p = pedido([item("y unas kolas", "B01")], datos=datos)
    assert [(ln.sku, ln.cantidad) for ln in p.lineas] == [("B01", 1)]


def test_unidades_sueltas_y_docenas_se_convierten(datos):
    p = pedido(
        [
            item("48 kola", "B01", 48, unidad=UnidadPedida.UNIDADES),  # fardo de 24 -> 2
            item("2 docenas", "B04", 2, unidad=UnidadPedida.DOCENAS),  # fardo de 24 -> 1
        ],
        datos=datos,
    )
    assert [(ln.sku, ln.cantidad) for ln in p.lineas] == [("B01", 2), ("B04", 1)]


def test_cantidad_no_convertible_genera_pendiente(datos):
    p = pedido([item("36 kola", "B01", 36, unidad=UnidadPedida.UNIDADES)], datos=datos)
    assert p.estado is Estado.REQUIERE_REVISION
    assert p.lineas == []
    assert p.pendientes[0].motivo is MotivoPendiente.CANTIDAD_NO_CONVERTIBLE
    assert p.motivos_revision == [MotivoRevision.CANTIDAD_NO_CONVERTIBLE]


def test_misma_cantidad_mencionada_dos_veces_se_suma(datos):
    p = pedido([item("kola", "B01", 2), item("más kola", "B01", 3)], datos=datos)
    assert [(ln.sku, ln.cantidad) for ln in p.lineas] == [("B01", 5)]


def test_correccion_reemplaza_en_vez_de_sumar(datos):
    p = pedido(
        [item("3 kola", "B01", 3), item("no, 5", "B01", 5, accion=Accion.CORREGIR)], datos=datos
    )
    assert [(ln.sku, ln.cantidad) for ln in p.lineas] == [("B01", 5)]


def test_quitar_elimina_la_linea(datos):
    p = pedido(
        [
            item("kola", "B01", 3),
            item("naranjita", "B04", 1),
            item("sin kola", "B01", accion=Accion.QUITAR),
        ],
        datos=datos,
    )
    assert [ln.sku for ln in p.lineas] == ["B04"]


# --------------------------------------------------------------------------- productos §1


def test_ambiguo_no_elige(datos):
    p = pedido([item("aceite", candidatos=["A06", "A07"], cantidad=2)], datos=datos)
    assert p.lineas == []
    pen = p.pendientes[0]
    assert pen.motivo is MotivoPendiente.PRODUCTO_AMBIGUO and pen.opciones == ["A06", "A07"]


def test_no_existe_no_inventa_sku(datos):
    p = pedido([item("cerveza", cantidad=2)], datos=datos)
    assert p.pendientes[0].motivo is MotivoPendiente.PRODUCTO_NO_EXISTE
    assert p.lineas == []


def test_sku_fuera_del_catalogo_es_no_existe(datos):
    p = pedido([item("algo", "ZZ99", 1)], datos=datos)
    assert p.pendientes[0].motivo is MotivoPendiente.PRODUCTO_NO_EXISTE


def test_un_solo_candidato_se_usa(datos):
    p = pedido([item("kola", candidatos=["B01"], cantidad=1)], datos=datos)
    assert p.lineas[0].sku == "B01"


# --------------------------------------------------------------------------- agotados §4


def test_agotado_con_sustituto(datos):
    p = pedido([item("aceite palma", "A07", 2)], datos=datos)  # A07 -> A06
    assert [(ln.sku, ln.cantidad) for ln in p.lineas] == [("A06", 2)]
    assert p.sustituciones[0].model_dump() == {
        "sku_solicitado": "A07",
        "sku_entregado": "A06",
        "cantidad": 2,
    }
    assert p.estado is Estado.CONFIRMADO


def test_sustituto_se_suma_si_ya_se_pidio(datos):
    p = pedido([item("a", "A06", 1), item("b", "A07", 2)], datos=datos)
    assert [(ln.sku, ln.cantidad) for ln in p.lineas] == [("A06", 3)]


def test_agotado_sin_sustituto(datos):
    p = pedido([item("café", "A13", 1)], datos=datos)
    assert p.estado is Estado.REQUIERE_REVISION
    assert p.pendientes[0].motivo is MotivoPendiente.AGOTADO_SIN_SUSTITUTO
    assert p.pendientes[0].opciones == ["A13"]


# --------------------------------------------------------------------------- precios §5


def test_descuento_usa_cantidad_de_la_linea(datos):
    p = pedido([item("sopa", "A14", 10)], datos=datos)
    assert p.lineas[0].descuento_pct == 4 and p.lineas[0].subtotal == 1497.6


# --------------------------------------------------------------------------- crédito §6


def test_credito_excedido_calcula_las_lineas_igual(datos):
    # C006: límite 5000, saldo 4600; 4 jabones rosa suman 672 > 400 disponibles
    p = pedido([item("jabón", "P01", 4)], cliente="C006", datos=datos)
    assert p.estado is Estado.REQUIERE_REVISION
    assert p.motivos_revision == [MotivoRevision.CREDITO_EXCEDIDO]
    assert p.total == 672.0 and p.pendientes == []


# --------------------------------------------------------------------------- habitual §3


def test_habitual_con_agregado_y_exclusion(datos):
    base = ultimo_pedido_entregado("C023", datos.historial)
    sku_quitar = next(iter(base))
    p = pedido(
        [item("más", "B11", 1), item("sin eso", sku_quitar, accion=Accion.QUITAR)],
        cliente="C023",
        datos=datos,
        usa_historial=True,
    )
    skus = {ln.sku for ln in p.lineas}
    assert "B11" in skus and sku_quitar not in skus
    assert skus >= set(base) - {sku_quitar}


def test_habitual_sin_historial_pide_revision(datos):
    sin_historial = replace(datos, historial=[])
    p = pedido([], datos=sin_historial, usa_historial=True)
    assert p.estado is Estado.REQUIERE_REVISION
    assert p.pendientes[0].motivo is MotivoPendiente.SIN_HISTORIAL


def test_habitual_cada_cliente_recibe_su_ultimo_entregado(datos):
    """Con los datos reales: coincide con el pedido entregado más reciente de cada cliente."""
    hist = datos.historial
    cancelados_al_final = 0
    for cid in datos.clientes:
        propias = [h for h in hist if h.cliente_id == cid]
        entregadas = [h for h in propias if h.estado == "entregado"]
        fecha = max(h.fecha_entrega for h in entregadas)
        esperado = {h.sku: h.cantidad for h in entregadas if h.fecha_entrega == fecha}
        assert ultimo_pedido_entregado(cid, hist) == esperado
        if max(h.fecha_entrega for h in propias) > fecha:
            cancelados_al_final += 1
    assert cancelados_al_final > 0  # el conjunto sí ejercita "el cancelado más reciente no cuenta"


def test_habitual_con_sku_descontinuado_va_a_pendientes(datos):
    hist = (
        LineaHistorial("PX", "C002", date(2026, 11, 20), "B01", 2, "entregado"),
        LineaHistorial("PX", "C002", date(2026, 11, 20), "ZZ99", 1, "entregado"),
    )
    p = pedido([], datos=replace(datos, historial=hist), usa_historial=True)
    assert [(ln.sku, ln.cantidad) for ln in p.lineas] == [("B01", 2)]  # lo vigente sí se pide
    assert p.estado is Estado.REQUIERE_REVISION
    assert p.pendientes[0].motivo is MotivoPendiente.PRODUCTO_NO_EXISTE
    assert "ZZ99" in p.pendientes[0].texto
    assert p.motivos_revision == [MotivoRevision.PRODUCTO_NO_EXISTE]


def test_habitual_solo_con_descontinuados_no_rompe(datos):
    hist = (LineaHistorial("PX", "C002", date(2026, 11, 20), "ZZ99", 1, "entregado"),)
    p = pedido([], datos=replace(datos, historial=hist), usa_historial=True)
    assert p.lineas == [] and p.estado is Estado.REQUIERE_REVISION
    assert p.total == 0 and p.fecha_entrega is not None


def test_quitar_producto_que_no_estaba_en_el_historial_no_hace_nada(datos):
    base = ultimo_pedido_entregado("C023", datos.historial)
    ajeno = next(s for s in datos.productos if s not in base and datos.productos[s].disponible)
    sin_quitar = pedido([], cliente="C023", datos=datos, usa_historial=True)
    con_quitar = pedido(
        [item("sin eso", ajeno, accion=Accion.QUITAR)],
        cliente="C023",
        datos=datos,
        usa_historial=True,
    )
    assert con_quitar == sin_quitar
    assert con_quitar.pendientes == [] and con_quitar.estado is Estado.CONFIRMADO


def test_quitar_producto_inexistente_o_sin_historial_no_rompe(datos):
    p = pedido([item("kola", "B01", 1), item("sin cerveza", accion=Accion.QUITAR)], datos=datos)
    assert [ln.sku for ln in p.lineas] == ["B01"] and p.pendientes == []
    p = pedido([item("sin ZZ", "ZZ99", accion=Accion.QUITAR)], datos=datos, usa_historial=True)
    assert p.pendientes == []  # nada que quitar de un sku que no existe


def test_quitar_ambiguo_con_un_solo_presente_quita_ese(datos):
    p = pedido(
        [
            item("aceite", "A06", 2),
            item("sin aceite", candidatos=["A06", "A07"], accion=Accion.QUITAR),
            item("kola", "B01", 1),
        ],
        datos=datos,
    )
    assert [ln.sku for ln in p.lineas] == ["B01"]


def test_quitar_ambiguo_con_varios_presentes_pide_revision(datos):
    p = pedido(
        [
            item("a", "A06", 2),
            item("b", "A07", 1),
            item("sin aceite", candidatos=["A06", "A07"], accion=Accion.QUITAR),
        ],
        datos=datos,
    )
    assert p.pendientes[0].motivo is MotivoPendiente.PRODUCTO_AMBIGUO
    assert p.pendientes[0].opciones == ["A06", "A07"]


def test_quitar_sin_nada_pedido_es_fuera_de_alcance_y_no_rompe(datos):
    p = pedido([item("sin kola", "B01", accion=Accion.QUITAR)], datos=datos)
    assert p.estado is Estado.FUERA_DE_ALCANCE


# --------------------------------------------------------------------------- estado §8


def test_fuera_de_alcance(datos):
    p = construir_pedido("C002", AHORA, Extraccion(es_pedido=False), datos)
    assert p.estado is Estado.FUERA_DE_ALCANCE
    assert p.lineas == [] and p.total == 0 and p.fecha_entrega is None


def test_pedido_sin_nada_que_entregar_ni_revisar_es_fuera_de_alcance(datos):
    p = pedido([item("kola", "B01", 1), item("sin kola", "B01", accion=Accion.QUITAR)], datos=datos)
    assert p.estado is Estado.FUERA_DE_ALCANCE


def test_cliente_desconocido(datos):
    with pytest.raises(ClienteDesconocido):
        pedido([item("kola", "B01", 1)], cliente="C999", datos=datos)


def test_motivos_no_se_repiten(datos):
    p = pedido([item("café", "A13", 1), item("galletas", "S02", 1)], datos=datos)
    assert len(p.pendientes) == 2
    assert p.motivos_revision == [MotivoRevision.AGOTADO_SIN_SUSTITUTO]


# --------------------------------------------------------------------------- ejemplos de dev


def _cargar_ejemplos():
    return [json.loads(linea) for linea in EJEMPLOS.read_text().splitlines() if linea.strip()]


def _extraccion_desde_esperado(esperado: dict) -> Extraccion:
    """Reconstruye lo que un LLM perfecto habría extraído, a partir de la respuesta esperada.

    No prueba la comprensión del lenguaje (eso es de la etapa LLM), sino que, dada una
    extracción correcta, las reglas reproducen precios, descuentos, totales, fecha,
    sustituciones, pendientes, crédito y estado de los 84 ejemplos.
    """
    if esperado["estado"] == "fuera_de_alcance":
        return Extraccion(es_pedido=False)
    items = []
    sustituidas = {}
    for s in esperado["sustituciones"]:
        sustituidas[s["sku_entregado"]] = sustituidas.get(s["sku_entregado"], 0) + s["cantidad"]
        items.append(item(f"pidió {s['sku_solicitado']}", s["sku_solicitado"], s["cantidad"]))
    for ln in esperado["lineas"]:
        directa = ln["cantidad"] - sustituidas.get(ln["sku"], 0)
        if directa > 0:
            items.append(item(f"pidió {ln['sku']}", ln["sku"], directa))
    for p in esperado["pendientes"]:
        if p["motivo"] == "producto_ambiguo":
            items.append(item(p["texto"], candidatos=p["opciones"], cantidad=1))
        elif p["motivo"] == "producto_no_existe":
            items.append(item(p["texto"], cantidad=1))
        elif p["motivo"] == "agotado_sin_sustituto":
            items.append(item(p["texto"], p["opciones"][0], 1))
        else:  # pragma: no cover - no aparece en el conjunto de dev
            raise AssertionError(p["motivo"])
    return Extraccion(es_pedido=True, operaciones=items)


@pytest.mark.parametrize("caso", _cargar_ejemplos(), ids=lambda c: c["id"])
def test_reglas_reproducen_ejemplos_de_dev(caso, datos):
    entrada, esperado = caso["entrada"], caso["esperado"]
    obtenido = construir_pedido(
        entrada["cliente_id"],
        datetime.fromisoformat(entrada["fecha_hora"]),
        _extraccion_desde_esperado(esperado),
        datos,
    ).model_dump(mode="json", exclude={"mensaje_cliente"})

    def por_sku(lineas):
        return sorted(lineas, key=lambda ln: ln["sku"])

    assert obtenido["estado"] == esperado["estado"]
    assert por_sku(obtenido["lineas"]) == por_sku(esperado["lineas"])
    assert obtenido["total"] == esperado["total"]
    assert obtenido["fecha_entrega"] == esperado["fecha_entrega"]
    assert obtenido["sustituciones"] == esperado["sustituciones"]
    assert sorted(obtenido["motivos_revision"]) == sorted(esperado["motivos_revision"])
    clave = lambda p: (p["motivo"], p["texto"])  # noqa: E731
    assert sorted(obtenido["pendientes"], key=clave) == sorted(esperado["pendientes"], key=clave)


def test_habitual_de_d043_reproduce_el_ejemplo(datos):
    caso = next(c for c in _cargar_ejemplos() if c["id"] == "D043")
    e = caso["esperado"]
    p = construir_pedido(
        "C023",
        datetime.fromisoformat(caso["entrada"]["fecha_hora"]),
        Extraccion(es_pedido=True, usa_historial=True, operaciones=[item("energía max", "B11", 1)]),
        datos,
    )
    assert sorted((ln.sku, ln.cantidad) for ln in p.lineas) == sorted(
        (ln["sku"], ln["cantidad"]) for ln in e["lineas"]
    )
    assert p.total == e["total"]
