"""Resolución texto -> sku (determinista, sin LLM). Menciones reales del dev set."""

import subprocess
import sys

import pytest

from novapedidos.resolucion import (
    Ambiguo,
    NoExiste,
    Resuelto,
    mencion_sin_cantidad,
    normalizar,
    resolver,
)


@pytest.fixture(scope="module")
def indice(datos):
    return datos.indice


def R(sku, via):
    return Resuelto(sku, via)


def A(*skus, via):
    return Ambiguo(tuple(skus), via)


# --------------------------------------------------------------------------- normalizar


@pytest.mark.parametrize(
    "texto, esperado",
    [
        ("Kola Norte 600 ML", "kola norte 600 ml"),
        ("  azúcar   dulzura  5 LB ", "azucar dulzura 5 lb"),
        ("Azúcar Dulzura 5 libras", "azucar dulzura 5 lb"),
        ("kola de litro y medio", "kola de 1.5 l"),
        ("kola norte 3 litros", "kola norte 3 l"),
        ("agua pura 600ml", "agua pura 600 ml"),
        ("naranjita 1.5 l", "naranjita 1.5 l"),
        ("GALLETA CRAC.", "galleta crac"),
        ("papel higiénico!!", "papel higienico"),
        ("recargas de Q50 👍", "recargas de q50"),
        ("¿jabón?", "jabon"),
        ("350 gramos", "350 g"),
    ],
)
def test_normalizar(texto, esperado):
    assert normalizar(texto) == esperado


@pytest.mark.parametrize(
    "texto, esperado",
    [
        ("3 fardos de kola 600", "kola 600"),
        ("dos displays de chicharritos", "chicharritos"),
        ("5 shampoo birsa sobre 10 ml", "shampoo birsa sobre 10 ml"),
        ("naranjitas: 3", "naranjitas"),
        ("papel suave 4: 2", "papel suave 4"),  # el 4 es parte del nombre
        ("una docena de cloro", "cloro"),
        ("cuatro de juguitos", "juguitos"),
        ("cinco cajas de cerveza", "cerveza"),
        ("recargas de Q50", "recargas de Q50"),  # conserva mayúsculas
        ("papel higiénico", "papel higiénico"),  # conserva tildes
        ("kola 600", "kola 600"),
    ],
)
def test_mencion_sin_cantidad(texto, esperado):
    assert mencion_sin_cantidad(texto) == esperado


# --------------------------------------------------------------------------- tabla del dev set

# (mención, resultado esperado). Sin candidatos del LLM: solo código.
SIN_LLM = [
    # --- sinónimo exacto (alias o nombre completo)
    ("kola de 3", R("B03", "sinonimo")),
    ("kola 600", R("B01", "sinonimo")),
    ("3 fardos de kola 600", R("B01", "sinonimo")),
    ("naranjita 600", R("B04", "sinonimo")),
    ("arroz ceiba de libra", R("A01", "sinonimo")),
    ("arroz la ceiba quintal", R("A02", "sinonimo")),
    ("frijol rojo", R("A04", "sinonimo")),
    ("azúcar dulzura 5 lb", R("A05", "sinonimo")),
    ("chicharritos", R("S04", "sinonimo")),
    ("galleta crac", R("S03", "sinonimo")),
    ("papel suave 4", R("L04", "sinonimo")),
    ("papel suave 12", R("L05", "sinonimo")),  # agotado: igual se resuelve
    ("jabon rosa", R("P01", "sinonimo")),
    ("sal pacifico", R("A11", "sinonimo")),
    ("sopa rapida", R("A15", "sinonimo")),
    ("kola de litro y medio", R("B02", "sinonimo")),
    ("Kola Norte 600 ml", R("B01", "sinonimo")),  # nombre completo
    ("TE FRIO QUETZAL LIMON 500 ML", R("B12", "sinonimo")),  # mayúsculas (D041)
    # --- difuso: faltas de ortografía, plural, palabras de menos o de más
    ("maní sallado la finca 50 g", R("S06", "difuso")),
    ("te qutzal", R("B12", "difuso")),
    ("té qutezal", R("B12", "difuso")),
    ("galletas ducitas vainilla", R("S01", "difuso")),
    ("jaabón de tocador rosa 100 g", R("P01", "difuso")),
    ("deetrgente espumoso 500 g", R("L01", "difuso")),
    ("shampoo birsa sobre 10 ml", R("P02", "difuso")),
    ("chicharritos picntes 30 g", R("S04", "difuso")),
    ("aceite girasol dordo 750 ml", R("A06", "difuso")),
    ("laavaplatos brillo 450 g", R("L06", "difuso")),
    ("azúúcar dulzura 5 lb", R("A05", "difuso")),
    ("naranjita 1.5 l", R("B05", "sinonimo")),
    ("agua pura 1.5", R("B08", "sinonimo")),
    ("papitas doradas", R("S05", "sinonimo")),
    ("papitas dorada 40 g", R("S05", "difuso")),  # plural/singular
    ("detergente espumoso", R("L01", "sinonimo")),
    ("detergentes espumosos", R("L01", "difuso")),
    ("jabón de barra lavandero 350 g", R("L02", "sinonimo")),
    # --- ambiguo: falta el dato que distingue (puede cruzar categorías; opciones ordenadas)
    ("naranjitas", A("B04", "B05", via="difuso")),  # D003, D028
    ("naranjitas: 3", A("B04", "B05", via="difuso")),
    ("papel higiénico", A("L04", "L05", via="difuso")),  # D005 (L05 está agotado: se incluye)
    ("pasta", A("A09", "A10", "P03", via="difuso")),  # D008, D014: comida y cuidado personal
    ("aceite", A("A06", "A07", via="difuso")),  # D082 (A07 agotado: se incluye)
    ("kola", A("B01", "B02", "B03", via="difuso")),
    ("agua pura", A("B07", "B08", via="difuso")),
    ("jabón", A("L02", "P01", via="difuso")),  # cruza limpieza y cuidado personal
    ("galletas", A("S01", "S02", "S03", via="difuso")),
    # --- no existe (sin ayuda del LLM)
    ("cerveza", NoExiste("llm")),  # D036
    ("velas", NoExiste("llm")),  # D039
    ("recargas de Q50", NoExiste("llm")),  # D045
    ("gas propano", NoExiste("llm")),  # D048
    ("5 cilindros de gas propano", NoExiste("llm")),
]


@pytest.mark.parametrize("mencion, esperado", SIN_LLM, ids=[m for m, _ in SIN_LLM])
def test_mencion_del_dev_set(mencion, esperado, indice):
    assert resolver(mencion, indice) == esperado


# ------------------------------------------------------------- el LLM como último recurso

CON_LLM = [
    # slang que el código no puede resolver: el LLM propone, el código valida
    ("juguitos", ["B09", "B10"], A("B09", "B10", via="llm")),  # D053
    ("cocas", ["B01", "B02", "B03"], A("B01", "B02", "B03", via="llm")),  # D064
    ("cocas", ["B03", "B01", "B02"], A("B01", "B02", "B03", via="llm")),  # ordena
    ("coca de 3 litros", ["B03"], R("B03", "llm")),  # un candidato y la mención trae el tamaño
    # salvaguarda: el LLM eligió UNO pero la mención no lo distingue de su marca
    ("cocas", ["B01"], A("B01", "B02", "B03", via="llm")),
    ("juguitos", ["B09"], A("B09", "B10", via="llm")),
    # el LLM no puede inventar
    ("cocas", ["ZZ99"], NoExiste("llm")),
    ("cocas", ["ZZ99", "B01", "B02"], A("B01", "B02", via="llm")),  # descarta el inventado
    ("cerveza", [], NoExiste("llm")),
    # lo más seguro manda: el código no se deja llevar por el LLM si encuentra la respuesta
    ("kola 600", ["B02"], R("B01", "sinonimo")),
    ("naranjitas", ["B04"], A("B04", "B05", via="difuso")),  # el fallo real de D003
    ("pasta", ["A09"], A("A09", "A10", "P03", via="difuso")),
]


@pytest.mark.parametrize(
    "mencion, candidatos, esperado", CON_LLM, ids=[f"{m}-{c}" for m, c, _ in CON_LLM]
)
def test_llm_solo_como_ultimo_recurso_y_validado(mencion, candidatos, esperado, indice):
    assert resolver(mencion, indice, candidatos_llm=candidatos) == esperado


# --------------------------------------------------------------------------- quitar / corregir

# (mención, skus que ya están en el pedido, resultado esperado)
CONTRA_EL_PEDIDO = [
    # D040 "pero sin desodorante fresco", D025 "quíteme sal pacífico"
    ("desodorante fresco", {"A11", "P04"}, R("P04", "sinonimo")),
    ("desodorante fresco", {"A11"}, NoExiste("llm")),  # no estaba pedido: no hace nada
    ("sal pacifico", {"A11", "B01"}, R("A11", "sinonimo")),
    # ambiguo en el catálogo, pero solo uno está en el pedido -> ese
    ("papel higiénico", {"L04", "B01"}, R("L04", "difuso")),
    ("papel higiénico", {"L04", "L05"}, A("L04", "L05", via="difuso")),
    ("papel higiénico", {"B01"}, NoExiste("llm")),
    ("aceite", {"A07"}, R("A07", "difuso")),
    # D054 "de papitas doradas 40 g mejor 4", D077 "mejor 6 fardos de sal pacifico 1 lb"
    ("papitas doradas 40 g", {"B11", "S05"}, R("S05", "sinonimo")),
    ("sal pacifico 1 lb", {"A11"}, R("A11", "sinonimo")),
    # D081 "5 fardos de arroz ceiba de libra, no perdón, que sean 6"
    ("arroz ceiba de libra", {"A01", "A03"}, R("A01", "sinonimo")),
    ("arroz", {"A01", "A02"}, A("A01", "A02", via="difuso")),
    # nada pedido todavía
    ("kola 600", set(), NoExiste("llm")),
]


@pytest.mark.parametrize(
    "mencion, en_pedido, esperado",
    CONTRA_EL_PEDIDO,
    ids=[f"{m}-{sorted(p)}" for m, p, _ in CONTRA_EL_PEDIDO],
)
def test_quitar_y_corregir_buscan_primero_entre_lo_ya_pedido(mencion, en_pedido, esperado, indice):
    assert resolver(mencion, indice, universo=en_pedido) == esperado


def test_el_universo_tambien_limita_a_los_candidatos_del_llm(indice):
    # el LLM propone [B09, B10] pero solo B10 está en el pedido
    res = resolver("juguitos", indice, candidatos_llm=["B09", "B10"], universo={"B10", "A01"})
    assert res == R("B10", "llm")


# --------------------------------------------------------------------------- propiedades


def test_las_opciones_siempre_van_ordenadas_y_sin_repetir(indice):
    for mencion, candidatos in [("cocas", ["B03", "B01", "B03", "B02"]), ("pasta", [])]:
        res = resolver(mencion, indice, candidatos_llm=candidatos)
        assert isinstance(res, Ambiguo)
        assert list(res.opciones) == sorted(set(res.opciones))


def test_la_ambiguedad_no_filtra_por_categoria(indice, datos):
    res = resolver("pasta", indice)
    assert {datos.productos[s].categoria for s in res.opciones} == {"abarrotes", "cuidado_personal"}


def test_las_opciones_incluyen_agotados(indice, datos):
    res = resolver("papel higiénico", indice)
    assert any(not datos.productos[s].disponible for s in res.opciones)


def test_no_confunde_palabras_distintas_de_poca_diferencia(indice):
    # "naranja" (sabor de un jugo) no es "naranjita" (la marca)
    assert resolver("naranjitas", indice) == A("B04", "B05", via="difuso")
    assert resolver("sal", indice) == R("A11", "difuso")  # no se mezcla con "saladas"/"salado"


def test_mencion_vacia_o_solo_cantidad_no_existe(indice):
    assert isinstance(resolver("", indice), NoExiste)
    assert isinstance(resolver("3 fardos de", indice), NoExiste)


def test_resolucion_es_pura_sin_pandas_pydantic_ni_langchain():
    codigo = (
        "import sys; sys.path.insert(0, 'src'); import novapedidos.resolucion;"
        "malos = {'pandas', 'pydantic', 'langchain', 'langchain_core', 'fastapi', 'mlflow'};"
        "sys.exit(1 if malos & {m.split('.')[0] for m in sys.modules} else 0)"
    )
    assert subprocess.run([sys.executable, "-c", codigo]).returncode == 0
