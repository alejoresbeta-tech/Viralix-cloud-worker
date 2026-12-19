"""Puente cola WORLD (ai.world_requests) → bus LICAN para encargos VIRALIX.

Recibe una fila ya reclamada con ai.world_claim (id, tenant, capability, input) y devuelve el «patch»
que el worker escribe en la fila. El tenant SIEMPRE sale de la fila (fijado por world_encolar con
lican_world.tenant_actual()); cualquier _tenant enviado por el cliente se descarta.
No toca créditos: la cuota mensual ya la valida world_encolar y el consumo lo registra este patch.
"""
from __future__ import annotations

import uuid
from typing import Any

from lican_core.ecosystem.bus import LicanBus

CAPABILITY = "lican.creator.video"
# Agente único VIRALIX (antes Agente YouTube): operaciones gratuitas del mismo agente por la misma cola.
# op del cliente -> acción del agente_youtube (IDs históricos yt.73-yt.76). «publicar» (yt.77) NO está aquí:
# la atiende el estudio y devuelve needs_approval sin autorización explícita del propietario.
AGENT_OPS: dict[str, tuple[str, str]] = {"radar": ("radar", "yt.73"), "temas": ("tema", "yt.74"),
                                         "guion": ("guion", "yt.75"), "metricas": ("metricas", "yt.76")}


def sanitize_input(raw: Any) -> dict:
    inp = dict(raw) if isinstance(raw, dict) else {}
    for k in list(inp):
        if k.startswith("_"):
            inp.pop(k)          # el cliente no puede fijar tenant ni ids internos
    return inp


def process_world_row(bus: LicanBus, row: dict, *, owner_authorization: Any = None) -> dict:
    rid = str(uuid.UUID(str(row["id"])))
    tenant = row.get("tenant")
    if not tenant:
        return {"estado": "error", "error_code": "unauthorized", "error_msg": "fila sin tenant", "output": None,
                "uso_creditos": 0, "coste_eur": 0, "latency_ms": 0, "proveedor": "lican:world_bridge"}
    if row.get("capability") != CAPABILITY:
        return {"estado": "error", "error_code": "not_integrated", "error_msg": "el puente VIRALIX solo atiende lican.creator.video",
                "output": None, "uso_creditos": 0, "coste_eur": 0, "latency_ms": 0, "proveedor": "lican:world_bridge"}
    inp = sanitize_input(row.get("input"))
    inp.update({"_tenant": tenant, "_world_request_id": rid})
    op = inp.get("op")
    if inp.get("estudio") == "viralix" and op in AGENT_OPS:
        return _agent_op(bus, inp, op, owner_authorization)
    res = bus.send("eco.lican_world.encargo", {"capability": CAPABILITY, "input": inp}, origen="lican_world",
                   owner_authorization=owner_authorization)
    out = res.get("output")
    creditos = 0
    coste = 0.0
    try:
        r = out["resultado"]["resultado"]          # world → agente_youtube → viralix
        t = r.get("toma") if isinstance(r, dict) else None
        if t:
            creditos, coste = int(t.get("creditos", 0)), float(t.get("coste_usd", 0))
    except (TypeError, KeyError):
        pass
    flat = _flatten_crear_y_montar(out)
    if flat is not None:
        out = flat
    estado = "ok" if res["ok"] else ("needs_approval" if res["error_code"] == "needs_approval" else "error")
    return {"estado": estado, "output": out, "error_code": res["error_code"], "error_msg": res["error_msg"],
            "aprobacion": res.get("aprobacion"), "uso_creditos": creditos, "coste_eur": coste, "latency_ms": res["latency_ms"],
            "proveedor": res["proveedor"]}


_CLOSE_KEYS = ("video_path", "thumbnail_path", "subtitulos_path", "duracion_s", "formato", "motor", "publicado")


def _flatten_crear_y_montar(out: Any) -> dict | None:
    """Deja el output de cola con las rutas y metadatos que consume viralix-api /signed-url."""
    if not isinstance(out, dict):
        return None
    candidates = [out]
    nested = out.get("resultado")
    if isinstance(nested, dict):
        candidates.append(nested)
        inner = nested.get("resultado")
        if isinstance(inner, dict):
            candidates.append(inner)
            deeper = inner.get("resultado")
            if isinstance(deeper, dict):
                candidates.append(deeper)
    src = next((c for c in candidates if c.get("video_path") or c.get("motor") == "viralix-cpu-ffmpeg"
                or c.get("op") == "crear_y_montar" or c.get("accion") == "crear_y_montar"), None)
    if src is None:
        return None
    # Preferir el dict que ya trae video_path (handle_viralix) frente al envoltorio world.
    src = next((c for c in candidates if c.get("video_path")), src)
    flat = {k: src.get(k) for k in _CLOSE_KEYS}
    if flat.get("publicado") is None:
        flat["publicado"] = False
    if not flat.get("motor"):
        flat["motor"] = "viralix-cpu-ffmpeg"
    return flat


def _agent_op(bus: LicanBus, inp: dict, op: str, owner_authorization: Any = None) -> dict:
    """Radar / temas / guion / métricas del agente único, por el bus (Sentinel revisa permisos y contenido). 0 €."""
    action, cap = AGENT_OPS[op]
    if op == "metricas":
        # yt.76 honesto: sin OAuth de YouTube Analytics no hay métricas reales (no se usan puntuaciones como si fueran métricas).
        return {"estado": "error", "output": None, "error_code": "not_integrated",
                "error_msg": "yt.76: las métricas reales requieren OAuth de YouTube Analytics del canal verificado; hoy no hay métricas que mostrar (no se inventan).",
                "aprobacion": None, "uso_creditos": 0, "coste_eur": 0, "latency_ms": 0, "proveedor": "lican:world_bridge"}
    payload = {k: v for k, v in inp.items() if k not in ("estudio", "op")}
    enc = payload.pop("encargo", None)
    if isinstance(enc, dict):
        payload.setdefault("topic", str(enc.get("tema") or enc.get("titulo") or "")[:200])
        payload.setdefault("text", str(enc.get("descripcion") or "")[:2000])
    res = bus.send(f"eco.agente_youtube.{action}", payload, origen="lican_world", owner_authorization=owner_authorization)
    out = {"estudio": "viralix", "op": op, "agente": "agente_youtube", "capacidad": cap, "resultado": res.get("output")}
    estado = "ok" if res["ok"] else ("needs_approval" if res["error_code"] == "needs_approval" else "error")
    return {"estado": estado, "output": out if res["ok"] else None, "error_code": res["error_code"],
            "error_msg": res["error_msg"], "aprobacion": res.get("aprobacion"), "uso_creditos": 0, "coste_eur": 0,
            "latency_ms": res["latency_ms"], "proveedor": res["proveedor"]}
