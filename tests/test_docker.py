"""Archivos de empaquetado: imágenes con versión fija y sin secretos ni peso extra."""

import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]


def _lineas(nombre: str) -> list[str]:
    return (RAIZ / nombre).read_text(encoding="utf-8").splitlines()


def test_dockerfile_usa_imagen_base_fija():
    bases = [m for linea in _lineas("Dockerfile") if (m := re.match(r"FROM\s+(\S+)", linea))]
    assert bases
    for m in bases:
        # versión exacta (X.Y.Z), no `latest` ni solo `3.12`
        assert re.search(r":\d+\.\d+\.\d+-slim", m.group(1)), m.group(1)


def test_dockerfile_no_corre_como_root():
    assert any(linea.startswith("USER ") and "root" not in linea for linea in _lineas("Dockerfile"))


def test_compose_mlflow_con_version_fija_y_misma_serie_que_el_cliente():
    texto = (RAIZ / "docker-compose.yml").read_text(encoding="utf-8")
    imagen = re.search(r"image:\s*(ghcr\.io/mlflow/mlflow:v(\d+\.\d+\.\d+))", texto)
    assert imagen, "la imagen de MLflow debe tener versión exacta"
    serie = ".".join(imagen.group(2).split(".")[:2])
    requisito = next(x for x in _lineas("requirements-api.txt") if x.startswith("mlflow"))
    assert f"<{serie.split('.')[0]}.{int(serie.split('.')[1]) + 1}" in requisito


def test_compose_apunta_la_api_al_servicio_mlflow():
    texto = (RAIZ / "docker-compose.yml").read_text(encoding="utf-8")
    assert "MLFLOW_TRACKING_URI: http://mlflow:5000" in texto
    assert "mlflow:5000" in texto.split("--allowed-hosts")[1].splitlines()[0]


def test_dockerignore_excluye_secretos_y_peso():
    reglas = {x.strip() for x in _lineas(".dockerignore")}
    for esperado in (".env", ".git", "eval/", "tests/"):
        assert esperado in reglas, esperado


def test_la_api_no_depende_de_pytest_ni_ruff():
    assert not any(x.startswith(("pytest", "ruff")) for x in _lineas("requirements-api.txt"))
