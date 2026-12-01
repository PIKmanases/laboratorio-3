"""Resolución de productos: mención (texto) -> SKU. Código puro, sin pandas ni LLM.

Cada mención termina en uno de tres resultados: `Resuelto(sku)`, `Ambiguo(opciones)` o
`NoExiste`. Se busca en cascada, de lo más seguro a lo menos seguro:

  1. **sinónimo exacto**: el texto normalizado es un alias o el nombre completo de un producto.
  2. **difuso**: cada palabra de la mención coincide (tolerando plural y faltas de ortografía)
     con alguna palabra del producto. Si varios productos encajan, es ambiguo.
  3. **LLM**: solo si lo anterior no encontró nada, se usan los `candidatos` que propuso el
     modelo (validados contra el catálogo).

Salvaguarda de ambigüedad (en código): si el LLM eligió un único SKU pero la mención no trae
ningún dato que lo distinga de los demás productos de su misma marca, el resultado es
ambiguo; el código no confía en que el modelo "adivine" bien.

Las opciones de un `Ambiguo` van ordenadas alfabéticamente, incluyen productos agotados (la
disponibilidad se aplica después) y pueden cruzar categorías ("pasta": comida y dental).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass

from .reglas import Producto

# --------------------------------------------------------------------------- resultados


@dataclass(frozen=True)
class Resuelto:
    sku: str
    via: str  # "sinonimo" | "difuso" | "llm"


@dataclass(frozen=True)
class Ambiguo:
    opciones: tuple[str, ...]  # skus, ordenados alfabéticamente
    via: str


@dataclass(frozen=True)
class NoExiste:
    via: str = "ninguna"


Resolucion = Resuelto | Ambiguo | NoExiste

# --------------------------------------------------------------------------- normalización

_PALABRAS_NUMERO = (
    "un uno una unos unas dos tres cuatro cinco seis siete ocho nueve diez once doce trece "
    "catorce quince veinte treinta media medio"
).split()
_UNIDADES_PEDIDO = (
    "fardos? cajas? cajitas? displays? quintal(?:es)? unidades? docenas? botellas? latas? "
    "bolsas? paquetes? cilindros? sobres?"
).replace(" ", "|")
_PREFIJO_CANTIDAD = re.compile(
    rf"^\s*(?:(?:\d+|{'|'.join(_PALABRAS_NUMERO)})\s+)+(?:(?:{_UNIDADES_PEDIDO})\s+)?(?:de\s+)?",
    re.IGNORECASE,
)
_SUFIJO_CANTIDAD = re.compile(r"\s*[:x×]\s*\d+\s*$", re.IGNORECASE)
_STOPWORDS = frozenset("de del la las el los un una unos unas y en con para por".split())


def mencion_sin_cantidad(texto: str) -> str:
    """Quita cantidad y unidad de pedido de una mención; conserva tildes y mayúsculas.

    "3 fardos de kola" -> "kola"; "naranjitas: 3" -> "naranjitas"; "papel suave 4: 2" ->
    "papel suave 4" (el 4 es parte del nombre y se conserva).
    """
    texto = _SUFIJO_CANTIDAD.sub("", texto.strip())
    texto = _PREFIJO_CANTIDAD.sub("", texto)
    return " ".join(texto.split())


def normalizar(texto: str) -> str:
    """Forma canónica para comparar: minúsculas, sin tildes ni signos, medidas unificadas.

    "Kola de litro y medio" -> "kola de 1.5 l"; "Azúcar Dulzura 5 libras" -> "azucar dulzura 5 lb".
    """
    t = unicodedata.normalize("NFD", texto.lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    t = re.sub(r"litro\s+y\s+medio", "1.5 l", t)
    t = re.sub(r"(\d)\s*(ml|mililitros?|lts?|litros?|l|lb|libras?|gr?|gramos?)\b", r"\1 \2", t)
    t = re.sub(r"\b(mililitros?)\b", "ml", t)
    t = re.sub(r"\b(lts?|litros?)\b", "l", t)
    t = re.sub(r"\blibras?\b", "lb", t)
    t = re.sub(r"\b(gramos?|gr)\b", "g", t)
    t = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", t)  # puntos que no son decimales
    t = re.sub(r"[^a-z0-9. ]+", " ", t)
    return " ".join(t.split())


def _raiz(token: str) -> str:
    """Quita el plural simple (naranjitas -> naranjita); no toca números ni palabras cortas."""
    return (
        token[:-1] if len(token) > 3 and token.endswith("s") and not token[0].isdigit() else token
    )


def _tokens(texto: str) -> tuple[str, ...]:
    return tuple(_raiz(t) for t in normalizar(texto).split() if t not in _STOPWORDS)


def _distancia(a: str, b: str) -> int:
    """Distancia de edición con transposiciones adyacentes (Damerau-Levenshtein restringida)."""
    d = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        d[i][0] = i
    for j in range(len(b) + 1):
        d[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            costo = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + costo)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[len(a)][len(b)]


def coincide_palabra(mencion: str, doc: str) -> bool:
    """¿Son la misma palabra? Los números deben ser idénticos; las palabras toleran faltas
    de ortografía (0 errores si tienen < 5 letras, 1 si < 10, 2 si más)."""
    if mencion == doc:
        return True
    if any(c.isdigit() for c in mencion + doc):
        return False
    permitido = 0 if len(mencion) < 5 else 1 if len(mencion) < 10 else 2
    return permitido > 0 and _distancia(mencion, doc) <= permitido


# --------------------------------------------------------------------------- índice


@dataclass(frozen=True)
class Indice:
    exactos: Mapping[str, tuple[str, ...]]  # texto normalizado -> skus (nombre y alias)
    palabras: Mapping[str, frozenset[str]]  # sku -> palabras de su nombre y alias
    distintivas: Mapping[str, frozenset[str]]  # sku -> palabras de su nombre que lo distinguen
    familia: Mapping[str, tuple[str, ...]]  # sku -> skus de su misma marca (incluye el propio)


def construir_indice(
    productos: Mapping[str, Producto], sinonimos: Mapping[str, Iterable[str]] | None = None
) -> Indice:
    sinonimos = sinonimos or {}
    exactos: dict[str, set[str]] = {}
    palabras: dict[str, set[str]] = {}
    nombres: dict[str, frozenset[str]] = {}
    for sku, p in productos.items():
        textos = [p.nombre, *sinonimos.get(sku, ())]
        palabras[sku] = {t for texto in textos for t in _tokens(texto)}
        nombres[sku] = frozenset(_tokens(p.nombre))
        for texto in textos:
            exactos.setdefault(normalizar(texto), set()).add(sku)

    por_marca: dict[str, list[str]] = {}
    for sku, p in productos.items():
        por_marca.setdefault(p.marca or sku, []).append(sku)
    familia = {sku: tuple(sorted(por_marca[p.marca or sku])) for sku, p in productos.items()}
    distintivas = {}
    for sku in productos:
        comunes = frozenset.intersection(*(nombres[f] for f in familia[sku]))
        distintivas[sku] = nombres[sku] - comunes
    return Indice(
        exactos={k: tuple(sorted(v)) for k, v in exactos.items()},
        palabras={k: frozenset(v) for k, v in palabras.items()},
        distintivas=distintivas,
        familia=familia,
    )


# --------------------------------------------------------------------------- cascada


def _resultado(skus: Collection[str], via: str) -> Resolucion:
    if not skus:
        return NoExiste(via)
    ordenados = tuple(sorted(skus))
    return Resuelto(ordenados[0], via) if len(ordenados) == 1 else Ambiguo(ordenados, via)


def _difuso(tokens: tuple[str, ...], indice: Indice, universo: Collection[str]) -> list[str]:
    """Skus donde TODAS las palabras de la mención coinciden con alguna palabra del producto."""
    if not tokens:
        return []
    return [
        sku
        for sku in universo
        if all(any(coincide_palabra(t, d) for d in indice.palabras[sku]) for t in tokens)
    ]


def _salvaguarda(sku: str, tokens: tuple[str, ...], indice: Indice) -> Resolucion:
    """Un solo sku elegido por el LLM solo se acepta si la mención lo distingue de su familia."""
    familia = indice.familia[sku]
    if len(familia) == 1:
        return Resuelto(sku, "llm")
    hay_dato = any(
        any(c.isdigit() for c in t) or any(coincide_palabra(t, d) for d in indice.distintivas[sku])
        for t in tokens
    )
    return Resuelto(sku, "llm") if hay_dato else Ambiguo(familia, "llm")


def resolver(
    mencion: str,
    indice: Indice,
    *,
    candidatos_llm: Iterable[str] = (),
    universo: Collection[str] | None = None,
) -> Resolucion:
    """Mención -> `Resuelto` | `Ambiguo` | `NoExiste`.

    `universo`: restringe la búsqueda a esos skus (para quitar/corregir: solo lo que ya está
    en el pedido). `candidatos_llm`: lo que propuso el modelo; es el último recurso.
    """
    todos = indice.palabras.keys()
    base = set(todos) if universo is None else set(universo) & set(todos)
    texto = normalizar(mencion_sin_cantidad(mencion))
    tokens = _tokens(texto)

    # 1. sinónimo exacto (alias o nombre completo)
    exactos = [s for s in indice.exactos.get(texto, ()) if s in base]
    if exactos:
        return _resultado(exactos, "sinonimo")

    # 2. difuso
    difusos = _difuso(tokens, indice, base)
    if difusos:
        return _resultado(difusos, "difuso")

    # 3. LLM (validado contra el catálogo y el universo) + salvaguarda de ambigüedad
    candidatos = [c for c in dict.fromkeys(candidatos_llm) if c in base]
    if len(candidatos) == 1:
        res = _salvaguarda(candidatos[0], tokens, indice)
        if isinstance(res, Ambiguo) and universo is not None:
            res = _resultado([s for s in res.opciones if s in base], "llm")
        return res
    return _resultado(candidatos, "llm") if candidatos else NoExiste("llm")
