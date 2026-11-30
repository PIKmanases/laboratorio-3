import json
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from novapedidos.reglas import (
    ClienteDesconocido,
    a_unidades_venta,
    construir_pedido,
    descuento_pct,
    excede_credito,
    fecha_entrega,
    subtotal,
    ultimo_pedido_entregado,
)
from novapedidos.schemas import (
    Accion,
    Estado,
    Extraccion,
    ItemExtraido,
    LineaHistorial,
    MotivoPendiente,
    MotivoRevision,
    UnidadPedida,
)

EJEMPLOS = Path(__file__).resolve().parents[1] / "ejemplos" / "mensajes_dev.jsonl"
AHORA = datetime(2026, 12, 1, 9, 0)  # martes 09:00
C_MARTES_VIERNES = "C002"  # martes,viernes; límite 12000, saldo 2500


def item(texto, sku=None, cantidad=None, **kw):
    return ItemExtraido(texto=texto, sku=sku, cantidad=cantidad, **kw)


def pedido(items, cliente=C_MARTES_VIERNES, cuando=AHORA, datos=None, **kw):
    return construir_pedido(cliente, cuando, Extraccion(es_pedido=True, items=items, **kw), datos)


# --------------------------------------------------------------------------- fecha §7


@pytest.mark.parametrize(
    "dias, recibido, esperado",
    [
        (["martes", "viernes"], "2026-12-01T09:00", date(2026, 12, 4)),  # martes -> no el mismo día
        (["martes", "viernes"], "2026-12-01T13:59", date(2026, 12, 4)),
        (["martes", "viernes"], "2026-12-01T14:00", date(2026, 12, 4)),  # miércoles -> viernes
        (
            ["martes", "viernes"],
            "2026-12-03T14:00",
            date(2026, 12, 8),
        ),  # jueves 14:00 -> vie -> mar
        (["lunes", "jueves"], "2026-12-12T13:21", date(2026, 12, 14)),  # sábado -> lunes
        (["sábado"], "2026-11-28T09:00", date(2026, 12, 5)),  # sábado -> siguiente sábado
        (["miércoles", "sábado"], "2026-11-24T18:13", date(2026, 11, 28)),
    ],
)
def test_fecha_entrega(dias, recibido, esperado):
    assert fecha_entrega(dias, datetime.fromisoformat(recibido)) == esperado


# --------------------------------------------------------------------------- cantidades §2


def test_unidades_sueltas_exactas(datos):
    kola = datos.productos["B01"]  # fardo de 24
    assert a_unidades_venta(kola, 48, UnidadPedida.UNIDADES) == 2
    assert a_unidades_venta(kola, 2, UnidadPedida.DOCENAS) == 1


def test_unidades_no_exactas_no_se_redondean(datos):
    kola = datos.productos["B01"]
    assert a_unidades_venta(kola, 36, UnidadPedida.UNIDADES) is None
    assert a_unidades_venta(kola, 5, UnidadPedida.UNIDADES) is None  # menos de un fardo


def test_sin_cantidad_es_una_unidad_de_venta(datos):
    assert a_unidades_venta(datos.productos["B01"], None, UnidadPedida.VENTA) == 1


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


def test_descuento_toma_el_mayor_tramo_alcanzado(datos):
    assert descuento_pct("bebidas", 9, datos.escala) == 0
    assert descuento_pct("bebidas", 10, datos.escala) == 3
    assert descuento_pct("bebidas", 19, datos.escala) == 3
    assert descuento_pct("bebidas", 20, datos.escala) == 5
    assert descuento_pct("abarrotes", 10, datos.escala) == 4
    assert descuento_pct("snacks", 5, datos.escala) == 0


def test_subtotal_redondea_mitad_hacia_arriba():
    assert subtotal(1, Decimal("0.125"), 0) == Decimal("0.13")
    assert subtotal(3, Decimal("33.33"), 0) == Decimal("99.99")
    assert subtotal(10, Decimal("156"), 4) == Decimal("1497.60")


def test_descuento_usa_cantidad_de_la_linea(datos):
    p = pedido([item("sopa", "A14", 10)], datos=datos)
    assert p.lineas[0].descuento_pct == 4 and p.lineas[0].subtotal == 1497.6


# --------------------------------------------------------------------------- crédito §6


def test_limite_exacto_no_excede():
    assert not excede_credito(Decimal(100), Decimal(50), Decimal(150))
    assert excede_credito(Decimal(100), Decimal("50.01"), Decimal(150))


def test_credito_excedido_calcula_las_lineas_igual(datos):
    # C006: límite 5000, saldo 4600; 4 jabones rosa suman 672 > 400 disponibles
    p = pedido([item("jabón", "P01", 4)], cliente="C006", datos=datos)
    assert p.estado is Estado.REQUIERE_REVISION
    assert p.motivos_revision == [MotivoRevision.CREDITO_EXCEDIDO]
    assert p.total == 672.0 and p.pendientes == []


# --------------------------------------------------------------------------- habitual §3


def _h(pid, fecha, sku, cant, estado="entregado", cliente="C001"):
    return LineaHistorial(
        pedido_id=pid,
        cliente_id=cliente,
        fecha_entrega=fecha,
        sku=sku,
        cantidad=cant,
        estado=estado,
    )


def test_habitual_ignora_cancelados_y_toma_el_ultimo_entregado():
    hist = [
        _h("P1", date(2026, 11, 1), "A01", 1),
        _h("P2", date(2026, 11, 8), "A02", 2),
        _h("P2", date(2026, 11, 8), "A03", 3),
        _h("P3", date(2026, 11, 15), "A04", 9, estado="cancelado"),
        _h("P9", date(2026, 11, 20), "A05", 1, cliente="C999"),
    ]
    assert ultimo_pedido_entregado("C001", hist) == {"A02": 2, "A03": 3}
    assert ultimo_pedido_entregado("C000", hist) is None


def test_habitual_con_agregado_y_exclusion(datos):
    base = ultimo_pedido_entregado("C023", datos.historial)
    sku_quitar = next(iter(base))
    p = pedido(
        [item("más", "B11", 1), item("sin eso", sku_quitar, accion=Accion.QUITAR)],
        cliente="C023",
        datos=datos,
        usa_habitual=True,
    )
    skus = {ln.sku for ln in p.lineas}
    assert "B11" in skus and sku_quitar not in skus
    assert skus >= set(base) - {sku_quitar}


def test_habitual_sin_historial_pide_revision(datos):
    sin_historial = replace(datos, historial=[])
    p = pedido([], datos=sin_historial, usa_habitual=True)
    assert p.estado is Estado.REQUIERE_REVISION
    assert p.pendientes[0].motivo is MotivoPendiente.SIN_HISTORIAL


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
    return Extraccion(es_pedido=True, items=items)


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
        Extraccion(es_pedido=True, usa_habitual=True, items=[item("energía max", "B11", 1)]),
        datos,
    )
    assert sorted((ln.sku, ln.cantidad) for ln in p.lineas) == sorted(
        (ln["sku"], ln["cantidad"]) for ln in e["lineas"]
    )
    assert p.total == e["total"]
