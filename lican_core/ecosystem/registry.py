"""Registro de proyectos, agentes y vínculos del ecosistema LICAN (orquestador central).

Estados de conexión honestos:
- conectado_local: funciona en este código local con pruebas.
- pendiente_produccion: existe en producción pero el vínculo con LICAN no está desplegado/verificado.
- bloqueado: no se ejecuta sin autorización explícita del propietario.
"""
from __future__ import annotations

from dataclasses import dataclass, field

ESTADOS = ("conectado_local", "pendiente_produccion", "bloqueado")
PROTECTED = frozenset({"eva", "lady_j"})  # nunca enrutables, nunca modificados


@dataclass(frozen=True)
class Project:
    code: str                 # código del proyecto (alineado con ai.projects / cc_project_links cuando existe)
    name: str
    agent_id: str             # agente propio (modo separado)
    role: str
    estado_local: str
    estado_produccion: str
    produccion_refs: tuple[str, ...] = ()
    acciones_bloqueadas: tuple[str, ...] = ()
    notas: str = ""


@dataclass(frozen=True)
class Link:
    origen: str
    destino: str
    tipo: str                 # enruta | agrega | vigila | delega | frontal | agente_de
    estado: str
    evidencia: str


PROJECTS: dict[str, Project] = {p.code: p for p in [
    Project("lican_core", "LICAN (motor / orquestador)", "lican-orquestador", "enruta tareas y agrega resultados",
            "conectado_local", "pendiente_produccion", ("edge lican-cloud (reglas, sin IA)", "lican-cloud-engine v7"),
            notas="Producción responde con reglas (lican_responder_cero_coste), no con IA real."),
    Project("lican_world", "LICAN WORLD", "world-agente", "producto cliente; pide encargos por contrato v2.1",
            "conectado_local", "pendiente_produccion", ("https://lican-world.vercel.app", "ai.world_requests (lican_world_v1)"),
            notas="World→LICAN por cola v2 probada en local; integración del motor la lleva ChatGPT."),
    Project("synaph_chat", "Chat de LICAN (Synaph IA)", "synaph-chat", "puerta de entrada conversacional",
            "conectado_local", "pendiente_produccion", ("https://lican-synaph-ia.vercel.app",),
            notas="Sin IA real: clasifica por palabras clave y enruta; no simula respuestas."),
    Project("agentes_wpp", "Agentes WPP", "wpp-agente", "canal WhatsApp",
            "conectado_local", "pendiente_produccion", ("wpp-ycloud", "wpp-worker-cada-minuto", "lican-skill-wpp"),
            acciones_bloqueadas=("respuesta_auto",), notas="wpp.3 bloqueada. No se envía ningún mensaje desde aquí."),
    Project("agente_youtube", "Agente YouTube", "youtube-agente", "contenidos de vídeo",
            "conectado_local", "pendiente_produccion", ("owner-agenrte-youtube: crons apagados a propósito",),
            acciones_bloqueadas=("publicar",), notas="yt.77 bloqueada; render local con ffmpeg."),
    Project("casa_proffyt", "Casa Proffyt", "casa-proffyt-agente", "holding: vista de grupo y finanzas",
            "conectado_local", "pendiente_produccion", ("casa-proffyt-router", "crons NEXO/ATLAS/PULSE/VECTOR/ALMA/AURA")),
    Project("coldrogas", "Coldrogas Colombia", "coldrogas-agente", "vertical salud/distribución",
            "conectado_local", "pendiente_produccion", ("https://coldrogas-red-colombia.vercel.app/",),
            notas="Auditoría: la web llama a un proyecto pausado."),
    Project("stilrece", "StilRece", "stilrece-agente", "retail / ecommerce",
            "conectado_local", "pendiente_produccion", ("stilrece-worker (crons apagados a propósito)",),
            acciones_bloqueadas=("investigar_producto", "estructura_tienda")),
    Project("sentinel_security", "Sentinel Security", "sentinel", "seguridad: revisa tráfico, riesgos y trading",
            "conectado_local", "pendiente_produccion", ("proyecto de Laboratorio inactivo, 0 agentes",),
            acciones_bloqueadas=("control_riesgos",),
            notas="El cron 'casa-sentinel' de Casa Proffyt es otro componente; no se toca. Cerca del entorno de EVA: no se toca EVA."),
    Project("agente_trading", "Agente Trading", "trading-agente", "trading educativo",
            "conectado_local", "pendiente_produccion", ("trading-kraken (simulación)",),
            acciones_bloqueadas=("senales",), notas="Sin brókeres ni órdenes; trading.signals bloqueada."),
]}

LINKS: list[Link] = [
    *[Link("lican_core", c, "enruta", "conectado_local", "bus.route + pruebas test_ecosystem")
      for c in PROJECTS if c != "lican_core"],
    Link("synaph_chat", "lican_core", "frontal", "conectado_local", "SynaphAgent clasifica y envía al bus"),
    Link("lican_world", "lican_core", "enruta", "conectado_local", "WorldAgent traduce lican.* v2.1 a proyectos"),
    Link("sentinel_security", "sentinel_security", "agente_de", "conectado_local", "agente 'sentinel' del proyecto Sentinel Security"),
    Link("sentinel_security", "lican_core", "vigila", "conectado_local", "revisión previa de cada petición del bus"),
    Link("sentinel_security", "agente_trading", "vigila", "conectado_local", "aprobación obligatoria de peticiones de trading"),
    Link("casa_proffyt", "lican_core", "agrega", "conectado_local", "estado_grupo agrega salud de todos los proyectos"),
    Link("coldrogas", "agentes_wpp", "delega", "conectado_local", "ecosystem_bridges: Coldrogas usa agentes WPP"),
    Link("stilrece", "agentes_wpp", "delega", "pendiente_produccion", "producción: sec_fix_wpp_tienda_stilrece (otra sesión)"),
    Link("agente_youtube", "lican_core", "delega", "conectado_local", "render de short vía creator.render local"),
]


def project(code: str) -> Project | None:
    return PROJECTS.get(code)


def links_for(code: str) -> list[Link]:
    return [l for l in LINKS if code in (l.origen, l.destino)]


def connection_map() -> dict:
    return {"projects": {c: {"name": p.name, "agent": p.agent_id, "local": p.estado_local, "produccion": p.estado_produccion,
                             "bloqueadas": list(p.acciones_bloqueadas), "notas": p.notas} for c, p in PROJECTS.items()},
            "links": [l.__dict__ for l in LINKS], "protegidos_no_enrutables": sorted(PROTECTED)}


assert all(p.estado_local in ESTADOS and p.estado_produccion in ESTADOS for p in PROJECTS.values())
assert not (set(PROJECTS) & PROTECTED)
