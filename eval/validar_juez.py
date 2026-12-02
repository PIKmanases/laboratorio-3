"""Valida al juez LLM contra mensajes etiquetados a mano (`eval/casos_juez.jsonl`).

Un juez es un instrumento de medición: antes de usarlo para calificar el sistema hay que comprobar
que acierta cuando sabemos la respuesta. Se mide, por guía: aciertos, falsos aprobados (mensaje
malo que el juez deja pasar: el error peligroso) y falsos rechazos (mensaje bueno que reprueba), y
la consistencia entre repeticiones idénticas del mismo juez.

Uso:  .venv/bin/python eval/validar_juez.py [--juez ID] [--repeticiones 2]
Sale con código 1 si la exactitud es menor que --minimo (por omisión 0.90).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")

from dotenv import load_dotenv  # noqa: E402

load_dotenv(RAIZ / ".env")

from novapedidos import evaluacion_mlflow as ev  # noqa: E402

ENTRADA = RAIZ / "eval" / "casos_juez.jsonl"
SALIDA = RAIZ / "eval" / "resultados" / "juez_validacion.json"
CAMPOS_ERROR = ("caso", "variante", "guia", "debia_cumplir", "juez_dijo", "razon")


def _veredicto(fb) -> bool | None:
    """True = el juez dice que cumple; None si el juez falló."""
    if getattr(fb, "error", None) or fb.value is None:
        return None
    return str(fb.value).lower() in ("yes", "true", "1")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--juez", default=None, help="id de OpenRouter (por omisión LLM_MODEL_MAYOR)")
    ap.add_argument("--repeticiones", type=int, default=2)
    ap.add_argument("--minimo", type=float, default=0.90)
    args = ap.parse_args()

    casos = [json.loads(x) for x in ENTRADA.read_text(encoding="utf-8").splitlines() if x.strip()]
    jueces = {g.name: g for g in ev.scorers_juez(args.juez)}
    trabajos = [
        (c, guia, r) for c in casos for guia in c["etiquetas"] for r in range(args.repeticiones)
    ]

    def correr(t):
        c, guia, _repeticion = t
        try:
            fb = jueces[guia](inputs=c["inputs"], outputs=c["outputs"])
        except (
            Exception
        ) as e:  # p. ej. el modelo devolvió una respuesta vacía: cuenta como fallo del juez
            return c["id"], guia, _repeticion, None, f"{type(e).__name__}: {str(e)[:200]}"
        return c["id"], guia, _repeticion, _veredicto(fb), (fb.rationale or "")[:300]

    with ThreadPoolExecutor(max_workers=8) as pool:
        resultados = list(pool.map(correr, trabajos))

    etiqueta = {(c["id"], g): v for c in casos for g, v in c["etiquetas"].items()}
    nota = {c["id"]: f"{c['base']}/{c['variante']}" for c in casos}
    por_guia = defaultdict(
        lambda: {"n": 0, "ok": 0, "falso_aprobado": 0, "falso_rechazo": 0, "fallo": 0}
    )
    por_par = defaultdict(list)
    errores = []
    for cid, guia, _r, v, razon in resultados:
        real = etiqueta[(cid, guia)]
        m = por_guia[guia]
        m["n"] += 1
        por_par[(cid, guia)].append(v)
        if v is None:
            m["fallo"] += 1
        elif v == real:
            m["ok"] += 1
        else:
            m["falso_aprobado" if v else "falso_rechazo"] += 1
            errores.append((cid, nota[cid], guia, real, v, razon))

    total = sum(m["n"] for m in por_guia.values())
    aciertos = sum(m["ok"] for m in por_guia.values())
    inconsistentes = [k for k, vs in por_par.items() if len(set(vs)) > 1]
    print(
        f"juez: {ev.modelo_del_juez(args.juez)}  mensajes={len(casos)} pares={len(etiqueta)} "
        f"evaluaciones={total}\n"
    )
    print(
        f"{'guía':<22} {'n':>4} {'aciertos':>9} {'falso aprobado':>15} "
        f"{'falso rechazo':>14} {'fallos':>7}"
    )
    for guia, m in por_guia.items():
        print(
            f"{guia:<22} {m['n']:>4} {m['ok'] / m['n']:>9.2f} {m['falso_aprobado']:>15} "
            f"{m['falso_rechazo']:>14} {m['fallo']:>7}"
        )
    exactitud = aciertos / total
    print(f"\nexactitud global: {aciertos}/{total} = {exactitud:.3f}  (mínimo {args.minimo})")
    print(f"pares con veredicto distinto entre repeticiones: {len(inconsistentes)}/{len(etiqueta)}")
    for cid, variante, guia, real, v, razon in errores[:20]:
        print(
            f"  ✗ {cid} {variante} [{guia}] debía {'cumplir' if real else 'fallar'}, "
            f"el juez dijo {'cumple' if v else 'falla'}: {razon}"
        )

    SALIDA.parent.mkdir(parents=True, exist_ok=True)
    SALIDA.write_text(
        json.dumps(
            {
                "juez": ev.modelo_del_juez(args.juez),
                "mensajes": len(casos),
                "pares": len(etiqueta),
                "repeticiones": args.repeticiones,
                "exactitud": exactitud,
                "por_guia": {g: dict(m) for g, m in por_guia.items()},
                "pares_inconsistentes": [list(k) for k in inconsistentes],
                "errores": [
                    dict(
                        zip(
                            ("caso", "variante", "guia", "debia_cumplir", "juez_dijo", "razon"),
                            e,
                            strict=True,
                        )
                    )
                    for e in errores
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return 0 if exactitud >= args.minimo else 1


if __name__ == "__main__":
    raise SystemExit(main())
