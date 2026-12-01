"""Primera medición real: el pipeline completo (LLM real + reglas) sobre el dev set.

Llama a la red y cuesta dinero (clave de `.env`), por eso no es un test de pytest. Compara cada
respuesta con el campo `esperado` de `ejemplos/mensajes_dev.jsonl` y guarda el detalle en
`eval/` (sin claves ni datos reales: el dev set es sintético).

Uso:
    .venv/bin/python scripts/medir_pipeline.py [--modelo ID] [--version v1] [--ids D001 ...]
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

import mlflow  # noqa: E402

from novapedidos.datos import cargar_datos  # noqa: E402
from novapedidos.extractor import PROMPT_VERSION, Extractor  # noqa: E402
from novapedidos.mensaje import Redactor  # noqa: E402
from novapedidos.pipeline import Dependencias, interpretar_con_metadatos  # noqa: E402
from novapedidos.schemas import Solicitud  # noqa: E402


def _normalizar(p: dict) -> dict:
    """Forma comparable de un pedido (el orden de líneas y pendientes no importa)."""
    return {
        "estado": p["estado"],
        "lineas": sorted((x["sku"], x["cantidad"], x["subtotal"]) for x in p["lineas"]),
        "total": p["total"],
        "fecha_entrega": p["fecha_entrega"],
        "sustituciones": sorted(
            (s["sku_solicitado"], s["sku_entregado"], s["cantidad"]) for s in p["sustituciones"]
        ),
        "pendientes": sorted((x["motivo"], tuple(x["opciones"])) for x in p["pendientes"]),
        "motivos": sorted(p["motivos_revision"]),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modelo", default=None, help="ID de OpenRouter (default: LLM_MODEL_BASICO)")
    ap.add_argument("--version", default=PROMPT_VERSION)
    ap.add_argument("--ids", nargs="*", default=None)
    ap.add_argument(
        "--casos",
        default="ejemplos/mensajes_dev.jsonl",
        help="conjunto a medir: ejemplos/mensajes_dev.jsonl (dev) o eval/casos_propios.jsonl",
    )
    args = ap.parse_args()
    mlflow.tracing.disable()  # sin esto cada `@mlflow.trace` crearía un mlflow.db/mlruns locales

    datos = cargar_datos()
    extractor = Extractor.crear(datos, modelo=args.modelo, version_prompt=args.version)
    deps = Dependencias(datos, extractor, Redactor(datos.productos))
    casos = [
        json.loads(x)
        for x in (RAIZ / args.casos).read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    if args.ids:
        casos = [c for c in casos if c["id"] in args.ids]

    filas, latencias = [], []
    print(f"modelo={extractor.modelo} prompt={args.version} casos={len(casos)}\n")
    for c in casos:
        r = interpretar_con_metadatos(Solicitud.model_validate(c["entrada"]), deps)
        obtenido = _normalizar(r.respuesta.model_dump(mode="json"))
        esperado = _normalizar(c["esperado"])
        fila = {
            "id": c["id"],
            "tipo": c["tipo"],
            "estado_ok": obtenido["estado"] == esperado["estado"],
            "total_ok": obtenido["total"] == esperado["total"],
            "correcto": obtenido == esperado,
            "extraccion_fallida": r.metadatos.extraccion_fallida,
            "latencia_s": round(r.metadatos.latencia_total_s, 2),
            "tokens": r.metadatos.tokens_total,
        }
        if not fila["correcto"]:
            fila["diferencias"] = {
                k: {"obtuvo": obtenido[k], "esperaba": esperado[k]}
                for k in esperado
                if obtenido[k] != esperado[k]
            }
        filas.append(fila)
        latencias.append(r.metadatos.latencia_total_s)
        print(
            f"[{c['id']}] {'OK  ' if fila['correcto'] else 'DIFF'} {c['tipo']:<16} "
            f"{fila['latencia_s']:>5.1f}s {fila['tokens']:>6} tok"
        )

    n = len(filas)

    def pct(clave: str) -> str:
        k = sum(f[clave] for f in filas)
        return f"{k}/{n} = {100 * k / n:.1f}%"

    resumen = {
        "modelo": extractor.modelo,
        "version_prompt": args.version,
        "conjunto": args.casos,
        "casos": n,
        "estado_correcto": pct("estado_ok"),
        "total_correcto": pct("total_ok"),
        "totalmente_correctos": pct("correcto"),
        "extracciones_fallidas": sum(f["extraccion_fallida"] for f in filas),
        "latencia_promedio_s": round(statistics.mean(latencias), 2),
        "latencia_mediana_s": round(statistics.median(latencias), 2),
        "latencia_max_s": round(max(latencias), 2),
        "tokens_promedio": round(statistics.mean(f["tokens"] for f in filas)),
    }
    print("\n" + json.dumps(resumen, ensure_ascii=False, indent=2))
    conjunto = "dev" if "mensajes_dev" in args.casos else Path(args.casos).stem
    salida = RAIZ / "eval" / f"pipeline_{conjunto}_{args.version}.json"
    salida.write_text(
        json.dumps({"resumen": resumen, "casos": filas}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"\ndetalle en {salida.relative_to(RAIZ)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
