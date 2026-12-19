from __future__ import annotations

from pathlib import Path

from lican_core.viralix import bridge
from lican_core.viralix.worker import RestQueue, RestStorageUploader


def test_bridge_pending_claim_liberar_cerrar_upload(bridge_server, tmp_path, monkeypatch):
    base, state = bridge_server
    monkeypatch.setenv("VIRALIX_WORKER_TOKEN", state.token)
    monkeypatch.setenv("VIRALIX_BRIDGE_URL", base)
    monkeypatch.setenv("VIRALIX_QUEUE_TRANSPORT", "rest")
    monkeypatch.delenv("VIRALIX_LEGACY_REST", raising=False)

    assert bridge.pending_count() == 2
    assert bridge.liberar(30, 3) == {"liberadas": 0}
    assert state.liberar[0]["minutes"] == 30

    rid = "11111111-1111-1111-1111-111111111111"
    state.claimed = [{"id": rid, "tenant": "demo", "capability": "lican.creator.video", "input": {"accion": "crear_y_montar"}}]
    q = RestQueue(legacy=False)
    rows = q.claim("worker-1", ["lican.creator.video"], 1)
    assert rows[0]["id"] == rid

    closed = q.close(rid, "worker-1", "ok", output={"video_path": "viralix-privado/demo/x/video.mp4"},
                     error_code=None, error_msg=None, uso_creditos=0, proveedor="t", latency_ms=1, aprobacion=None)
    assert closed.get("cerrada") is True
    assert state.closed[0]["ok"] is True
    assert state.closed[0]["worker"] == "worker-1"

    local = tmp_path / "video.mp4"
    local.write_bytes(b"fake-mp4-bytes")
    up = RestStorageUploader(legacy=False, worker_id="worker-1")
    full = up.upload(local, f"demo/{rid}/video.mp4")
    assert full == f"viralix-privado/demo/{rid}/video.mp4"
    assert state.uploads[0]["qs"]["worker"] == "worker-1"
    assert state.uploads[0]["qs"]["filename"] == "video.mp4"
    assert state.uploads[0]["content_type"] == "video/mp4"


def test_bridge_rejects_missing_token(monkeypatch):
    monkeypatch.delenv("VIRALIX_WORKER_TOKEN", raising=False)
    try:
        bridge.pending_count()
        assert False, "debía fallar"
    except bridge.BridgeError as e:
        assert "VIRALIX_WORKER_TOKEN" in str(e)
