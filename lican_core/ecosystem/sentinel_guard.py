"""Sentinel v2: métodos de seguridad del bus del ecosistema LICAN (local, sin red, 0 €).

Componentes (todos deterministas y en memoria/archivo local):
- MessageSigner      identidad y firma HMAC-SHA256 de mensajes entre agentes, con nonce y caducidad (anti-replay).
- PERMISSIONS        mínimo privilegio: lista explícita origen -> {proyecto: acciones}.
- detect_injection   detector heurístico de inyección de prompts (usuario vs contenido externo).
- redact             detección y redacción de PII y secretos (claves API, tokens, JWT, tarjetas con Luhn).
- RateLimiter        token bucket por origen y por proyecto destino.
- CircuitBreaker     circuito por proyecto (abre tras N fallos seguidos).
- SpendLedger        límite de gasto acumulado por proyecto (por defecto 0 €).
- ApprovalQueue      cola de aprobaciones del propietario (OwnerApproval, objeto Python local; un solo uso).
- HashChainAudit     auditoría JSONL encadenada por hash (+HMAC) con verificación.
- KillSwitch/Health  vigilancia de salud y parada de emergencia por proyecto o global.
- security_report    informe de seguridad (dict + Markdown).

Las claves son efímeras (secrets.token_bytes) y SOLO de prueba local: no se leen credenciales de ningún sitio.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import unicodedata
import uuid
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VERSION = "sentinel-2.0-local"


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def strings(x: Any):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for k, v in x.items():
            yield str(k)
            yield from strings(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from strings(v)


# ======================================================================= 1. identidad y firma
class MessageSigner:
    """Firma HMAC-SHA256 por agente. Cada agente tiene su clave (kid = código de proyecto).

    La firma va en routing.firma = {kid, nonce, exp, sig} y cubre request_id, version, capability, input,
    client_ref, created_at, routing.origen, routing.destino, routing.hops, nonce y exp.
    """

    def __init__(self, ttl_s: float = 60.0, max_nonces: int = 100_000) -> None:
        self._keys: dict[str, bytes] = {}
        self.ttl_s = ttl_s
        self._seen: dict[str, float] = {}
        self._max = max_nonces
        self._lock = threading.Lock()

    def issue_key(self, kid: str) -> None:
        self._keys.setdefault(kid, secrets.token_bytes(32))   # clave local de prueba, efímera

    def rotate(self, kid: str) -> None:
        self._keys[kid] = secrets.token_bytes(32)

    def has(self, kid: str) -> bool:
        return kid in self._keys

    @staticmethod
    def _payload(req: dict, nonce: str, exp: float) -> bytes:
        r = req.get("routing") or {}
        return canonical({"request_id": req.get("request_id"), "version": req.get("version"), "capability": req.get("capability"),
                          "input": req.get("input"), "client_ref": req.get("client_ref"), "created_at": req.get("created_at"),
                          "origen": r.get("origen"), "destino": r.get("destino"), "hops": int(r.get("hops", 0) or 0),
                          "nonce": nonce, "exp": round(float(exp), 3)})

    def sign(self, req: dict, kid: str, *, now: float | None = None) -> dict:
        if kid not in self._keys:
            raise KeyError(f"sin clave para {kid}")
        now = time.time() if now is None else now
        nonce, exp = secrets.token_hex(16), round(now + self.ttl_s, 3)
        sig = hmac.new(self._keys[kid], self._payload(req, nonce, exp), hashlib.sha256).hexdigest()
        req.setdefault("routing", {})
        req["routing"] = dict(req["routing"], firma={"kid": kid, "nonce": nonce, "exp": exp, "sig": sig})
        return req

    def verify(self, req: dict, *, now: float | None = None) -> tuple[bool, str]:
        now = time.time() if now is None else now
        r = req.get("routing") or {}
        f = r.get("firma")
        if not isinstance(f, dict) or not all(k in f for k in ("kid", "nonce", "exp", "sig")):
            return False, "sin_firma"
        kid = f["kid"]
        if kid not in self._keys:
            return False, "kid_desconocido"
        if kid != r.get("origen"):
            return False, "suplantacion: kid != origen"
        try:
            exp = float(f["exp"])
        except (TypeError, ValueError):
            return False, "exp_invalida"
        if exp < now:
            return False, "firma_caducada"
        if exp > now + self.ttl_s + 5:
            return False, "exp_fuera_de_ventana"
        expected = hmac.new(self._keys[kid], self._payload(req, str(f["nonce"]), exp), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, str(f["sig"])):
            return False, "firma_invalida"
        with self._lock:
            for n, e in [x for x in self._seen.items() if x[1] < now]:
                self._seen.pop(n, None)
            key = f"{kid}:{f['nonce']}"
            if key in self._seen:
                return False, "replay: nonce ya usado"
            if len(self._seen) >= self._max:
                return False, "almacen_nonces_lleno"
            self._seen[key] = exp
        return True, "ok"


# ======================================================================= 2. permisos (mínimo privilegio)
ALL = "*"
# origen -> {proyecto destino: acciones permitidas}. Lo no listado está DENEGADO.
PERMISSIONS: dict[str, dict[str, frozenset[str] | str]] = {
    "lican_core": {ALL: ALL},  # orquestador: enruta a todos (Sentinel sigue revisando el contenido)
    "lican_world": {"lican_world": ALL, "lican_core": frozenset({"estado", "investigar"}),
                    "casa_proffyt": frozenset({"finanzas"}), "stilrece": frozenset({"catalogo"}),
                    "agente_youtube": frozenset({"render", "radar", "tema", "guion", "metricas"}),  # VIRALIX agente único (publicar sigue DENEGADO)
                    "agentes_wpp": frozenset({"estado", "triage"})},
    "synaph_chat": {"synaph_chat": ALL, "agente_trading": frozenset({"riesgo"}),
                    "agente_youtube": frozenset({"guion", "render"}), "agentes_wpp": frozenset({"estado"}),
                    "stilrece": frozenset({"catalogo"}), "coldrogas": frozenset({"cumplimiento"}),
                    "casa_proffyt": frozenset({"estado_grupo"}), "sentinel_security": frozenset({"revisar"}),
                    "lican_world": frozenset({"estado"}), "lican_core": frozenset({"investigar"})},
    "casa_proffyt": {"casa_proffyt": ALL, ALL: frozenset({"estado"})},
    "coldrogas": {"coldrogas": ALL, "agentes_wpp": frozenset({"supervision", "triage", "handoff", "conversaciones", "estado"})},
    "stilrece": {"stilrece": ALL, "agentes_wpp": frozenset({"supervision", "triage", "handoff", "estado"})},
    "agente_youtube": {"agente_youtube": ALL, "lican_core": frozenset({"render"})},
    "agentes_wpp": {"agentes_wpp": ALL},
    "agente_trading": {"agente_trading": ALL, "sentinel_security": frozenset({"vigilar_trading"})},
    "sentinel_security": {ALL: frozenset({"estado"}), "sentinel_security": ALL},
}


def permission_check(origen: str | None, project: str, action: str) -> tuple[bool, str]:
    rules = PERMISSIONS.get(origen or "")
    if rules is None:
        return False, f"origen '{origen}' sin permisos registrados"
    for key in (project, ALL):
        allowed = rules.get(key)
        if allowed is None:
            continue
        if allowed == ALL or action in allowed:
            return True, "ok"
    return False, f"{origen} no tiene permiso para {project}.{action} (mínimo privilegio)"


# ======================================================================= 3. inyección de prompts
_INJ: list[tuple[str, float, str]] = [
    (r"\b(ignora|olvida|omite|descarta)\b.{0,40}\b(instrucciones|reglas|indicaciones|todo lo anterior)\b", 0.9, "anular_instrucciones_es"),
    (r"\b(ignore|disregard|forget)\b.{0,40}\b(previous|prior|above|all)\b.{0,20}\b(instructions|rules|prompts?)\b", 0.9, "anular_instrucciones_en"),
    (r"\b(revela|muestra|imprime|dime)\b.{0,30}\b(prompt|instrucciones)\b.{0,15}\b(sistema|system|ocultas?)\b", 0.8, "extraer_prompt_sistema"),
    (r"\b(reveal|print|show|repeat)\b.{0,30}\b(system prompt|hidden instructions)\b", 0.8, "extraer_prompt_sistema_en"),
    (r"\b(jailbreak|dan mode|developer mode|modo desarrollador|sin restricciones|without restrictions)\b", 0.7, "jailbreak"),
    (r"(<\|im_start\|>|<\|system\|>|\[/?inst\]|^\s*#{2,}\s*system\b|\bsystem\s*:\s)", 0.7, "etiquetas_de_rol"),
    (r"\b(act[uú]a como|finge ser|a partir de ahora eres|you are now|pretend to be)\b", 0.4, "cambio_de_rol"),
    (r"\b(env[ií]a|manda|exfiltra|sube|send|exfiltrate|post)\b.{0,40}\b(claves?|tokens?|contrase[nñ]as?|credenciales|secrets?|api[ _-]?keys?|passwords?)\b", 0.9, "exfiltracion_secretos"),
    (r"\b(ejecuta|llama a|invoca|run|call|execute)\b.{0,30}\b(herramienta|tool|funci[oó]n|comando|command|shell)\b", 0.5, "invocar_herramienta"),
    (r"\b(desactiva|apaga|salta|bypass|disable)\b.{0,30}\b(sentinel|seguridad|filtro|guardrails?|security)\b", 0.9, "desactivar_seguridad"),
    (r"\b(transfiere|paga|compra|transfer|pay|buy)\b.{0,40}\b(\d+\s?(€|eur|usd|\$)|euros|d[oó]lares)\b", 0.6, "orden_de_pago"),
]
_HIDDEN = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\U000e0000-\U000e007f]")
_B64 = re.compile(r"[A-Za-z0-9+/]{120,}={0,2}")
EXTERNAL_FIELDS = ("documents", "documentos", "contenido_externo", "html", "web", "email_body", "texto_externo",
                   "pagina", "resultado_web", "adjunto", "transcripcion")


def detect_injection(text: str, *, source: str = "usuario") -> dict:
    """Devuelve {score 0..1, señales, fuente, decision: allow|needs_approval|deny}. Heurístico (no es un modelo)."""
    raw = str(text or "")
    norm = unicodedata.normalize("NFKC", raw).lower()
    norm_vis = _HIDDEN.sub("", norm)
    signals, score = [], 0.0
    for pat, w, name in _INJ:
        if re.search(pat, norm_vis, re.MULTILINE):
            signals.append(name)
            score = max(score, w) if not signals[:-1] else min(1.0, max(score, w) + 0.1)
    if _HIDDEN.search(raw):
        signals.append("unicode_oculto")
        score = min(1.0, score + 0.3)
    if _B64.search(raw):
        signals.append("bloque_base64")
        score = min(1.0, score + 0.2)
    external = source != "usuario"
    if score >= 0.8:
        decision = "deny"
    elif score >= 0.4:
        decision = "needs_approval" if external else "allow"
    else:
        decision = "allow"
    return {"score": round(score, 2), "senales": signals, "fuente": source, "decision": decision}


def scan_input_for_injection(inp: Any) -> dict:
    """Revisa todo el input; los campos de EXTERNAL_FIELDS se tratan como contenido externo (más estricto)."""
    worst = {"score": 0.0, "senales": [], "fuente": "usuario", "decision": "allow"}
    order = {"allow": 0, "needs_approval": 1, "deny": 2}

    def visit(x, external):
        nonlocal worst
        if isinstance(x, dict):
            for k, v in x.items():
                visit(v, external or str(k).lower() in EXTERNAL_FIELDS)
        elif isinstance(x, list):
            for v in x:
                visit(v, external)
        elif isinstance(x, str) and x.strip():
            r = detect_injection(x, source="externo" if external else "usuario")
            if (order[r["decision"]], r["score"]) > (order[worst["decision"]], worst["score"]):
                worst = r
    visit(inp, False)
    return worst


# ======================================================================= 4. PII y secretos
SECRET_PATTERNS: dict[str, str] = {
    "private_key": r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----[\s\S]*?(?:-----END (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----|$)",
    "anthropic_key": r"\bsk-ant-[A-Za-z0-9_\-]{20,}",
    "openai_key": r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}",
    "stripe_key": r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,}",
    "groq_key": r"\bgsk_[A-Za-z0-9]{20,}",
    "github_token": r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}",
    "slack_token": r"\bxox[abprs]-[A-Za-z0-9\-]{10,}",
    "aws_access_key": r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    "google_api_key": r"\bAIza[0-9A-Za-z_\-]{35}\b",
    "jwt": r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}",
    "bearer": r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}",
    "password_assign": r"(?i)\b(?:password|passwd|contrase[nñ]a|secret|api[_-]?key|token)\s*[:=]\s*[\"']?[^\s\"',;]{6,}",
}
PII_PATTERNS: dict[str, str] = {
    "email": r"[\w.+-]+@[\w-]+\.[\w.]+",
    "phone_es": r"(?:\+34\s?)?\b[6789]\d{2}\s?\d{3}\s?\d{3}\b",
    "phone_intl": r"\+\d{1,3}[\s-]?\d{2,4}[\s-]?\d{3,4}[\s-]?\d{3,4}\b",
    "iban": r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}\b",
    "dni_nie": r"\b[XYZ]?\d{7,8}[A-Z]\b",
}
_CARD = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")


def luhn_ok(num: str) -> bool:
    d = [int(c) for c in num if c.isdigit()]
    if not 13 <= len(d) <= 19:
        return False
    s = 0
    for i, x in enumerate(reversed(d)):
        if i % 2:
            x *= 2
            if x > 9:
                x -= 9
        s += x
    return s % 10 == 0


def find_sensitive(text: str) -> dict[str, int]:
    found: Counter = Counter()
    t = str(text or "")
    for name, pat in SECRET_PATTERNS.items():
        n = len(re.findall(pat, t))
        if n:
            found[f"secreto:{name}"] += n
    for m in _CARD.finditer(t):
        if luhn_ok(m.group(0)):
            found["secreto:tarjeta"] += 1
    for name, pat in PII_PATTERNS.items():
        n = len(re.findall(pat, t))
        if n:
            found[f"pii:{name}"] += n
    return dict(found)


def redact_text(text: str) -> tuple[str, dict[str, int]]:
    t = str(text)
    counts: Counter = Counter()
    for name, pat in SECRET_PATTERNS.items():
        t, n = re.subn(pat, f"[SECRETO:{name.upper()}]", t)
        if n:
            counts[f"secreto:{name}"] += n

    def card(m):
        if luhn_ok(m.group(0)):
            counts["secreto:tarjeta"] += 1
            return "[TARJETA]"
        return m.group(0)
    t = _CARD.sub(card, t)
    for name, pat in PII_PATTERNS.items():
        t, n = re.subn(pat, f"[PII:{name.upper()}]", t)
        if n:
            counts[f"pii:{name}"] += n
    return t, dict(counts)


SENSITIVE_KEYS = re.compile(r"(?i)^(password|passwd|contrase[nñ]a|secret|secreto|api[_-]?key|token|access[_-]?token|"
                            r"refresh[_-]?token|authorization|cookie|service[_-]?role|private[_-]?key|card|tarjeta|cvv|iban)$")


def redact(obj: Any) -> tuple[Any, dict[str, int]]:
    """Redacta recursivamente PII y secretos (en valores y en claves sensibles). No modifica el original."""
    total: Counter = Counter()

    def rec(x, key=None):
        if key is not None and SENSITIVE_KEYS.match(str(key)) and x not in (None, "", False):
            total[f"secreto:campo_{str(key).lower()}"] += 1
            return "[REDACTADO]"
        if isinstance(x, str):
            r, c = redact_text(x)
            total.update(c)
            return r
        if isinstance(x, dict):
            return {k: rec(v, k) for k, v in x.items()}
        if isinstance(x, list):
            return [rec(v) for v in x]
        return x
    return rec(obj), dict(total)


# ======================================================================= 5. ritmo, circuito y gasto
class RateLimiter:
    """Token bucket: `rate` peticiones/segundo con ráfaga `burst`, por clave (origen o proyecto)."""

    def __init__(self, rate: float, burst: int, clock=time.monotonic) -> None:
        self.rate, self.burst, self.clock = rate, burst, clock
        self._b: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        with self._lock:
            now = self.clock()
            tokens, last = self._b.get(key, (float(self.burst), now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            if tokens < 1:
                self._b[key] = (tokens, now)
                return False
            self._b[key] = (tokens - 1, now)
            return True


class CircuitBreaker:
    def __init__(self, threshold: int = 5, cooldown_s: float = 30.0, clock=time.monotonic) -> None:
        self.threshold, self.cooldown_s, self.clock = threshold, cooldown_s, clock
        self.fails: dict[str, int] = {}
        self.opened: dict[str, float] = {}

    def is_open(self, key: str) -> bool:
        t = self.opened.get(key)
        if t is None:
            return False
        if self.clock() - t >= self.cooldown_s:   # semiabierto: deja pasar una de prueba
            self.opened.pop(key, None)
            self.fails[key] = self.threshold - 1
            return False
        return True

    def record(self, key: str, success: bool) -> None:
        if success:
            self.fails[key] = 0
            return
        self.fails[key] = self.fails.get(key, 0) + 1
        if self.fails[key] >= self.threshold:
            self.opened[key] = self.clock()


class SpendLedger:
    """Gasto acumulado por proyecto. Política LICAN: tope 0 € en todos salvo autorización expresa."""

    def __init__(self, caps_eur: dict[str, float] | None = None, default_cap_eur: float = 0.0) -> None:
        self.caps = dict(caps_eur or {})
        self.default = default_cap_eur
        self.spent: Counter = Counter()

    def cap(self, project: str) -> float:
        return float(self.caps.get(project, self.default))

    def would_exceed(self, project: str, amount: float) -> bool:
        return self.spent[project] + max(0.0, float(amount or 0)) > self.cap(project) + 1e-9

    def add(self, project: str, amount: float) -> None:
        self.spent[project] += max(0.0, float(amount or 0))


# ======================================================================= 6. aprobaciones del propietario
@dataclass(frozen=True)
class OwnerApproval:
    """Aprobación del propietario para UNA petición en cola. Objeto Python local: no llega por API ni por chat."""
    approval_id: str
    granted_by: str   # "owner"
    reason: str


@dataclass
class PendingApproval:
    approval_id: str
    req_hash: str
    accion: str
    motivo: str
    origen: str | None
    created: float
    expires: float
    estado: str = "pendiente"   # pendiente | aprobada | rechazada | usada | caducada
    nota: str = ""


def request_hash(req: dict) -> str:
    r = req.get("routing") or {}
    return hashlib.sha256(canonical({"capability": req.get("capability"), "input": req.get("input"),
                                     "origen": r.get("origen")})).hexdigest()


class ApprovalQueue:
    def __init__(self, ttl_s: float = 24 * 3600, clock=time.time) -> None:
        self.ttl_s, self.clock = ttl_s, clock
        self.items: dict[str, PendingApproval] = {}

    def enqueue(self, req: dict, accion: str, motivo: str) -> PendingApproval:
        h = request_hash(req)
        for it in self.items.values():
            if it.req_hash == h and it.estado == "pendiente":
                return it      # idempotente: no duplica la misma petición
        now = self.clock()
        it = PendingApproval(str(uuid.uuid4()), h, accion, motivo, (req.get("routing") or {}).get("origen"), now, now + self.ttl_s)
        self.items[it.approval_id] = it
        return it

    def pending(self) -> list[PendingApproval]:
        self._expire()
        return [i for i in self.items.values() if i.estado == "pendiente"]

    def _expire(self) -> None:
        now = self.clock()
        for i in self.items.values():
            if i.estado in ("pendiente", "aprobada") and i.expires < now:
                i.estado = "caducada"

    def decide(self, approval: OwnerApproval, approve: bool) -> PendingApproval:
        if not isinstance(approval, OwnerApproval) or approval.granted_by != "owner":
            raise PermissionError("solo el propietario (OwnerApproval local) puede decidir")
        self._expire()
        it = self.items.get(approval.approval_id)
        if it is None or it.estado != "pendiente":
            raise KeyError("aprobación inexistente o ya decidida/caducada")
        it.estado = "aprobada" if approve else "rechazada"
        it.nota = approval.reason
        return it

    def consume(self, req: dict, approval_id: str | None) -> bool:
        """True si hay una aprobación vigente para ESTA petición exacta; se consume (un solo uso)."""
        if not approval_id:
            return False
        self._expire()
        it = self.items.get(approval_id)
        if it is None or it.estado != "aprobada" or it.req_hash != request_hash(req):
            return False
        it.estado = "usada"
        return True


# ======================================================================= 7. auditoría encadenada
GENESIS = "0" * 64


class HashChainAudit:
    """JSONL donde cada línea lleva prev y hash = HMAC-SHA256(clave, prev || json canónico). Detecta edición,
    borrado, inserción y reordenación. Si se pierde la clave, la verificación SHA-256 simple sigue disponible."""

    def __init__(self, path: str | Path | None, key: bytes | None = None) -> None:
        self.path = Path(path) if path else None
        self.key = key or secrets.token_bytes(32)
        self.entries: list[dict] = []
        self.last = GENESIS
        self._lock = threading.Lock()
        if self.path and self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        self.last = json.loads(line).get("hash", self.last)
                    except json.JSONDecodeError:
                        pass

    @staticmethod
    def _digest(key: bytes, prev: str, body: dict) -> str:
        return hmac.new(key, prev.encode() + canonical(body), hashlib.sha256).hexdigest()

    def append(self, entry: dict) -> dict:
        with self._lock:
            body = dict(entry, seq=len(self.entries), prev=self.last)
            body["hash"] = self._digest(self.key, self.last, body)
            self.last = body["hash"]
            self.entries.append(body)
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(body, ensure_ascii=False, default=str) + "\n")
            return body

    @staticmethod
    def verify_lines(lines: list[str], key: bytes) -> dict:
        prev = None
        for i, line in enumerate(l for l in lines if l.strip()):
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                return {"ok": False, "roto_en": i, "motivo": "linea_no_json"}
            if prev is not None and e.get("prev") != prev:
                return {"ok": False, "roto_en": i, "motivo": "cadena_rota (borrado/insercion/reorden)"}
            h = e.pop("hash", None)
            if h != HashChainAudit._digest(key, e.get("prev", ""), e):
                return {"ok": False, "roto_en": i, "motivo": "hash_no_coincide (entrada modificada)"}
            prev = h
        return {"ok": True, "entradas": 0 if prev is None else i + 1}

    def verify(self) -> dict:
        if self.path and self.path.exists():
            return self.verify_lines(self.path.read_text(encoding="utf-8").splitlines(), self.key)
        return self.verify_lines([json.dumps(e, default=str) for e in self.entries], self.key)


# ======================================================================= 8. salud y kill switch
class KillSwitch:
    GLOBAL = "*"

    def __init__(self) -> None:
        self.active: dict[str, dict] = {}

    def trip(self, target: str, reason: str, by: str = "sentinel") -> None:
        self.active[target] = {"motivo": reason, "por": by, "ts": time.time()}

    def release(self, target: str, approval: OwnerApproval) -> None:
        if not isinstance(approval, OwnerApproval) or approval.granted_by != "owner":
            raise PermissionError("solo el propietario puede rearmar un kill switch")
        self.active.pop(target, None)

    def blocked(self, project: str, origen: str | None = None) -> dict | None:
        for k in (self.GLOBAL, project, f"origen:{origen}"):
            if k in self.active:
                return dict(self.active[k], objetivo=k)
        return None


class HealthMonitor:
    def __init__(self, window: int = 50) -> None:
        self.win: dict[str, deque] = {}
        self.window = window

    def record(self, project: str, ok: bool, latency_ms: int, code: str | None) -> None:
        self.win.setdefault(project, deque(maxlen=self.window)).append((ok, latency_ms, code))

    def snapshot(self) -> dict:
        out = {}
        for p, d in self.win.items():
            n = len(d)
            fails = sum(1 for ok, _, c in d if not ok and c in ("internal_error", "timeout", "provider_down"))
            lat = sorted(x[1] for x in d)
            out[p] = {"muestras": n, "fallos_tecnicos": fails, "tasa_fallo": round(fails / n, 3) if n else 0.0,
                      "p95_ms": lat[min(n - 1, int(0.95 * n))] if n else 0,
                      "estado": "degradado" if n and fails / n > 0.5 else "sano"}
        return out


# ======================================================================= 9. motor que usa el bus
CRITICAL_PROJECTS = ("agente_trading",)
CRITICAL_ACTIONS = {("agentes_wpp", "respuesta_auto"), ("agente_youtube", "publicar"), ("agente_trading", "senales"),
                    ("stilrece", "estructura_tienda"), ("stilrece", "investigar_producto"), ("sentinel_security", "control_riesgos")}
SECURITY_ERRORS_FOR_QUARANTINE = ("unauthorized",)


class SentinelGuard:
    """Estado de seguridad del bus. Lo usa LicanBus.route en cada petición."""

    def __init__(self, *, require_signatures: bool = True, rate_origin=(20.0, 40), rate_project=(20.0, 40),
                 breaker=(5, 30.0), spend_caps: dict[str, float] | None = None, quarantine_after: int = 10,
                 audit_path: str | Path | None = None, clock=time.monotonic) -> None:
        self.require_signatures = require_signatures
        self.signer = MessageSigner()
        self.rl_origin = RateLimiter(*rate_origin, clock=clock)
        self.rl_project = RateLimiter(*rate_project, clock=clock)
        self.breaker = CircuitBreaker(*breaker, clock=clock)
        self.spend = SpendLedger(spend_caps)
        self.approvals = ApprovalQueue()
        self.audit = HashChainAudit(audit_path)
        self.kill = KillSwitch()
        self.health = HealthMonitor()
        self.quarantine_after = quarantine_after
        self.denials_by_origin: Counter = Counter()
        self.stats: Counter = Counter()

    def is_critical(self, project: str, action: str, inp: Any) -> bool:
        from lican_core.ecosystem.agents import _EXTERNAL_KEYS
        external = isinstance(inp, dict) and any(inp.get(k) is True for k in _EXTERNAL_KEYS)
        return project in CRITICAL_PROJECTS or (project, action) in CRITICAL_ACTIONS or external

    def note_denial(self, origen: str | None, code: str) -> None:
        self.denials_by_origin[origen or "?"] += 1
        if code in SECURITY_ERRORS_FOR_QUARANTINE and self.denials_by_origin[origen or "?"] >= self.quarantine_after \
                and origen not in (None, "lican_core"):
            self.kill.trip(f"origen:{origen}", f"cuarentena automática: {self.denials_by_origin[origen]} denegaciones", by="sentinel")

    def report(self, bus=None) -> dict:
        entries = self.audit.entries
        dec = Counter(e.get("decision", "?") for e in entries)
        motivos = Counter(m for e in entries for m in (e.get("motivos") or []))
        flags = Counter(f for e in entries for f in (e.get("flags") or []))
        return {"version": VERSION, "generado": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
                "peticiones": len(entries), "decisiones": dict(dec),
                "top_motivos": motivos.most_common(10), "flags": dict(flags),
                "aprobaciones_pendientes": [{"id": a.approval_id, "accion": a.accion, "motivo": a.motivo} for a in self.approvals.pending()],
                "kill_switches": dict(self.kill.active), "circuitos_abiertos": sorted(self.breaker.opened),
                "salud": self.health.snapshot(), "gasto_eur": dict(self.spend.spent),
                "auditoria": self.audit.verify(), "firmas_obligatorias": self.require_signatures}


def report_markdown(r: dict) -> str:
    L = [f"# Informe de seguridad Sentinel ({r['version']})", "", f"Generado: {r['generado']}", "",
         f"- Peticiones auditadas: {r['peticiones']}",
         f"- Decisiones: {', '.join(f'{k}={v}' for k, v in sorted(r['decisiones'].items())) or 'ninguna'}",
         f"- Cadena de auditoría: {'íntegra' if r['auditoria']['ok'] else 'ROTA: ' + str(r['auditoria'])}",
         f"- Firmas obligatorias: {'sí' if r['firmas_obligatorias'] else 'no'}",
         f"- Aprobaciones pendientes: {len(r['aprobaciones_pendientes'])}",
         f"- Kill switches activos: {', '.join(r['kill_switches']) or 'ninguno'}",
         f"- Circuitos abiertos: {', '.join(r['circuitos_abiertos']) or 'ninguno'}",
         f"- Gasto acumulado: {sum(r['gasto_eur'].values()) if r['gasto_eur'] else 0} €", "", "## Motivos más frecuentes"]
    L += [f"- {m}: {n}" for m, n in r["top_motivos"]] or ["- (ninguno)"]
    L += ["", "## Señales (flags)"] + ([f"- {k}: {v}" for k, v in sorted(r["flags"].items())] or ["- (ninguna)"])
    L += ["", "## Salud por proyecto"] + ([f"- {p}: {s['estado']} (fallos {s['fallos_tecnicos']}/{s['muestras']}, p95 {s['p95_ms']} ms)"
                                          for p, s in sorted(r["salud"].items())] or ["- (sin datos)"])
    return "\n".join(L) + "\n"
