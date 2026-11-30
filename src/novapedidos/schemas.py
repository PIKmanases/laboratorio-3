"""Contrato de datos de NovaPedidos.

Tres capas:

1. **Datos maestros** (`Producto`, `Cliente`, `EscalaDescuento`, `LineaHistorial`): lo que
   viene de `datos/*.parquet`.
2. **Extracción** (`Extraccion`, `ItemExtraido`): lo único que decide el LLM. Solo interpreta
   el mensaje; no calcula precios, descuentos, crédito ni fechas.
3. **Pedido** (`Solicitud`, `Pedido` y sus partes): la salida final, calculada por las reglas
   deterministas de `reglas.py` según `politicas.md`. Coincide con el campo `esperado` de
   `ejemplos/mensajes_dev.jsonl`.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Modelo(BaseModel):
    """Base: rechaza campos desconocidos para que el LLM no pueda colar datos."""

    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- enums


class Estado(str, Enum):
    CONFIRMADO = "confirmado"
    REQUIERE_REVISION = "requiere_revision"
    FUERA_DE_ALCANCE = "fuera_de_alcance"


class MotivoPendiente(str, Enum):
    """Por qué una parte del mensaje no pudo convertirse en una línea."""

    PRODUCTO_AMBIGUO = "producto_ambiguo"
    PRODUCTO_NO_EXISTE = "producto_no_existe"
    CANTIDAD_NO_CONVERTIBLE = "cantidad_no_convertible"
    AGOTADO_SIN_SUSTITUTO = "agotado_sin_sustituto"
    # Extensión (no está en politicas.md): "lo de siempre" sin pedido entregado previo.
    SIN_HISTORIAL = "sin_historial"


class MotivoRevision(str, Enum):
    """Por qué una persona debe revisar el pedido (pendientes + crédito)."""

    PRODUCTO_AMBIGUO = "producto_ambiguo"
    PRODUCTO_NO_EXISTE = "producto_no_existe"
    CANTIDAD_NO_CONVERTIBLE = "cantidad_no_convertible"
    AGOTADO_SIN_SUSTITUTO = "agotado_sin_sustituto"
    SIN_HISTORIAL = "sin_historial"
    CREDITO_EXCEDIDO = "credito_excedido"


class UnidadPedida(str, Enum):
    """En qué unidad escribió la cantidad el cliente."""

    VENTA = "venta"  # fardo/caja/display/quintal, o sin unidad explícita
    UNIDADES = "unidades"  # piezas sueltas: "48 latas"
    DOCENAS = "docenas"  # "una docena de cloro" -> 12 unidades


class Accion(str, Enum):
    AGREGAR = "agregar"  # suma a lo ya pedido
    CORREGIR = "corregir"  # "no, mejor que sean 5": reemplaza la cantidad
    QUITAR = "quitar"  # "pero sin las papalinas": elimina la línea


# --------------------------------------------------------------------------- datos maestros


class Producto(_Modelo):
    sku: str
    nombre: str
    marca: str
    categoria: str
    presentacion: str
    unidad_venta: str
    unidades_por_empaque: int = Field(gt=0)
    precio: Decimal = Field(gt=0)
    disponible: bool
    sustituto_sku: str | None = None


class Cliente(_Modelo):
    cliente_id: str
    nombre_tienda: str
    propietario: str
    municipio: str
    dias_visita: list[str] = Field(min_length=1)  # ["lunes", "jueves"]
    limite_credito: Decimal = Field(ge=0)
    saldo_pendiente: Decimal = Field(ge=0)


class EscalaDescuento(_Modelo):
    categoria: str
    cantidad_minima: int = Field(gt=0)
    descuento_pct: int = Field(ge=0, le=100)


class LineaHistorial(_Modelo):
    pedido_id: str
    cliente_id: str
    fecha_entrega: date
    sku: str
    cantidad: int = Field(gt=0)
    estado: str  # "entregado" | "cancelado"


# --------------------------------------------------------------------------- extracción (LLM)


class ItemExtraido(_Modelo):
    """Un producto mencionado en el mensaje, tal como lo entendió el LLM.

    `texto` es el fragmento literal del mensaje que lo originó (trazabilidad).
    `sku` solo se llena si el LLM está seguro de un único producto; si el texto podría
    ser varios, se dejan los `candidatos` y las reglas generan un pendiente.
    """

    texto: str = Field(min_length=1)
    sku: str | None = None
    candidatos: list[str] = Field(default_factory=list)
    cantidad: int | None = Field(default=None, gt=0)  # None = el cliente no la dijo
    unidad: UnidadPedida = UnidadPedida.VENTA
    accion: Accion = Accion.AGREGAR


class Extraccion(_Modelo):
    """Salida estructurada del LLM para una solicitud."""

    es_pedido: bool  # False: consulta, agradecimiento o reclamo
    usa_habitual: bool = False  # "lo de siempre"
    items: list[ItemExtraido] = Field(default_factory=list)  # en orden de aparición

    @model_validator(mode="after")
    def _coherente(self) -> Extraccion:
        if not self.es_pedido and (self.items or self.usa_habitual):
            raise ValueError("un mensaje fuera de alcance no puede traer items ni lo habitual")
        return self


# --------------------------------------------------------------------------- pedido


class Solicitud(_Modelo):
    """Entrada: uno o varios mensajes de un mismo cliente."""

    cliente_id: str
    fecha_hora: datetime
    mensajes: list[str] = Field(min_length=1)


def _dos_decimales(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class Linea(_Modelo):
    sku: str
    cantidad: int = Field(gt=0)  # en unidades de venta
    precio_unitario: float
    descuento_pct: int = Field(ge=0, le=100)
    subtotal: float

    @model_validator(mode="after")
    def _subtotal_consistente(self) -> Linea:
        esperado = _dos_decimales(
            Decimal(self.cantidad)
            * Decimal(str(self.precio_unitario))
            * (Decimal(100) - self.descuento_pct)
            / Decimal(100)
        )
        if Decimal(str(self.subtotal)) != esperado:
            raise ValueError(f"subtotal {self.subtotal} != cantidad×precio×(1-desc) = {esperado}")
        return self


class Sustitucion(_Modelo):
    sku_solicitado: str
    sku_entregado: str
    cantidad: int = Field(gt=0)


class Pendiente(_Modelo):
    motivo: MotivoPendiente
    texto: str
    opciones: list[str] = Field(default_factory=list)  # skus posibles


class Pedido(_Modelo):
    estado: Estado
    lineas: list[Linea] = Field(default_factory=list)
    total: float = 0.0
    fecha_entrega: date | None = None
    sustituciones: list[Sustitucion] = Field(default_factory=list)
    pendientes: list[Pendiente] = Field(default_factory=list)
    motivos_revision: list[MotivoRevision] = Field(default_factory=list)
    mensaje_cliente: str | None = None  # lo redacta el LLM en una etapa posterior

    @model_validator(mode="after")
    def _invariantes(self) -> Pedido:
        skus = [linea.sku for linea in self.lineas]
        if len(skus) != len(set(skus)):
            raise ValueError("hay skus repetidos en las líneas")
        suma = sum((Decimal(str(linea.subtotal)) for linea in self.lineas), Decimal(0))
        if Decimal(str(self.total)) != suma:
            raise ValueError(f"total {self.total} != suma de subtotales {suma}")
        if len(self.motivos_revision) != len(set(self.motivos_revision)):
            raise ValueError("motivos_revision no debe repetirse")
        motivos = {m.value for m in self.motivos_revision}
        for p in self.pendientes:
            if p.motivo.value not in motivos:
                raise ValueError(f"el pendiente '{p.motivo.value}' falta en motivos_revision")

        if self.estado is Estado.FUERA_DE_ALCANCE:
            if self.lineas or self.total or self.fecha_entrega or self.pendientes or motivos:
                raise ValueError("fuera_de_alcance: sin líneas, total 0 y fecha_entrega null")
        else:
            if self.fecha_entrega is None:
                raise ValueError("un pedido necesita fecha_entrega")
            if self.estado is Estado.CONFIRMADO and (not self.lineas or motivos):
                raise ValueError("confirmado: al menos una línea y ningún motivo de revisión")
            if self.estado is Estado.REQUIERE_REVISION and not motivos:
                raise ValueError("requiere_revision: debe indicar al menos un motivo")
        return self
