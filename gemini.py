"""Minimal Gemini (Google AI Studio) client. Key comes from the sidebar, st.secrets or env, never from the repo.

Replies are streamed, so callers can show partial results, and a model that goes quiet is abandoned quickly."""
import base64, hashlib, json, os, re, time
import requests
import streamlit as st

API = "https://generativelanguage.googleapis.com/v1beta"
# Not general text/vision chat models, or not usable on the free tier.
SKIP = ("image", "tts", "live", "audio", "exp", "thinking", "robotics", "computer", "omni", "embedding")
READ_TIMEOUT = 20  # seconds of silence before a model counts as stuck (healthy ones start streaming in ~1 s)
# Long hidden "thinking" made each call 2-3x slower without better recipes; low keeps it short.
THINKING = {"thinkingLevel": "low"}
WHY = {404: "not available", 429: "quota used up", 500: "server error", 503: "overloaded", 504: "timed out",
       "slow": "too slow", "bad": "unreadable answer"}
COOLDOWN = {404: 24 * 3600, 429: 6 * 3600, 500: 300, 503: 300, 504: 300, "slow": 300}
_cooling = {}  # (key fingerprint, model) -> skip until this unix time. Module-level: shared by all sessions.


def _secret(name):
    try:
        return st.secrets.get(name, "")
    except Exception:
        return ""


def api_key():
    return st.session_state.get("api_key") or _secret("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY", "")


def _fp(k):
    return hashlib.sha256(k.encode()).hexdigest()[:12]


def _version(m):
    """'gemini-3.8-flash' -> (3, 8). Unversioned aliases like 'gemini-flash-latest' rank first."""
    v = re.match(r"gemini-(\d+)(?:\.(\d+))?", m)
    return (int(v.group(1)), int(v.group(2) or 0)) if v else (999, 0)


def rank(models):
    """Flash-family text models: stable before preview, full before lite, newest version first."""
    flash = [m for m in models if "flash" in m and not any(s in m for s in SKIP)]
    return sorted(flash, key=lambda m: ("lite" in m, "preview" in m, tuple(-x for x in _version(m)))) or models


@st.cache_data(show_spinner=False, ttl=3600)
def _models(k):
    r = requests.get(f"{API}/models", params={"pageSize": 200}, headers={"x-goog-api-key": k}, timeout=30)
    if r.status_code in (400, 401, 403):
        raise RuntimeError("Google rejected the API key. Check it at aistudio.google.com/apikey.")
    r.raise_for_status()
    return rank([m["name"].split("/")[-1] for m in r.json().get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])])


def _retry_delay(text):
    m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', text)
    return float(m.group(1)) if m else None


class BadAnswer(RuntimeError):
    """The model replied, but not with usable JSON. Worth trying another model."""


def loads(text):
    """Parse a JSON answer, tolerating ``` fences and chatter around the object."""
    text = re.sub(r"^```(?:json)?|```$", "", text.strip()).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        a, b = text.find("{"), text.rfind("}")
        if 0 <= a < b:
            return json.loads(text[a:b + 1])
        raise


def _stream(model, k, body, on_text):
    """One streamed generateContent call. Returns (status, text, finish_reason, block_reason, error_body).
    status is the HTTP code, or "slow" if the model stopped sending for READ_TIMEOUT seconds."""
    try:
        r = requests.post(f"{API}/models/{model}:streamGenerateContent", params={"alt": "sse"},
                          headers={"x-goog-api-key": k}, json=body, stream=True, timeout=(10, READ_TIMEOUT))
    except requests.Timeout:
        return "slow", "", "", "", ""
    except requests.RequestException as e:
        raise RuntimeError(f"Couldn't reach Gemini ({type(e).__name__}). Check your connection.") from None
    with r:
        if not r.ok:
            return r.status_code, "", "", "", r.text
        text, finish, block = "", "", ""
        try:
            for raw in r.iter_lines():  # bytes; decode whole lines so emoji split across chunks stay intact
                if not raw.startswith(b"data:"):
                    continue
                j = json.loads(raw[5:].decode("utf-8"))
                block = (j.get("promptFeedback") or {}).get("blockReason") or block
                cand = (j.get("candidates") or [{}])[0]
                finish = cand.get("finishReason") or finish
                piece = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts") or []
                                if not p.get("thought"))
                if piece:
                    text += piece
                    if on_text:
                        on_text(text)
        except (requests.RequestException, ValueError):
            return "slow", "", "", "", ""
        return 200, text, finish, block, ""


def _parse(text, finish, block, model):
    if not text.strip():
        raise BadAnswer(f"Gemini ({model}) gave no answer ({block or finish or 'empty answer'}). Please try again.")
    try:
        return loads(text)
    except json.JSONDecodeError:
        cut = " (the answer was cut off)" if finish == "MAX_TOKENS" else ""
        raise BadAnswer(f"Gemini ({model}) sent back an unreadable answer{cut}. Please try again.") from None


def ask(prompt, image_jpeg=None, temperature=0.8, on_text=None):
    """Send a prompt (optionally with a JPEG) and return parsed JSON.
    on_text(text_so_far) is called as the answer streams in. If a model is out of quota, overloaded, stuck or
    retired, moves on to the next one and skips it for a while (for every session)."""
    k = api_key()
    if not k:
        raise RuntimeError("Add your Google AI Studio API key in the sidebar.")
    fp = _fp(k)
    pinned = os.getenv("GEMINI_MODEL") or _secret("GEMINI_MODEL")
    cands = [pinned] if pinned else [m for m in _models(k) if _cooling.get((fp, m), 0) < time.time()]
    last_ok = st.session_state.get("model")
    if last_ok in cands:  # start with the model that worked last time
        cands.remove(last_ok); cands.insert(0, last_ok)
    parts = [{"text": prompt}]
    if image_jpeg:
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(image_jpeg).decode()}})
    problems, last_bad = [], None
    for model in cands[:8]:
        think = True
        for attempt in range(3):
            gc = {"responseMimeType": "application/json", "temperature": temperature}
            if think:
                gc["thinkingConfig"] = THINKING
            status, text, finish, block, err = _stream(model, k, {"contents": [{"parts": parts}],
                                                                  "generationConfig": gc}, on_text)
            if status == 400 and think and "thinking" in err.lower():  # model without thinking levels
                think = False
                continue
            if status == 429 and attempt == 0 and (_retry_delay(err) or 99) <= 20:  # per-minute limit: wait once
                time.sleep(_retry_delay(err) + 1)
                continue
            break
        if status == 200:
            try:
                out = _parse(text, finish, block, model)
            except BadAnswer as e:
                if pinned:
                    raise
                problems.append(f"{model} ({WHY['bad']})")
                last_bad = e
                continue
            st.session_state["model"] = model
            return out
        if status not in WHY:
            raise RuntimeError(f"Gemini error {status} ({model}): {err[:300]}")
        if not pinned:  # for quota errors, trust Google's own retry delay when it gives one
            wait = (_retry_delay(err) or COOLDOWN[429]) if status == 429 else COOLDOWN[status]
            _cooling[(fp, model)] = time.time() + wait
        problems.append(f"{model} ({WHY[status]})")
    if pinned and problems:
        raise RuntimeError(f"Pinned model {problems[0]}. Remove GEMINI_MODEL to let the app pick a model.")
    if last_bad and all(WHY["bad"] in x for x in problems):
        raise last_bad
    hint = ("Wait a minute and try again. If it keeps happening, check usage at ai.dev/rate-limit "
            "or create a key in a NEW project at aistudio.google.com/apikey.")
    raise RuntimeError(f"No Gemini model could answer right now: {', '.join(problems) or 'none available'}. {hint}")
