import pytest
from pydantic import ValidationError

from novapedidos.schemas import (
    Estado,
    Extraccion,
    Linea,
    MotivoRevision,
    Operacion,
    Pedido,
)


def linea(**kw):
    base = dict(sku="B01", cantidad=2, precio_unitario=120.0, descuento_pct=0, subtotal=240.0)
    return Linea(**{**base, **kw})


def test_linea_subtotal_incorrecto_se_rechaza():
    with pytest.raises(ValidationError):
        linea(subtotal=239.0)


def test_linea_cantidad_debe_ser_positiva():
    with pytest.raises(ValidationError):
        linea(cantidad=0, subtotal=0.0)


def test_campos_desconocidos_se_rechazan():
    with pytest.raises(ValidationError):
        Operacion(texto="kola", producto="kola", precio=1)


def test_extraccion_contradictoria_se_trata_como_pedido():
    op = Operacion(texto="kola", producto="kola")
    assert Extraccion(es_pedido=False, operaciones=[op]).es_pedido_efectivo
    assert Extraccion(es_pedido=False, usa_historial=True).es_pedido_efectivo
    assert not Extraccion(es_pedido=False).es_pedido_efectivo
    with pytest.raises(ValidationError):  # lo contrario sí es inválido: pedido sin nada
        Extraccion(es_pedido=True)


def test_pedido_total_debe_sumar_subtotales():
    with pytest.raises(ValidationError):
        Pedido(estado=Estado.CONFIRMADO, lineas=[linea()], total=1.0, fecha_entrega="2026-12-01")


def test_pedido_confirmado_no_admite_motivos():
    with pytest.raises(ValidationError):
        Pedido(
            estado=Estado.CONFIRMADO,
            lineas=[linea()],
            total=240.0,
            fecha_entrega="2026-12-01",
            motivos_revision=[MotivoRevision.CREDITO_EXCEDIDO],
        )


def test_pedido_requiere_revision_necesita_motivo():
    with pytest.raises(ValidationError):
        Pedido(
            estado=Estado.REQUIERE_REVISION,
            lineas=[linea()],
            total=240.0,
            fecha_entrega="2026-12-01",
        )


def test_pedido_fuera_de_alcance_sin_lineas_ni_fecha():
    p = Pedido(estado=Estado.FUERA_DE_ALCANCE)
    assert p.total == 0 and p.fecha_entrega is None
    with pytest.raises(ValidationError):
        Pedido(estado=Estado.FUERA_DE_ALCANCE, lineas=[linea()], total=240.0)


def test_pedido_skus_repetidos_se_rechazan():
    with pytest.raises(ValidationError):
        Pedido(
            estado=Estado.CONFIRMADO,
            lineas=[linea(), linea()],
            total=480.0,
            fecha_entrega="2026-12-01",
        )
