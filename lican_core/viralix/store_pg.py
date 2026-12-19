"""Almacén de proyectos VIRALIX en Postgres/Supabase (migración 035).

Misma interfaz que StudioStore (JSON). Cada guardado llama a youtube_agente.viralix_guardar_proyecto, que escribe en UNA
transacción el documento completo (producciones.viralix_doc) y su proyección normalizada (escenas, planos, tomas, QA, montajes).
La puerta SQL impide guardar 'terminado' si hay bloqueantes o planos sin aprobar. Los archivos de medios siguen en disco
local (`root`), solo se guardan rutas. Conexión: VIRALIX_DATABASE_URL (rol viralix_worker por el pooler en modo sesión).
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from lican_core.viralix.store import TenantError, now

_TENANT = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_PID = re.compile(r"^prj_[0-9a-f]{12}$")


class StoreError(RuntimeError):
    pass


class PgStudioStore:
    backend = "postgres"

    def __init__(self, dsn: str | None = None, conn: Any = None, root: str | Path | None = None) -> None:
        if conn is None:
            import psycopg
            conn = psycopg.connect(dsn or os.environ["VIRALIX_DATABASE_URL"], autocommit=True)
        self.conn = conn
        self.root = Path(root or os.environ.get("VIRALIX_DATA_DIR", "/tmp/viralix-dev-data"))

    @staticmethod
    def _tenant(t: str) -> str:
        if not isinstance(t, str) or not _TENANT.match(t):
            raise TenantError("tenant inválido")
        return t

    def _call(self, sql: str, args: tuple) -> Any:
        import psycopg
        from psycopg.rows import tuple_row
        try:
            with self.conn.cursor(row_factory=tuple_row) as cur:
                cur.execute(sql, args)
                return cur.fetchone()[0]
        except psycopg.errors.RaiseException as e:
            msg = str(e).split("\n")[0]
            if msg.startswith("unauthorized"):
                raise TenantError(msg) from e
            raise StoreError(msg) from e

    # ---------------- proyectos
    def save_project(self, p: dict) -> dict:
        from psycopg.types.json import Jsonb
        self._tenant(p.get("tenant"))
        p["actualizado_en"] = now()
        self._call("select youtube_agente.viralix_guardar_proyecto(%s, %s)", (p["tenant"], Jsonb(p)))
        return p

    def get_project(self, tenant: str, pid: str) -> dict | None:
        self._tenant(tenant)
        if not _PID.match(str(pid)):
            return None
        p = self._call("select youtube_agente.viralix_obtener_proyecto(%s, %s)", (tenant, pid))
        if p is not None and p.get("tenant") != tenant:      # defensa en profundidad
            raise TenantError("tenant_mismatch")
        return p

    def list_projects(self, tenant: str) -> list[dict]:
        return self._call("select youtube_agente.viralix_listar_proyectos(%s)", (self._tenant(tenant),))

    # ---------------- biblioteca
    def library(self, tenant: str) -> dict[str, dict]:
        return self._call("select youtube_agente.viralix_biblioteca(%s)", (self._tenant(tenant),))

    def put_reference(self, tenant: str, ref: dict) -> dict:
        from psycopg.types.json import Jsonb
        self._call("select youtube_agente.viralix_guardar_referencia(%s, %s)", (self._tenant(tenant), Jsonb(ref)))
        return ref

    def get_reference(self, tenant: str, rid: str) -> dict | None:
        return self.library(tenant).get(rid)


def store_from_env(conn: Any = None):
    """VIRALIX_STORE=postgres (o VIRALIX_DATABASE_URL definido y VIRALIX_STORE distinto de 'json') → Postgres; si no, JSON local (dev/pruebas)."""
    from lican_core.viralix.store import StudioStore
    root = Path(os.environ.get("VIRALIX_DATA_DIR", "/tmp/viralix-dev-data"))
    mode = os.environ.get("VIRALIX_STORE", "").lower()
    if mode == "json" or (mode != "postgres" and not os.environ.get("VIRALIX_DATABASE_URL") and conn is None):
        return StudioStore(root)
    return PgStudioStore(conn=conn, root=root)
