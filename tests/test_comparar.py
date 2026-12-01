"""La regla de decisión de `eval/comparar.py` (evidencia/criterio_decision.md), sin LLM ni red."""

import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "eval"))
import comparar  # noqa: E402

BASE = comparar.BASE


def fila(exacto=0.95, costo=0.0002, p95=10.0, valida=1.0, errónea=0.0, sin_inventar=1.0):
    return {
        "pedido_exacto": exacto,
        "costo_por_solicitud_usd": costo,
        "latencia_p95_s": p95,
        "extraccion_valida": valida,
        "confirmacion_erronea": errónea,
        "sin_datos_inventados": sin_inventar,
    }


def ic(bajo=-0.01, alto=0.01):
    return {"diferencia": (bajo + alto) / 2, "ic95": [bajo, alto], "casos": 152}


def decide(res, dif=None):
    dif = dif or {c: ic() for c in res if c != BASE}
    return comparar.decidir(res, dif)["ganador"]


def test_la_base_se_queda_si_nadie_ahorra_el_20_por_ciento():
    res = {BASE: fila(costo=0.0002), "otro": fila(exacto=0.96, costo=0.00017)}  # ahorra 15 %
    assert decide(res) == BASE


def test_un_reemplazo_equivalente_que_ahorra_20_por_ciento_o_mas_gana():
    res = {BASE: fila(costo=0.0002), "otro": fila(exacto=0.94, costo=0.00015)}  # ahorra 25 %
    assert decide(res) == "otro"


def test_una_mejora_con_ic_que_excluye_cero_se_adopta_aunque_cueste_mas():
    res = {BASE: fila(exacto=0.90, costo=0.0002), "mejor": fila(exacto=0.95, costo=0.0009)}
    assert decide(res, {"mejor": ic(0.02, 0.08)}) == "mejor"
    assert decide(res, {"mejor": ic(-0.01, 0.10)}) == BASE  # el IC incluye 0: es ruido


def test_quien_no_pasa_las_puertas_queda_fuera_aunque_sea_el_mas_barato_y_el_mejor():
    for roto in (
        {"valida": 0.90},
        {"errónea": 0.02},
        {"sin_inventar": 0.90},
        {"p95": 25.0},
    ):
        res = {BASE: fila(), "trampa": fila(exacto=0.99, costo=0.00001, **roto)}
        assert decide(res) == BASE, roto


def test_si_la_base_queda_a_mas_de_dos_puntos_gana_la_mas_barata_de_las_equivalentes():
    res = {
        BASE: fila(exacto=0.90, costo=0.0002),
        "a": fila(exacto=0.96, costo=0.0008),
        "b": fila(exacto=0.945, costo=0.0004),  # a ≤ 2 puntos de la mejor: equivalente a "a"
        "c": fila(exacto=0.93, costo=0.00001),  # a más de 2 puntos de la mejor: no cuenta
    }
    mejoran = {"a": ic(0.02, 0.09), "b": ic(0.01, 0.08), "c": ic(0.0, 0.06)}
    assert decide(res, mejoran) == "b"
    # sin mejora demostrable (IC con 0) y sin ahorro, la base se queda aunque otra tenga más puntos
    assert decide(res) == BASE


def test_si_la_base_no_pasa_las_puertas_gana_la_mas_barata_de_las_equivalentes():
    res = {
        BASE: fila(valida=0.5),
        "a": fila(exacto=0.96, costo=0.0008),
        "b": fila(exacto=0.95, costo=0.0004),
    }
    assert decide(res) == "b"


def test_si_dos_cuestan_casi_lo_mismo_gana_la_de_menor_p95():
    res = {
        BASE: fila(exacto=0.80, costo=0.0006),
        "a": fila(exacto=0.95, costo=0.00020, p95=12.0),
        "b": fila(exacto=0.95, costo=0.00023, p95=6.0),  # 15 % más cara pero más rápida
    }
    assert decide(res) == "b"


def test_si_ninguna_pasa_las_puertas_no_hay_ganador():
    res = {BASE: fila(valida=0.5), "otro": fila(p95=99)}
    assert decide(res) is None


def test_la_decision_explica_cada_paso():
    res = {BASE: fila(), "otro": fila(exacto=0.94, costo=0.00015)}
    texto = " ".join(comparar.decidir(res, {"otro": ic()})["pasos"])
    assert "Puertas" in texto and "Equivalencia" in texto and "ahorro" in texto


def test_percentiles():
    xs = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert comparar.percentil(xs, 0.5) == 5.5
    assert comparar.percentil(xs, 0.95) == pytest.approx(9.55)
    assert comparar.percentil([7.0], 0.95) == 7.0


def llamadas(n, aciertos):
    return [
        {"dataset": "dev", "caso": f"D{i}", "ronda": 1, "exacto": i < aciertos} for i in range(n)
    ]


def test_el_bootstrap_es_reproducible_y_detecta_una_diferencia_real():
    a, base = llamadas(100, 95), llamadas(100, 80)
    d1, d2 = comparar.diferencia_bootstrap(a, base), comparar.diferencia_bootstrap(a, base)
    assert d1 == d2  # semilla fija
    assert d1["diferencia"] == pytest.approx(0.15) and d1["ic95"][0] > 0
    igual = comparar.diferencia_bootstrap(llamadas(100, 80), base)
    assert igual["ic95"][0] <= 0 <= igual["ic95"][1]


def test_las_configuraciones_cambian_un_solo_factor_respecto_a_la_base():
    base = {c[0]: c for c in comparar.CONFIGS}[BASE]
    for config_id, modelo, metodo in comparar.CONFIGS:
        if config_id == BASE:
            continue
        cambia_modelo, cambia_metodo = modelo != base[1], metodo != base[2]
        assert cambia_modelo != cambia_metodo, f"{config_id} cambia más de un factor (o ninguno)"
