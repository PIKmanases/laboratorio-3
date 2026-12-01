"""Evaluación con MLflow: conversión de datos, predict_fn, scorers y juez. Sin LLM ni red."""

import json

import mlflow
import pytest

from conftest import KOLA600, extraccion, pide
from novapedidos import evaluacion_mlflow as ev
from novapedidos.pipeline import Dependencias

CASO = {
    "id": "X001",
    "tipo": "simple",
    "entrada": {
        "cliente_id": "C001",
        "fecha_hora": "2026-12-01T09:00",
        "mensajes": ["mándeme 2 kola 600", "gracias"],
    },
    "esperado": {
        "estado": "confirmado",
        "lineas": [
            {
                "sku": "B01",
                "cantidad": 2,
                "precio_unitario": 120.0,
                "descuento_pct": 0,
                "subtotal": 240.0,
            }
        ],
        "total": 240.0,
        "fecha_entrega": "2026-12-04",
        "sustituciones": [],
        "pendientes": [],
        "motivos_revision": [],
    },
}


# --------------------------------------------------------------------------- 1. datos


def test_un_caso_se_convierte_a_inputs_y_expectations():
    r = ev.a_formato_mlflow(CASO)
    assert set(r) == {"inputs", "expectations"}
    assert r["inputs"] == {
        "caso_id": "X001",
        "tipo": "simple",
        "cliente_id": "C001",
        "fecha_hora": "2026-12-01T09:00",
        "mensaje": "mándeme 2 kola 600\ngracias",
        "mensajes": ["mándeme 2 kola 600", "gracias"],
    }
    assert r["expectations"] == CASO["esperado"]  # el esperado completo, sin tocar


@pytest.mark.parametrize("nombre", ["dev", "propios"])
def test_los_conjuntos_existentes_se_convierten_enteros(nombre):
    registros = ev.cargar_dataset(nombre)
    assert len(registros) == len(ev.cargar_casos(nombre)) > 50
    json.dumps(registros)  # serializable, como exige MLflow
    assert {r["inputs"]["caso_id"] for r in registros} == {c["id"] for c in ev.cargar_casos(nombre)}


def test_el_valor_null_se_omite_porque_mlflow_no_lo_admite():
    fuera = {
        **CASO,
        "esperado": {**CASO["esperado"], "estado": "fuera_de_alcance", "lineas": [], "total": 0.0},
    }
    fuera["esperado"]["fecha_entrega"] = None
    esperado = ev.a_formato_mlflow(fuera)["expectations"]
    assert "fecha_entrega" not in esperado and esperado["estado"] == "fuera_de_alcance"
    # y los scorers entienden "ausente" como null
    salida = {**fuera["esperado"], "mensaje_cliente": "hola"}
    assert ev.comparar(salida, esperado)["fecha"][0] is True
    assert ev.comparar({**salida, "fecha_entrega": "2026-12-05"}, esperado)["fecha"][0] is False


def test_se_puede_evaluar_un_subconjunto_por_id():
    assert [r["inputs"]["caso_id"] for r in ev.cargar_dataset("propios", ["E003", "E001"])] == [
        "E001",
        "E003",
    ]


def test_el_conjunto_reserva_existe_y_un_archivo_inexistente_da_un_error_claro(tmp_path):
    assert len(ev.cargar_dataset("reserva")) >= 40
    with pytest.raises(FileNotFoundError, match="No existe"):
        ev.cargar_casos(tmp_path / "no_existe.jsonl")


def test_el_hash_del_conjunto_cambia_si_el_archivo_cambia(tmp_path):
    a = tmp_path / "a.jsonl"
    a.write_text("uno\n")
    h1 = ev.hash_archivo(a)
    a.write_text("dos\n")
    assert h1 != ev.hash_archivo(a) and len(h1) == 12


# --------------------------------------------------------------------------- 2. predict_fn


def entradas(caso=CASO):
    return ev.a_formato_mlflow(caso)["inputs"]


def test_predict_fn_llama_al_pipeline_y_devuelve_un_diccionario(estado, llm):
    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    predict = ev.construir_predict_fn(ev.ConfigEval(modelo="falso/m"), deps=estado.deps)
    salida = predict(**entradas())
    assert isinstance(salida, dict)
    assert salida["estado"] == "confirmado" and salida["total"] == 240.0
    assert salida["fecha_entrega"] == "2026-12-04"  # fechas como texto, JSON-serializable
    json.dumps(salida)
    assert "Mensaje 2: gracias" in llm.llamadas[0]["mensajes"]  # recibió la lista original


def test_predict_fn_captura_las_excepciones_del_pipeline(estado, llm):
    class RedactorRoto:
        def redactar(self, pedido, fecha_hora):
            raise RuntimeError("boom")

    llm.responde(extraccion(pide("2 kola 600", cantidad=2, **KOLA600)))
    deps = Dependencias(estado.datos, estado.deps.extractor, RedactorRoto())
    salida = ev.construir_predict_fn(ev.ConfigEval(modelo="falso/m"), deps=deps)(**entradas())
    assert salida["estado"] == "error" and "RuntimeError: boom" in salida["error"]
    assert salida["lineas"] == [] and salida["total"] == 0.0


def test_predict_fn_captura_un_cliente_inexistente(estado, llm):
    otro = {**CASO, "entrada": {**CASO["entrada"], "cliente_id": "C999"}}
    salida = ev.construir_predict_fn(ev.ConfigEval(modelo="falso/m"), deps=estado.deps)(
        **entradas(otro)
    )
    assert salida["estado"] == "error" and "C999" in salida["error"]
    assert llm.llamadas == []


def test_la_configuracion_se_valida_y_se_puede_registrar():
    config = ev.ConfigEval(modelo="a/b", prompt="v2")
    assert config.a_dict() == {
        "modelo": "a/b",
        "prompt": "v2",
        "arquitectura": "extraccion_reglas",
        "max_intentos": 3,
        "metodo": "function_calling",
    }
    with pytest.raises(ValueError, match="arquitectura"):
        ev.ConfigEval(modelo="a/b", arquitectura="otra")
    with pytest.raises(ValueError, match="método"):
        ev.ConfigEval(modelo="a/b", metodo="telepatia")


# --------------------------------------------------------------------------- 3. scorers


ESPERADO = CASO["esperado"]


def obtenido(**cambios):
    return {**ESPERADO, "mensaje_cliente": "hola", **cambios}


def test_comparar_detecta_cada_campo():
    assert all(ok for ok, _ in ev.comparar(obtenido(), ESPERADO).values())
    cambios = {
        "estado": {"estado": "requiere_revision"},
        "lineas": {"lineas": [{**ESPERADO["lineas"][0], "cantidad": 3}]},
        "total": {"total": 241.0},
        "fecha": {"fecha_entrega": "2026-12-05"},
        "sustituciones": {
            "sustituciones": [{"sku_solicitado": "B03", "sku_entregado": "B02", "cantidad": 1}]
        },
        "pendientes": {
            "pendientes": [{"motivo": "producto_no_existe", "texto": "x", "opciones": []}]
        },
        "motivos": {"motivos_revision": ["credito_excedido"]},
    }
    for campo, cambio in cambios.items():
        resultado = ev.comparar(obtenido(**cambio), ESPERADO)
        assert resultado[campo][0] is False, campo
        assert "esperaba" in resultado[campo][1]


def test_el_orden_de_lineas_y_pendientes_no_importa():
    esperado = {
        **ESPERADO,
        "lineas": [{"sku": "B01", "cantidad": 1}, {"sku": "A01", "cantidad": 2}],
        "pendientes": [
            {"motivo": "producto_ambiguo", "texto": "a", "opciones": ["A06", "A07"]},
            {"motivo": "producto_no_existe", "texto": "b", "opciones": []},
        ],
    }
    invertido = {
        **esperado,
        "lineas": esperado["lineas"][::-1],
        "pendientes": esperado["pendientes"][::-1],
    }
    comparado = ev.comparar(invertido, esperado)
    assert comparado["lineas"][0] and comparado["pendientes"][0]


def test_exactitud_de_producto_y_de_cantidad():
    dos = {**ESPERADO, "lineas": [{"sku": "B01", "cantidad": 2}, {"sku": "A01", "cantidad": 1}]}
    solo_uno = {"lineas": [{"sku": "B01", "cantidad": 3}]}
    assert ev.exactitud_producto(solo_uno, dos) == 0.5  # 1 de 2 skus
    assert ev.exactitud_cantidad(solo_uno, dos) == 0.0  # B01 con otra cantidad; A01 no llegó
    assert ev.exactitud_producto({"lineas": []}, {"lineas": []}) == 1.0
    assert ev.exactitud_cantidad({"lineas": []}, {"lineas": []}) == 1.0


def test_datos_inventados():
    assert ev.datos_inventados(obtenido(), ESPERADO) == []
    inventa = obtenido(lineas=[*ESPERADO["lineas"], {"sku": "Z99", "cantidad": 1}])
    assert "Z99" in ev.datos_inventados(inventa, ESPERADO)[0]
    nada = {**ESPERADO, "estado": "fuera_de_alcance", "lineas": []}
    assert ev.datos_inventados(obtenido(), nada)  # armó un pedido donde no había
    assert ev.datos_inventados({"estado": "error", "lineas": []}, nada) == []  # un error no inventa
    # el sku entregado por una sustitución esperada no es inventado
    sust = {**ESPERADO, "lineas": [{"sku": "B02", "cantidad": 2}]}
    assert ev.datos_inventados(sust, ESPERADO) != []
    con_sust = {
        **ESPERADO,
        "sustituciones": [{"sku_solicitado": "B03", "sku_entregado": "B02", "cantidad": 2}],
    }
    assert ev.datos_inventados(sust, con_sust) == []


def test_los_scorers_de_codigo_devuelven_feedback_y_numeros():
    bien, mal = obtenido(), obtenido(total=1.0, estado="requiere_revision")
    assert ev.pedido_exacto(outputs=bien, expectations=ESPERADO).value is True
    fallo = ev.pedido_exacto(outputs=mal, expectations=ESPERADO)
    assert fallo.value is False and "estado" in fallo.rationale and "total" in fallo.rationale
    assert ev.escalamiento_correcto(outputs=mal, expectations=ESPERADO).value is False
    assert ev.sin_error(outputs=bien).value is True
    assert ev.sin_error(outputs={"estado": "error", "error": "X: y"}).value is False
    assert ev.exactitud_de_producto(outputs=bien, expectations=ESPERADO) == 1.0


def test_los_scorers_de_observabilidad_leen_la_traza():
    class Info:
        trace_metadata = {
            "tokens_total": "6260",
            "costo_usd": "0.00015229",
            "latencia_total_s": "5.2",
        }
        tags = {"extraccion_fallida": "true"}

    class Traza:
        info = Info()

    assert ev.tokens_total(trace=Traza()) == 6260
    assert ev.costo_usd(trace=Traza()) == pytest.approx(0.00015229)
    assert ev.latencia_s(trace=Traza()) == pytest.approx(5.2)
    assert ev.extraccion_valida(trace=Traza()).value is False
    assert ev.tokens_total(trace=None) == 0


# --------------------------------------------------------------------------- 4. juez


def test_el_juez_apunta_a_openrouter_y_solo_califica_el_mensaje():
    assert ev.modelo_del_juez("deepseek/x") == "openrouter:/deepseek/x"
    assert ev.modelo_del_juez("openai:/gpt-4.1-mini") == "openai:/gpt-4.1-mini"
    nombres = [s.name for s in ev.scorers_juez("deepseek/x")]
    assert nombres == list(ev.GUIDELINES_MENSAJE) and len(nombres) == 4
    assert all(n.startswith("juez_") for n in nombres)
    assert ev.CONTEXTO_JUEZ.startswith("Evalúa SOLO el campo `mensaje_cliente`")
    sin_juez = [s.name for s in ev.crear_scorers(con_juez=False)]
    assert not any(n.startswith("juez_") for n in sin_juez)


def test_el_juez_ve_los_nombres_de_producto_y_no_se_modifica_la_respuesta():
    salida = {
        "lineas": [{"sku": "B01"}],
        "sustituciones": [],
        "pendientes": [{"opciones": ["A06"]}],
    }
    rico = ev.enriquecer_para_juez(salida)
    assert rico["nombres_de_producto"] == {
        "A06": "Aceite Girasol Dorado 750 ml",
        "B01": "Kola Norte 600 ml",
    }
    assert "nombres_de_producto" not in salida


def test_hay_casos_etiquetados_para_validar_al_juez():
    casos = [
        json.loads(x) for x in (ev.RAIZ / "eval" / "casos_juez.jsonl").read_text().splitlines()
    ]
    assert len(casos) >= 20
    for c in casos:
        assert set(c["etiquetas"]) <= set(ev.GUIDELINES_MENSAJE)
        assert c["outputs"]["mensaje_cliente"]
    assert any(False in c["etiquetas"].values() for c in casos)  # hay malos...
    assert any(set(c["etiquetas"].values()) == {True} for c in casos)  # ...y buenos


# --------------------------------------------------------------------------- integración MLflow


@pytest.mark.trazas
def test_mlflow_evaluate_corre_de_punta_a_punta_con_scorers_de_codigo(tmp_path):
    previo = mlflow.get_tracking_uri()
    mlflow.set_tracking_uri(f"sqlite:///{tmp_path / 'm.db'}")
    mlflow.create_experiment("t", artifact_location=str(tmp_path / "art"))
    mlflow.set_experiment("t")
    try:
        datos = [ev.a_formato_mlflow(CASO)]
        perfecto = lambda **inputs: {**CASO["esperado"], "mensaje_cliente": "hola"}  # noqa: E731
        torcido = lambda **inputs: {**CASO["esperado"], "total": 1.0, "mensaje_cliente": "hola"}  # noqa: E731
        ok = mlflow.genai.evaluate(data=datos, scorers=ev.crear_scorers(False), predict_fn=perfecto)
        mal = mlflow.genai.evaluate(data=datos, scorers=ev.crear_scorers(False), predict_fn=torcido)
    finally:
        mlflow.set_tracking_uri(previo)
    assert ok.metrics["pedido_exacto/mean"] == 1.0 and ok.metrics["estado_correcto/mean"] == 1.0
    assert mal.metrics["pedido_exacto/mean"] == 0.0 and mal.metrics["total_correcto/mean"] == 0.0
    assert mal.metrics["estado_correcto/mean"] == 1.0  # un fallo no contamina los demás


# --------------------------------------------------------------------------- análisis de errores


def pedido(lineas=(), pendientes=(), estado="confirmado", **resto):
    return {
        "estado": estado,
        "lineas": [{"sku": s, "cantidad": n} for s, n in lineas],
        "pendientes": [{"motivo": m, "texto": "x", "opciones": list(o)} for m, o in pendientes],
        "sustituciones": [],
        "motivos_revision": [],
        "total": 0.0,
        "fecha_entrega": None,
        **resto,
    }


def op(*candidatos, cantidad=1):
    return {
        "accion": "agregar",
        "producto": "x",
        "candidatos": list(candidatos),
        "cantidad": cantidad,
    }


@pytest.mark.parametrize(
    ("esperado", "obtenido", "operaciones", "fallida", "categoria", "origen"),
    [
        # el LLM propuso UN candidato correcto y el resolutor lo marcó ambiguo -> resolución
        (
            pedido([("A02", 1)]),
            pedido(pendientes=[("producto_ambiguo", ["A01", "A02"])], estado="requiere_revision"),
            [op("A02")],
            False,
            "falso_ambiguo",
            "resolucion",
        ),
        # el LLM mismo no se decidió -> LLM
        (
            pedido([("A02", 1)]),
            pedido(pendientes=[("producto_ambiguo", ["A01", "A02"])], estado="requiere_revision"),
            [op("A01", "A02")],
            False,
            "falso_ambiguo",
            "LLM",
        ),
        (
            pedido(pendientes=[("producto_ambiguo", ["B04", "B05"])], estado="requiere_revision"),
            pedido([("B04", 1)]),
            [op("B04")],
            False,
            "ambiguo_omitido",
            "LLM",
        ),
        (  # E059: todo quitado (fuera de alcance) y la resolución preguntó por "kola"
            pedido(estado="fuera_de_alcance"),
            pedido(
                pendientes=[("producto_ambiguo", ["B01", "B02", "B03"])], estado="requiere_revision"
            ),
            [op("B01")],
            False,
            "falso_ambiguo",
            "resolucion",
        ),
        (
            pedido(
                pendientes=[("producto_ambiguo", ["B01", "B02", "B03"])], estado="requiere_revision"
            ),
            pedido(pendientes=[("producto_no_existe", [])], estado="requiere_revision"),
            [op()],
            False,
            "llm_sin_candidatos",
            "LLM",
        ),
        (
            pedido(
                [("B04", 3)], pendientes=[("producto_no_existe", [])], estado="requiere_revision"
            ),
            pedido([("B04", 3)]),
            [op("B04", cantidad=3)],
            False,
            "operacion_omitida",
            "LLM",
        ),
        (
            pedido([("S06", 1)]),
            pedido([("S04", 1)]),
            [op("S04")],
            False,
            "producto_equivocado",
            "LLM",
        ),
        (
            pedido([("S06", 1)]),
            pedido([("S04", 1)]),
            [op("S06")],
            False,
            "producto_equivocado",
            "resolucion",
        ),
        (
            pedido([("B01", 3)]),
            pedido([("B01", 30)]),
            [op("B01", cantidad=30)],
            False,
            "cantidad_o_unidad",
            "LLM",
        ),
        (pedido([("B01", 3)]), pedido(), [], True, "llm_sin_extraccion", "LLM"),
        (
            pedido(estado="fuera_de_alcance"),
            pedido([("B01", 1)]),
            [op("B01")],
            False,
            "alcance",
            "LLM",
        ),
        (
            pedido([("B01", 3)], total=1.0),
            pedido([("B01", 3)], total=2.0),
            [op("B01")],
            False,
            "reglas_o_esperado",
            "desconocido",
        ),
    ],
    ids=[
        "falso-ambiguo-resolutor",
        "falso-ambiguo-llm",
        "ambiguo-omitido",
        "falso-ambiguo-fuera-de-alcance",
        "sin-candidatos",
        "operacion-omitida",
        "producto-llm",
        "producto-resolutor",
        "cantidad",
        "sin-extraccion",
        "alcance",
        "reglas",
    ],
)
def test_clasificar_fallo(esperado, obtenido, operaciones, fallida, categoria, origen):
    c, o, _ = ev.clasificar_fallo(esperado, obtenido, operaciones, fallida)
    assert (c, o) == (categoria, origen)


def test_las_operaciones_se_leen_del_span_extraer():
    class Span:
        def __init__(self, name, outputs):
            self.name, self.outputs = name, outputs

    class Datos:
        spans = [
            Span("interpretar", {}),
            Span("extraer", [{"operaciones": [op("B01")]}, {"tokens_entrada": 10}]),
        ]

    class Traza:
        data = Datos()

    ops, uso = ev.operaciones_de_traza(Traza())
    assert ops[0]["candidatos"] == ["B01"] and uso == {"tokens_entrada": 10}
    Datos.spans = []
    assert ev.operaciones_de_traza(Traza()) == ([], {})
