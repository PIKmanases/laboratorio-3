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
    descuento_pct,
    excede_credito,
    fecha_entrega,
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


# --------------------------------------------------------------------------- §4 agotados


def _p(sku, disponible=True, sustituto=None):
    return Producto(sku, sku, "bebidas", 12, Decimal("10"), disponible, sustituto)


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
