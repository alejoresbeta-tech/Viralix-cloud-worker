"""Comprueba si hay encargos pendientes de VIRALIX (RPC viralix_world_pending_count) sin cargar voz ni montaje.
Solo usa la biblioteca estándar: no hace falta instalar nada."""
from __future__ import annotations

import json
import os
import urllib.request


def main() -> int:
    key = os.environ.get("SUPABASE_SERVICE_KEY", "").strip()
    base = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    if not key or not base:
        print("PENDING=0")
        return 0
    req = urllib.request.Request(
        f"{base}/rest/v1/rpc/viralix_world_pending_count",
        data=b"{}",
        method="POST",
        headers={"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            n = int(json.loads(r.read().decode("utf-8") or "0") or 0)
    except Exception as e:  # nunca se vuelcan cabeceras ni claves
        print(f"Aviso: no se pudo consultar la cola ({type(e).__name__}); se procesará por si acaso.")
        n = 1
    print(f"PENDING={n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
