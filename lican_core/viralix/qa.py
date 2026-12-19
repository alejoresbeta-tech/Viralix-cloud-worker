"""Control de calidad audiovisual por toma y del vídeo final.

Medido de verdad con ffprobe/ffmpeg: resolución y encuadre, duración, congelados (freezedetect),
negros (blackdetect), parpadeo (saltos de luminancia YAVG entre fotogramas), presencia y sonoridad de audio
(ebur128), desfase de duración audio/vídeo (indicador de sincronía) y salto de color entre planos de la misma escena.
Sin detector automático disponible (se exige revisión humana, BLOQUEANTE hasta aprobar):
cambio de rostro/identidad, deformaciones anatómicas, movimiento artificial.
Derechos/licencias: se comprueba la procedencia y licencia de cada toma.
"""
from __future__ import annotations

import json
import re
import shutil
import statistics
import subprocess
from pathlib import Path
from typing import Any

HUMAN_CHECKS = ("identidad_personaje", "anatomia", "movimiento_natural")
ASPECTS = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1)}


def _run(cmd: list[str], timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def probe(path: str | Path) -> dict[str, Any]:
    r = _run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,r_frame_rate,duration:format=duration",
              "-of", "json", str(path)])
    d = json.loads(r.stdout or "{}")
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in d.get("streams", []) if s.get("codec_type") == "audio"), None)
    dur = float(d.get("format", {}).get("duration") or 0)
    return {"width": v and v.get("width"), "height": v and v.get("height"), "vcodec": v and v.get("codec_name"),
            "fps": v and v.get("r_frame_rate"), "duration_s": round(dur, 3),
            "v_duration_s": round(float(v.get("duration") or dur), 3) if v else 0,
            "has_audio": a is not None, "a_duration_s": round(float(a.get("duration") or 0), 3) if a else 0}


def _luma_series(path: str) -> list[float]:
    r = _run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "scale=160:-2,signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-",
              "-an", "-f", "null", "-"])
    return [float(m) for m in re.findall(r"lavfi\.signalstats\.YAVG=([0-9.]+)", r.stdout + r.stderr)]


def mean_rgb(path: str, at_s: float = 0.0) -> tuple[int, int, int] | None:
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(max(0, at_s)), "-i", str(path), "-frames:v", "1", "-vf", "scale=1:1",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, timeout=60)
    return tuple(r.stdout[:3]) if len(r.stdout) >= 3 else None  # type: ignore[return-value]


def loudness_lufs(path: str) -> float | None:
    r = _run(["ffmpeg", "-v", "info", "-i", str(path), "-vn", "-af", "ebur128", "-f", "null", "-"])
    m = re.findall(r"I:\s+(-?[0-9.]+) LUFS", r.stderr)
    return float(m[-1]) if m else None


def _issue(code: str, sev: str, detail: str, **ev: Any) -> dict:
    return {"codigo": code, "severidad": sev, "detalle": detail, "evidencia": ev}


def check_media(path: str, *, aspect: str, min_height: int, planned_s: float | None, needs_audio: bool) -> list[dict]:
    issues: list[dict] = []
    if not shutil.which("ffprobe"):
        return [_issue("qa_no_disponible", "bloqueante", "ffprobe no instalado")]
    if not path or not Path(path).is_file():
        return [_issue("sin_archivo", "bloqueante", "la toma no tiene archivo")]
    pr = probe(path)
    w, h = pr["width"] or 0, pr["height"] or 0
    aw, ah = ASPECTS.get(aspect, (16, 9))
    if not w or not h:
        issues.append(_issue("resolucion_encuadre", "bloqueante", "sin pista de vídeo", probe=pr))
    else:
        if abs(w / h - aw / ah) > 0.02:
            issues.append(_issue("resolucion_encuadre", "bloqueante", f"relación {w}x{h} no es {aspect}", probe=pr))
        if min(w, h) < min_height:
            issues.append(_issue("resolucion_encuadre", "bloqueante", f"lado corto {min(w, h)} < {min_height}", probe=pr))
    if planned_s:
        diff = abs(pr["duration_s"] - planned_s)
        if diff > max(0.5, planned_s * 0.3):
            issues.append(_issue("duracion", "bloqueante", f"dura {pr['duration_s']}s; plan {planned_s}s"))
        elif diff > 0.5:
            issues.append(_issue("duracion", "aviso", f"dura {pr['duration_s']}s; plan {planned_s}s"))
    fr = _run(["ffmpeg", "-v", "info", "-i", path, "-vf", "freezedetect=n=0.001:d=1.5", "-an", "-f", "null", "-"])
    frozen = re.findall(r"freeze_duration: ([0-9.]+)", fr.stderr)
    if frozen:
        issues.append(_issue("congelado_artefacto", "aviso", f"{len(frozen)} tramo(s) congelado(s) ≥1,5 s", duraciones=frozen))
    bd = _run(["ffmpeg", "-v", "info", "-i", path, "-vf", "blackdetect=d=0.5:pix_th=0.05", "-an", "-f", "null", "-"])
    blacks = re.findall(r"black_duration:([0-9.]+)", bd.stderr)
    if blacks:
        issues.append(_issue("negros", "aviso", f"{len(blacks)} tramo(s) en negro", duraciones=blacks))
    ys = _luma_series(path)
    if len(ys) > 3:
        jumps = [abs(b - a) for a, b in zip(ys, ys[1:])]
        spikes = sum(1 for j in jumps if j > 25)
        if spikes >= 3:
            issues.append(_issue("parpadeo", "bloqueante" if spikes > 6 else "aviso", f"{spikes} saltos bruscos de luminancia",
                                 max_salto=round(max(jumps), 1), mediana=round(statistics.median(jumps), 2)))
    if needs_audio:
        if not pr["has_audio"]:
            issues.append(_issue("audio", "bloqueante", "el plano requiere audio y no tiene pista"))
        else:
            lufs = loudness_lufs(path)
            if lufs is None or lufs < -35:
                issues.append(_issue("audio", "bloqueante", f"audio prácticamente silencioso ({lufs} LUFS)"))
            elif not -24 <= lufs <= -9:
                issues.append(_issue("audio", "aviso", f"sonoridad {lufs} LUFS fuera de -24..-9"))
            if abs(pr["a_duration_s"] - pr["v_duration_s"]) > 0.25:
                issues.append(_issue("sincronia_av", "bloqueante", f"audio {pr['a_duration_s']}s vs vídeo {pr['v_duration_s']}s"))
    return issues


def check_rights(toma: dict, *, commercial: bool) -> list[dict]:
    out = []
    if toma.get("synthetic_test"):
        out.append(_issue("derechos_licencia", "bloqueante", "activo sintético de PRUEBA (no IA, no entregable)"))
    lic = str(toma.get("licencia") or "")
    if not lic:
        out.append(_issue("derechos_licencia", "bloqueante", "sin licencia registrada"))
    elif commercial and re.search(r"no comercial|atribuci[oó]n obligatoria|solo_pruebas", lic, re.I):
        out.append(_issue("derechos_licencia", "bloqueante", f"licencia incompatible con uso comercial: {lic}"))
    return out


def check_continuity(plano: dict, prev: dict | None, toma: dict, prev_toma: dict | None, library: dict) -> list[dict]:
    out = []
    cont = plano.get("continuidad") or {}
    for pid in plano.get("personajes", []):
        ref = library.get(pid)
        if not ref:
            out.append(_issue("continuidad", "bloqueante", f"personaje {pid} sin referencia maestra"))
            continue
        want = (cont.get("vestuario") or {}).get(pid)
        if want and ref.get("vestuario") and want != ref["vestuario"] and not cont.get("cambio_vestuario_intencionado"):
            out.append(_issue("continuidad", "bloqueante", f"vestuario de {pid} '{want}' ≠ referencia '{ref['vestuario']}'"))
    if prev and prev.get("escena_id") == plano.get("escena_id") and prev_toma and toma.get("salida") and prev_toma.get("salida"):
        pr = probe(prev_toma["salida"])
        a = mean_rgb(prev_toma["salida"], max(0, pr["duration_s"] - 0.2))
        b = mean_rgb(toma["salida"], 0.05)
        if a and b:
            dist = sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5
            if dist > 60:
                out.append(_issue("continuidad", "aviso", f"salto de color/iluminación entre planos de la misma escena (Δ={dist:.0f})",
                                  rgb_prev=a, rgb_actual=b))
    return out


def review_shot(plano: dict, toma: dict, *, project: dict, prev: dict | None, prev_toma: dict | None, library: dict) -> dict:
    needs_audio = bool(project.get("requiere_voz") and plano.get("dialogo")) and toma.get("tipo") == "mezcla"
    issues = check_media(toma.get("salida"), aspect=project["formato"], min_height=project.get("min_lado", 720),
                         planned_s=plano.get("duracion_s"), needs_audio=needs_audio)
    issues += check_rights(toma, commercial=project.get("comercial", True))
    issues += check_continuity(plano, prev, toma, prev_toma, library)
    voz = plano.get("voz")
    if project.get("requiere_voz") and plano.get("dialogo") and not voz:
        issues.append(_issue("audio", "bloqueante", "el plano tiene diálogo y aún no tiene voz"))
    if voz:
        vd = float(voz.get("duracion_s") or 0)
        if vd <= 0 or not Path(str(voz.get("archivo"))).is_file():
            issues.append(_issue("audio", "bloqueante", "pista de voz ausente o vacía"))
        elif vd > float(plano.get("duracion_s") or 0) + 0.1:
            issues.append(_issue("sincronia_av", "bloqueante", f"la voz ({vd:.2f}s) no cabe en el plano ({plano.get('duracion_s')}s)"))
        else:
            lufs = loudness_lufs(voz["archivo"])
            if lufs is None or lufs < -40:
                issues.append(_issue("audio", "bloqueante", f"voz silenciosa ({lufs} LUFS)"))
        issues += [dict(i, detalle="voz: " + i["detalle"]) for i in check_rights(voz, commercial=project.get("comercial", True))
                   if not voz.get("synthetic_test")]
    humanos = {c: "pendiente" for c in HUMAN_CHECKS}
    if not plano.get("personajes"):
        humanos.pop("identidad_personaje")
        humanos.pop("anatomia")
    bloqueantes = [i for i in issues if i["severidad"] == "bloqueante"]
    return {"toma_id": toma["id"], "automatico": issues, "revision_humana": humanos,
            "bloqueante": bool(bloqueantes) or any(v != "aprobado" for v in humanos.values()),
            "motivos_bloqueo": [i["codigo"] for i in bloqueantes] + [f"humano:{k}" for k, v in humanos.items() if v != "aprobado"]}


def review_final(path: str, project: dict, shots_ok: bool) -> dict:
    needs_audio = bool(project.get("requiere_voz"))
    planned = sum(pl.get("duracion_s", 0) for e in project["escenas"] for pl in e["planos"])
    issues = check_media(path, aspect=project["formato"], min_height=project.get("min_lado", 720), planned_s=planned, needs_audio=needs_audio)
    for e in project["escenas"]:
        for pl in e["planos"]:
            tk = next((v for v in pl["versiones"] if v["id"] == pl.get("version_activa")), None) or {}
            for i in check_rights(tk, commercial=project.get("comercial", True)):
                issues.append(dict(i, detalle=f"plano {pl['numero']}: {i['detalle']}"))
    if not shots_ok:
        issues.append(_issue("planos_no_aprobados", "bloqueante", "hay planos sin aprobar o con errores bloqueantes"))
    bl = [i for i in issues if i["severidad"] == "bloqueante"]
    return {"archivo": path, "automatico": issues, "bloqueante": bool(bl), "motivos_bloqueo": sorted({i["codigo"] for i in bl})}


def loudness_metrics(path: str | Path) -> dict[str, float | None]:
    """Mide sonoridad integrada (LUFS) y pico real (dBTP) con FFmpeg ebur128."""
    r = _run(["ffmpeg", "-v", "info", "-i", str(path), "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"])
    lufs_m = re.findall(r"I:\s+(-?[0-9.]+)\s+LUFS", r.stderr)
    peak_m = re.findall(r"Peak:\s+(-?[0-9.]+)\s+dBFS", r.stderr)
    return {
        "lufs": float(lufs_m[-1]) if lufs_m else None,
        "true_peak_db": float(peak_m[-1]) if peak_m else None,
    }


def detect_silences(path: str | Path, *, noise_db: int = -45, min_duration: float = 2.0) -> list[float]:
    """Detecta tramos de silencio prolongado con FFmpeg silencedetect."""
    r = _run(["ffmpeg", "-v", "info", "-i", str(path), "-vn", "-af", f"silencedetect=n={noise_db}dB:d={min_duration}", "-f", "null", "-"])
    return [round(float(x), 3) for x in re.findall(r"silence_duration:\s*([0-9.]+)", r.stderr)]


def qa_report(path: str | Path, *, aspect: str = "16:9", min_height: int = 720,
              planned_s: float | None = None, needs_audio: bool = True) -> dict[str, Any]:
    """Informe completo de control de calidad audiovisual (ffprobe + LUFS + clipping + negros + silencios)."""
    p = str(path)
    pr = probe(p) if Path(p).is_file() else {}
    issues = check_media(p, aspect=aspect, min_height=min_height, planned_s=planned_s, needs_audio=needs_audio)
    lm = loudness_metrics(p) if (Path(p).is_file() and pr.get("has_audio")) else {"lufs": None, "true_peak_db": None}
    silences = detect_silences(p) if (Path(p).is_file() and pr.get("has_audio")) else []
    if lm["true_peak_db"] is not None and lm["true_peak_db"] > 0.0:
        issues.append(_issue("clipping", "bloqueante", f"clipping detectado ({lm['true_peak_db']} dBFS > 0.0)"))
    dur = float(pr.get("duration_s") or 0)
    if dur > 0 and sum(silences) > dur * 0.5:
        issues.append(_issue("silencio_excesivo", "bloqueante", f"silencio excesivo ({sum(silences):.1f}s de {dur:.1f}s)", silencios=silences))
    bloqueantes = [i for i in issues if i["severidad"] == "bloqueante"]
    return {
        "archivo": p,
        "probe": pr,
        "loudness_lufs": lm["lufs"],
        "true_peak_db": lm["true_peak_db"],
        "silencios_s": silences,
        "issues": issues,
        "bloqueante": bool(bloqueantes),
        "passed": not bloqueantes,
        "motivos_bloqueo": sorted({i["codigo"] for i in bloqueantes}),
    }
