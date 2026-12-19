from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path

from lican_core.ecosystem import contract as C
from lican_core.ecosystem.agents import YouTubeAgent, _youtube_render
from lican_core.ecosystem.bus import LicanBus
from lican_core.viralix.cpu_render import auto_storyboard, normalize_scenes, render_crear_y_montar
from lican_core.viralix.world_bridge import process_world_row


PAYLOAD = {
    "accion": "crear_y_montar",
    "titulo": "Kiwe en la ciudad",
    "descripcion": "Un corto visual sin voz. Luces de noche. Cierre suave.",
    "formato": "9:16",
    "idioma": "es",
    "estilo": "editorial",
    "escenas": ["Apertura en la calle", "Kiwe mira el escaparate", "Cierre con el logo"],
    "publicar_youtube": False,
    "sin_voz": True,
}


def test_auto_storyboard_when_escenas_missing():
    scenes = normalize_scenes({"titulo": "Demo", "descripcion": "Primera idea. Segunda idea. Tercera idea. Cuarta idea."})
    assert 3 <= len(scenes) <= 5
    auto = auto_storyboard("Solo titulo", "")
    assert 3 <= len(auto) <= 5


def test_youtube_render_routes_crear_y_montar_without_restricted_exec(monkeypatch, tmp_path):
    monkeypatch.setenv("VIRALIX_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("VIRALIX_RENDER_DRAFT", "1")
    agent = YouTubeAgent()
    inp = dict(PAYLOAD, _tenant="demo", _world_request_id=str(uuid.uuid4()))
    req = C.new_request("eco.agente_youtube.render", inp, origen="lican_world")
    res = agent.handle(req)
    assert res["ok"] is True, res
    out = res["output"]
    assert out["motor"] == "viralix-cpu-ffmpeg"
    assert Path(out["video_path"]).is_file()
    assert Path(out["thumbnail_path"]).is_file()
    assert out["publicado"] is False


def test_crear_y_montar_ffmpeg_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALIX_RENDER_DRAFT", "1")
    out = render_crear_y_montar(PAYLOAD, tmp_path / "job")
    video = Path(out["video_path"])
    thumb = Path(out["thumbnail_path"])
    assert video.is_file() and video.stat().st_size > 1000
    assert thumb.is_file() and thumb.stat().st_size > 100
    probe = json.loads(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(video)], text=True))
    kinds = {s["codec_type"] for s in probe["streams"]}
    assert "video" in kinds and "audio" in kinds
    v = next(s for s in probe["streams"] if s["codec_type"] == "video")
    a = next(s for s in probe["streams"] if s["codec_type"] == "audio")
    assert v["codec_name"] == "h264"
    assert a["codec_name"] == "aac"
    assert int(v["width"]) == 720 and int(v["height"]) == 1280
    assert v.get("pix_fmt") == "yuv420p"
    assert float(probe["format"]["duration"]) > 1.0
    assert out["motor"] == "viralix-cpu-ffmpeg"
    assert out["publicado"] is False


def test_crear_y_montar_writes_srt_when_narration_exists(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALIX_RENDER_DRAFT", "1")
    payload = {
        "titulo": "Con narracion",
        "descripcion": "Hola mundo desde Viralix.",
        "formato": "16:9",
        "escenas": [{"titulo": "Uno", "narracion": "Primera frase de prueba.", "duracion": 2.2}],
        "sin_voz": False,
    }
    out = render_crear_y_montar(payload, tmp_path / "narr")
    assert Path(out["video_path"]).is_file()
    assert out["subtitulos_path"] and Path(out["subtitulos_path"]).is_file()
    probe = json.loads(subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,codec_name",
         "-of", "json", out["video_path"]], text=True))
    stream = probe["streams"][0]
    assert stream["codec_name"] == "h264"
    assert int(stream["width"]) == 1280 and int(stream["height"]) == 720


def test_world_bridge_flattens_crear_y_montar_output(monkeypatch, tmp_path):
    monkeypatch.setenv("VIRALIX_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("VIRALIX_RENDER_DRAFT", "1")
    bus = LicanBus(timeout_s=180)
    try:
        row = {
            "id": str(uuid.uuid4()),
            "tenant": "demo",
            "capability": "lican.creator.video",
            "input": dict(PAYLOAD),
        }
        patch = process_world_row(bus, row)
        assert patch["estado"] == "ok", patch
        out = patch["output"]
        assert out["video_path"].endswith("video.mp4")
        assert out["thumbnail_path"].endswith("thumbnail.jpg")
        assert out["motor"] == "viralix-cpu-ffmpeg"
        assert out["publicado"] is False
        assert out["formato"] == "9:16"
        assert Path(out["video_path"]).is_file()
    finally:
        bus.close()


def test_youtube_render_estudio_viralix_still_routes(monkeypatch):
    called = {}

    def fake_handle(req, inp, prov, t0, auth=None):
        called["ok"] = True
        return C.ok(req, {"estudio": "viralix"}, proveedor=prov)

    monkeypatch.setattr("lican_core.viralix.bus_entry.handle_viralix", fake_handle)
    agent = YouTubeAgent()
    req = C.new_request("eco.agente_youtube.render", {"estudio": "viralix", "op": "estado", "_tenant": "demo"},
                        origen="lican_world")
    # handle_viralix is imported inside _youtube_render; patch the function used after import via bus_entry
    import lican_core.viralix.bus_entry as be
    monkeypatch.setattr(be, "handle_viralix", fake_handle)
    res = _youtube_render(agent, req, req["input"], None, None, 0.0)
    assert called.get("ok") is True
    assert res["ok"] is True
