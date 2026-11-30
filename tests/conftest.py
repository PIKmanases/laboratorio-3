import pytest

from novapedidos.datos import cargar_datos


@pytest.fixture(scope="session")
def datos():
    return cargar_datos()
