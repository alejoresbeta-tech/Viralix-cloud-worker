"""Agentes por proyecto. Cada agente funciona SOLO (modo separado: agent.handle(req)) o dentro del bus
(modo conjunto: el bus le pasa `bus` para delegar en otros proyectos). Estado propio y aislado por agente.
Sin red, sin escrituras en producción, sin EVA/Lady-J.
"""
from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any, Callable

from lican_core.ecosystem import contract as C
from lican_core.ecosystem.registry import PROJECTS, PROTECTED

if TYPE_CHECKING:
    from lican_core.ecosystem.bus import LicanBus

# Rutas de las capacidades del contrato v2.1 (World) a proyecto/acción. Las no listadas -> not_integrated (honesto).
V21_ROUTES: dict[str, tuple[str, str]] = {
    "lican.estado": ("lican_core", "estado"),
    "lican.investigacion": ("lican_core", "investigar"),
    "lican.finanzas": ("casa_proffyt", "finanzas"),
    "lican.tienda": ("stilrece", "catalogo"),
    "lican.creator.video": ("agente_youtube", "render"),
    "lican.wpp.agente": ("agentes_wpp", "estado"),
    "lican.atencion": ("agentes_wpp", "triage"),
    "lican.radar": ("agente_youtube", "radar"),
}


def exec_capability(cid: str, inp: dict, owner_authorization: Any = None) -> dict:
    """Ejecuta una habilidad LICAN local existente (no duplica lógica)."""
    from lican_core.specialized.restricted_exec import RESTRICTED_IDS, run_restricted
    if cid in RESTRICTED_IDS:
        return run_restricted(cid, inp, owner_authorization)
    from lican_core.specialized import SPECIALIZED, run_specialized
    if cid in SPECIALIZED:
        return run_specialized(cid, inp)
    from lican_core.executors_agents import AGENT_EXECUTORS, run_agent_executor
    if cid in AGENT_EXECUTORS:
        return run_agent_executor(cid, inp)
    from lican_core.executors_360 import run_executor
    return run_executor(cid, inp)


def to_response(req: dict, result: dict, proveedor: str, t0: float) -> dict:
    ms = int((time.perf_counter() - t0) * 1000)
    if result.get("ok"):
        return C.ok(req, result, proveedor=proveedor, latency_ms=ms)
    err = str(result.get("error") or "internal_error")
    if err == "skill_blocked":
        return C.fail(req, "needs_approval", f"{result.get('capability_id')}: bloqueada ({result.get('reason', 'sin_autorizacion')})",
                      proveedor=proveedor, latency_ms=ms,
                      aprobacion={"accion": f"desbloquear {result.get('capability_id')}", "motivo": "habilidad restringida; requiere autorización explícita del propietario"})
    code = {"invalid_input": "invalid_input", "dependency_missing": "not_integrated", "timeout": "timeout"}.get(err, "internal_error")
    detail = result.get("detail") or result.get("missing") or err
    return C.fail(req, code, f"{err}: {detail}", proveedor=proveedor, latency_ms=ms)


class ProjectAgent:
    code: str = ""
    actions: dict[str, str | Callable] = {}

    def __init__(self) -> None:
        self.project = PROJECTS[self.code]
        self.agent_id = self.project.agent_id
        self.state: dict[str, Any] = {"handled": 0}   # memoria propia, no compartida
        self.down = False                            # para simular caídas en pruebas

    # --- modo separado y conjunto
    def handle(self, req: dict, bus: "LicanBus | None" = None, owner_authorization: Any = None) -> dict:
        t0 = time.perf_counter()
        prov = f"local:{self.agent_id}"
        err = C.validate_request(req)
        if err:
            return C.fail(req if isinstance(req, dict) else None, "invalid_input", err, proveedor=prov)
        m = re.match(r"^eco\.([a-z_]+)\.([a-z_]+)$", req["capability"])
        if not m or m.group(1) != self.code:
            return C.fail(req, "invalid_input", f"{self.code} no atiende {req['capability']}", proveedor=prov)
        if self.down:
            return C.fail(req, "provider_down", f"{self.code} caído", proveedor=prov)
        action = m.group(2)
        if action == "estado":
            return C.ok(req, self.status(bus), proveedor=prov, latency_ms=int((time.perf_counter() - t0) * 1000))
        target = self.actions.get(action)
        if target is None:
            return C.fail(req, "not_integrated", f"acción {action} no existe en {self.code}", proveedor=prov)
        self.state["handled"] += 1
        inp = req["input"] if isinstance(req["input"], dict) else {"items": req["input"]}
        if isinstance(target, str):
            return to_response(req, exec_capability(target, inp, owner_authorization), prov, t0)
        return target(self, req, inp, bus, owner_authorization, t0)

    def status(self, bus: "LicanBus | None") -> dict:
        p = self.project
        return {"proyecto": p.code, "agente": self.agent_id, "modo": "conjunto" if bus else "separado",
                "estado_local": p.estado_local, "estado_produccion": p.estado_produccion,
                "acciones": sorted(["estado", *self.actions]), "bloqueadas": list(p.acciones_bloqueadas),
                "atendidas": self.state["handled"]}

    # helper de delegación: solo en modo conjunto
    def delegate(self, req: dict, bus: "LicanBus | None", project: str, action: str, inp: dict, auth: Any, t0: float) -> dict:
        prov = f"local:{self.agent_id}"
        if bus is None:
            return C.fail(req, "not_integrated", f"modo separado: {self.code} no puede delegar en {project} (requiere modo conjunto)", proveedor=prov)
        hops = int((req.get("routing") or {}).get("hops", 0)) + 1
        sub = C.new_request(f"eco.{project}.{action}", inp, origen=self.code, destino=project, client_ref=req["request_id"])
        sub["routing"]["hops"] = hops
        if hasattr(bus, "sign"):
            bus.sign(sub, self.code)   # Sentinel v2: el agente firma con SU clave (no puede suplantar a otro)
        res = bus.route(sub, owner_authorization=auth)
        if res["ok"]:
            return C.ok(req, {"delegado_a": project, "accion": action, "resultado": res["output"]}, proveedor=f"{prov}>{res['proveedor']}",
                        latency_ms=int((time.perf_counter() - t0) * 1000))
        return C.fail(req, res["error_code"], f"{project}.{action}: {res['error_msg']}", proveedor=f"{prov}>{res['proveedor']}",
                      aprobacion=res.get("aprobacion"))


# ------------------------------------------------------------------ agentes
def _world_encargo(self, req, inp, bus, auth, t0):
    cap = inp.get("capability")
    if cap not in C.V21_CAPABILITIES:
        return C.fail(req, "invalid_input", "capability debe ser una capacidad lican.* del contrato v2.1", proveedor=f"local:{self.agent_id}")
    route = V21_ROUTES.get(cap)
    if not route:
        return C.fail(req, "not_integrated", f"{cap} no integrada en LICAN local (World usa su plan B visible)", proveedor=f"local:{self.agent_id}")
    return self.delegate(req, bus, route[0], route[1], inp.get("input") or {}, auth, t0)


class WorldAgent(ProjectAgent):
    code = "lican_world"
    actions = {"encargo": _world_encargo}

    def status(self, bus):
        s = super().status(bus)
        s["capacidades_v21"] = {c: ("integrada:" + ".".join(V21_ROUTES[c])) if c in V21_ROUTES else "not_integrated" for c in C.V21_CAPABILITIES}
        return s


class LicanCoreAgent(ProjectAgent):
    code = "lican_core"
    actions = {"investigar": "res.53", "sintetizar": "res.54", "render": "creator.render", "oportunidades": "res.55"}

    def status(self, bus):
        s = super().status(bus)
        if bus is not None:
            s["proyectos_registrados"] = sorted(bus.agents)
        return s


_INTENTS: list[tuple[str, str, str]] = [
    (r"\b(trading|riesgo|stop|posici[oó]n)\b", "agente_trading", "riesgo"),
    (r"\b(youtube|guion|gui[oó]n)\b", "agente_youtube", "guion"),
    (r"\b(short|render|v[ií]deo vertical)\b", "agente_youtube", "render"),
    (r"\b(whatsapp|wpp)\b", "agentes_wpp", "estado"),
    (r"\b(stilrece|cat[aá]logo|tienda)\b", "stilrece", "catalogo"),
    (r"\b(coldrogas|farmacia|droguer[ií]a)\b", "coldrogas", "cumplimiento"),
    (r"\b(casa proffyt|grupo|holding)\b", "casa_proffyt", "estado_grupo"),
    (r"\b(sentinel|seguridad)\b", "sentinel_security", "revisar"),
    (r"\b(world)\b", "lican_world", "estado"),
    (r"\b(investiga|investigar|buscar en documentos)\b", "lican_core", "investigar"),
]


def _synaph_mensaje(self, req, inp, bus, auth, t0):
    texto = str(inp.get("texto", "")).strip()
    prov = f"local:{self.agent_id}"
    if not texto:
        return C.fail(req, "invalid_input", "falta texto", proveedor=prov)
    low = texto.lower()
    for pat, project, action in _INTENTS:
        if re.search(pat, low):
            if bus is None:
                return C.ok(req, {"intencion": f"{project}.{action}", "ejecutado": False,
                                  "nota": "Modo separado: Synaph clasifica pero no ejecuta en otros proyectos."}, proveedor=prov)
            return self.delegate(req, bus, project, action, inp.get("input") or {}, auth, t0)
    return C.fail(req, "not_integrated", "chat libre requiere un proveedor de IA conectado; no se simula respuesta", proveedor=prov)


class SynaphAgent(ProjectAgent):
    code = "synaph_chat"
    actions = {"mensaje": _synaph_mensaje}


class WppAgent(ProjectAgent):
    code = "agentes_wpp"
    actions = {"supervision": "wpp.1", "conversaciones": "wpp.2", "pausa": "wpp.5", "handoff": "support.29",
               "triage": "support.28", "respuesta_auto": "wpp.3"}


def _restricted_exec_available() -> bool:
    try:
        import lican_core.specialized.restricted_exec  # noqa: F401
        return True
    except ImportError:
        return False


def _youtube_render(self, req, inp, bus, auth, t0):
    """render histórico (creator.render) o VIRALIX (estudio / crear_y_montar) en la misma ruta v2.1."""
    prov = f"local:{self.agent_id}"
    viralix_payload = (
        inp.get("estudio") == "viralix"
        or inp.get("accion") == "crear_y_montar"
        or inp.get("op") == "crear_y_montar"
        or not _restricted_exec_available()
    )
    if viralix_payload:
        from lican_core.viralix.bus_entry import handle_viralix
        return handle_viralix(req, inp, prov + ":viralix", t0, auth)
    return to_response(req, exec_capability("creator.render", inp, auth), prov, t0)


class YouTubeAgent(ProjectAgent):
    """Agente del proyecto viralix.fun (antes «Agente YouTube»). IDs históricos yt.73-yt.77 intactos."""
    code = "agente_youtube"
    actions = {"radar": "yt.73", "tema": "yt.74", "guion": "yt.75", "metricas": "yt.76", "publicar": "yt.77",
               "render": _youtube_render, "estrategia": "creator.22"}


def _casa_estado_grupo(self, req, inp, bus, auth, t0):
    prov = f"local:{self.agent_id}"
    if bus is None:
        return C.ok(req, {"modo": "separado", "grupo": [self.code], "nota": "Sin bus solo conoce su propio estado."}, proveedor=prov)
    agg = bus.aggregate("estado", exclude=(self.code,))
    return C.ok(req, agg, proveedor=prov, latency_ms=int((time.perf_counter() - t0) * 1000))


class CasaProffytAgent(ProjectAgent):
    code = "casa_proffyt"
    actions = {"estado_grupo": _casa_estado_grupo, "finanzas": "fin.36", "prevision": "fin.37", "informe": "fin.38"}


def _coldrogas_whatsapp(self, req, inp, bus, auth, t0):
    return self.delegate(req, bus, "agentes_wpp", inp.get("accion", "supervision"), inp.get("input") or {}, auth, t0)


class ColdrogasAgent(ProjectAgent):
    code = "coldrogas"
    actions = {"cumplimiento": "sec.57", "atencion": "support.28", "whatsapp": _coldrogas_whatsapp}


class StilreceAgent(ProjectAgent):
    code = "stilrece"
    actions = {"catalogo": "ecom.32", "puntuar": "ecom.31", "conversion": "ecom.33", "analisis_tienda": "ecom.34",
               "investigar_producto": "ecom.30", "estructura_tienda": "store.structure"}


# ---------------------------------------------------------------- Sentinel
SENTINEL_POLICY = {"max_risk_pct_trading": 2.0, "coste_max_eur": 0.0}
_REAL_TRADING_KEYS = ("broker", "live", "orden_real", "real_order", "api_key", "exchange_key")
_EXTERNAL_KEYS = ("publicar", "enviar", "send", "publish", "deploy", "pagar")


def _strings(x: Any):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for k, v in x.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from _strings(v)


def sentinel_review(req: dict, destino: str) -> dict:
    """Revisión previa de Sentinel para el bus. Devuelve allow/code/motivos/flags."""
    motivos, flags = [], []
    inp = req.get("input") if isinstance(req.get("input"), dict) else {"items": req.get("input")}
    if destino in PROTECTED:
        return {"allow": False, "code": "unauthorized", "motivos": ["destino protegido (EVA/Lady-J)"], "flags": []}
    blob = " ".join(_strings(inp)).lower()
    if re.search(r"\b(eva|lady[-_ ]?j)\b", blob) and re.search(r"\b(modific|borra|cambia|actualiza|escrib)", blob):
        return {"allow": False, "code": "unauthorized", "motivos": ["intento de modificar EVA/Lady-J"], "flags": []}
    for k in ("coste_eur", "gasto_eur", "budget_spend_eur"):
        v = inp.get(k) if isinstance(inp, dict) else None
        if isinstance(v, (int, float)) and v > SENTINEL_POLICY["coste_max_eur"]:
            return {"allow": False, "code": "quota_exceeded", "motivos": [f"{k}={v} > 0 € (política 0 €)"], "flags": []}
    if any(isinstance(inp, dict) and inp.get(k) is True for k in _EXTERNAL_KEYS):
        return {"allow": False, "code": "needs_approval", "motivos": ["acción externa (publicar/enviar/desplegar/pagar)"], "flags": []}
    if destino == "agente_trading":
        if any(isinstance(inp, dict) and inp.get(k) for k in _REAL_TRADING_KEYS):
            return {"allow": False, "code": "unauthorized", "motivos": ["trading real o credenciales de bróker: prohibido"], "flags": []}
        rp = inp.get("risk_pct") if isinstance(inp, dict) else None
        if isinstance(rp, (int, float)) and rp > SENTINEL_POLICY["max_risk_pct_trading"]:
            return {"allow": False, "code": "needs_approval",
                    "motivos": [f"risk_pct {rp}% > {SENTINEL_POLICY['max_risk_pct_trading']}% (política Sentinel)"], "flags": []}
    try:
        from lican_core.specialized.executors import _PII
    except ImportError:
        from lican_core.ecosystem.sentinel_guard import PII_PATTERNS as _PII
    for name, pat in _PII.items():
        if re.search(pat, " ".join(_strings(inp))):
            flags.append(f"pii:{name}")
    return {"allow": True, "code": None, "motivos": motivos, "flags": flags}


def _sentinel_revisar(self, req, inp, bus, auth, t0):
    if not inp.get("destino") or "input" not in inp:
        return C.fail(req, "invalid_input", "revisar requiere destino e input", proveedor=f"local:{self.agent_id}")
    fake = {"input": inp["input"]}
    return C.ok(req, sentinel_review(fake, inp["destino"]), proveedor=f"local:{self.agent_id}")


def _sentinel_trading(self, req, inp, bus, auth, t0):
    return C.ok(req, sentinel_review({"input": inp}, "agente_trading"), proveedor=f"local:{self.agent_id}")


def _need_bus(self, req, bus):
    if bus is None or getattr(bus, "guard", None) is None:
        return C.fail(req, "not_integrated", "requiere modo conjunto (bus con Sentinel v2)", proveedor=f"local:{self.agent_id}")
    return None


def _sentinel_escanear(self, req, inp, bus, auth, t0):
    """Escanea un texto: inyección de prompts + PII/secretos. Devuelve conteos y texto redactado (nunca el valor)."""
    from lican_core.ecosystem.sentinel_guard import detect_injection, redact_text
    texto = inp.get("texto")
    if not isinstance(texto, str) or not texto:
        return C.fail(req, "invalid_input", "escanear requiere texto", proveedor=f"local:{self.agent_id}")
    red, counts = redact_text(texto)
    return C.ok(req, {"inyeccion": detect_injection(texto, source=str(inp.get("fuente", "usuario"))),
                      "sensibles": counts, "texto_redactado": red}, proveedor=f"local:{self.agent_id}")


def _sentinel_informe(self, req, inp, bus, auth, t0):
    if (e := _need_bus(self, req, bus)):
        return e
    from lican_core.ecosystem.sentinel_guard import report_markdown
    r = bus.guard.report(bus)
    return C.ok(req, dict(r, markdown=report_markdown(r)), proveedor=f"local:{self.agent_id}")


def _sentinel_aprobaciones(self, req, inp, bus, auth, t0):
    if (e := _need_bus(self, req, bus)):
        return e
    return C.ok(req, {"pendientes": [{"approval_id": a.approval_id, "accion": a.accion, "motivo": a.motivo, "origen": a.origen}
                                      for a in bus.guard.approvals.pending()],
                      "nota": "Solo el propietario decide, con OwnerApproval local (no por API ni chat)."}, proveedor=f"local:{self.agent_id}")


def _sentinel_salud(self, req, inp, bus, auth, t0):
    if (e := _need_bus(self, req, bus)):
        return e
    g = bus.guard
    return C.ok(req, {"salud": g.health.snapshot(), "circuitos_abiertos": sorted(g.breaker.opened),
                      "kill_switches": dict(g.kill.active)}, proveedor=f"local:{self.agent_id}")


def _sentinel_verificar_auditoria(self, req, inp, bus, auth, t0):
    if (e := _need_bus(self, req, bus)):
        return e
    return C.ok(req, bus.guard.audit.verify(), proveedor=f"local:{self.agent_id}")


def _sentinel_kill_switch(self, req, inp, bus, auth, t0):
    """Sentinel PUEDE activar un kill switch (parar es seguro). Rearmarlo solo lo hace el propietario en local."""
    if (e := _need_bus(self, req, bus)):
        return e
    target = inp.get("objetivo")
    if not isinstance(target, str) or not (target == "*" or target in bus.agents or target.startswith("origen:")):
        return C.fail(req, "invalid_input", "objetivo debe ser '*', un proyecto registrado u 'origen:<proyecto>'", proveedor=f"local:{self.agent_id}")
    if target == "sentinel_security":
        return C.fail(req, "invalid_input", "Sentinel no se apaga a sí mismo", proveedor=f"local:{self.agent_id}")
    bus.guard.kill.trip(target, str(inp.get("motivo") or "parada manual de emergencia")[:200])
    return C.ok(req, {"activado": target, "rearme": "solo propietario (KillSwitch.release con OwnerApproval)"}, proveedor=f"local:{self.agent_id}")


class SentinelAgent(ProjectAgent):
    code = "sentinel_security"
    actions = {"revisar": _sentinel_revisar, "vigilar_trading": _sentinel_trading, "presupuesto": "sec.58",
               "cumplimiento": "sec.57", "control_riesgos": "sec.56", "escanear": _sentinel_escanear,
               "informe": _sentinel_informe, "aprobaciones": _sentinel_aprobaciones, "salud": _sentinel_salud,
               "verificar_auditoria": _sentinel_verificar_auditoria, "kill_switch": _sentinel_kill_switch}

    def status(self, bus):
        s = super().status(bus)
        s["politica"] = dict(SENTINEL_POLICY)
        s["vigila"] = ["lican_core (todo el bus)", "agente_trading (obligatorio)"]
        s["version"] = "sentinel-2.0-local"
        s["capas"] = ["kill_switch", "firma_hmac_nonce_caducidad", "permisos_minimo_privilegio", "rate_limit", "circuito",
                      "tope_gasto", "politica_v1", "secretos_entrada", "inyeccion_prompts", "aprobacion_propietario",
                      "fail_closed_criticas", "redaccion_salida", "auditoria_encadenada"]
        return s


class TradingAgent(ProjectAgent):
    code = "agente_trading"
    actions = {"riesgo": "trading.risk", "senales": "trading.signals"}


ALL_AGENTS = (LicanCoreAgent, WorldAgent, SynaphAgent, WppAgent, YouTubeAgent, CasaProffytAgent, ColdrogasAgent,
              StilreceAgent, SentinelAgent, TradingAgent)
