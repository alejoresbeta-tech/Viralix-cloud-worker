"""Comprueba si hay encargos pendientes de VIRALIX vía el puente viralix-worker-bridge.

stdout SOLO emite PENDING=<n> (el workflow hace COUNT=${OUT#PENDING=}).
Avisos y errores van a stderr. Solo biblioteca estándar: no hace falta instalar nada.
"""
from __future__ import annotations

import os
import sys

from lican_core.viralix.bridge import BridgeError, pending_count, using_bridge, worker_token


def _legacy_pending() -> int | None:
    """Modo REST legado (service_role) solo si VIRALIX_LEGACY_REST=1 de forma explícita."""
    import json
    import urllib.request

    key = os.environ.get("SUPABASE_SERVICE_KEY", "").strip()
    base = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    if not key or not base:
        print("Aviso: modo legado sin SUPABASE_URL/SUPABASE_SERVICE_KEY; PENDING=0.", file=sys.stderr)
        return 0
    req = urllib.request.Request(
        f"{base}/rest/v1/rpc/viralix_world_pending_count",
        data=b"{}",
        method="POST",
        headers={"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return int(json.loads(r.read().decode("utf-8") or "0") or 0)
    except Exception as e:  # nunca se vuelcan cabeceras ni claves
        print(f"Aviso: no se pudo consultar la cola ({type(e).__name__}); se procesará por si acaso.", file=sys.stderr)
        return 1


def main() -> int:
    n = 0
    try:
        if os.environ.get("VIRALIX_LEGACY_REST", "").strip() == "1" and not using_bridge():
            n = int(_legacy_pending() or 0)
        elif not worker_token():
            print("Aviso: VIRALIX_WORKER_TOKEN no configurado; PENDING=0.", file=sys.stderr)
            n = 0
        else:
            n = pending_count()
    except BridgeError as e:
        print(f"Aviso: no se pudo consultar la cola ({e}); se procesará por si acaso.", file=sys.stderr)
        n = 1
    except Exception as e:  # nunca se vuelcan cabeceras ni claves
        print(f"Aviso: no se pudo consultar la cola ({type(e).__name__}); se procesará por si acaso.", file=sys.stderr)
        n = 1
    print(f"PENDING={n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
