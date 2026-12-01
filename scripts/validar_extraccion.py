"""Validación manual del prompt de extracción contra el LLM REAL (usa la clave de .env).

No es un test de pytest porque llama a la red y cuesta dinero. Corre `Extractor.extraer` sobre
las extracciones doradas escritas a mano (`ejemplos/extracciones_dev.jsonl`) y compara.

Uso:
    .venv/bin/python scripts/validar_extraccion.py [--modelo ID] [--version v1]
                                                    [--metodo function_calling] [--ids D001 D003]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from novapedidos.datos import cargar_datos  # noqa: E402
from novapedidos.evaluacion import diferencias  # noqa: E402
from novapedidos.extractor import (  # noqa: E402
    PROMPT_VERSION,
    ErrorExtraccion,
    Extractor,
)
from novapedidos.pedido import construir_pedido  # noqa: E402
from novapedidos.schemas import Extraccion  # noqa: E402


def _leer(ruta: Path) -> list[dict]:
    return [json.loads(x) for x in ruta.read_text(encoding="utf-8").splitlines() if x.strip()]


def _clave_pedido(p) -> dict:
    return {
        "estado": p.estado.value,
        "lineas": sorted((ln.sku, ln.cantidad) for ln in p.lineas),
        "total": p.total,
        "sust": [s.model_dump() for s in p.sustituciones],
        "pend": sorted((x.motivo.value, tuple(x.opciones)) for x in p.pendientes),
        "motivos": sorted(m.value for m in p.motivos_revision),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modelo", default=None, help="ID de OpenRouter (default: LLM_MODEL_BASICO)")
    ap.add_argument("--version", default=PROMPT_VERSION)
    ap.add_argument("--metodo", default="function_calling")
    ap.add_argument("--ids", nargs="*", default=None)
    args = ap.parse_args()

    datos = cargar_datos()
    extractor = Extractor.crear(
        datos, modelo=args.modelo, metodo=args.metodo, version_prompt=args.version
    )
    dev = {c["id"]: c for c in _leer(RAIZ / "ejemplos" / "mensajes_dev.jsonl")}
    gold = _leer(RAIZ / "ejemplos" / "extracciones_dev.jsonl")
    if args.ids:
        gold = [g for g in gold if g["id"] in args.ids]

    print(f"prompt={args.version} metodo={args.metodo} casos={len(gold)}\n")
    iguales = pedidos_ok = 0
    for caso in gold:
        d = dev[caso["id"]]
        esperada = Extraccion.model_validate(caso["extraccion"])
        t0 = time.time()
        try:
            obtenida = extractor.extraer(d["entrada"]["mensajes"])
        except ErrorExtraccion as e:
            print(f"[{caso['id']}] FALLÓ  {e}")
            continue
        seg = time.time() - t0
        difs = diferencias(obtenida, esperada)
        e = d["entrada"]
        pedido = construir_pedido(
            e["cliente_id"], datetime.fromisoformat(e["fecha_hora"]), obtenida, datos
        )
        esperado_p = construir_pedido(
            e["cliente_id"], datetime.fromisoformat(e["fecha_hora"]), esperada, datos
        )
        p_ok = _clave_pedido(pedido) == _clave_pedido(esperado_p)
        iguales += not difs
        pedidos_ok += p_ok
        print(
            f"[{caso['id']}] extracción {'OK ' if not difs else 'DIFF'} "
            f"pedido {'OK ' if p_ok else 'DIFF'} ({seg:.1f}s)"
        )
        for x in difs:
            print(f"     - {x}")
    n = len(gold)
    print(
        f"\nextracción idéntica a la dorada: {iguales}/{n}   pedido final igual: {pedidos_ok}/{n}"
    )
    return 0 if iguales == n else 1


if __name__ == "__main__":
    raise SystemExit(main())
