"""Router multimedia de Synaph: elige el proveedor más adecuado para una toma.

Criterios (pesos configurables): calidad, consistencia de personaje, control de cámara, duración/resolución,
audio/lipsync, velocidad/disponibilidad, licencia comercial y coste real.
Reglas duras:
  - Solo proveedores REALMENTE configurados en LICAN (presencia de conexión).
  - Licencia comercial obligatoria si el encargo es comercial.
  - Pago solo si la política del tenant lo permite Y el proveedor está aprobado expresamente. Presupuesto 0 => nunca.
  - Sin fallback automático a pago: si falla un gratuito, solo se reintenta con otros gratuitos.
  - La fuente sintética de prueba solo entra con allow_synthetic_test (tests) y nunca es entregable.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from lican_core.media.providers import (Job, PaidApprovalRequired, ProviderAdapter, ProviderNotConfigured,
                                        ProviderResult, registry)

DEFAULT_WEIGHTS = {"quality": 3.0, "character_consistency": 3.0, "camera_control": 1.5, "audio_lipsync": 1.0,
                   "speed": 1.0, "cost": 2.0}


@dataclass
class MediaPolicy:
    allow_paid: bool = False                      # política del propietario (hoy: False, presupuesto 0 €)
    approved_paid: tuple[str, ...] = ()           # ids de proveedores de pago aprobados expresamente
    max_usd_per_job: float = 0.0
    commercial: bool = True
    allow_synthetic_test: bool = False
    weights: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))


@dataclass
class Requirements:
    kind: str
    duration_s: float = 5
    resolution_p: int = 720
    needs_lipsync: bool = False
    needs_image_to_video: bool = False
    reference_images: int = 0
    priority: str = "quality"   # quality | speed | cost


def _kind_ok(a: ProviderAdapter, req: Requirements, pol: MediaPolicy) -> bool:
    if a.kind == req.kind:
        return True
    return pol.allow_synthetic_test and a.kind == "synthetic_test" and req.kind in ("video", "image")


def evaluate(req: Requirements, pol: MediaPolicy, adapters: dict[str, ProviderAdapter] | None = None) -> list[dict[str, Any]]:
    """Devuelve todos los candidatos con su puntuación y el motivo de exclusión (trazabilidad)."""
    adapters = adapters or registry()
    out = []
    w = pol.weights
    probe = Job(kind=req.kind, prompt="", duration_s=req.duration_s, resolution_p=req.resolution_p, text="x" * 500)
    for a in adapters.values():
        if not _kind_ok(a, req, pol):
            continue
        p = a.profile
        excl = []
        if not a.configured():
            excl.append("no_configurado_en_lican")
        if a.kind == "synthetic_test" and not pol.allow_synthetic_test:
            excl.append("solo_pruebas")
        if pol.commercial and not p.commercial_license and a.kind != "synthetic_test":
            excl.append("sin_licencia_comercial")
        cost = a.estimate_cost_usd(probe) if a.paid else 0.0
        if a.paid:
            if not pol.allow_paid:
                excl.append("pago_no_permitido_por_politica")
            elif a.id not in pol.approved_paid:
                excl.append("pago_no_aprobado_para_este_proveedor")
            elif cost > pol.max_usd_per_job:
                excl.append(f"coste_{cost:.2f}usd_supera_tope_{pol.max_usd_per_job:.2f}")
        if req.kind in ("video", "avatar") and p.max_duration_s and req.duration_s > p.max_duration_s:
            excl.append(f"duracion_max_{p.max_duration_s}s")
        if p.max_resolution_p and req.resolution_p > p.max_resolution_p:
            excl.append(f"resolucion_max_{p.max_resolution_p}p")
        if req.needs_lipsync and p.audio_lipsync < 3:
            excl.append("sin_lipsync")
        if req.needs_image_to_video and req.kind == "video" and not p.image_to_video and a.kind != "synthetic_test":
            excl.append("sin_image_to_video")
        if req.reference_images and p.max_reference_images < min(req.reference_images, 1) and a.kind != "synthetic_test":
            excl.append("sin_referencias")
        cost_score = 5.0 if cost == 0 else max(0.0, 5.0 - cost)   # 1 USD resta 1 punto
        factor = {"speed": {"speed": 2.0}, "cost": {"cost": 2.0}}.get(req.priority, {})
        score = (p.quality * w["quality"] + p.character_consistency * w["character_consistency"]
                 + p.camera_control * w["camera_control"] + p.audio_lipsync * w["audio_lipsync"]
                 + p.speed * w["speed"] * factor.get("speed", 1.0) + cost_score * w["cost"] * factor.get("cost", 1.0))
        out.append({"provider": a.id, "paid": a.paid, "local": a.local, "score": round(score, 2), "cost_usd_est": cost,
                    "eligible": not excl, "excluded_by": excl})
    out.sort(key=lambda c: (not c["eligible"], -c["score"]))
    return out


def select(req: Requirements, pol: MediaPolicy, adapters: dict[str, ProviderAdapter] | None = None) -> dict[str, Any]:
    cands = evaluate(req, pol, adapters)
    elig = [c for c in cands if c["eligible"]]
    if not elig:
        return {"ok": False, "error": "sin_proveedor_conectado", "candidatos": cands,
                "detalle": "Ningún proveedor elegible está conectado en LICAN para este tipo de toma; no se simula el resultado."}
    return {"ok": True, "provider": elig[0]["provider"], "candidatos": cands}


def run_with_policy(job: Job, req: Requirements, pol: MediaPolicy, *, paid_approval: dict | None = None,
                    adapters: dict[str, ProviderAdapter] | None = None) -> dict[str, Any]:
    """Ejecuta con el elegido; si falla, solo reintenta con candidatos GRATUITOS (sin fallback automático a pago)."""
    adapters = adapters or registry()
    sel = select(req, pol, adapters)
    if not sel["ok"]:
        return {"ok": False, "error": sel["error"], "detalle": sel["detalle"], "intentos": [], "candidatos": sel["candidatos"]}
    order = [c["provider"] for c in sel["candidatos"] if c["eligible"]]
    first = order[0]
    chain = [first] + [p for p in order[1:] if not adapters[p].paid]
    intentos = []
    for pid in chain:
        a = adapters[pid]
        try:
            r: ProviderResult = a.run(job, paid_approval=paid_approval)
        except (ProviderNotConfigured, PaidApprovalRequired, ValueError) as e:
            intentos.append({"provider": pid, "ok": False, "error": type(e).__name__, "detalle": str(e)})
            continue
        intentos.append({"provider": pid, "ok": r.ok, "error": r.error, "latency_ms": r.latency_ms})
        if r.ok:
            return {"ok": True, "result": r, "intentos": intentos, "candidatos": sel["candidatos"]}
    return {"ok": False, "error": "todos_los_intentos_fallaron", "intentos": intentos, "candidatos": sel["candidatos"]}
