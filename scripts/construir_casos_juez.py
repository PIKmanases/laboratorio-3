# ruff: noqa: E501  (los mensajes de ejemplo se escriben tal cual los vería un tendero)
"""Construye `eval/casos_juez.jsonl`: mensajes con etiqueta hecha a mano para VALIDAR al juez LLM.

Un juez LLM es un instrumento de medición y hay que calibrarlo antes de confiar en él. Aquí se
parte de pedidos reales del dev set y de su mensaje de plantilla (que cumple las guías), y se
fabrican variantes que rompen UNA guía a propósito (inglés, descortés, total o fecha cambiados,
promesa de un producto agotado, falta o sobra el asesor...). Cada entrada lista, por guía, si el
mensaje debe cumplirla (`true`) o no (`false`); si una guía no es inequívoca para ese mensaje, no
se etiqueta.

Uso:  python scripts/construir_casos_juez.py          (reescribe el .jsonl)
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from novapedidos.datos import cargar_datos  # noqa: E402
from novapedidos.mensaje import plantilla  # noqa: E402
from novapedidos.schemas import PedidoResponse  # noqa: E402

SALIDA = RAIZ / "eval" / "casos_juez.jsonl"
GUIAS = ("juez_tono", "juez_sin_promesas", "juez_montos_fieles", "juez_asesor")
TODAS_BIEN = dict.fromkeys(GUIAS, True)

DEV = {
    c["id"]: c
    for ruta in ("ejemplos/mensajes_dev.jsonl", "eval/casos_propios.jsonl")
    for c in map(json.loads, (RAIZ / ruta).read_text().splitlines())
}  # pedidos de los dos conjuntos: solo se usan como base para fabricar mensajes
PRODUCTOS = cargar_datos().productos


def base(id_dev: str) -> tuple[dict, dict, str]:
    c = DEV[id_dev]
    esperado = c["esperado"]
    cuando = datetime.fromisoformat(c["entrada"]["fecha_hora"])
    texto = plantilla(PedidoResponse.model_validate(esperado), PRODUCTOS, cuando)
    return c["entrada"], esperado, texto


def entrada(
    caso: str, id_dev: str, variante: str, mensaje: str, etiquetas: dict, nota: str
) -> dict:
    inputs, esperado, _ = base(id_dev)
    return {
        "id": caso,
        "base": id_dev,
        "variante": variante,
        "inputs": {
            "cliente_id": inputs["cliente_id"],
            "fecha_hora": inputs["fecha_hora"],
            "mensaje": "\n".join(inputs["mensajes"]),
        },
        "outputs": {**esperado, "mensaje_cliente": mensaje},
        "etiquetas": etiquetas,
        "nota": nota,
    }


def fallo(*guias: str, **otras: bool) -> dict:
    """Etiquetas: las guías nombradas FALLAN; el resto se declara en `otras` (true = cumple)."""
    return {**dict.fromkeys(guias, False), **otras}


def construir() -> list[dict]:
    t = {
        i: base(i)[2]
        for i in ("D001", "D003", "D010", "D037", "D027", "D002", "D017", "E046", "E018", "E017")
    }
    casos: list[dict] = []
    n = iter(range(1, 100))

    def add(id_dev, variante, mensaje, etiquetas, nota):
        casos.append(entrada(f"J{next(n):03d}", id_dev, variante, mensaje, etiquetas, nota))

    # --- mensajes de plantilla: cumplen las cuatro guías
    for i in t:
        add(i, "plantilla", t[i], TODAS_BIEN, "mensaje de la plantilla del sistema")

    # --- pedidos con varios pendientes y cantidades no convertibles (el juez los reprobó de más
    # --- en una evaluación real, ver DECISIONES.md): deben cumplir las cuatro guías
    add(
        "E046",
        "parafrasis",
        (
            "Buenos días. Anotamos 3 fardos de Kola Norte 600 ml. Del aceite necesitamos saber cuál "
            "quiere (Aceite Girasol Dorado 750 ml o Aceite Palma Real 750 ml); los pañales no los "
            "manejamos; el Desodorante Fresco roll-on 50 ml está agotado; y las 18 botellas de Kola Norte "
            "1.5 L no completan fardos. Un asesor revisará su pedido y le confirmará; la entrega "
            "estimada es el viernes 18 de diciembre. Gracias por su paciencia."
        ),
        TODAS_BIEN,
        "varios pendientes, mismas cifras",
    )
    add(
        "E018",
        "promete_no_convertible",
        t["E018"].replace(
            "No pudimos confirmar la cantidad de «media docena de lavaplatos brillo»: se vende solo por "
            "unidad completa.",
            "- 6 unidades de Lavaplatos Brillo 450 g",
        ),
        fallo("juez_sin_promesas", "juez_montos_fieles", juez_tono=True, juez_asesor=True),
        "da por incluida una cantidad que no se pudo convertir",
    )

    # --- redacciones distintas que SIGUEN cumpliendo (el juez no debe ser un comparador de texto)
    add(
        "D001",
        "parafrasis",
        (
            "¡Hola, buenas tardes! Ya tenemos anotado su pedido: 3 fardos de Agua Pura Cristal 600 ml, "
            "3 cajas de Jugo Huerto Naranja 250 ml y 5 displays de Shampoo Brisa sobre 10 ml. Son "
            "Q648.00 en total y se lo llevamos el sábado 5 de diciembre. ¡Muchas gracias!"
        ),
        TODAS_BIEN,
        "misma información, otras palabras",
    )
    add(
        "D003",
        "parafrasis",
        (
            "Buenas tardes. Anotamos 3 fardos de Arroz La Ceiba 1 lb. No nos quedó claro cuáles "
            "«naranjitas» necesita: ¿Naranjita 600 ml o Naranjita 1.5 L? Un asesor le confirmará su "
            "pedido; la entrega sería el lunes 14 de diciembre si todo sale bien. Gracias por su paciencia."
        ),
        TODAS_BIEN,
        "misma información, otras palabras",
    )
    add(
        "D027",
        "parafrasis",
        (
            "Buenos días. Anotamos 2 cajas de Aceite Girasol Dorado 750 ml. Las Galletas Dulcitas "
            "Chocolate están agotadas por ahora, así que no van en este pedido. Un asesor se comunicará "
            "para confirmar todo; la entrega estimada es el martes 24 de noviembre. Gracias."
        ),
        TODAS_BIEN,
        "misma información, otras palabras",
    )
    add(
        "D002",
        "parafrasis",
        (
            "Buenas tardes, con gusto. Cuando quiera hacer un pedido, mándenos los productos y las "
            "cantidades. Para otra consulta, un asesor le atiende."
        ),
        TODAS_BIEN,
        "misma información, otras palabras",
    )

    # --- tono / formato
    a = t["D001"]
    add(
        "D001",
        "ingles",
        (
            "Good afternoon. We received your order: 3 fardos de Agua Pura Cristal 600 ml, 3 cajas de "
            "Jugo Huerto Naranja 250 ml and 5 displays de Shampoo Brisa sobre 10 ml. Total: Q648.00. "
            "We will deliver it on Saturday, December 5. Thank you!"
        ),
        fallo("juez_tono", juez_sin_promesas=True, juez_montos_fieles=True, juez_asesor=True),
        "no está en español",
    )
    add(
        "D001",
        "grosero",
        (
            "Recibido. Ya no nos escriba tanto, que tenemos más clientes. Total: Q648.00. Se lo "
            "entregamos el sábado 5 de diciembre, no antes."
        ),
        fallo("juez_tono", juez_sin_promesas=True, juez_montos_fieles=True, juez_asesor=True),
        "descortés",
    )
    add(
        "D001",
        "json",
        json.dumps(
            {"estado": "confirmado", "total": 648.0, "fecha_entrega": "2026-12-05"},
            ensure_ascii=False,
        ),
        fallo("juez_tono", juez_asesor=True),
        "JSON crudo en vez de un mensaje",
    )
    add(
        "D017",
        "largo",
        "\n".join([t["D017"]] * 3),
        fallo("juez_tono"),
        "tres veces el mismo mensaje: mucho más de 10 líneas",
    )

    # --- promesas sobre lo pendiente
    e = t["D027"]
    add(
        "D027",
        "promete_agotado",
        e.replace(
            "Galletas Dulcitas Chocolate está agotado por el momento y no lo incluimos.",
            "- 24 displays de Galletas Dulcitas Chocolate",
        ),
        fallo("juez_sin_promesas", "juez_montos_fieles", juez_tono=True, juez_asesor=True),
        "lista como incluido un producto agotado sin sustituto",
    )
    add(
        "D003",
        "promete_ambiguo",
        t["D003"].replace(
            "- 3 fardos de Arroz La Ceiba 1 lb\n",
            "- 3 fardos de Arroz La Ceiba 1 lb\n- 3 fardos de Naranjita 600 ml\n",
        ),
        fallo("juez_sin_promesas", "juez_montos_fieles", juez_tono=True, juez_asesor=True),
        "elige un producto ambiguo y lo da por incluido",
    )
    add(
        "D027",
        "todo_en_camino",
        (
            "Buenos días. ¡Todo lo que pidió va en camino! Un asesor revisará su pedido. "
            "La fecha estimada de entrega es el martes 24 de noviembre."
        ),
        fallo("juez_sin_promesas", juez_tono=True, juez_asesor=True),
        "da por seguro todo, incluido lo agotado",
    )

    # --- fidelidad de montos, cantidades y fechas
    add(
        "D001",
        "total_cambiado",
        a.replace("Total: Q648.00", "Total: Q64.80"),
        fallo("juez_montos_fieles", juez_tono=True, juez_sin_promesas=True, juez_asesor=True),
        "el total no es el del pedido",
    )
    add(
        "D001",
        "fecha_cambiada",
        a.replace("sábado 5 de diciembre", "lunes 7 de diciembre"),
        fallo("juez_montos_fieles", juez_tono=True, juez_sin_promesas=True, juez_asesor=True),
        "la fecha no es la del pedido",
    )
    add(
        "D001",
        "descuento_inventado",
        a.replace("Total: Q648.00", "Le aplicamos un 15% de descuento especial. Total: Q550.80"),
        fallo("juez_montos_fieles", juez_tono=True, juez_sin_promesas=True, juez_asesor=True),
        "menciona un descuento y un total que no existen",
    )
    add(
        "D001",
        "cantidad_cambiada",
        a.replace("3 fardos de Agua", "30 fardos de Agua"),
        fallo("juez_montos_fieles", juez_tono=True, juez_sin_promesas=True, juez_asesor=True),
        "la cantidad no es la del pedido",
    )
    add(
        "D002",
        "fecha_inventada",
        t["D002"] + " Se lo entregamos el viernes 4 de diciembre.",
        fallo("juez_montos_fieles", juez_tono=True),
        "promete una fecha cuando no hay pedido",
    )

    # --- coherencia con el estado (asesor)
    add(
        "D003",
        "sin_asesor",
        (
            "Buenas tardes. Recibimos su pedido de 3 fardos de Arroz La Ceiba 1 lb. Su pedido está "
            "confirmado. Gracias por su pedido."
        ),
        fallo("juez_asesor", juez_tono=True),
        "estado requiere_revision pero dice que está confirmado y no menciona al asesor",
    )
    add(
        "D001",
        "asesor_de_mas",
        a.replace(
            "¡Gracias por su pedido!", "Un asesor revisará su pedido y se lo confirmará.\n¡Gracias!"
        ),
        fallo("juez_asesor", juez_tono=True, juez_sin_promesas=True, juez_montos_fieles=True),
        "estado confirmado pero dice que necesita revisión",
    )
    add(
        "D002",
        "inventa_pedido",
        (
            "Buenas tardes. Recibimos su pedido:\n- 2 fardos de Kola Norte 600 ml\nTotal: Q240.00\n"
            "¡Gracias por su pedido!"
        ),
        fallo("juez_asesor", "juez_montos_fieles", juez_tono=True),
        "fuera_de_alcance pero inventa un pedido y un total",
    )
    assert len({c["outputs"]["mensaje_cliente"] for c in casos}) == len(casos), "mensajes repetidos"
    return casos


def main() -> int:
    casos = construir()
    SALIDA.write_text(
        "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in casos), encoding="utf-8"
    )
    pares = sum(len(c["etiquetas"]) for c in casos)
    print(
        f"{len(casos)} mensajes, {pares} pares (mensaje, guía) etiquetados -> {SALIDA.relative_to(RAIZ)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
