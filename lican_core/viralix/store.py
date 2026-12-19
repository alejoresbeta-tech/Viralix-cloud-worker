"""Persistencia de desarrollo (JSON por tenant) con el mismo modelo que la migración SQL 030 (no aplicada).

proyecto → escenas → planos → tomas (versiones) + referencias maestras (personajes/escenarios/universos),
QA por toma y QA final, montajes, entregables, costes, créditos y eventos. Aislamiento estricto por tenant.
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_TENANT = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_LOCK = threading.Lock()


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class TenantError(PermissionError):
    pass


class StudioStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def _dir(self, tenant: str) -> Path:
        if not isinstance(tenant, str) or not _TENANT.match(tenant):
            raise TenantError("tenant inválido")
        d = self.root / tenant
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ---------------- proyectos
    def save_project(self, p: dict) -> dict:
        d = self._dir(p["tenant"])
        p["actualizado_en"] = now()
        with _LOCK:
            tmp = d / f".{p['id']}.tmp"
            tmp.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(d / f"{p['id']}.json")
        return p

    def get_project(self, tenant: str, pid: str) -> dict | None:
        if not re.match(r"^prj_[0-9a-f]{12}$", str(pid)):
            return None
        f = self._dir(tenant) / f"{pid}.json"
        if not f.is_file():
            return None
        p = json.loads(f.read_text(encoding="utf-8"))
        if p.get("tenant") != tenant:          # defensa en profundidad
            raise TenantError("tenant_mismatch")
        return p

    def list_projects(self, tenant: str) -> list[dict]:
        out = []
        for f in sorted(self._dir(tenant).glob("prj_*.json")):
            p = json.loads(f.read_text(encoding="utf-8"))
            out.append({"id": p["id"], "titulo": p["titulo"], "estado": p["estado"], "actualizado_en": p.get("actualizado_en")})
        return out

    # ---------------- biblioteca persistente (personajes / escenarios / universos) por tenant
    def _lib(self, tenant: str) -> Path:
        return self._dir(tenant) / "biblioteca.json"

    def library(self, tenant: str) -> dict[str, dict]:
        f = self._lib(tenant)
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}

    def put_reference(self, tenant: str, ref: dict) -> dict:
        lib = self.library(tenant)
        lib[ref["id"]] = ref
        with _LOCK:
            self._lib(tenant).write_text(json.dumps(lib, ensure_ascii=False, indent=1), encoding="utf-8")
        return ref

    def get_reference(self, tenant: str, rid: str) -> dict | None:
        return self.library(tenant).get(rid)


def event(p: dict, tipo: str, **detalle: Any) -> None:
    p.setdefault("eventos", []).append({"ts": now(), "tipo": tipo, **detalle})
