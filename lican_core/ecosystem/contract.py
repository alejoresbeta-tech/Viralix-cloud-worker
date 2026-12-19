"""Contrato común de mensajes del ecosistema = sobres del contrato LICAN v2.1 + extensión «eco».

- Response: idéntico a $defs/Response del contrato v2.1 (se valida con el JSON Schema original).
- Request: mismos campos que v2.1; `capability` admite las 23 capacidades lican.* de v2.1
  o `eco.<proyecto>.<accion>`. Extensión opcional `routing` {origen, destino?, modo}.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SCHEMA = json.loads((Path(__file__).with_name("contrato_v21.schema.json")).read_text(encoding="utf-8"))
ERROR_CODES = tuple(_SCHEMA["$defs"]["ErrorCode"]["enum"])
V21_CAPABILITIES = tuple(_SCHEMA["$defs"]["Request"]["properties"]["capability"]["enum"])
ECO_CAP = re.compile(r"^eco\.[a-z_]+\.[a-z_]+$")
VERSION = "2.1"


def response_schema() -> dict:
    return {"$schema": _SCHEMA["$schema"], "$defs": _SCHEMA["$defs"], "$ref": "#/$defs/Response"}


def new_request(capability: str, input: dict | list, *, origen: str, destino: str | None = None,
                client_ref: str | None = None) -> dict:
    return {"request_id": str(uuid.uuid4()), "version": VERSION, "capability": capability, "input": input,
            "client_ref": client_ref, "created_at": datetime.now(timezone.utc).isoformat(),
            "routing": {"origen": origen, "destino": destino}}


def validate_request(req: Any) -> str | None:
    if not isinstance(req, dict):
        return "request no es objeto"
    for k in ("request_id", "version", "capability", "input", "client_ref", "created_at"):
        if k not in req:
            return f"falta {k}"
    try:
        uuid.UUID(str(req["request_id"]))
    except ValueError:
        return "request_id no es uuid"
    if req["version"] != VERSION:
        return "version != 2.1"
    cap = req["capability"]
    if cap not in V21_CAPABILITIES and not ECO_CAP.match(str(cap)):
        return f"capability no admitida: {cap}"
    if not isinstance(req["input"], (dict, list)):
        return "input debe ser objeto o lista"
    if req["client_ref"] is not None and (not isinstance(req["client_ref"], str) or len(req["client_ref"]) > 120):
        return "client_ref inválido"
    extra = set(req) - {"request_id", "version", "capability", "input", "client_ref", "created_at", "routing"}
    if extra:
        return f"campos no admitidos: {sorted(extra)}"
    return None


def ok(req: dict, output: Any, *, proveedor: str, latency_ms: int = 0) -> dict:
    return {"request_id": req["request_id"], "ok": True, "output": output, "error_code": None, "error_msg": None,
            "uso_creditos": 0, "coste_eur": 0, "latency_ms": max(0, int(latency_ms)), "proveedor": proveedor[:120],
            "aprobacion": None}


def fail(req: dict | None, code: str, msg: str, *, proveedor: str, latency_ms: int = 0,
         aprobacion: dict | None = None) -> dict:
    assert code in ERROR_CODES, code
    rid = (req or {}).get("request_id")
    try:
        uuid.UUID(str(rid))
    except ValueError:
        rid = str(uuid.uuid4())
    return {"request_id": rid, "ok": False, "output": None, "error_code": code, "error_msg": str(msg)[:1000],
            "uso_creditos": 0, "coste_eur": 0, "latency_ms": max(0, int(latency_ms)), "proveedor": proveedor[:120],
            "aprobacion": aprobacion}
