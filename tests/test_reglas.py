"""Pruebas de las reglas puras: sin parquet, sin pandas, sin red."""

import subprocess
import sys
from datetime import date, datetime
from decimal import Decimal

import pytest

from novapedidos.reglas import (
    Escala,
    LineaHistorial,
    Producto,
    a_unidades_venta,
    consolidar,
    descuento_pct,
    excede_credito,
    fecha_entrega,
    separar_por_catalogo,
    subtotal,
    sustituto_disponible,
    ultimo_pedido_entregado,
)

LUN, MAR, MIE, JUE, VIE, SAB, DOM = range(7)


def test_reglas_no_importa_pandas_pydantic_langchain_ni_fastapi():
    """Corre en un proceso limpio para que otros tests no contaminen sys.modules."""
    codigo = (
        "import sys; sys.path.insert(0, 'src'); import novapedidos.reglas;"
        "malos = {'pandas', 'pydantic', 'langchain', 'langchain_core', 'fastapi', 'mlflow'};"
        "sys.exit(1 if malos & {m.split('.')[0] for m in sys.modules} else 0)"
    )
    assert subprocess.run([sys.executable, "-c", codigo]).returncode == 0


# --------------------------------------------------------------------------- §7 fecha


@pytest.mark.parametrize(
    "dias, recibido, esperado",
    [
        ((MAR, VIE), "2026-12-01T09:00", date(2026, 12, 4)),  # martes: no el mismo día
        ((MAR, VIE), "2026-12-01T13:59", date(2026, 12, 4)),
        ((MAR, VIE), "2026-12-01T14:00", date(2026, 12, 4)),  # corte: miércoles -> viernes
        ((MAR, VIE), "2026-12-03T14:00", date(2026, 12, 8)),  # jueves 14:00 -> vie -> mar
        ((LUN, JUE), "2026-12-12T13:21", date(2026, 12, 14)),  # sábado -> lunes
        ((SAB,), "2026-11-28T09:00", date(2026, 12, 5)),  # sábado -> siguiente sábado
        ((MIE, SAB), "2026-11-24T18:13", date(2026, 11, 28)),
        ((LUN,), "2026-12-31T20:00", date(2027, 1, 4)),  # cruza fin de año
    ],
)
def test_fecha_entrega(dias, recibido, esperado):
    assert fecha_entrega(dias, datetime.fromisoformat(recibido)) == esperado


def test_fecha_entrega_sin_dias_falla():
    with pytest.raises(ValueError):
        fecha_entrega((), datetime(2026, 12, 1, 9))


# --------------------------------------------------------------------------- §2 cantidades


def test_a_unidades_venta_exacto():
    assert a_unidades_venta(48, 24) == 2
    assert a_unidades_venta(24, 24) == 1


@pytest.mark.parametrize("sueltas, empaque", [(36, 24), (5, 24), (0, 24)])
def test_a_unidades_venta_no_exacto_no_se_redondea(sueltas, empaque):
    assert a_unidades_venta(sueltas, empaque) is None


# --------------------------------------------------------------------------- §3 habitual


def _p(sku, disponible=True, sustituto=None):
    return Producto(sku, sku, "bebidas", 12, Decimal("10"), disponible, sustituto)


def _h(pid, fecha, sku, cant, estado="entregado", cliente="C001"):
    return LineaHistorial(pid, cliente, fecha, sku, cant, estado)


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


def test_habitual_solo_cancelados_es_sin_historial():
    assert (
        ultimo_pedido_entregado("C001", [_h("P1", date(2026, 11, 1), "A01", 1, "cancelado")])
        is None
    )


def test_habitual_el_ultimo_se_decide_por_fecha_no_por_pedido_id():
    hist = [
        _h("P9", date(2026, 11, 1), "A01", 1),  # id mayor pero fecha anterior
        _h("P1", date(2026, 11, 20), "A02", 2),
    ]
    assert ultimo_pedido_entregado("C001", hist) == {"A02": 2}


def test_habitual_cancelado_mas_reciente_usa_el_entregado_anterior():
    hist = [
        _h("P1", date(2026, 11, 1), "A01", 4),
        _h("P2", date(2026, 11, 10), "A02", 9, estado="cancelado"),
    ]
    assert ultimo_pedido_entregado("C001", hist) == {"A01": 4}


def test_habitual_empate_de_fecha_gana_mayor_pedido_id():
    hist = [_h("P1", date(2026, 11, 1), "A01", 1), _h("P2", date(2026, 11, 1), "A02", 2)]
    assert ultimo_pedido_entregado("C001", hist) == {"A02": 2}


def test_habitual_suma_sku_repetido_y_conserva_cantidades():
    hist = [_h("P1", date(2026, 11, 1), "A01", 2), _h("P1", date(2026, 11, 1), "A01", 3)]
    assert ultimo_pedido_entregado("C001", hist) == {"A01": 5}


def test_habitual_historial_vacio():
    assert ultimo_pedido_entregado("C001", []) is None


def test_separar_por_catalogo():
    catalogo = {"A01": _p("A01"), "A02": _p("A02")}
    vigentes, fuera = separar_por_catalogo({"A01": 2, "Z99": 1, "A02": 3}, catalogo)
    assert vigentes == {"A01": 2, "A02": 3}
    assert fuera == ["Z99"]


# --------------------------------------------------------------------------- §4 agotados


def test_sustituto_disponible():
    catalogo = {
        p.sku: p for p in [_p("X", False, "Y"), _p("Y"), _p("Z", False, "W"), _p("W", False)]
    }
    assert sustituto_disponible(catalogo["X"], catalogo).sku == "Y"
    assert (
        sustituto_disponible(catalogo["Z"], catalogo) is None
    )  # el sustituto también está agotado
    assert sustituto_disponible(catalogo["Y"], catalogo) is None  # sin sustituto
    assert sustituto_disponible(_p("Q", False, "NOEXISTE"), catalogo) is None


# --------------------------------------------------------------------------- §5 precios

ESCALA = (Escala("bebidas", 10, 3), Escala("bebidas", 20, 5), Escala("abarrotes", 5, 2))


@pytest.mark.parametrize(
    "categoria, cantidad, esperado",
    [
        ("bebidas", 9, 0),
        ("bebidas", 10, 3),
        ("bebidas", 19, 3),
        ("bebidas", 20, 5),
        ("bebidas", 99, 5),
        ("abarrotes", 5, 2),
        ("snacks", 50, 0),
    ],
)
def test_descuento_toma_el_mayor_tramo_alcanzado(categoria, cantidad, esperado):
    assert descuento_pct(categoria, cantidad, ESCALA) == esperado


def test_descuento_no_depende_del_orden_de_la_escala():
    assert descuento_pct("bebidas", 25, tuple(reversed(ESCALA))) == 5


@pytest.mark.parametrize(
    "cantidad, precio, desc, esperado",
    [
        (1, "0.125", 0, "0.13"),  # mitad hacia arriba
        (3, "33.33", 0, "99.99"),
        (10, "156", 4, "1497.60"),
        (5, "220", 2, "1078.00"),
        (1, "0.005", 0, "0.01"),
    ],
)
def test_subtotal(cantidad, precio, desc, esperado):
    assert subtotal(cantidad, Decimal(precio), desc) == Decimal(esperado)


# --------------------------------------------------------------------------- §6 crédito


def test_limite_exacto_no_excede():
    assert not excede_credito(Decimal(100), Decimal(50), Decimal(150))
    assert excede_credito(Decimal(100), Decimal("50.01"), Decimal(150))


# --------------------------------------------------------------------------- consolidar


def test_consolidar_agregar_suma():
    assert consolidar({"A": 2}, "agregar", "A", 3) == {"A": 5}
    assert consolidar({"A": 2}, "agregar", "B", 1) == {"A": 2, "B": 1}


def test_consolidar_corregir_reemplaza_y_mantiene_el_orden():
    assert list(consolidar({"A": 2, "B": 1}, "corregir", "A", 5).items()) == [("A", 5), ("B", 1)]
    assert consolidar({}, "corregir", "A", 5) == {"A": 5}  # corregir lo que no estaba = alta


def test_consolidar_quitar_elimina_y_es_no_op_si_no_estaba():
    assert consolidar({"A": 2, "B": 1}, "quitar", "A", 0) == {"B": 1}
    assert consolidar({"B": 1}, "quitar", "A", 0) == {"B": 1}


def test_consolidar_no_modifica_el_original():
    original = {"A": 2}
    consolidar(original, "agregar", "A", 1)
    assert original == {"A": 2}


def test_consolidar_accion_desconocida():
    with pytest.raises(ValueError):
        consolidar({}, "borrar", "A", 1)
