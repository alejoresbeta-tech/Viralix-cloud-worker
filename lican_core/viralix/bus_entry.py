"""Entrada de VIRALIX en el bus LICAN (contrato v2.1, sin cambiar el contrato ni los permisos de Sentinel).

World envía `lican.creator.video` → ruta existente agente_youtube.render.
- Payload viralix-api: {"accion": "crear_y_montar", titulo, descripcion, formato, idioma, estilo, escenas, ...}
  se monta en un solo pase CPU (FFmpeg) dentro de /tmp, apto para un `--once` efímero.
- Si el input trae {"estudio": "viralix", "op": ...} se atiende con el estudio.
El tenant lo fija el worker de la cola (ai.world_requests.tenant) en input["_tenant"]; nunca el cliente.
"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Any

from lican_core.ecosystem import contract as C
from lican_core.viralix.cpu_render import RenderError, render_crear_y_montar

log = logging.getLogger("viralix.bus_entry")

OPS = ("crear", "referencia", "storyboard", "generar_plano", "regenerar_plano", "voz", "revisar_plano", "decision",
       "montar", "estado", "entregables", "publicar", "proveedores", "analitica", "crear_y_montar")
_studio = None
_TENANT = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")


def get_studio():
    global _studio
    if _studio is None:
        from lican_core.media.router import MediaPolicy
        from lican_core.viralix.store_pg import store_from_env
        from lican_core.viralix.studio import Studio
        _studio = Studio(store_from_env(), MediaPolicy())   # Postgres si VIRALIX_DATABASE_URL/VIRALIX_STORE; si no, JSON local. Sin pago (0 €)
    return _studio


def set_studio(s) -> None:
    global _studio
    _studio = s


def _work_dir(tenant: str, request_id: str | None) -> Path:
    root = Path(os.environ.get("VIRALIX_DATA_DIR", "/tmp/viralix-data"))
    safe_tenant = tenant if _TENANT.match(tenant or "") else "tenant"
    rid = re.sub(r"[^a-zA-Z0-9_-]", "", str(request_id or "local"))[:80] or "local"
    d = root / safe_tenant / rid
    d.mkdir(parents=True, exist_ok=True)
    return d


def handle_crear_y_montar(req: dict, inp: dict, prov: str, t0: float) -> dict:
    tenant = inp.get("_tenant")
    if not tenant:
        return C.fail(req, "unauthorized", "falta tenant (lo fija el worker de la cola, no el cliente)", proveedor=prov)
    titulo = str(inp.get("titulo") or "").strip()
    if not titulo and not inp.get("descripcion") and not inp.get("escenas"):
        return C.fail(req, "invalid_input", "crear_y_montar requiere titulo, descripcion o escenas", proveedor=prov)
    out_dir = _work_dir(str(tenant), inp.get("_world_request_id"))
    try:
        rendered = render_crear_y_montar(inp, out_dir)
    except RenderError as e:
        log.error("crear_y_montar falló: %s", e)
        return C.fail(req, "internal_error", str(e)[:900], proveedor=prov,
                      latency_ms=int((time.perf_counter() - t0) * 1000))
    except Exception as e:
        log.error("crear_y_montar error interno %s", type(e).__name__)
        return C.fail(req, "internal_error", f"crear_y_montar: {type(e).__name__}", proveedor=prov,
                      latency_ms=int((time.perf_counter() - t0) * 1000))
    output = {
        "estudio": "viralix",
        "op": "crear_y_montar",
        "accion": "crear_y_montar",
        "video_path": rendered["video_path"],
        "thumbnail_path": rendered["thumbnail_path"],
        "subtitulos_path": rendered.get("subtitulos_path"),
        "duracion_s": rendered["duracion_s"],
        "formato": rendered["formato"],
        "motor": rendered["motor"],
        "publicado": False,
        "titulo": titulo or None,
        "resultado": rendered,
    }
    return C.ok(req, output, proveedor=prov, latency_ms=int((time.perf_counter() - t0) * 1000))


def handle_viralix(req: dict, inp: dict, prov: str, t0: float, owner_authorization: Any = None) -> dict:
    if inp.get("accion") == "crear_y_montar" or inp.get("op") == "crear_y_montar":
        return handle_crear_y_montar(req, inp, prov, t0)
    # viralix-api a veces omite accion/op: si hay forma de encargo de vídeo, montar en un pase.
    if not inp.get("op") and (inp.get("titulo") or inp.get("escenas") or inp.get("descripcion")):
        return handle_crear_y_montar(req, inp, prov, t0)
    op = inp.get("op")
    tenant = inp.get("_tenant")
    if op not in OPS:
        return C.fail(req, "invalid_input", f"op debe ser una de {OPS}", proveedor=prov)
    if op == "proveedores":
        from lican_core.media.providers import connector_status
        return C.ok(req, {"estudio": "viralix", "op": op, "resultado": {"proveedores": connector_status()}}, proveedor=prov, latency_ms=int((time.perf_counter() - t0) * 1000))
    if not tenant:
        return C.fail(req, "unauthorized", "falta tenant (lo fija el worker de la cola, no el cliente)", proveedor=prov)
    try:
        from lican_core.viralix.store import TenantError
        from lican_core.viralix.studio import StudioError
        s = get_studio()
    except Exception as e:
        return C.fail(req, "not_integrated", f"estudio VIRALIX no disponible ({type(e).__name__})", proveedor=prov)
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
