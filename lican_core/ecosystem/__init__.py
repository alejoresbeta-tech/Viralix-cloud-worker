"""Ecosistema LICAN unificado: registro, contrato común, agentes por proyecto y bus central (local)."""
from lican_core.ecosystem.agents import ALL_AGENTS, V21_ROUTES, exec_capability, sentinel_review  # noqa: F401
from lican_core.ecosystem.bus import LicanBus  # noqa: F401
from lican_core.ecosystem.registry import LINKS, PROJECTS, PROTECTED, connection_map  # noqa: F401
