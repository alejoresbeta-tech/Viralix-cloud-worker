"""Departamento H · edición y montaje con FFmpeg local (real): concatena la toma activa de cada plano,
coloca la voz de cada plano en su instante, mezcla música/ambiente opcional, genera subtítulos SRT
(sidecar y quemados opcionales), corrección de color básica, exporta 16:9 o 9:16, miniatura y metadatos."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from lican_core.viralix.qa import probe

SIZES = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080)}


def _ts(s: float) -> str:
    ms = int(round(s * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def build_srt(segments: list[dict]) -> str:
    out = []
    for n, s in enumerate([s for s in segments if s.get("texto")], 1):
        out += [str(n), f"{_ts(s['inicio'])} --> {_ts(s['fin'])}", s["texto"], ""]
    return "\n".join(out)


def assemble(project: dict, out_dir: str | Path, *, burn_subtitles: bool = False, music: str | None = None,
             color: dict | None = None, height: int | None = None) -> dict[str, Any]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    W, H = SIZES.get(project["formato"], (1920, 1080))
    if height:
        W, H = (int(W * height / H) // 2 * 2, height)
    clips, voices, segs, t = [], [], [], 0.0
    for e in project["escenas"]:
        for pl in e["planos"]:
            tk = next((v for v in pl["versiones"] if v["id"] == pl.get("version_activa")), None)
            if not tk or not tk.get("salida"):
                return {"ok": False, "error": "plano_sin_toma_activa", "plano": pl["id"]}
            d = float(pl["duracion_s"])
            clips.append((tk["salida"], d))
            if pl.get("voz"):
                voices.append((pl["voz"]["archivo"], t))
            segs.append({"inicio": t, "fin": t + d, "texto": pl.get("dialogo") or pl.get("textos_pantalla") or ""})
            t += d
    srt = out_dir / "subtitulos.srt"
    srt.write_text(build_srt(segs), encoding="utf-8")
    cmd = ["ffmpeg", "-y", "-v", "error"]
    for path, d in clips:
        cmd += ["-t", f"{d:.3f}", "-i", path]
    for path, _ in voices:
        cmd += ["-i", path]
    if music:
        cmd += ["-stream_loop", "-1", "-i", music]
    eq = ""
    if color:
        eq = f",eq=contrast={float(color.get('contraste', 1)):.2f}:saturation={float(color.get('saturacion', 1)):.2f}:brightness={float(color.get('brillo', 0)):.2f}"
    fc = []
    for i, (_, d) in enumerate(clips):
        fc.append(f"[{i}:v]trim=duration={d:.3f},setpts=PTS-STARTPTS,scale={W}:{H}:force_original_aspect_ratio=decrease,"
                  f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p{eq}[v{i}]")
    fc.append("".join(f"[v{i}]" for i in range(len(clips))) + f"concat=n={len(clips)}:v=1:a=0[vcat]")
    vlabel = "[vcat]"
    if burn_subtitles and srt.stat().st_size:
        fc.append(f"[vcat]subtitles={srt.as_posix()}:force_style='FontName=DejaVu Sans,FontSize=14,Outline=1'[vsub]")
        vlabel = "[vsub]"
    alabels = []
    base = len(clips)
    for j, (_, start) in enumerate(voices):
        ms = int(start * 1000)
        fc.append(f"[{base + j}:a]aresample=48000,adelay={ms}|{ms},apad[a{j}]")
        alabels.append(f"[a{j}]")
    if music:
        fc.append(f"[{base + len(voices)}:a]aresample=48000,volume=0.18[mus]")
        alabels.append("[mus]")
    total = t
    if alabels:
        fc.append("".join(alabels) + f"amix=inputs={len(alabels)}:normalize=0:duration=longest,atrim=0:{total:.3f},"
                  f"loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
    final = out_dir / f"{project['id']}_{project['formato'].replace(':', 'x')}.mp4"
    cmd += ["-filter_complex", ";".join(fc), "-map", vlabel]
    if alabels:
        cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-t", f"{total:.3f}", "-movflags", "+faststart", str(final)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    if p.returncode != 0 or not final.is_file():
        return {"ok": False, "error": "ffmpeg_fallo", "detalle": p.stderr[-800:]}
    thumb = out_dir / "miniatura.jpg"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{min(total / 2, 3):.2f}", "-i", str(final), "-frames:v", "1", "-q:v", "3", str(thumb)],
                   capture_output=True, timeout=60)
    meta = {"titulo": project["titulo"], "descripcion": project.get("descripcion", ""), "idioma": project.get("idioma", "es"),
            "duracion_s": round(total, 3), "formato": project["formato"], "contiene_medios_sinteticos": True,
            "creado_para_ninos": bool(project.get("creado_para_ninos", False)), "etiquetas": project.get("etiquetas", [])}
    (out_dir / "metadatos.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "archivo": str(final), "srt": str(srt), "miniatura": str(thumb) if thumb.is_file() else None,
            "metadatos": str(out_dir / "metadatos.json"), "probe": probe(final), "duracion_plan_s": round(total, 3)}
