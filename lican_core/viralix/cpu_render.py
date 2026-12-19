"""Render CPU 0 € para crear_y_montar: fotogramas editoriales, voz Piper o silencio, FFmpeg, SRT y miniatura.

Sin APIs de pago ni GPU. Si Piper no está disponible se genera una pista de audio silenciosa válida (AAC).
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import textwrap
import urllib.request
from pathlib import Path
from typing import Any

log = logging.getLogger("viralix.cpu_render")

MOTOR = "viralix-cpu-ffmpeg"
FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)
BOLD_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)


class RenderError(RuntimeError):
    pass


def _run(cmd: list[str], timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _which_ffmpeg() -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RenderError("ffmpeg/ffprobe no están instalados")


def frame_size(formato: str) -> tuple[int, int]:
    draft = os.environ.get("VIRALIX_RENDER_DRAFT", "").strip() == "1"
    if formato == "9:16":
        return (720, 1280) if draft else (1080, 1920)
    return (1280, 720)


def _font(size: int, bold: bool = False):
    from PIL import ImageFont
    for path in (BOLD_CANDIDATES if bold else FONT_CANDIDATES):
        if Path(path).is_file():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def _split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"(?<=[\.\!\?\n])\s+", text.strip()) if p.strip()]
    return parts or ([text.strip()] if text.strip() else [])


def auto_storyboard(titulo: str, descripcion: str) -> list[dict]:
    source = (descripcion or titulo or "VIRALIX").strip()
    sentences = _split_sentences(source)
    if len(sentences) == 1:
        words = sentences[0].split()
        if len(words) <= 12:
            chunks = [sentences[0]]
        else:
            n = 4 if len(words) > 24 else 3
            size = max(1, (len(words) + n - 1) // n)
            chunks = [" ".join(words[i:i + size]) for i in range(0, len(words), size)]
    else:
        chunks = sentences
    if len(chunks) < 3:
        base = chunks or [source]
        extras = [
            titulo.strip() or "Apertura",
            source,
            "Cierre: " + (titulo.strip() or source[:80]),
        ]
        while len(base) < 3:
            base.append(extras[len(base) % len(extras)])
        chunks = base
    if len(chunks) > 5:
        # Compacta en 5 bloques conservando el orden.
        grouped: list[str] = [""] * 5
        for i, c in enumerate(chunks):
            grouped[min(4, i * 5 // len(chunks))] = (grouped[min(4, i * 5 // len(chunks))] + " " + c).strip()
        chunks = [g for g in grouped if g]
    scenes = []
    for i, chunk in enumerate(chunks[:5], 1):
        scenes.append({
            "titulo": (titulo if i == 1 and titulo else f"Escena {i}")[:80],
            "texto": chunk[:500],
            "narracion": chunk[:800],
            "duracion": None,
            "image_url": None,
        })
    return scenes


def normalize_scenes(inp: dict) -> list[dict]:
    raw = inp.get("escenas")
    scenes: list[dict] = []
    if isinstance(raw, list):
        for i, item in enumerate(raw, 1):
            if isinstance(item, str) and item.strip():
                scenes.append({"titulo": f"Escena {i}", "texto": item.strip()[:500], "narracion": item.strip()[:800],
                               "duracion": None, "image_url": None})
            elif isinstance(item, dict):
                texto = str(item.get("texto") or item.get("narracion") or item.get("titulo") or "").strip()
                narracion = str(item.get("narracion") or item.get("texto") or texto).strip()
                if not texto and not narracion:
                    continue
                dur = item.get("duracion")
                try:
                    dur_f = float(dur) if dur is not None and str(dur).strip() != "" else None
                except (TypeError, ValueError):
                    dur_f = None
                scenes.append({
                    "titulo": str(item.get("titulo") or f"Escena {i}")[:80],
                    "texto": (texto or narracion)[:500],
                    "narracion": (narracion or texto)[:800],
                    "duracion": dur_f,
                    "image_url": item.get("image_url") or item.get("imagen") or item.get("image"),
                })
    if not scenes:
        scenes = auto_storyboard(str(inp.get("titulo") or ""), str(inp.get("descripcion") or ""))
    return scenes


def planned_duration(scene: dict, sin_voz: bool) -> float:
    if scene.get("duracion"):
        return max(2.0, min(20.0, float(scene["duracion"])))
    words = len(str(scene.get("narracion") or scene.get("texto") or "").split())
    if sin_voz:
        return 3.2
    return max(3.0, min(12.0, 1.6 + words * 0.38))


def _download_image(url: str, dest: Path) -> Path | None:
    if not isinstance(url, str) or not re.match(r"^https?://", url, re.I):
        local = Path(url) if isinstance(url, str) else None
        return local if local and local.is_file() else None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "viralix-cpu-render/1.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = resp.read(8_000_000)
        dest.write_bytes(data)
        return dest if dest.stat().st_size > 32 else None
    except Exception as e:
        log.warning("no se pudo descargar imagen de escena (%s)", type(e).__name__)
        return None


def render_frame(scene: dict, *, index: int, total: int, size: tuple[int, int], estilo: str, dest: Path,
                 image_path: Path | None = None) -> Path:
    from PIL import Image, ImageDraw, ImageFilter
    w, h = size
    img = Image.new("RGB", (w, h), (10, 14, 22))
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(12 + 18 * t)
        g = int(16 + 10 * t)
        b = int(28 + 22 * (1 - t))
        draw.line([(0, y), (w, y)], fill=(r, g, b))
    if image_path and image_path.is_file():
        try:
            photo = Image.open(image_path).convert("RGB")
            photo = _cover(photo, w, h)
            photo = photo.filter(ImageFilter.GaussianBlur(radius=0.4))
            overlay = Image.new("RGB", (w, h), (8, 10, 16))
            img = Image.blend(photo, overlay, 0.38)
            draw = ImageDraw.Draw(img)
        except Exception as e:
            log.warning("imagen de escena ignorada (%s)", type(e).__name__)
    accent = (56, 189, 168) if "claro" not in (estilo or "").lower() else (232, 196, 104)
    bar_h = max(8, h // 90)
    draw.rectangle([0, 0, w, bar_h], fill=accent)
    draw.rectangle([0, h - bar_h, w, h], fill=accent)
    margin = int(w * 0.08)
    title_font = _font(max(28, w // 16), bold=True)
    body_font = _font(max(22, w // 22), bold=False)
    meta_font = _font(max(16, w // 36), bold=False)
    draw.text((margin, int(h * 0.08)), "VIRALIX", font=meta_font, fill=accent)
    counter = f"{index:02d}  /  {total:02d}"
    cw = draw.textlength(counter, font=meta_font)
    draw.text((w - margin - cw, int(h * 0.08)), counter, font=meta_font, fill=(210, 216, 224))
    title = str(scene.get("titulo") or f"Escena {index}")
    body = str(scene.get("texto") or scene.get("narracion") or "")
    y = int(h * 0.28) if h > w else int(h * 0.26)
    for line in _wrap(title, title_font, w - 2 * margin, draw):
        draw.text((margin, y), line, font=title_font, fill=(245, 247, 250))
        y += int(title_font.size * 1.25) if hasattr(title_font, "size") else 36
    y += int(h * 0.03)
    draw.rectangle([margin, y, margin + int(w * 0.18), y + 4], fill=accent)
    y += int(h * 0.035)
    for line in _wrap(body, body_font, w - 2 * margin, draw)[:10]:
        draw.text((margin, y), line, font=body_font, fill=(220, 226, 232))
        y += int(body_font.size * 1.35) if hasattr(body_font, "size") else 30
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(dest, "PNG")
    return dest


def _cover(im, w: int, h: int):
    from PIL import Image
    src_w, src_h = im.size
    scale = max(w / src_w, h / src_h)
    nw, nh = max(1, int(src_w * scale)), max(1, int(src_h * scale))
    im = im.resize((nw, nh), Image.Resampling.LANCZOS)
    left, top = (nw - w) // 2, (nh - h) // 2
    return im.crop((left, top, left + w, top + h))


def _wrap(text: str, font, max_width: int, draw) -> list[str]:
    words = (text or "").split()
    if not words:
        return []
    lines, cur = [], words[0]
    for word in words[1:]:
        trial = f"{cur} {word}"
        if draw.textlength(trial, font=font) <= max_width:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    lines.append(cur)
    # Si una palabra es más ancha que el marco, parte por caracteres.
    out = []
    for line in lines:
        if draw.textlength(line, font=font) <= max_width:
            out.append(line)
        else:
            out.extend(textwrap.wrap(line, width=18) or [line])
    return out


def _piper_bin() -> list[str] | None:
    exe = shutil.which("piper")
    if exe:
        return [exe]
    try:
        import piper  # noqa: F401
        return [os.environ.get("PYTHON", "python3"), "-m", "piper"]
    except Exception:
        return None


def synthesize_piper(text: str, dest: Path) -> bool:
    model = os.environ.get("VIRALIX_PIPER_MODEL", "").strip()
    cmd0 = _piper_bin()
    if not cmd0 or not model or not Path(model).is_file() or not text.strip():
        log.info("Piper no disponible (binario/modelo); se usará audio de respaldo")
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [*cmd0, "--model", model, "--output_file", str(dest)]
    try:
        p = subprocess.run(cmd, input=text, text=True, capture_output=True, timeout=120)
    except Exception as e:
        log.warning("Piper falló (%s)", type(e).__name__)
        return False
    if p.returncode != 0 or not dest.is_file() or dest.stat().st_size < 64:
        log.warning("Piper no generó audio usable; se usará silencio")
        return False
    return True


def silent_wav(dest: Path, duration: float) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    p = _run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
              "-t", f"{duration:.3f}", "-c:a", "pcm_s16le", str(dest)], timeout=60)
    if p.returncode != 0 or not dest.is_file():
        raise RenderError(f"anullsrc falló: {p.stderr[-300:]}")
    return dest


def probe_duration(path: Path) -> float:
    p = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)], timeout=30)
    try:
        return max(0.0, float((p.stdout or "0").strip() or 0))
    except ValueError:
        return 0.0


def ken_burns_clip(frame: Path, dest: Path, duration: float, size: tuple[int, int]) -> Path:
    w, h = size
    frames = max(2, int(round(duration * 30)))
    vf = (
        f"scale={w * 2}:{h * 2},zoompan=z='min(1.0+0.0009*on,1.08)':"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps=30,format=yuv420p"
    )
    p = _run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(frame), "-vf", vf,
              "-t", f"{duration:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
              "-pix_fmt", "yuv420p", str(dest)], timeout=180)
    if p.returncode != 0 or not dest.is_file():
        log.warning("Ken Burns falló; clip estático (%s)", (p.stderr or "")[-200:])
        p = _run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(frame), "-t", f"{duration:.3f}",
                  "-vf", f"scale={w}:{h},fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
                  "-crf", "20", "-pix_fmt", "yuv420p", str(dest)], timeout=180)
        if p.returncode != 0 or not dest.is_file():
            raise RenderError(f"clip ffmpeg falló: {(p.stderr or '')[-400:]}")
    return dest


def _concat_videos(clips: list[Path], dest: Path) -> Path:
    lst = dest.with_suffix(".txt")
    lst.write_text("".join(f"file '{c.as_posix()}'\n" for c in clips), encoding="utf-8")
    p = _run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", str(dest)], timeout=300)
    if p.returncode != 0 or not dest.is_file():
        raise RenderError(f"concat vídeo falló: {(p.stderr or '')[-400:]}")
    return dest


def _concat_wavs(wavs: list[Path], dest: Path) -> Path:
    lst = dest.with_suffix(".txt")
    lst.write_text("".join(f"file '{c.as_posix()}'\n" for c in wavs), encoding="utf-8")
    p = _run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
              "-c:a", "pcm_s16le", str(dest)], timeout=120)
    if p.returncode != 0 or not dest.is_file():
        raise RenderError(f"concat audio falló: {(p.stderr or '')[-400:]}")
    return dest


def _ts(s: float) -> str:
    ms = int(round(s * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def build_srt(segments: list[dict]) -> str:
    out = []
    n = 1
    for s in segments:
        texto = str(s.get("texto") or "").strip()
        if not texto:
            continue
        out += [str(n), f"{_ts(s['inicio'])} --> {_ts(s['fin'])}", texto, ""]
        n += 1
    return "\n".join(out)


def mux(video: Path, audio: Path, dest: Path) -> Path:
    p = _run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-i", str(audio),
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
              "-shortest", "-movflags", "+faststart", str(dest)], timeout=300)
    if p.returncode != 0 or not dest.is_file():
        raise RenderError(f"mux falló: {(p.stderr or '')[-400:]}")
    return dest


def extract_thumbnail(video: Path, dest: Path) -> Path:
    p = _run(["ffmpeg", "-y", "-v", "error", "-ss", "0.4", "-i", str(video), "-frames:v", "1", "-q:v", "3", str(dest)],
             timeout=60)
    if p.returncode != 0 or not dest.is_file():
        raise RenderError(f"miniatura falló: {(p.stderr or '')[-300:]}")
    return dest


def render_crear_y_montar(inp: dict, out_dir: str | Path) -> dict[str, Any]:
    _which_ffmpeg()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    formato = str(inp.get("formato") or "9:16")
    if formato not in ("9:16", "16:9"):
        formato = "9:16" if "9" in formato else "16:9"
    size = frame_size(formato)
    estilo = str(inp.get("estilo") or "editorial")
    sin_voz = bool(inp.get("sin_voz"))
    scenes = normalize_scenes(inp)
    clips, wavs, segs = [], [], []
    t = 0.0
    narration_any = False
    for i, scene in enumerate(scenes, 1):
        planned = planned_duration(scene, sin_voz)
        wav = out_dir / f"voz_{i:02d}.wav"
        narr = str(scene.get("narracion") or "").strip()
        used_piper = False
        if not sin_voz and narr:
            used_piper = synthesize_piper(narr, wav)
            if used_piper:
                narration_any = True
        if not used_piper:
            silent_wav(wav, planned)
        audio_d = probe_duration(wav) or planned
        duration = max(planned, audio_d + 0.15) if used_piper else planned
        if used_piper and audio_d + 0.05 < duration:
            padded = out_dir / f"voz_{i:02d}_pad.wav"
            p = _run(["ffmpeg", "-y", "-v", "error", "-i", str(wav), "-af", f"apad=pad_dur={duration - audio_d:.3f}",
                      "-t", f"{duration:.3f}", str(padded)], timeout=60)
            if p.returncode == 0 and padded.is_file():
                wav = padded
        img_path = None
        if scene.get("image_url"):
            img_path = _download_image(str(scene["image_url"]), out_dir / f"img_{i:02d}.jpg")
        frame = render_frame(scene, index=i, total=len(scenes), size=size, estilo=estilo,
                             dest=out_dir / f"frame_{i:02d}.png", image_path=img_path)
        clip = ken_burns_clip(frame, out_dir / f"clip_{i:02d}.mp4", duration, size)
        clips.append(clip)
        wavs.append(wav)
        segs.append({"inicio": t, "fin": t + duration, "texto": narr if (narr and not sin_voz) else ""})
        if narr and not sin_voz:
            narration_any = True
        t += duration
    raw_video = _concat_videos(clips, out_dir / "video_sin_audio.mp4")
    audio = _concat_wavs(wavs, out_dir / "audio.wav")
    video = mux(raw_video, audio, out_dir / "video.mp4")
    thumb = extract_thumbnail(video, out_dir / "thumbnail.jpg")
    srt_path = None
    if narration_any:
        srt_path = out_dir / "subtitulos.srt"
        srt_path.write_text(build_srt(segs), encoding="utf-8")
    dur = probe_duration(video) or t
    return {
        "ok": True,
        "video_path": str(video),
        "thumbnail_path": str(thumb),
        "subtitulos_path": str(srt_path) if srt_path else None,
        "duracion_s": round(dur, 3),
        "formato": formato,
        "motor": MOTOR,
        "publicado": False,
        "escenas": len(scenes),
        "sin_voz": sin_voz,
        "voz": "piper" if narration_any else "silencio",
    }
