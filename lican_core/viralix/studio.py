"""VIRALIX Studio Pro · orquestación de los 12 departamentos sobre el motor Synaph.

A Dirección creativa · B Imagen · C Vídeo · D Personajes · E Escenarios/universos · F Storyboard
G Voz y audio · H Montaje · I Control de calidad · J YouTube y redes · K Analítica · L Proyectos/versiones/entregas
"""
from __future__ import annotations

import math
import re
import time
from pathlib import Path
from typing import Any

from lican_core.cost_controller import CostController
from lican_core.media.providers import Job, registry
from lican_core.media.router import MediaPolicy, Requirements, run_with_policy, select
from lican_core.viralix import assembly, qa
from lican_core.viralix.store import StudioStore, event, new_id, now

CREDITOS_POR_USD = 100          # 1 crédito = 0,01 USD de coste real de proveedor (pendiente de decisión comercial)
FORMATOS = ("16:9", "9:16", "1:1")
TIPOS_REF = ("personaje", "escenario", "universo", "utileria", "estilo")
ESTADOS_PROYECTO = ("borrador", "storyboard", "produccion", "qa", "bloqueado", "terminado", "entregado")


class StudioError(ValueError):
    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code


def _req(cond: bool, msg: str, code: str = "invalid_input") -> None:
    if not cond:
        raise StudioError(code, msg)


class Studio:
    def __init__(self, store: StudioStore, policy: MediaPolicy | None = None, adapters: dict | None = None) -> None:
        self.store = store
        self.policy = policy or MediaPolicy()
        self.adapters = adapters or registry()
        self.cost = CostController()

    # ------------------------------------------------------------ L · proyecto
    def crear_proyecto(self, tenant: str, encargo: dict, *, world_request_id: str | None = None) -> dict:
        titulo = str(encargo.get("titulo") or "").strip()
        _req(1 <= len(titulo) <= 120, "titulo 1-120 caracteres")
        fmt = encargo.get("formato", "16:9")
        _req(fmt in FORMATOS, f"formato debe ser uno de {FORMATOS}")
        tipo = encargo.get("tipo", "video_youtube")
        _req(tipo in ("video_youtube", "short", "reel", "tiktok", "anuncio", "cortometraje", "serie_episodio"), "tipo no admitido")
        p = {"id": new_id("prj"), "tenant": tenant, "world_request_id": world_request_id, "marca": "VIRALIX IA",
             "titulo": titulo, "descripcion": str(encargo.get("descripcion", ""))[:5000], "tipo": tipo, "formato": fmt,
             "idioma": encargo.get("idioma", "es"), "comercial": bool(encargo.get("comercial", True)),
             "requiere_voz": bool(encargo.get("requiere_voz", False)), "creado_para_ninos": bool(encargo.get("creado_para_ninos", False)),
             "min_lado": int(encargo.get("min_lado", 720)), "etiquetas": list(encargo.get("etiquetas", []))[:30],
             "serie": encargo.get("serie"), "episodio": encargo.get("episodio"),
             "estado": "borrador", "escenas": [], "montajes": [], "qa_final": None, "entregables": None,
             "coste_total_usd": 0.0, "creditos_total": 0, "publicacion": {"publicado": False, "aprobada": False},
             "creado_en": now(), "eventos": []}
        event(p, "proyecto_creado", origen="world" if world_request_id else "directo")
        return self.store.save_project(p)

    def _get(self, tenant: str, pid: str) -> dict:
        p = self.store.get_project(tenant, pid)
        _req(p is not None, "proyecto no encontrado en este tenant", "unauthorized")
        return p  # type: ignore[return-value]

    # ------------------------------------------------------------ D/E · biblioteca persistente
    def registrar_referencia(self, tenant: str, datos: dict) -> dict:
        tipo = datos.get("tipo")
        _req(tipo in TIPOS_REF, f"tipo de referencia: {TIPOS_REF}")
        nombre = str(datos.get("nombre") or "").strip()
        _req(1 <= len(nombre) <= 80, "nombre 1-80")
        imgs = [str(i) for i in datos.get("imagenes", [])]
        for i in imgs:
            _req(not re.match(r"^[a-z]+://", i) and Path(i).is_file(), f"imagen de referencia no encontrada (solo rutas locales/almacenamiento privado): {i}")
        _req(datos.get("derechos") in ("propios", "licenciados", "generados_con_licencia_comercial"),
             "derechos obligatorio: propios | licenciados | generados_con_licencia_comercial")
        ref = {"id": datos.get("id") or new_id(tipo[:3]), "tipo": tipo, "nombre": nombre,
               "descripcion": str(datos.get("descripcion", ""))[:2000], "imagenes": imgs,
               "vestuario": datos.get("vestuario"), "personalidad": datos.get("personalidad"),
               "voz": datos.get("voz"), "iluminacion": datos.get("iluminacion"), "paleta": datos.get("paleta"),
               "reglas_continuidad": list(datos.get("reglas_continuidad", [])), "derechos": datos["derechos"],
               "version": int(datos.get("version", 1)), "creado_en": now()}
        return self.store.put_reference(tenant, ref)

    # ------------------------------------------------------------ F · storyboard por planos
    def cargar_storyboard(self, tenant: str, pid: str, escenas: list[dict]) -> dict:
        p = self._get(tenant, pid)
        _req(isinstance(escenas, list) and 1 <= len(escenas) <= 60, "1-60 escenas")
        lib = self.store.library(tenant)
        out, n_pl = [], 0
        for ei, e in enumerate(escenas, 1):
            esc_id = e.get("escenario")
            _req(esc_id is None or esc_id in lib, f"escena {ei}: escenario {esc_id} no está en la biblioteca")
            planos = e.get("planos") or []
            _req(1 <= len(planos) <= 40, f"escena {ei}: 1-40 planos")
            esc = {"id": new_id("esc"), "numero": ei, "titulo": str(e.get("titulo", f"Escena {ei}"))[:120], "escenario": esc_id,
                   "iluminacion": e.get("iluminacion"), "hora": e.get("hora"), "planos": []}
            for pi, pl in enumerate(planos, 1):
                d = float(pl.get("duracion_s", 5))
                _req(1 <= d <= 30, f"escena {ei} plano {pi}: duracion_s 1-30")
                for c in pl.get("personajes", []):
                    _req(c in lib and lib[c]["tipo"] == "personaje", f"plano {ei}.{pi}: personaje {c} no registrado")
                _req(bool(str(pl.get("descripcion", "")).strip()), f"plano {ei}.{pi}: falta descripcion")
                n_pl += 1
                esc["planos"].append({"id": new_id("pln"), "escena_id": esc["id"], "numero": n_pl,
                                      "descripcion": str(pl["descripcion"])[:2000], "camara": pl.get("camara", "plano medio"),
                                      "movimiento": pl.get("movimiento", "estático"), "duracion_s": d,
                                      "personajes": list(pl.get("personajes", [])), "dialogo": pl.get("dialogo"),
                                      "textos_pantalla": pl.get("textos_pantalla"), "continuidad": pl.get("continuidad") or {},
                                      "versiones": [], "version_activa": None, "voz": None, "qa": [], "estado": "planificado"})
            out.append(esc)
        p["escenas"] = out
        p["estado"] = "storyboard"
        event(p, "storyboard_cargado", escenas=len(out), planos=n_pl)
        return self.store.save_project(p)

    def dirigir_con_ia(self, tenant: str, pid: str) -> dict:
        """A · Dirección creativa automática: requiere un proveedor LLM conectado en LICAN. No se simula."""
        from lican_core.connectors.groq_free import GroqFreeConnector  # conector existente del motor
        try:
            conn = GroqFreeConnector()
            ready = bool(getattr(conn, "configured", lambda: False)())
        except Exception:
            ready = False
        return {"ok": False, "error": "not_integrated",
                "detalle": "Dirección creativa con IA requiere un proveedor LLM conectado (p. ej. Groq gratuito con GROQ_API_KEY). "
                           "Mientras tanto se acepta storyboard aportado por el cliente o el equipo.", "llm_configurado": ready}

    # ------------------------------------------------------------ prompt maestro (plantilla determinista, no IA)
    @staticmethod
    def prompt_plano(p: dict, esc: dict, pl: dict, lib: dict) -> tuple[str, list[str]]:
        partes, refs = [], []
        for c in pl["personajes"]:
            r = lib[c]
            partes.append(f"Personaje «{r['nombre']}»: {r['descripcion']}" + (f"; vestuario: {r['vestuario']}" if r.get("vestuario") else ""))
            refs += r["imagenes"][:3]
        if esc.get("escenario"):
            e = lib[esc["escenario"]]
            partes.append(f"Escenario «{e['nombre']}»: {e['descripcion']}" + (f"; iluminación: {e.get('iluminacion')}" if e.get("iluminacion") else ""))
            refs += e["imagenes"][:2]
        for s in (r for r in lib.values() if r["tipo"] == "estilo"):
            partes.append(f"Estilo: {s['descripcion']}")
        partes.append(f"Acción: {pl['descripcion']}. Cámara: {pl['camara']}, movimiento: {pl['movimiento']}. Duración {pl['duracion_s']} s.")
        if esc.get("iluminacion"):
            partes.append(f"Iluminación de la escena: {esc['iluminacion']}.")
        partes.append("Hiperrealismo cinematográfico, anatomía correcta, física natural, continuidad con el plano anterior.")
        return " ".join(partes), refs

    def _find(self, p: dict, plano_id: str) -> tuple[dict, dict, dict | None]:
        prev = None
        for e in p["escenas"]:
            for pl in e["planos"]:
                if pl["id"] == plano_id:
                    return e, pl, prev
                prev = pl
        raise StudioError("invalid_input", "plano no encontrado")

    # ------------------------------------------------------------ C · generar / regenerar un plano concreto
    def generar_plano(self, tenant: str, pid: str, plano_id: str, *, motivo: str = "inicial", tenant_ctx: Any = None,
                      paid_approval: dict | None = None, params: dict | None = None) -> dict:
        p = self._get(tenant, pid)
        esc, pl, _ = self._find(p, plano_id)
        lib = self.store.library(tenant)
        prompt, refs = self.prompt_plano(p, esc, pl, lib)
        res_p = 1080 if p["min_lado"] >= 1080 else 720
        req = Requirements(kind="video", duration_s=pl["duracion_s"], resolution_p=res_p, reference_images=len(refs),
                           needs_image_to_video=bool(refs))
        sel = select(req, self.policy, self.adapters)
        if sel["ok"] and self.adapters[sel["provider"]].paid:
            est = self.adapters[sel["provider"]].estimate_cost_usd(Job("video", prompt, pl["duracion_s"], res_p))
            if tenant_ctx is None:
                raise StudioError("needs_approval", "proveedor de pago sin contexto de créditos del tenant")
            ok, why = self.cost.check(tenant_ctx, est * CREDITOS_POR_USD)
            _req(ok, f"créditos: {why}", "quota_exceeded")
        n = len(pl["versiones"]) + 1
        job = Job(kind="video", prompt=prompt, duration_s=pl["duracion_s"], resolution_p=res_p, aspect=p["formato"],
                  references=refs, first_frame=refs[0] if refs else None,
                  output_dir=str(self.store.root / tenant / "medios" / pid / "tomas"), name=f"{pl['id']}_v{n}",
                  params=dict(params or {}))
        t0 = time.perf_counter()
        r = run_with_policy(job, req, self.policy, paid_approval=paid_approval, adapters=self.adapters)
        lat = int((time.perf_counter() - t0) * 1000)
        toma = {"id": new_id("tma"), "n": n, "motivo": motivo, "prompt": prompt, "referencias": refs, "creado_en": now(),
                "intentos": r.get("intentos", []), "candidatos": r.get("candidatos", []), "latencia_ms": lat}
        if r["ok"]:
            res = r["result"]
            cost = round(res.cost_usd, 4)
            toma.update({"proveedor": res.provider, "modelo": res.model, "salida": res.output_path, "coste_usd": cost,
                         "creditos": math.ceil(cost * CREDITOS_POR_USD), "error": None, "ai_generated": res.ai_generated,
                         "synthetic_test": res.synthetic_test, "licencia": res.license, "tipo": "video", "estado": "generada"})
            pl["versiones"].append(toma)
            pl["version_activa"] = toma["id"]
            pl["estado"] = "generado"
            p["coste_total_usd"] = round(p["coste_total_usd"] + cost, 4)
            p["creditos_total"] += toma["creditos"]
            p["estado"] = "produccion"
        else:
            toma.update({"proveedor": None, "salida": None, "coste_usd": 0, "creditos": 0, "error": r["error"],
                         "detalle": r.get("detalle"), "estado": "fallida"})
            pl["versiones"].append(toma)
        event(p, "toma", plano=pl["id"], toma=toma["id"], ok=r["ok"], proveedor=toma.get("proveedor"), motivo=motivo,
              coste_usd=toma["coste_usd"], latencia_ms=lat, error=toma.get("error"))
        self.store.save_project(p)
        return {"ok": r["ok"], "plano": pl["id"], "toma": toma}

    def subir_toma_cliente(self, tenant: str, pid: str, plano_id: str, archivo: str, *, derechos: str, motivo: str = "material_cliente") -> dict:
        """Toma aportada por el cliente (rodaje propio / material licenciado). No es generación IA."""
        _req(derechos in ("propios", "licenciados"), "derechos: propios | licenciados")
        _req(not re.match(r"^[a-z]+://", archivo) and Path(archivo).is_file(), "archivo local no encontrado")
        p = self._get(tenant, pid)
        _, pl, _ = self._find(p, plano_id)
        toma = {"id": new_id("tma"), "n": len(pl["versiones"]) + 1, "motivo": motivo, "prompt": None, "referencias": [],
                "proveedor": "material_cliente", "modelo": None, "salida": archivo, "coste_usd": 0.0, "creditos": 0,
                "latencia_ms": 0, "error": None, "ai_generated": False, "synthetic_test": False, "tipo": "video",
                "licencia": f"{derechos} (declarado por el cliente)", "estado": "generada", "creado_en": now(), "intentos": []}
        pl["versiones"].append(toma)
        pl["version_activa"] = toma["id"]
        pl["estado"] = "generado"
        p["estado"] = "produccion"
        event(p, "toma", plano=plano_id, toma=toma["id"], ok=True, proveedor="material_cliente", motivo=motivo, coste_usd=0, latencia_ms=0)
        self.store.save_project(p)
        return {"ok": True, "plano": plano_id, "toma": toma}

    def regenerar_plano(self, tenant: str, pid: str, plano_id: str, motivo: str, **kw: Any) -> dict:
        """Regenera SOLO ese plano: nueva versión; el resto de planos y sus tomas quedan intactos."""
        _req(bool(motivo), "motivo obligatorio")
        return self.generar_plano(tenant, pid, plano_id, motivo=f"regeneracion: {motivo}", **kw)

    def activar_version(self, tenant: str, pid: str, plano_id: str, toma_id: str) -> dict:
        p = self._get(tenant, pid)
        _, pl, _ = self._find(p, plano_id)
        _req(any(v["id"] == toma_id and v.get("salida") for v in pl["versiones"]), "toma no válida")
        pl["version_activa"] = toma_id
        pl["estado"] = "generado"
        event(p, "version_activada", plano=plano_id, toma=toma_id)
        return self.store.save_project(p)

    # ------------------------------------------------------------ G · voz
    def generar_voz(self, tenant: str, pid: str, plano_id: str, *, paid_approval: dict | None = None) -> dict:
        p = self._get(tenant, pid)
        _, pl, _ = self._find(p, plano_id)
        _req(bool(pl.get("dialogo")), "el plano no tiene diálogo")
        lib = self.store.library(tenant)
        voice_id = None
        for c in pl["personajes"]:
            voice_id = ((lib.get(c) or {}).get("voz") or {}).get("voice_id") or voice_id
        req = Requirements(kind="voice", duration_s=pl["duracion_s"], priority="quality")
        job = Job(kind="voice", prompt="", text=pl["dialogo"], voice_id=voice_id, language=p["idioma"],
                  output_dir=str(self.store.root / tenant / "medios" / pid / "voz"), name=f"{pl['id']}_voz")
        r = run_with_policy(job, req, self.policy, paid_approval=paid_approval, adapters=self.adapters)
        if not r["ok"]:
            event(p, "voz", plano=plano_id, ok=False, error=r["error"])
            self.store.save_project(p)
            return {"ok": False, "error": r["error"], "detalle": r.get("detalle"), "intentos": r.get("intentos")}
        res = r["result"]
        d = qa.probe(res.output_path)["duration_s"]
        pl["voz"] = {"archivo": res.output_path, "proveedor": res.provider, "modelo": res.model, "duracion_s": d,
                     "licencia": res.license, "ai_generated": res.ai_generated, "synthetic_test": res.synthetic_test,
                     "coste_usd": res.cost_usd, "latencia_ms": res.latency_ms}
        p["coste_total_usd"] = round(p["coste_total_usd"] + res.cost_usd, 4)
        event(p, "voz", plano=plano_id, ok=True, proveedor=res.provider, duracion_s=d, latencia_ms=res.latency_ms)
        self.store.save_project(p)
        return {"ok": True, "voz": pl["voz"]}

    # ------------------------------------------------------------ I · control de calidad
    def revisar_plano(self, tenant: str, pid: str, plano_id: str) -> dict:
        p = self._get(tenant, pid)
        _, pl, prev = self._find(p, plano_id)
        tk = next((v for v in pl["versiones"] if v["id"] == pl.get("version_activa")), None)
        _req(tk is not None, "el plano no tiene toma activa")
        prev_tk = next((v for v in (prev or {}).get("versiones", []) if v["id"] == (prev or {}).get("version_activa")), None)
        rep = qa.review_shot(pl, tk, project=p, prev=prev, prev_toma=prev_tk, library=self.store.library(tenant))
        rep.update({"id": new_id("qa"), "creado_en": now(), "tipo": "automatica"})
        pl["qa"].append(rep)
        pl["estado"] = "qa_bloqueado" if rep["bloqueante"] else "qa_ok"
        event(p, "qa_plano", plano=plano_id, bloqueante=rep["bloqueante"], motivos=rep["motivos_bloqueo"])
        self.store.save_project(p)
        return rep

    def decision_humana(self, tenant: str, pid: str, plano_id: str, *, decision: str, revisor: str,
                        checks: dict[str, str] | None = None, nota: str = "") -> dict:
        """Aprobar / rechazar / regenerar un plano concreto. Aprobar exige QA automática sin bloqueantes
        y los controles humanos (identidad, anatomía, movimiento) marcados como aprobados."""
        _req(decision in ("aprobar", "rechazar", "regenerar"), "decision: aprobar | rechazar | regenerar")
        _req(bool(revisor.strip()), "revisor obligatorio")
        p = self._get(tenant, pid)
        _, pl, _ = self._find(p, plano_id)
        _req(bool(pl["qa"]), "primero ejecuta la QA automática del plano")
        last = pl["qa"][-1]
        _req(last["toma_id"] == pl.get("version_activa"), "la última QA no corresponde a la toma activa; vuelve a revisar")
        for k, v in (checks or {}).items():
            _req(k in last["revision_humana"] and v in ("aprobado", "rechazado"), f"control humano no válido: {k}={v}")
            last["revision_humana"][k] = v
        auto_bl = [i for i in last["automatico"] if i["severidad"] == "bloqueante"]
        if decision == "aprobar":
            pend = [k for k, v in last["revision_humana"].items() if v != "aprobado"]
            if auto_bl or pend:
                self.store.save_project(p)
                return {"ok": False, "error": "no_aprobable", "bloqueantes": [i["codigo"] for i in auto_bl],
                        "controles_humanos_pendientes": pend}
            pl["estado"] = "aprobado"
            last["bloqueante"] = False
        elif decision == "rechazar":
            pl["estado"] = "rechazado"
        else:
            pl["estado"] = "regenerar"
        last.setdefault("decisiones", []).append({"decision": decision, "revisor": revisor, "nota": nota, "ts": now()})
        event(p, "decision_plano", plano=plano_id, decision=decision, revisor=revisor)
        self.store.save_project(p)
        return {"ok": True, "estado_plano": pl["estado"]}

    # ------------------------------------------------------------ H · montaje + QA final
    def montar(self, tenant: str, pid: str, **opts: Any) -> dict:
        p = self._get(tenant, pid)
        planos = [pl for e in p["escenas"] for pl in e["planos"]]
        _req(bool(planos), "sin planos")
        n = len(p["montajes"]) + 1
        out = self.store.root / tenant / "medios" / pid / f"montaje_v{n}"
        r = assembly.assemble(p, out, **opts)
        if not r["ok"]:
            event(p, "montaje", ok=False, error=r["error"])
            self.store.save_project(p)
            return r
        shots_ok = all(pl["estado"] == "aprobado" for pl in planos)
        rep = qa.review_final(r["archivo"], p, shots_ok)
        m = {"id": new_id("mnt"), "n": n, **r, "qa": rep, "creado_en": now()}
        p["montajes"].append(m)
        p["qa_final"] = rep
        p["estado"] = "terminado" if not rep["bloqueante"] else "bloqueado"
        event(p, "montaje", ok=True, version=n, bloqueante=rep["bloqueante"], motivos=rep["motivos_bloqueo"])
        self.store.save_project(p)
        return {"ok": True, "montaje": m, "estado_proyecto": p["estado"]}

    # ------------------------------------------------------------ L · estado y entregables
    def estado(self, tenant: str, pid: str) -> dict:
        p = self._get(tenant, pid)
        planos = [pl for e in p["escenas"] for pl in e["planos"]]
        return {"id": p["id"], "titulo": p["titulo"], "estado": p["estado"], "formato": p["formato"],
                "planos": [{"id": pl["id"], "numero": pl["numero"], "estado": pl["estado"], "versiones": len(pl["versiones"]),
                            "proveedor": next((v.get("proveedor") for v in pl["versiones"] if v["id"] == pl.get("version_activa")), None)}
                           for pl in planos],
                "coste_total_usd": p["coste_total_usd"], "creditos_total": p["creditos_total"],
                "qa_final": p["qa_final"] and {"bloqueante": p["qa_final"]["bloqueante"], "motivos": p["qa_final"]["motivos_bloqueo"]},
                "publicacion": p["publicacion"]}

    def entregables(self, tenant: str, pid: str) -> dict:
        p = self._get(tenant, pid)
        if p["estado"] != "terminado" or not p["montajes"]:
            return {"ok": False, "error": "no_terminado", "estado": p["estado"],
                    "motivos": (p["qa_final"] or {}).get("motivos_bloqueo", ["sin_montaje"])}
        m = p["montajes"][-1]
        return {"ok": True, "video": m["archivo"], "subtitulos": m["srt"], "miniatura": m["miniatura"], "metadatos": m["metadatos"],
                "nota": "En producción se servirán con URL firmada del almacenamiento privado (no públicas)."}

    # ------------------------------------------------------------ J · YouTube y redes (nunca publica sin aprobación)
    def preparar_publicacion(self, tenant: str, pid: str, plataforma: str = "youtube", *, owner_authorization: Any = None) -> dict:
        p = self._get(tenant, pid)
        _req(plataforma in ("youtube", "instagram", "facebook", "tiktok"), "plataforma no admitida")
        if p["estado"] != "terminado":
            return {"ok": False, "error": "no_terminado", "detalle": "QA final con bloqueantes o sin montaje: no se prepara publicación"}
        if plataforma != "youtube":
            return {"ok": False, "error": "not_integrated", "detalle": f"{plataforma}: conector no configurado en LICAN (ver matriz)"}
        from lican_core.ecosystem.agents import exec_capability   # reutiliza yt.77 (restringida) sin duplicarla
        m = p["montajes"][-1]
        r = exec_capability("yt.77", {"video_path": m["archivo"], "title": p["titulo"][:100], "description": p["descripcion"][:4900],
                                      "tags": p["etiquetas"], "privacy": "private", "made_for_kids": p["creado_para_ninos"]},
                            owner_authorization)
        event(p, "publicacion_preparada", plataforma=plataforma, ok=bool(r.get("ok")), error=r.get("error"))
        self.store.save_project(p)
        return r

    # ------------------------------------------------------------ K · analítica
    def analitica(self, tenant: str, pid: str) -> dict:
        self._get(tenant, pid)
        return {"ok": False, "error": "not_integrated",
                "detalle": "YouTube Analytics requiere OAuth del canal verificado en LICAN; hoy no hay métricas reales que mostrar (no se inventan)."}
