"""Cliente HTTP del puente viralix-worker-bridge (Supabase Edge Function).

Autenticación exclusiva con VIRALIX_WORKER_TOKEN. Nunca usa ni registra SUPABASE_SERVICE_KEY.
Solo biblioteca estándar: check_pending.py puede ejecutarse antes de pip install.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_BRIDGE_URL = "https://ybhqdlgfykvzuofsrldc.supabase.co/functions/v1/viralix-worker-bridge"
ALLOWED_UPLOAD_TYPES = frozenset({
    "video/mp4", "image/jpeg", "image/png", "text/plain", "application/json", "application/x-subrip",
})
_EXT_TYPES = {
    ".mp4": "video/mp4",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".txt": "text/plain",
    ".json": "application/json",
    ".srt": "application/x-subrip",
}


class BridgeError(RuntimeError):
    """Fallo HTTP o de contrato del puente. El mensaje no incluye tokens ni cabeceras."""


def bridge_url() -> str:
    return (os.environ.get("VIRALIX_BRIDGE_URL") or DEFAULT_BRIDGE_URL).strip().rstrip("/")


def worker_token() -> str:
    return os.environ.get("VIRALIX_WORKER_TOKEN", "").strip()


def using_bridge() -> bool:
    """rest/bridge → puente. El modo REST legado solo si VIRALIX_LEGACY_REST=1 de forma explícita."""
    transport = os.environ.get("VIRALIX_QUEUE_TRANSPORT", "pg").strip().lower()
    if transport == "bridge":
        return True
    if transport == "rest":
        return os.environ.get("VIRALIX_LEGACY_REST", "").strip() != "1"
    return bool(worker_token()) and bool(os.environ.get("VIRALIX_BRIDGE_URL", "").strip())


def content_type_for(path: str, fallback: str = "application/octet-stream") -> str:
    ext = os.path.splitext(path)[1].lower()
    ctype = _EXT_TYPES.get(ext, fallback)
    return ctype if ctype in ALLOWED_UPLOAD_TYPES else fallback


def _headers(token: str, content_type: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": content_type}


def _read_json(raw: bytes) -> Any:
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise BridgeError(f"respuesta no JSON ({type(e).__name__})") from e


def post_json(path: str, body: dict | None = None, *, timeout: float = 30, token: str | None = None,
              base: str | None = None) -> Any:
    tok = (token if token is not None else worker_token()).strip()
    if not tok:
        raise BridgeError("VIRALIX_WORKER_TOKEN no configurado")
    url = f"{(base or bridge_url()).rstrip('/')}/{path.lstrip('/')}"
    data = json.dumps(body if body is not None else {}).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers=_headers(tok, "application/json"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = _read_json(resp.read())
            status = getattr(resp, "status", 200)
    except urllib.error.HTTPError as e:
        raise BridgeError(f"{path} -> HTTP {e.code}") from e
    except urllib.error.URLError as e:
        raise BridgeError(f"{path} -> {type(e.reason).__name__ if getattr(e, 'reason', None) else type(e).__name__}") from e
    if status >= 300:
        raise BridgeError(f"{path} -> HTTP {status}")
    if isinstance(payload, dict) and payload.get("ok") is False:
        raise BridgeError(f"{path} -> ok=false")
    return payload


def post_bytes(path_qs: str, data: bytes, content_type: str, *, timeout: float = 600, token: str | None = None,
               base: str | None = None) -> Any:
    tok = (token if token is not None else worker_token()).strip()
    if not tok:
        raise BridgeError("VIRALIX_WORKER_TOKEN no configurado")
    if content_type not in ALLOWED_UPLOAD_TYPES:
        raise BridgeError(f"Content-Type no admitido: {content_type}")
    url = f"{(base or bridge_url()).rstrip('/')}/{path_qs.lstrip('/')}"
    req = urllib.request.Request(url, data=data, method="POST", headers=_headers(tok, content_type))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = _read_json(resp.read())
            status = getattr(resp, "status", 200)
    except urllib.error.HTTPError as e:
        raise BridgeError(f"upload -> HTTP {e.code}") from e
    except urllib.error.URLError as e:
        raise BridgeError(f"upload -> {type(e.reason).__name__ if getattr(e, 'reason', None) else type(e).__name__}") from e
    if status >= 300:
        raise BridgeError(f"upload -> HTTP {status}")
    if isinstance(payload, dict) and payload.get("ok") is False:
        raise BridgeError("upload -> ok=false")
    return payload


def pending_count(**kw: Any) -> int:
    payload = post_json("pending-count", {}, timeout=20, **kw)
    if not isinstance(payload, dict):
        raise BridgeError("pending-count: respuesta inválida")
    try:
        return int(payload.get("pending") or 0)
    except (TypeError, ValueError) as e:
        raise BridgeError("pending-count: pending no es entero") from e


def liberar(minutes: int, max_intentos: int, **kw: Any) -> Any:
    payload = post_json("liberar", {"minutes": int(minutes), "max_intentos": int(max_intentos)}, **kw)
    if isinstance(payload, dict) and "result" in payload:
        return payload["result"]
    return payload


def claim(worker: str, n: int, **kw: Any) -> list[dict]:
    payload = post_json("claim", {"worker": worker, "n": int(n)}, **kw)
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        rows = payload.get("rows")
        if rows is None:
            rows = payload.get("result")
        if isinstance(rows, list):
            return rows
    raise BridgeError("claim: rows ausente")


def cerrar(rid: str, worker: str, ok: bool, output: dict | None, error: str | None, **kw: Any) -> dict:
    payload = post_json("cerrar", {"id": rid, "worker": worker, "ok": bool(ok), "output": output, "error": error}, **kw)
    if not isinstance(payload, dict):
        return {"cerrada": False, "motivo": "respuesta_invalida"}
    result = payload.get("result")
    if isinstance(result, dict) and "cerrada" in result:
        return result
    if payload.get("ok") is True:
        return {"cerrada": True, "result": result}
    return {"cerrada": False, "motivo": payload.get("error") or "cierre_rechazado"}


def upload_file(local_path: str, *, tenant: str, request_id: str, worker: str, filename: str,
                content_type: str | None = None, **kw: Any) -> dict:
    ctype = content_type or content_type_for(filename)
    qs = urllib.parse.urlencode({
        "tenant": tenant, "request_id": request_id, "worker": worker, "filename": filename,
    })
    with open(local_path, "rb") as fh:
        data = fh.read()
    payload = post_bytes(f"upload?{qs}", data, ctype, **kw)
    if not isinstance(payload, dict):
        raise BridgeError("upload: respuesta inválida")
    object_path = payload.get("object_path") or f"{tenant}/{request_id}/{filename}"
    full_path = payload.get("full_path") or f"viralix-privado/{object_path}"
    return {"ok": True, "bucket": payload.get("bucket") or "viralix-privado",
            "object_path": object_path, "full_path": full_path}
