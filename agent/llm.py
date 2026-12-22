"""Gemini (free tier) client. Picks the newest available Flash model automatically."""
import json
import os
import re
import time

from .common import _session, log

API = "https://generativelanguage.googleapis.com/v1beta"


def _key():
    return os.environ.get("GEMINI_API_KEY", "").strip()


def available():
    return bool(_key())


def _version(name):
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", name)
    return float(m.group(1)) if m else 0.0


def pick_model():
    forced = os.environ.get("GEMINI_MODEL", "").strip()
    if forced:
        return [forced]
    try:
        r = _session.get(f"{API}/models", params={"key": _key(), "pageSize": 200}, timeout=20)
        models = [m["name"].split("/", 1)[1] for m in r.json().get("models", [])
                  if "generateContent" in m.get("supportedGenerationMethods", [])]
    except Exception as e:  # noqa: BLE001
        log("ListModels failed:", e)
        models = []
    bad = ("image", "tts", "audio", "live", "embedding", "learnlm", "gemma", "thinking-exp", "robotics", "computer")
    flash = [m for m in models if "flash" in m and not any(b in m for b in bad)]
    # Prefer stable over preview/exp, non-lite over lite, newest version first.
    flash.sort(key=lambda m: (("preview" in m or "exp" in m), ("lite" in m), -_version(m), len(m)))
    pro = sorted([m for m in models if "pro" in m and not any(b in m for b in bad)],
                 key=lambda m: (("preview" in m or "exp" in m), -_version(m)))
    full = [m for m in flash if "lite" not in m]
    lite = [m for m in flash if "lite" in m]
    order = full[:3] + lite[:2] + ["gemini-flash-latest"] + full[3:] + pro[:1]
    return list(dict.fromkeys(order))


def ask_json(system, prompt, max_tokens=8192):
    """Return parsed JSON from the model, or None."""
    if not available():
        log("No GEMINI_API_KEY: skipping AI analysis")
        return None
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": max_tokens,
                             "responseMimeType": "application/json"},
    }
    models = pick_model()
    # Free-tier Gemini is often overloaded (HTTP 503). Try several models, then wait and retry.
    for attempt in range(3):
        for model in models[:6]:
            try:
                r = _session.post(f"{API}/models/{model}:generateContent", params={"key": _key()},
                                  json=body, timeout=90)
                if r.status_code != 200:
                    log(f"Gemini {model} HTTP {r.status_code}: {r.text[:120]!r}")
                    continue
                parts = r.json()["candidates"][0]["content"]["parts"]
                text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
                log(f"Gemini answered with {model}")
                return json.loads(text)
            except Exception as e:  # noqa: BLE001
                log(f"Gemini {model} failed:", str(e)[:200])
        if attempt < 2:
            log("Gemini busy, retrying in 60 s")
            time.sleep(60)
    return None
