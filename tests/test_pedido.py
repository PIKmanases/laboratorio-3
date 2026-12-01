import json
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import pytest

from novapedidos.datos import cargar_datos
from novapedidos.pedido import ClienteNoEncontrado, construir_pedido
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


NOMBRES = {sku: p.nombre for sku, p in cargar_datos().productos.items()}


def item(texto, sku=None, cantidad=None, **kw):
    """Operación como la entregaría un LLM: `producto` es el nombre bien dicho del catálogo
    cuando se da un sku, o el texto tal cual cuando no (ambiguo / no existe)."""
    candidatos = kw.pop("candidatos", [sku] if sku else [])
    producto = kw.pop("producto", NOMBRES.get(sku, texto))
    return Operacion(texto=texto, producto=producto, candidatos=candidatos, cantidad=cantidad, **kw)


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


def test_un_solo_candidato_del_llm_se_acepta_si_la_mencion_lo_distingue(datos):
    p = pedido([item("kola 600", candidatos=["B01"], cantidad=1)], datos=datos)
    assert p.lineas[0].sku == "B01"


def test_salvaguarda_el_llm_elige_uno_pero_la_mencion_es_ambigua(datos):
    # El LLM eligió B01, pero "kola" no dice el tamaño: el código no confía y lo marca ambiguo.
    p = pedido([item("kola", candidatos=["B01"], producto="kola", cantidad=1)], datos=datos)
    assert p.lineas == []
    assert p.pendientes[0].motivo is MotivoPendiente.PRODUCTO_AMBIGUO
    assert p.pendientes[0].opciones == ["B01", "B02", "B03"]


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


# ------------------------------------------------------------------- resolver en el pipeline


def test_sin_desodorante_fresco_solo_puede_ser_lo_que_ya_se_pidio(datos):
    # D040: lo de siempre + "pero sin desodorante fresco". Se agrega P04 al último pedido real.
    base = ultimo_pedido_entregado("C023", datos.historial)
    ultimo = max(
        (h for h in datos.historial if h.cliente_id == "C023" and h.estado == "entregado"),
        key=lambda h: (h.fecha_entrega, h.pedido_id),
    )
    extra = LineaHistorial(ultimo.pedido_id, "C023", ultimo.fecha_entrega, "P04", 2, "entregado")
    con_p04 = replace(datos, historial=(*datos.historial, extra))
    assert ultimo_pedido_entregado("C023", con_p04.historial) == {**base, "P04": 2}

    quitar = item("sin desodorante fresco", accion=Accion.QUITAR, producto="desodorante fresco")
    p = pedido([quitar], cliente="C023", datos=con_p04, usa_historial=True)
    assert {ln.sku for ln in p.lineas} == set(base)  # P04 salió, el resto se queda
    assert p.pendientes == []


def test_quitar_lo_que_no_estaba_en_el_pedido_no_hace_nada_aunque_exista_en_el_catalogo(datos):
    p = pedido(
        [
            item("kola", "B01", 2),
            item("sin desodorante fresco", accion=Accion.QUITAR, producto="desodorante fresco"),
        ],
        datos=datos,
    )
    assert [ln.sku for ln in p.lineas] == ["B01"] and p.pendientes == []


def test_quitar_ambiguo_global_pero_unico_en_el_pedido_quita_ese(datos):
    p = pedido(
        [
            item("papel suave 4", "L04", 2),
            item("kola", "B01", 1),
            item("sin papel higiénico", accion=Accion.QUITAR, producto="papel higiénico"),
        ],
        datos=datos,
    )
    assert [ln.sku for ln in p.lineas] == ["B01"] and p.pendientes == []


def test_quitar_ambiguo_con_dos_en_el_pedido_pide_revision_con_opciones_ordenadas(datos):
    p = pedido(
        [
            item("papel 12", "L05", 1),
            item("papel 4", "L04", 1),
            item("sin papel", accion=Accion.QUITAR, producto="papel higiénico"),
        ],
        datos=datos,
    )
    assert p.pendientes[0].motivo is MotivoPendiente.PRODUCTO_AMBIGUO
    assert p.pendientes[0].opciones == ["L04", "L05"]
    assert p.pendientes[0].texto == "papel higiénico"


def test_corregir_se_resuelve_contra_el_pedido_con_una_mencion_mas_corta(datos):
    # D054: "1 papitas doradas" ... "Ah no, de papitas doradas 40 g mejor 4"
    p = pedido(
        [
            item("1 papitas doradas", "S05", 1, producto="papitas doradas"),
            item(
                "de papitas doradas 40 g mejor 4",
                "S05",
                4,
                accion=Accion.CORREGIR,
                producto="papitas doradas 40 g",
            ),
        ],
        datos=datos,
    )
    assert [(ln.sku, ln.cantidad) for ln in p.lineas] == [("S05", 4)]


def test_corregir_algo_que_no_estaba_lo_agrega(datos):
    p = pedido([item("mejor 5 de kola 600", "B01", 5, accion=Accion.CORREGIR)], datos=datos)
    assert [(ln.sku, ln.cantidad) for ln in p.lineas] == [("B01", 5)]


def test_pendiente_ambiguo_usa_la_mencion_sin_cantidad_y_opciones_ordenadas_con_agotados(datos):
    p = pedido(
        [
            item(
                "3 fardos de papel higiénico",
                candidatos=["L05", "L04"],
                cantidad=3,
                producto="3 fardos de papel higiénico",
            )
        ],
        datos=datos,
    )
    pen = p.pendientes[0]
    assert pen.texto == "papel higiénico"  # sin la cantidad
    assert pen.opciones == ["L04", "L05"]  # ordenadas; L05 está agotado y se incluye


def test_ambiguo_cruza_categorias(datos):
    p = pedido([item("pasta: 2", cantidad=2, producto="pasta")], datos=datos)
    assert p.pendientes[0].opciones == ["A09", "A10", "P03"]


def test_el_llm_resuelve_lo_que_el_codigo_no_puede(datos):
    p = pedido(
        [item("cuatro de juguitos", candidatos=["B10", "B09"], cantidad=4, producto="juguitos")],
        datos=datos,
    )
    assert p.pendientes[0].texto == "juguitos" and p.pendientes[0].opciones == ["B09", "B10"]


def test_convertir_unidades_solo_si_quedo_resuelto(datos):
    # ambiguo + unidades sueltas: solo hay pendiente de ambigüedad, no de conversión
    p = pedido(
        [item("36 de aceite", cantidad=36, unidad=UnidadPedida.UNIDADES, producto="aceite")],
        datos=datos,
    )
    assert [x.motivo for x in p.pendientes] == [MotivoPendiente.PRODUCTO_AMBIGUO]
    # no existe + unidades sueltas: idem
    p = pedido(
        [item("36 cervezas", cantidad=36, unidad=UnidadPedida.UNIDADES, producto="cerveza")],
        datos=datos,
    )
    assert [x.motivo for x in p.pendientes] == [MotivoPendiente.PRODUCTO_NO_EXISTE]


def test_el_pipeline_consolida_antes_de_aplicar_agotados_y_descuentos(datos):
    # 6 + 5 = 11 fardos (dos menciones): el descuento de bebidas (10+, 3%) usa lo consolidado
    p = pedido([item("6 kola 600", "B01", 6), item("5 más", "B01", 5)], datos=datos)
    assert p.lineas[0].cantidad == 11 and p.lineas[0].descuento_pct == 3
    # A07 agotado se sustituye por A06 y se consolida con lo ya pedido de A06 ANTES del descuento
    p = pedido([item("a", "A06", 5), item("b", "A07", 5)], datos=datos)
    assert [(ln.sku, ln.cantidad, ln.descuento_pct) for ln in p.lineas] == [("A06", 10, 4)]


# --------------------------------------------------------------------------- estado §8


def test_fuera_de_alcance(datos):
    p = construir_pedido("C002", AHORA, Extraccion(es_pedido=False), datos)
    assert p.estado is Estado.FUERA_DE_ALCANCE
    assert p.lineas == [] and p.total == 0 and p.fecha_entrega is None


def test_pedido_sin_nada_que_entregar_ni_revisar_es_fuera_de_alcance(datos):
    p = pedido([item("kola", "B01", 1), item("sin kola", "B01", accion=Accion.QUITAR)], datos=datos)
    assert p.estado is Estado.FUERA_DE_ALCANCE


def test_cliente_no_encontrado(datos):
    with pytest.raises(ClienteNoEncontrado):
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
