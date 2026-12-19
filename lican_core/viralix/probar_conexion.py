"""Comprobación SOLO DE LECTURA del PC del propietario antes de arrancar el worker VIRALIX.

No reclama encargos, no escribe nada y nunca imprime la contraseña. Uso: python -m lican_core.viralix.probar_conexion
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path


def _ok(msg: str) -> None:
    print(f"  [OK]    {msg}")


def _mal(msg: str) -> None:
    print(f"  [FALTA] {msg}")


def main() -> int:
    fallos = 0
    print("VIRALIX · comprobación del equipo (no cambia nada)\n")
    v = sys.version_info
    (_ok if v >= (3, 11) else _mal)(f"Python {v.major}.{v.minor}.{v.micro} (hace falta 3.11 o más)")
    fallos += v < (3, 11)
    if shutil.which("ffmpeg"):
        _ok("FFmpeg encontrado")
    else:
        _mal("FFmpeg no encontrado (ver guía, paso 3)")
        fallos += 1
    modelo = os.environ.get("VIRALIX_PIPER_MODEL", "")
    if shutil.which("piper") and modelo and Path(modelo).is_file():
        _ok("Voz Piper lista (" + Path(modelo).name + ")")
    else:
        _mal("Voz Piper no lista (opcional: sin ella no hay locución)")
    url = os.environ.get("VIRALIX_DATABASE_URL", "")
    if not url:
        _mal("VIRALIX_DATABASE_URL vacío en viralix.env (ver guía, paso 5)")
        return 1
    seguro = re.sub(r"(://[^:/@]+:)[^@]*@", r"\1********@", url)
    print(f"  ·       Conexión: {seguro}")
    if "<" in url or "CONTRASE" in url.upper():
        _mal("La URL todavía tiene el texto de ejemplo; ponga su contraseña real")
        return 1
    try:
        import psycopg
    except ImportError:
        _mal("Falta psycopg: ejecute primero el paso «preparar»")
        return 1
    try:
        with psycopg.connect(url, autocommit=True, connect_timeout=15) as c:
            usuario = c.execute("select current_user").fetchone()[0]
            (_ok if usuario == "viralix_worker" else _mal)(f"Conectado como «{usuario}» (debe ser viralix_worker)")
            fallos += usuario != "viralix_worker"
            c.execute("select youtube_agente.viralix_listar_proyectos('prueba-conexion')")
            _ok("Puede usar el almacén de proyectos VIRALIX")
            try:
                c.execute("select 1 from ai.world_requests limit 1")
                _mal("¡El usuario puede leer tablas directamente! Avise antes de seguir")
                fallos += 1
            except psycopg.errors.InsufficientPrivilege:
                _ok("Sin acceso directo a tablas (correcto: mínimo privilegio)")
    except psycopg.OperationalError as e:
        texto = str(e).split("\n")[0]
        texto = texto.replace(url, seguro)
        _mal(f"No conecta: {texto}")
        print("          Revise: contraseña, que ejecutó el paso 1 (LOGIN), host del pooler y puerto 5432.")
        return 1
    print("\nTodo listo." if not fallos else f"\nHay {fallos} punto(s) por resolver.")
    return 1 if fallos else 0


if __name__ == "__main__":
    raise SystemExit(main())
