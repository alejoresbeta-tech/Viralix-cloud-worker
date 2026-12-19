"""Worker de la cola WORLD para VIRALIX (lican.creator.video). NO arranca nada por sí solo.

Flujo por ciclo:  liberar atascadas → reclamar SOLO lican.creator.video → procesar con el bus LICAN → cerrar.
 * Reclamar/cerrar/liberar usan las funciones de la migración 032 (ai.world_claim_capacidad / world_cerrar / world_liberar_atascadas).
 * El `output` solo contiene rutas de almacenamiento (bucket privado viralix-privado), nunca URLs firmadas ni rutas locales:
   la URL firmada se genera al consultar (fuera de este worker).
 * Coste 0 €: nunca se envía coste_eur; los créditos son cuota interna. Los proveedores de pago los decide el router (sin respaldo automático).
 * Secretos solo por variables de entorno; nunca se imprimen.
Transportes:  "pg"   → conexión directa/pooler con el rol de mínimo privilegio (033) — recomendado, necesita psycopg.
              "rest" → API REST con la clave service_role + envolturas 034 (el esquema `ai` no está expuesto por la API).
Arranque seguro: exige VIRALIX_WORKER_ENABLED=1.
"""
from __future__ import annotations

import argparse
import logging
import mimetypes
import os
import re
import socket
import sys
import time
from pathlib import Path
from typing import Any, Protocol

from lican_core.ecosystem.bus import LicanBus
from lican_core.viralix.world_bridge import CAPABILITY, process_world_row

log = logging.getLogger("viralix.worker")
CAPS = [CAPABILITY]
BUCKET = "viralix-privado"
ERROR_CODES = {"not_integrated", "unauthorized", "invalid_input", "rate_limited", "provider_down", "timeout", "needs_approval",
               "quota_exceeded", "schema_mismatch", "internal_error"}
_SIGNED = re.compile(r"(/object/sign/|[?&]token=|x-amz-signature)", re.I)
_PATH_KEYS = ("video", "subtitulos", "miniatura", "archivo", "srt", "thumbnail", "path")


# ------------------------------------------------------------------ transportes
class Queue(Protocol):
    def claim(self, worker: str, caps: list[str], n: int) -> list[dict]: ...
    def close(self, rid: str, worker: str, estado: str, *, output: dict | None, error_code: str | None, error_msg: str | None,
              uso_creditos: int, proveedor: str | None, latency_ms: int | None, aprobacion: dict | None) -> dict: ...
    def release(self, minutes: int, max_intentos: int, caps: list[str]) -> dict: ...


class PgQueue:
    """Transporte directo a Postgres (pooler en modo sesión, rol viralix_worker). Requiere `pip install psycopg[binary]`."""

    def __init__(self, dsn: str | None = None, conn: Any = None):
        if conn is None:
            import psycopg
            from psycopg.rows import dict_row
            conn = psycopg.connect(dsn or os.environ["VIRALIX_DATABASE_URL"], autocommit=True, row_factory=dict_row)
        self.conn = conn

    def claim(self, worker, caps, n):
        with self.conn.cursor() as cur:
            cur.execute("select * from ai.world_claim_capacidad(%s, %s, %s)", (worker, caps, n))
            return list(cur.fetchall())

    def close(self, rid, worker, estado, *, output, error_code, error_msg, uso_creditos, proveedor, latency_ms, aprobacion):
        from psycopg.types.json import Jsonb
        with self.conn.cursor() as cur:
            cur.execute("select ai.world_cerrar(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) as r",
                        (rid, worker, estado, Jsonb(output) if output is not None else None, error_code, error_msg, uso_creditos,
                         proveedor, latency_ms, Jsonb(aprobacion) if aprobacion is not None else None))
            return cur.fetchone()["r"]

    def release(self, minutes, max_intentos, caps):
        with self.conn.cursor() as cur:
            cur.execute("select ai.world_liberar_atascadas(%s, %s, %s) as r", (minutes, max_intentos, caps))
            return cur.fetchone()["r"]


class RestQueue:
    """Transporte REST (PostgREST) con la clave service_role; requiere las envolturas de la migración 034."""

    def __init__(self, url: str | None = None, key: str | None = None, client: Any = None):
        import httpx
        self.base = (url or os.environ["SUPABASE_URL"]).rstrip("/")
        k = key or os.environ["SUPABASE_SERVICE_KEY"]
        self.client = client or httpx.Client(timeout=30)
        self._h = {"apikey": k, "Authorization": f"Bearer {k}", "Content-Type": "application/json"}

    def _rpc(self, fn: str, body: dict) -> Any:
        r = self.client.post(f"{self.base}/rest/v1/rpc/{fn}", headers=self._h, json=body)
        if r.status_code >= 300:
            raise RuntimeError(f"rpc {fn} -> HTTP {r.status_code}")      # nunca se vuelca el cuerpo ni las cabeceras
        return r.json()

    def claim(self, worker, caps, n):
        return self._rpc("viralix_world_claim", {"p_worker": worker, "p_capabilities": caps, "p_n": n}) or []

    def close(self, rid, worker, estado, *, output, error_code, error_msg, uso_creditos, proveedor, latency_ms, aprobacion):
        return self._rpc("viralix_world_cerrar", {"p_id": rid, "p_worker": worker, "p_estado": estado, "p_output": output,
                         "p_error_code": error_code, "p_error_msg": error_msg, "p_uso_creditos": uso_creditos, "p_proveedor": proveedor,
                         "p_latency_ms": latency_ms, "p_aprobacion": aprobacion})

    def release(self, minutes, max_intentos, caps):
        return self._rpc("viralix_world_liberar", {"p_minutes": minutes, "p_max_intentos": max_intentos, "p_capabilities": caps})


# ------------------------------------------------------------------ almacenamiento privado
class Uploader(Protocol):
    def upload(self, local: Path, bucket_path: str) -> bool: ...


class RestStorageUploader:
    """Sube a Storage (bucket privado) por REST. Solo devuelve rutas; no genera URLs."""

    def __init__(self, url: str | None = None, key: str | None = None, client: Any = None):
        import httpx
        self.base = (url or os.environ["SUPABASE_URL"]).rstrip("/")
        k = key or os.environ["SUPABASE_SERVICE_KEY"]
        self.client = client or httpx.Client(timeout=600)
        self._h = {"apikey": k, "Authorization": f"Bearer {k}"}

    def upload(self, local: Path, bucket_path: str) -> bool:
        ctype = mimetypes.guess_type(str(local))[0] or "application/octet-stream"
        r = self.client.post(f"{self.base}/storage/v1/object/{BUCKET}/{bucket_path}", content=local.read_bytes(),
                             headers={**self._h, "Content-Type": ctype, "x-upsert": "true"})
        return r.status_code < 300


def sanear_output(output: Any, tenant: str, request_id: str, uploader: Uploader | None) -> Any:
    """Deja el output apto para la cola: rutas del bucket privado, sin rutas locales ni URLs firmadas."""
    flags = {"omitido": False}

    def conv(v: Any, key: str = "") -> Any:
        if isinstance(v, dict):
            return {k: conv(x, k) for k, x in v.items()}
        if isinstance(v, list):
            return [conv(x, key) for x in v]
        if isinstance(v, str):
            if _SIGNED.search(v):
                flags["omitido"] = True
                return None
            if v.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", v):          # ruta local
                p = Path(v)
                if uploader is not None and p.is_file():
                    dest = f"{tenant}/{request_id}/{p.name}"
                    if uploader.upload(p, dest):
                        return f"{BUCKET}/{dest}"
                flags["omitido"] = True
                return None
        return v

    res = conv(output)
    if flags["omitido"] and isinstance(res, dict):
        res["almacenamiento"] = "ruta_local_no_subida" if uploader is None else "subida_no_confirmada"
    return res


# ------------------------------------------------------------------ ciclo
def _patch_to_close(patch: dict, row: dict, uploader: Uploader | None) -> dict:
    estado = patch["estado"] if patch["estado"] in ("ok", "error", "needs_approval") else "error"
    code = patch.get("error_code")
    out = patch.get("output")
    if estado == "ok":
        code = None
        out = sanear_output(out if out is not None else {}, str(row.get("tenant")), str(row["id"]), uploader)
    else:
        if code not in ERROR_CODES:
            code = "needs_approval" if estado == "needs_approval" else "internal_error"
        out = sanear_output(out, str(row.get("tenant")), str(row["id"]), uploader) if out is not None else None
    return dict(estado=estado, output=out, error_code=code, error_msg=(patch.get("error_msg") or None),
                uso_creditos=max(0, int(patch.get("uso_creditos") or 0)) if estado == "ok" else 0,
                proveedor=patch.get("proveedor"), latency_ms=patch.get("latency_ms"), aprobacion=patch.get("aprobacion"))


def run_once(queue: Queue, bus: LicanBus, *, worker_id: str, n: int = 3, release_minutes: int = 30, max_intentos: int = 3,
             uploader: Uploader | None = None) -> dict:
    resumen = {"liberadas": None, "reclamadas": 0, "ok": 0, "error": 0, "needs_approval": 0, "cierre_fallido": 0}
    try:
        resumen["liberadas"] = queue.release(release_minutes, max_intentos, CAPS)
    except Exception as e:                                   # liberar no debe impedir procesar
        log.warning("liberar atascadas falló: %s", type(e).__name__)
    rows = queue.claim(worker_id, CAPS, n)
    resumen["reclamadas"] = len(rows)
    for row in rows:
        rid = str(row["id"])
        try:
            patch = process_world_row(bus, row)
            c = _patch_to_close(patch, row, uploader)
        except Exception as e:                               # un fallo no deja la petición atascada
            log.error("petición %s: error interno %s", rid, type(e).__name__)
            c = dict(estado="error", output=None, error_code="internal_error", error_msg="Error interno del worker VIRALIX",
                     uso_creditos=0, proveedor="lican:viralix_worker", latency_ms=None, aprobacion=None)
        try:
            r = queue.close(rid, worker_id, c["estado"], **{k: v for k, v in c.items() if k != "estado"})
            if not r.get("cerrada"):
                resumen["cierre_fallido"] += 1
                log.warning("petición %s no se pudo cerrar (%s)", rid, r.get("motivo"))
            else:
                resumen[c["estado"]] += 1
        except Exception as e:
            resumen["cierre_fallido"] += 1                   # quedará 'procesando' y la liberará world_liberar_atascadas
            log.error("petición %s: cierre falló %s", rid, type(e).__name__)
    return resumen


def build_from_env() -> tuple[Queue, Uploader | None]:
    transport = os.environ.get("VIRALIX_QUEUE_TRANSPORT", "pg")
    if transport == "pg":
        q = PgQueue()
        if os.environ.get("VIRALIX_STORE", "postgres").lower() != "json":   # proyectos en Supabase (035) por la misma conexión
            from lican_core.media.router import MediaPolicy
            from lican_core.viralix import bus_entry
            from lican_core.viralix.store_pg import PgStudioStore
            from lican_core.viralix.studio import Studio
            bus_entry.set_studio(Studio(PgStudioStore(conn=q.conn), MediaPolicy()))
        return q, (RestStorageUploader() if os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_KEY") else None)
    if transport == "rest":
        return RestQueue(), RestStorageUploader()
    raise SystemExit("VIRALIX_QUEUE_TRANSPORT debe ser 'pg' o 'rest'")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Worker VIRALIX de la cola WORLD")
    ap.add_argument("--once", action="store_true", help="un solo ciclo y salir (GitHub Actions / cron)")
    ap.add_argument("--interval", type=int, default=60, help="segundos entre ciclos en modo continuo")
    ap.add_argument("--batch", type=int, default=3)
    ap.add_argument("--release-minutes", type=int, default=30, help="debe superar la duración máxima de un trabajo")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if os.environ.get("VIRALIX_WORKER_ENABLED") != "1":
        print("VIRALIX_WORKER_ENABLED no es 1: el worker no arranca (seguridad).", file=sys.stderr)
        return 2
    wid = os.environ.get("VIRALIX_WORKER_ID") or f"viralix-{socket.gethostname()}-{os.getpid()}"
    queue, uploader = build_from_env()
    bus = LicanBus(audit_path=Path(os.environ.get("VIRALIX_AUDIT_PATH", "/tmp/viralix-audit.jsonl")))
    stop_file = Path(os.environ["VIRALIX_STOP_FILE"]) if os.environ.get("VIRALIX_STOP_FILE") else None
    try:
        while True:
            if stop_file and stop_file.exists():          # parada ordenada: el script "parar" crea este archivo
                log.info("archivo de parada encontrado (%s): el worker se detiene", stop_file)
                return 0
            log.info("ciclo: %s", run_once(queue, bus, worker_id=wid, n=a.batch, release_minutes=a.release_minutes, uploader=uploader))
            if a.once:
                return 0
            for _ in range(max(5, a.interval)):
                if stop_file and stop_file.exists():
                    break
                time.sleep(1)
    finally:
        bus.close()


if __name__ == "__main__":
    raise SystemExit(main())
