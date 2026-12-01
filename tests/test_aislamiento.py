"""Las pruebas sin marca `llm` no pueden salir a la red (ver `sin_red` en conftest)."""

import socket

import pytest


def test_abrir_una_conexion_de_red_falla():
    with pytest.raises(AssertionError, match="conexión de red"):
        socket.create_connection(("openrouter.ai", 443), timeout=1)
