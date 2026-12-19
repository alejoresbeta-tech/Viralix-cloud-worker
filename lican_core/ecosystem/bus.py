"""Bus/orquestador central de LICAN: enruta peticiones (contrato v2.1 + eco) al proyecto adecuado,
aplica la revisión de Sentinel, aísla fallos (un proyecto caído no tumba a los demás) y agrega resultados.
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutTimeout
from pathlib import Path
from typing import Any

from lican_core.ecosystem import contract as C
from lican_core.ecosystem.agents import ALL_AGENTS, V21_ROUTES, ProjectAgent, sentinel_review
from lican_core.ecosystem.registry import PROJECTS, PROTECTED
from lican_core.ecosystem.sentinel_guard import (SentinelGuard, permission_check, redact, scan_input_for_injection,
                                                  find_sensitive, strings)

MAX_HOPS = 3


class LicanBus:
    def __init__(self, agents: list[ProjectAgent] | None = None, *, timeout_s: float = 30.0,
                 sentinel_required_for: tuple[str, ...] = ("agente_trading",), audit_path: str | Path | None = None,
                 require_signatures: bool = True, guard: SentinelGuard | None = None) -> None:
        self.agents: dict[str, ProjectAgent] = {}
        for a in agents if agents is not None else [cls() for cls in ALL_AGENTS]:
            self.register(a)
        self.timeout_s = timeout_s
        self.sentinel_required_for = sentinel_required_for
        self.audit: list[dict] = []
        self.audit_path = Path(audit_path) if audit_path else None
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="lican-bus")
        # Sentinel v2: guardia de seguridad del bus (firma, permisos, ritmo, circuito, gasto, aprobaciones, auditoría).
        self.guard = guard or SentinelGuard(require_signatures=require_signatures, audit_path=self.audit_path)
        for code in list(self.agents):
            self.guard.signer.issue_key(code)

    def register(self, agent: ProjectAgent) -> None:
        if agent.code in PROTECTED or agent.code not in PROJECTS:
            raise ValueError(f"proyecto no registrable: {agent.code}")
        self.agents[agent.code] = agent
        if getattr(self, "guard", None) is not None:
            self.guard.signer.issue_key(agent.code)

    def sign(self, req: dict, as_agent: str) -> dict:
        """Firma una petición con la clave del agente emisor (identidad entre agentes)."""
        return self.guard.signer.sign(req, as_agent)

    def _log(self, req: dict, destino: str | None, res: dict, extra: dict | None = None) -> None:
        extra = dict(extra or {})
        decision = extra.pop("decision", None) or ("allow" if res.get("ok") else
                                                   ("needs_approval" if res.get("error_code") == "needs_approval" else "deny"))
        e = {"ts": time.time(), "request_id": res.get("request_id"), "capability": (req or {}).get("capability"),
             "origen": ((req or {}).get("routing") or {}).get("origen"), "destino": destino, "ok": res.get("ok"),
             "error_code": res.get("error_code"), "decision": decision, **extra}
        if res.get("error_msg") and not res.get("ok"):
            e["error_msg"] = redact(res["error_msg"])[0][:300]   # nunca se registran secretos ni PII en claro
        if isinstance(req, dict) and "input" in req:
            red, counts = redact(req.get("input"))
            e["input_redactado"] = red if len(json.dumps(red, ensure_ascii=False, default=str)) <= 2000 else "[omitido: >2000 caracteres]"
            if counts:
                e["redacciones"] = counts
        self.audit.append(e)
        self.guard.audit.append(e)
        if decision != "allow":
            self.guard.stats[decision] += 1

    def _deny(self, req: dict, project: str | None, code: str, msg: str, *, prov: str, motivo: str,
              aprobacion: dict | None = None, extra: dict | None = None) -> dict:
        res = C.fail(req, code, msg, proveedor=prov, aprobacion=aprobacion)
        self._log(req, project, res, {"sentinel": "deny", "motivos": [motivo], **(extra or {})})
        self.guard.note_denial(((req or {}).get("routing") or {}).get("origen"), code)
        return res

    def resolve(self, req: dict) -> tuple[str | None, str | None, str | None]:
        cap = req["capability"]
        if cap.startswith("eco."):
            _, project, action = cap.split(".", 2)
            return project, action, None
        if cap in V21_ROUTES:
            project, action = V21_ROUTES[cap]
            return project, action, None
        return None, None, f"{cap} no integrada en el bus local"

    def route(self, req: dict, *, owner_authorization: Any = None, approval_id: str | None = None) -> dict:
        t0 = time.perf_counter()
        prov = "lican-bus"
        g = self.guard
        err = C.validate_request(req)
        if err:
            res = C.fail(req if isinstance(req, dict) else None, "invalid_input", err, proveedor=prov)
            self._log(req if isinstance(req, dict) else {}, None, res)
            return res
        hops = int((req.get("routing") or {}).get("hops", 0))
        if hops > MAX_HOPS:
            res = C.fail(req, "invalid_input", "demasiados saltos de delegación (posible bucle)", proveedor=prov)
            self._log(req, None, res)
            return res
        project, action, why = self.resolve(req)
        if project in PROTECTED:
            res = C.fail(req, "unauthorized", "EVA y Lady-J no forman parte del bus y no se tocan", proveedor=prov)
            self._log(req, project, res)
            return res
        if project is None or project not in self.agents:
            res = C.fail(req, "not_integrated", why or f"proyecto {project} no registrado", proveedor=prov)
            self._log(req, project, res)
            return res
        origen = (req.get("routing") or {}).get("origen")
        inner = dict(req, capability=f"eco.{project}.{action}")
        critical = g.is_critical(project, action, req.get("input"))
        # --- 1. kill switch (global, proyecto u origen en cuarentena)
        ks = g.kill.blocked(project, origen)
        lectura_sentinel = project == "sentinel_security" and action in ("estado", "informe", "salud", "aprobaciones", "verificar_auditoria")
        if ks and not lectura_sentinel and (action != "estado" or ks["objetivo"] == "*"):
            return self._deny(req, project, "provider_down", f"Sentinel kill switch activo en {ks['objetivo']}: {ks['motivo']}",
                              prov=f"{prov}>sentinel", motivo="kill_switch")
        # --- 2. identidad y firma (anti-suplantación y anti-replay)
        firmado = isinstance((req.get("routing") or {}).get("firma"), dict)
        if firmado or g.require_signatures:
            okf, why_f = g.signer.verify(req)
            if not okf:
                return self._deny(req, project, "unauthorized", f"Sentinel: identidad no verificada ({why_f})",
                                  prov=f"{prov}>sentinel", motivo=f"firma:{why_f}")
        # --- 3. permisos por proyecto y capacidad (mínimo privilegio)
        okp, why_p = permission_check(origen, project, action)
        if not okp:
            return self._deny(req, project, "unauthorized", f"Sentinel: {why_p}", prov=f"{prov}>sentinel", motivo="permiso_denegado")
        # --- 4. ritmo por origen y por proyecto; circuito por proyecto
        if not g.rl_origin.allow(f"o:{origen}") or not g.rl_project.allow(f"p:{project}"):
            return self._deny(req, project, "rate_limited", "Sentinel: límite de ritmo superado", prov=f"{prov}>sentinel", motivo="rate_limit")
        if g.breaker.is_open(project):
            return self._deny(req, project, "provider_down", f"Sentinel: circuito abierto para {project} (fallos repetidos)",
                              prov=f"{prov}>sentinel", motivo="circuito_abierto")
        # --- 5. gasto acumulado (tope 0 € por defecto)
        coste = 0.0
        if isinstance(req.get("input"), dict):
            for k in ("coste_eur", "gasto_eur", "budget_spend_eur"):
                v = req["input"].get(k)
                if isinstance(v, (int, float)):
                    coste = max(coste, float(v))
        if g.spend.would_exceed(project, coste):
            return self._deny(req, project, "quota_exceeded", f"Sentinel: gasto {coste} € supera el tope de {g.spend.cap(project)} € de {project}",
                              prov=f"{prov}>sentinel", motivo="tope_gasto")
        # --- 6. revisión de contenido por el agente Sentinel (política + inyección + secretos)
        sentinel = self.agents.get("sentinel_security")
        review = {"allow": True, "flags": [], "motivos": []}
        if project != "sentinel_security":
            if sentinel is None or sentinel.down:
                if project in self.sentinel_required_for or critical:
                    res = C.fail(req, "provider_down", "Sentinel no disponible: acción crítica en fallo cerrado"
                                 if project not in self.sentinel_required_for else "Sentinel no disponible: trading en fallo cerrado", proveedor=prov)
                    self._log(req, project, res, {"sentinel": "caido", "motivos": ["fail_closed"]})
                    return res
                review["flags"] = ["sentinel_no_disponible"]
            else:
                try:
                    review = sentinel_review(inner, project)
                    if review["allow"]:
                        review = self._review_v2(inner, review)
                except Exception as exc:  # fallo de Sentinel = fallo cerrado
                    return self._deny(req, project, "internal_error", f"Sentinel falló al revisar ({type(exc).__name__}): fallo cerrado",
                                      prov=f"{prov}>sentinel", motivo="sentinel_excepcion")
                if not review["allow"]:
                    motivo = "; ".join(review["motivos"])
                    aprob = None
                    if review["code"] == "needs_approval":
                        if g.approvals.consume(req, approval_id):
                            review = {"allow": True, "flags": review.get("flags", []) + ["aprobado_por_propietario"], "motivos": review["motivos"]}
                        else:
                            item = g.approvals.enqueue(req, f"{project}.{action}", motivo)
                            aprob = {"accion": f"{project}.{action}", "motivo": f"{motivo} [approval_id={item.approval_id}]"}
                    if not review["allow"]:
                        res = C.fail(req, review["code"], "Sentinel: " + motivo, proveedor=f"{prov}>sentinel", aprobacion=aprob)
                        self._log(req, project, res, {"sentinel": "deny", "motivos": review["motivos"], "flags": review.get("flags", [])})
                        g.note_denial(origen, review["code"])
                        return res
        # --- 7. ejecución aislada
        agent = self.agents[project]
        fut = self._pool.submit(agent.handle, inner, self, owner_authorization)
        try:
            res = fut.result(timeout=self.timeout_s)
        except FutTimeout:
            res = C.fail(req, "timeout", f"{project} no respondió en {self.timeout_s}s", proveedor=f"{prov}>{agent.agent_id}")
        except Exception as exc:  # aislamiento: el fallo de un agente no se propaga
            res = C.fail(req, "internal_error", f"{project}: {type(exc).__name__}: {exc}", proveedor=f"{prov}>{agent.agent_id}")
        res = dict(res, latency_ms=int((time.perf_counter() - t0) * 1000))
        tecnico = res.get("error_code") in ("internal_error", "timeout", "provider_down")
        g.breaker.record(project, not tecnico)
        g.health.record(project, bool(res.get("ok")), res["latency_ms"], res.get("error_code"))
        g.spend.add(project, float(res.get("coste_eur") or 0))
        # --- 8. salida: nunca devolver secretos (las PII se marcan; se redactan si la salida es para un origen externo)
        out_flags = []
        if res.get("ok") and res.get("output") is not None:
            sens = find_sensitive(" ".join(strings(res["output"])))
            if any(k.startswith("secreto:") for k in sens):
                red, _ = redact(res["output"])
                res = dict(res, output=red)
                out_flags.append("salida:secreto_redactado")
            elif sens:
                out_flags.append("salida:pii")
        self._log(req, project, res, {"sentinel_flags": review.get("flags", []), "salida_flags": out_flags})
        return res

    def _review_v2(self, req: dict, review: dict) -> dict:
        """Capas añadidas por Sentinel v2: secretos en la entrada e inyección de prompts."""
        inp = req.get("input")
        sens = find_sensitive(" ".join(strings(inp)))
        secretos = sorted(k for k in sens if k.startswith("secreto:"))
        if secretos:
            return {"allow": False, "code": "unauthorized", "flags": review["flags"],
                    "motivos": [f"la entrada contiene secretos ({', '.join(secretos)}): no se procesan credenciales"]}
        inj = scan_input_for_injection(inp)
        flags = list(review["flags"])
        if inj["senales"]:
            flags.append(f"inyeccion:{inj['fuente']}:{inj['score']}")
        if inj["decision"] == "deny":
            return {"allow": False, "code": "unauthorized", "flags": flags,
                    "motivos": [f"posible inyección de prompt ({', '.join(inj['senales'])})"]}
        if inj["decision"] == "needs_approval":
            return {"allow": False, "code": "needs_approval", "flags": flags,
                    "motivos": [f"contenido externo con instrucciones ({', '.join(inj['senales'])})"]}
        return dict(review, flags=flags)

    def send(self, capability: str, input: dict | list, *, origen: str = "lican_core", destino: str | None = None,
             owner_authorization: Any = None, approval_id: str | None = None, sign: bool = True) -> dict:
        req = C.new_request(capability, input, origen=origen, destino=destino)
        if sign and self.guard.signer.has(origen):
            self.sign(req, origen)
        return self.route(req, owner_authorization=owner_authorization, approval_id=approval_id)

    def aggregate(self, action: str = "estado", *, projects: list[str] | None = None, input: dict | None = None,
                  exclude: tuple[str, ...] = ()) -> dict:
        targets = [p for p in (projects or list(self.agents)) if p not in exclude]
        results = {p: self.send(f"eco.{p}.{action}", input or {}, origen="lican_core", destino=p) for p in targets}
        return {"accion": action, "total": len(targets), "ok": sum(1 for r in results.values() if r["ok"]),
                "fallidos": {p: r["error_code"] for p, r in results.items() if not r["ok"]},
                "resultados": {p: (r["output"] if r["ok"] else {"error_code": r["error_code"], "error_msg": r["error_msg"]})
                               for p, r in results.items()}}

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
