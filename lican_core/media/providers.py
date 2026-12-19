"""Adaptadores desacoplados de proveedores multimedia (imagen, vídeo, voz, avatar, montaje).

Cada adaptador declara un perfil de capacidades (para el router) y sabe:
  - configured(): si existe conexión REAL dentro de LICAN (variables de entorno presentes / binario local).
    Solo se comprueba la PRESENCIA de la variable, nunca se lee ni se registra su valor.
  - build_request(job): el payload documentado por el proveedor (probado en unidad, sin red).
  - run(job, approval): ejecuta. Los de pago exigen además aprobación explícita de gasto por trabajo.

Fuentes de precios/capacidades verificadas el 2026-12-05 (ver docs/MATRIZ_CONECTORES.md).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

KINDS = ("image", "video", "voice", "avatar", "assembly", "synthetic_test")


class ProviderNotConfigured(Exception):
    pass


class PaidApprovalRequired(Exception):
    pass


@dataclass(frozen=True)
class Profile:
    """Puntuaciones 0-5 declaradas a partir de documentación pública; se recalibran con mediciones reales (QA)."""
    quality: int = 0
    character_consistency: int = 0
    camera_control: int = 0
    max_duration_s: float = 0
    max_resolution_p: int = 0
    audio_lipsync: int = 0
    speed: int = 0
    commercial_license: bool = False
    max_reference_images: int = 0
    image_to_video: bool = False


@dataclass
class Job:
    kind: str
    prompt: str
    duration_s: float = 5
    resolution_p: int = 1080
    aspect: str = "16:9"
    references: list[str] = field(default_factory=list)   # rutas locales / ids de referencias maestras
    first_frame: str | None = None
    text: str | None = None          # voz
    voice_id: str | None = None
    language: str = "es"
    output_dir: str = "/tmp/viralix"
    name: str = "toma"
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProviderResult:
    ok: bool
    provider: str
    model: str
    output_path: str | None = None
    cost_usd: float = 0.0
    latency_ms: int = 0
    error: str | None = None
    ai_generated: bool = False
    synthetic_test: bool = False
    license: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


class ProviderAdapter:
    id: str = ""
    display: str = ""
    kind: str = ""
    model: str = ""
    paid: bool = True
    local: bool = False
    byok: bool = False
    env_keys: tuple[str, ...] = ()
    license: str = ""
    profile: Profile = Profile()
    docs: str = ""

    # --- coste estimado (USD) según tarifa pública verificada
    def estimate_cost_usd(self, job: Job) -> float:
        return 0.0

    def configured(self) -> bool:
        return bool(self.env_keys) and all(bool(os.environ.get(k)) for k in self.env_keys)

    def status(self) -> dict[str, Any]:
        return {"id": self.id, "display": self.display, "kind": self.kind, "model": self.model, "paid": self.paid,
                "local": self.local, "byok": self.byok, "configured": self.configured(),
                "env_keys_required": list(self.env_keys), "license": self.license, "docs": self.docs,
                "estado": "conectado" if self.configured() else "no_configurado"}

    def build_request(self, job: Job) -> dict[str, Any]:
        raise NotImplementedError

    def _call(self, job: Job, payload: dict[str, Any]) -> ProviderResult:  # pragma: no cover - requiere clave real
        raise ProviderNotConfigured(f"{self.id}: llamada real no habilitada en desarrollo")

    def run(self, job: Job, *, paid_approval: dict | None = None) -> ProviderResult:
        if not self.configured():
            raise ProviderNotConfigured(f"{self.id} no configurado en LICAN (faltan: {', '.join(self.env_keys) or 'binario/endpoint'})")
        if self.paid:
            ok = isinstance(paid_approval, dict) and paid_approval.get("provider") == self.id \
                and paid_approval.get("granted_by") == "owner" and float(paid_approval.get("max_usd", 0)) >= self.estimate_cost_usd(job) > 0
            if not ok:
                raise PaidApprovalRequired(f"{self.id} es de pago (~{self.estimate_cost_usd(job):.2f} USD): requiere aprobación explícita del propietario")
        t0 = time.perf_counter()
        res = self._call(job, self.build_request(job))
        res.latency_ms = res.latency_ms or int((time.perf_counter() - t0) * 1000)
        return res


# ============================================================ VÍDEO (pago, BYOK)
class RunwayGen4Turbo(ProviderAdapter):
    id, display, kind, model = "runway_gen4_turbo", "Runway Gen-4 Turbo", "video", "gen4_turbo"
    byok, env_keys = True, ("RUNWAYML_API_SECRET",)
    license = "Uso comercial según términos de Runway API (verificar contrato)"
    docs = "https://docs.dev.runwayml.com/guides/pricing/"
    profile = Profile(quality=4, character_consistency=3, camera_control=3, max_duration_s=10, max_resolution_p=720,
                      audio_lipsync=0, speed=4, commercial_license=True, max_reference_images=1, image_to_video=True)

    def estimate_cost_usd(self, job):
        return round(0.05 * max(2, min(10, job.duration_s)), 4)   # 5 créditos/s × 0,01 USD

    def build_request(self, job):
        if not job.first_frame:
            raise ValueError("gen4_turbo es image-to-video: falta first_frame")
        ratio = "720:1280" if job.aspect == "9:16" else "1280:720"
        return {"endpoint": "POST https://api.dev.runwayml.com/v1/image_to_video", "headers": {"X-Runway-Version": "2024-11-06"},
                "body": {"model": self.model, "promptImage": job.first_frame, "promptText": job.prompt[:1000],
                         "ratio": ratio, "duration": int(max(2, min(10, round(job.duration_s))))}}


class Kling40(ProviderAdapter):
    id, display, kind, model = "kling_4_0", "Kling 4.0", "video", "kling-4.0"
    byok, env_keys = True, ("KLING_API_KEY",)
    license = "Según términos de Kling API (verificar uso comercial)"
    docs = "https://kling.ai/document-api/pricing/base/video"
    profile = Profile(quality=5, character_consistency=4, camera_control=4, max_duration_s=30, max_resolution_p=2160,
                      audio_lipsync=2, speed=2, commercial_license=True, max_reference_images=10, image_to_video=True)

    def estimate_cost_usd(self, job):
        rate = 0.157 if job.resolution_p <= 720 else 0.235 if job.resolution_p <= 1080 else 0.549
        return round(rate * max(3, min(30, round(job.duration_s))), 4)

    def build_request(self, job):
        contents = [{"type": "prompt", "text": job.prompt[:2500]}]
        if job.first_frame:
            contents.append({"type": "first_frame", "image": job.first_frame})
        res = "720p" if job.resolution_p <= 720 else "1080p" if job.resolution_p <= 1080 else "4k"
        return {"endpoint": "POST /image-to-video/kling-4.0", "body": {"contents": contents,
                "settings": {"resolution": res, "duration": int(max(3, min(30, round(job.duration_s)))), "dynamic_range": "sdr"}}}


class GeminiOmniFlash(ProviderAdapter):
    """Sustituto oficial de Veo 3.1 (retirado de la Gemini API el 22-10-2026)."""
    id, display, kind, model = "gemini_omni_flash", "Google Gemini Omni 1.2 Flash (antes Veo)", "video", "gemini-omni-1.2-flash"
    byok, env_keys = True, ("GEMINI_API_KEY",)
    license = "Términos Gemini API de pago (sin nivel gratuito para vídeo)"
    docs = "https://aistudio.google.com/docs/omni"
    profile = Profile(quality=4, character_consistency=4, camera_control=3, max_duration_s=15, max_resolution_p=2160,
                      audio_lipsync=4, speed=3, commercial_license=True, max_reference_images=6, image_to_video=True)

    def estimate_cost_usd(self, job):
        rate = 0.07 if job.resolution_p <= 720 else 0.104 if job.resolution_p <= 1080 else 0.209
        return round(rate * max(1, min(15, job.duration_s)), 4)

    def build_request(self, job):
        inputs: list[dict] = [{"type": "image", "ref": r} for r in job.references[:6]]
        inputs.append({"type": "text", "text": job.prompt[:4000]})
        return {"endpoint": "client.interactions.create", "body": {"model": self.model, "input": inputs,
                "duration_s": min(15, job.duration_s), "aspect": job.aspect}}


# ============================================================ IMAGEN
class RunwayGen4Image(ProviderAdapter):
    id, display, kind, model = "runway_gen4_image", "Runway Gen-4 Image", "image", "gen4_image"
    byok, env_keys = True, ("RUNWAYML_API_SECRET",)
    license = "Según términos de Runway API"
    docs = "https://docs.dev.runwayml.com/guides/pricing/"
    profile = Profile(quality=4, character_consistency=4, camera_control=2, max_resolution_p=1080, speed=4,
                      commercial_license=True, max_reference_images=3)

    def estimate_cost_usd(self, job):
        return 0.05 if job.resolution_p <= 720 else 0.08

    def build_request(self, job):
        return {"endpoint": "POST https://api.dev.runwayml.com/v1/text_to_image",
                "body": {"model": self.model, "promptText": job.prompt[:1000], "ratio": "1080:1920" if job.aspect == "9:16" else "1920:1080",
                         "referenceImages": [{"uri": r, "tag": f"ref{i}"} for i, r in enumerate(job.references[:3])]}}


class ComfyUILocal(ProviderAdapter):
    """Motor local/gratuito: ComfyUI con FLUX.1 [schnell] (Apache-2.0) para imagen y Wan 2.2 (Apache-2.0) para vídeo.
    Requiere GPU propia (Wan2.2-TI2V-5B ~8 GB VRAM con offload). Se activa con VIRALIX_COMFYUI_URL."""
    paid, local = False, True
    env_keys = ("VIRALIX_COMFYUI_URL",)
    license = "Apache-2.0 (FLUX.1 schnell / Wan 2.2): uso comercial permitido conservando avisos"
    docs = "https://docs.comfy.org/tutorials/video/wan/wan2_2"

    def build_request(self, job):
        return {"endpoint": "POST {VIRALIX_COMFYUI_URL}/prompt", "workflow": self.model,
                "inputs": {"prompt": job.prompt, "seed": job.params.get("seed", 0), "frames": int(job.duration_s * 16),
                           "width": 720 if job.aspect == "9:16" else 1280, "height": 1280 if job.aspect == "9:16" else 720,
                           "references": job.references, "first_frame": job.first_frame}}


class ComfyFluxSchnell(ComfyUILocal):
    id, display, kind, model = "comfy_flux_schnell", "Local · FLUX.1 schnell (ComfyUI)", "image", "flux1-schnell"
    profile = Profile(quality=3, character_consistency=2, camera_control=1, max_resolution_p=1024, speed=3,
                      commercial_license=True, max_reference_images=1)


class ComfyWan22(ComfyUILocal):
    id, display, kind, model = "comfy_wan22", "Local · Wan 2.2 TI2V-5B (ComfyUI)", "video", "wan2.2-ti2v-5b"
    profile = Profile(quality=3, character_consistency=2, camera_control=2, max_duration_s=5, max_resolution_p=720,
                      audio_lipsync=0, speed=1, commercial_license=True, max_reference_images=1, image_to_video=True)


# ============================================================ VOZ
class ElevenLabsTTS(ProviderAdapter):
    id, display, kind, model = "elevenlabs_tts", "ElevenLabs TTS (multilingüe)", "voice", "eleven_multilingual_v2"
    byok, env_keys = True, ("ELEVENLABS_API_KEY",)
    license = "Comercial solo en planes de pago; el plan gratuito exige atribución y no es comercial"
    docs = "https://elevenlabs.io/pricing/api"
    profile = Profile(quality=5, character_consistency=5, audio_lipsync=0, speed=5, commercial_license=True)

    def estimate_cost_usd(self, job):
        return round(0.08 * max(1, len(job.text or "")) / 1000, 5)

    def build_request(self, job):
        if not job.text or not job.voice_id:
            raise ValueError("faltan text o voice_id")
        return {"endpoint": f"POST https://api.elevenlabs.io/v1/text-to-speech/{job.voice_id}",
                "body": {"text": job.text[:10000], "model_id": self.model, "language_code": job.language}}


class PiperLocal(ProviderAdapter):
    """Voz local gratuita (Piper). es_ES-davefx-medium: uso comercial sin atribución (CC0). Activa con VIRALIX_PIPER_MODEL + binario piper."""
    id, display, kind, model = "piper_local", "Local · Piper TTS", "voice", "es_ES-davefx-medium"
    paid, local = False, True
    env_keys = ("VIRALIX_PIPER_MODEL",)
    license = "Piper (GPL) + voz es_ES-davefx (CC0): uso comercial permitido"
    docs = "https://github.com/OHF-Voice/piper1-gpl/blob/main/docs/COMMERCIAL_USE.md"
    profile = Profile(quality=2, character_consistency=4, speed=4, commercial_license=True)

    def configured(self):
        return super().configured() and shutil.which("piper") is not None

    def build_request(self, job):
        return {"cmd": ["piper", "--model", os.environ.get("VIRALIX_PIPER_MODEL", "<modelo>"), "--output_file", f"{job.output_dir}/{job.name}.wav"],
                "stdin": job.text or ""}

    def _call(self, job, payload):  # pragma: no cover - requiere piper instalado
        Path(job.output_dir).mkdir(parents=True, exist_ok=True)
        p = subprocess.run(payload["cmd"], input=payload["stdin"], text=True, capture_output=True, timeout=120)
        out = payload["cmd"][-1]
        return ProviderResult(p.returncode == 0 and Path(out).is_file(), self.id, self.model, out if p.returncode == 0 else None,
                              error=None if p.returncode == 0 else p.stderr[-300:], ai_generated=True, license=self.license)


# ============================================================ AVATAR (opcional)
class HeyGenAvatar(ProviderAdapter):
    id, display, kind, model = "heygen_avatar", "HeyGen (avatares/presentadores, opcional)", "avatar", "avatar_iii"
    byok, env_keys = True, ("HEYGEN_API_KEY",)
    license = "Según términos HeyGen API (pago por uso, sin créditos gratis desde 02-2026)"
    docs = "https://help.heygen.com/en/articles/10060327-heygen-api-pricing-subscriptions-explained"
    profile = Profile(quality=4, character_consistency=5, camera_control=1, max_duration_s=300, max_resolution_p=1080,
                      audio_lipsync=5, speed=3, commercial_license=True)

    def estimate_cost_usd(self, job):
        return round(0.60 / 60 * job.duration_s, 4)   # Avatar III Digital Twin 0,60 USD/min

    def build_request(self, job):
        return {"endpoint": "POST https://api.heygen.com/v2/video/generate",
                "body": {"video_inputs": [{"character": {"type": "avatar", "avatar_id": job.params.get("avatar_id")},
                                           "voice": {"type": "text", "input_text": job.text or "", "voice_id": job.voice_id}}],
                         "dimension": {"width": 720, "height": 1280} if job.aspect == "9:16" else {"width": 1280, "height": 720}}}


# ============================================================ MONTAJE (local, real)
class FFmpegAssembly(ProviderAdapter):
    id, display, kind, model = "ffmpeg_local", "FFmpeg local (montaje/exportación)", "assembly", "ffmpeg"
    paid, local = False, True
    license = "LGPL/GPL (herramienta); no aporta contenido"
    docs = "https://ffmpeg.org/ffmpeg.html"
    profile = Profile(quality=5, speed=5, commercial_license=True, max_resolution_p=2160)

    def configured(self):
        return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


# ============================================================ PRUEBAS (NO es IA)
class SyntheticTestSource(ProviderAdapter):
    """Genera clips de PRUEBA con ffmpeg (patrón + texto). NO es IA, NO es entregable.
    Solo seleccionable con allow_synthetic_test=True (tests). Sus salidas quedan marcadas y el QA bloquea su entrega."""
    id, display, kind, model = "synthetic_test", "Fuente sintética de prueba (ffmpeg, no IA)", "synthetic_test", "ffmpeg-testsrc2"
    paid, local = False, True
    license = "solo_pruebas_no_entregable"
    profile = Profile(quality=0, character_consistency=0, max_duration_s=60, max_resolution_p=1080, speed=5)

    def configured(self):
        return shutil.which("ffmpeg") is not None

    def build_request(self, job):
        return {"duration_s": job.duration_s, "aspect": job.aspect, "seed": int(job.params.get("seed", 0))}

    def _call(self, job, payload):
        Path(job.output_dir).mkdir(parents=True, exist_ok=True)
        w, h = (720, 1280) if job.aspect == "9:16" else (1280, 720)
        out = Path(job.output_dir) / f"{job.name}.mp4"
        color = job.params.get("color", "0x1f6f5c")
        label = (job.params.get("label") or "PRUEBA SINTETICA - NO IA").replace(":", " ").replace("'", " ")[:60]
        vf = (f"color=c={color}:s={w}x{h}:d={payload['duration_s']}:r=24[bg];"
              f"testsrc2=s={w // 3}x{h // 3}:d={payload['duration_s']}:r=24[ts];[bg][ts]overlay=(W-w)/2:(H-h)/2,"
              f"drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf:text='{label}':fontcolor=white:fontsize={max(18, w // 30)}:x=(w-tw)/2:y=h*0.1")
        p = subprocess.run(["ffmpeg", "-y", "-v", "error", "-filter_complex", vf, "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-t", str(payload["duration_s"]), str(out)], capture_output=True, text=True, timeout=120)
        ok = p.returncode == 0 and out.is_file()
        return ProviderResult(ok, self.id, self.model, str(out) if ok else None, error=None if ok else p.stderr[-300:],
                              ai_generated=False, synthetic_test=True, license=self.license)


ALL_ADAPTERS: list[ProviderAdapter] = [ComfyFluxSchnell(), ComfyWan22(), RunwayGen4Image(), RunwayGen4Turbo(), Kling40(),
                                       GeminiOmniFlash(), ElevenLabsTTS(), PiperLocal(), HeyGenAvatar(), FFmpegAssembly(),
                                       SyntheticTestSource()]


def registry() -> dict[str, ProviderAdapter]:
    return {a.id: a for a in ALL_ADAPTERS}


def connector_status() -> list[dict[str, Any]]:
    return [a.status() for a in ALL_ADAPTERS]
