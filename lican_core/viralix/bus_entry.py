"""Entrada de VIRALIX en el bus LICAN (contrato v2.1, sin cambiar el contrato ni los permisos de Sentinel).

World envía `lican.creator.video` → ruta existente agente_youtube.render. Si el input trae
{"estudio": "viralix", "op": ...} se atiende con el estudio; si no, se mantiene el render histórico (creator.render).
El tenant lo fija el worker de la cola (ai.world_requests.tenant) en input["_tenant"]; nunca el cliente.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from lican_core.ecosystem import contract as C
from lican_core.media.providers import connector_status
from lican_core.media.router import MediaPolicy
from lican_core.viralix.store import StudioStore, TenantError
from lican_core.viralix.studio import Studio, StudioError

OPS = ("crear", "referencia", "storyboard", "generar_plano", "regenerar_plano", "voz", "revisar_plano", "decision",
       "montar", "estado", "entregables", "publicar", "proveedores", "analitica")
_studio: Studio | None = None


def get_studio() -> Studio:
    global _studio
    if _studio is None:
        from lican_core.viralix.store_pg import store_from_env
        _studio = Studio(store_from_env(), MediaPolicy())   # Postgres si VIRALIX_DATABASE_URL/VIRALIX_STORE; si no, JSON local. Sin pago (0 €)
    return _studio


def set_studio(s: Studio | None) -> None:
    global _studio
    _studio = s


def handle_viralix(req: dict, inp: dict, prov: str, t0: float, owner_authorization: Any = None) -> dict:
    op = inp.get("op")
    tenant = inp.get("_tenant")
    if op not in OPS:
        return C.fail(req, "invalid_input", f"op debe ser una de {OPS}", proveedor=prov)
    if op == "proveedores":
        return C.ok(req, {"estudio": "viralix", "op": op, "resultado": {"proveedores": connector_status()}}, proveedor=prov, latency_ms=int((time.perf_counter() - t0) * 1000))
    if not tenant:
        return C.fail(req, "unauthorized", "falta tenant (lo fija el worker de la cola, no el cliente)", proveedor=prov)
    s = get_studio()
    pid = inp.get("proyecto_id")
    try:
        if op == "crear":
            out = s.crear_proyecto(tenant, inp.get("encargo") or {}, world_request_id=inp.get("_world_request_id"))
            out = {"proyecto_id": out["id"], "estado": out["estado"]}
        elif op == "referencia":
            out = s.registrar_referencia(tenant, inp.get("referencia") or {})
        elif op == "storyboard":
            out = s.estado(tenant, s.cargar_storyboard(tenant, pid, inp.get("escenas") or [])["id"])
        elif op in ("generar_plano", "regenerar_plano"):
            fn = s.generar_plano if op == "generar_plano" else s.regenerar_plano
            args = (tenant, pid, inp.get("plano_id")) + ((inp.get("motivo") or "",) if op == "regenerar_plano" else ())
            out = fn(*args)
            if not out["ok"]:
                t = out["toma"]
                code = "not_integrated" if t.get("error") == "sin_proveedor_conectado" else "provider_down"
                return C.fail(req, code, f"{t.get('error')}: {t.get('detalle') or ''}"[:900], proveedor=prov,
                              latency_ms=int((time.perf_counter() - t0) * 1000))
        elif op == "voz":
            out = s.generar_voz(tenant, pid, inp.get("plano_id"))
            if not out["ok"]:
                return C.fail(req, "not_integrated", f"{out['error']}: {out.get('detalle') or ''}"[:900], proveedor=prov)
        elif op == "revisar_plano":
            out = s.revisar_plano(tenant, pid, inp.get("plano_id"))
        elif op == "decision":
            out = s.decision_humana(tenant, pid, inp.get("plano_id"), decision=inp.get("decision", ""),
                                    revisor=str(inp.get("revisor") or ""), checks=inp.get("checks"), nota=str(inp.get("nota") or ""))
        elif op == "montar":
            out = s.montar(tenant, pid, burn_subtitles=bool(inp.get("subtitulos_quemados")))
        elif op == "estado":
            out = s.estado(tenant, pid)
        elif op == "entregables":
            out = s.entregables(tenant, pid)
        elif op == "publicar":
            r = s.preparar_publicacion(tenant, pid, inp.get("plataforma", "youtube"), owner_authorization=owner_authorization)
            if r.get("error") == "skill_blocked":
                return C.fail(req, "needs_approval", "publicación bloqueada: requiere autorización explícita del propietario (yt.77)",
                              proveedor=prov, aprobacion={"accion": "publicar vídeo VIRALIX", "motivo": "nada se publica sin aprobación"})
            out = r
        else:
            out = s.analitica(tenant, pid)
    except TenantError as e:
        return C.fail(req, "unauthorized", str(e), proveedor=prov)
    except StudioError as e:
        code = e.code if e.code in C.ERROR_CODES else "invalid_input"
        return C.fail(req, code, str(e), proveedor=prov)
    return C.ok(req, {"estudio": "viralix", "op": op, "resultado": out}, proveedor=prov,
                latency_ms=int((time.perf_counter() - t0) * 1000))
