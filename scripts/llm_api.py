"""Appels HTTP aux API utilisées par l'index et l'évaluation, sans SDK.

- Embeddings : Gemini (même modèle que l'API du site).
- Génération : gpt-oss-120b via Groq (comme l'API du site), API compatible OpenAI.
- Juge de l'évaluation : Gemini.

Les clés sont lues dans l'environnement, ou à défaut dans le fichier .env à la racine.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

EMBEDDING_MODEL = "gemini-embedding-001"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
EMBED_BATCH_SIZE = 100  # maximum accepté par batchEmbedContents

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def _key(name: str) -> str:
    value = os.environ.get(name)
    if not value and _ENV_FILE.exists():
        for line in _ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"{name}="):
                value = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not value:
        sys.exit(f"{name} n'est pas défini (variable d'environnement ou fichier .env).")
    return value


def _post(url: str, payload: dict, headers: dict, retries: int = 8) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        # Cloudflare (devant Groq) refuse la signature par défaut de urllib : en-tête explicite.
        headers={"Content-Type": "application/json", "User-Agent": "rag-lectech-eval/1.0", **headers},
        method="POST",
    )
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            body = error.read()[:400]
            # 429 (limite des paliers gratuits) et 5xx (surcharge) : on attend puis on réessaie.
            if error.code == 429 or error.code >= 500:
                wait = float(error.headers.get("Retry-After") or min(2**attempt * 2, 60))
                print(f"    HTTP {error.code}, nouvel essai dans {wait:.0f} s", file=sys.stderr)
                time.sleep(wait)
                continue
            raise RuntimeError(f"{url} : HTTP {error.code} {body!r}") from error
    raise RuntimeError(f"{url} : échec après {retries} tentatives")


def embed_texts(texts: list[str]) -> list[list[float]]:
    headers = {"x-goog-api-key": _key("GOOGLE_AI_API_KEY")}
    vectors: list[list[float]] = []
    for start in range(0, len(texts), EMBED_BATCH_SIZE):
        batch = texts[start : start + EMBED_BATCH_SIZE]
        payload = {
            "requests": [
                {"model": f"models/{EMBEDDING_MODEL}", "content": {"parts": [{"text": t}]}}
                for t in batch
            ]
        }
        data = _post(f"{GEMINI_URL}/{EMBEDDING_MODEL}:batchEmbedContents", payload, headers)
        vectors.extend(e["values"] for e in data["embeddings"])
        time.sleep(1)
    return vectors


def chat_groq(model: str, messages: list[dict], temperature: float = 0.3,
              max_tokens: int = 2048) -> tuple[str, str]:
    """Renvoie (texte de la réponse, identifiant du modèle qui a répondu)."""
    data = _post(
        GROQ_URL,
        {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens,
         "reasoning_effort": "low"},  # comme l'API du site
        {"Authorization": f"Bearer {_key('GROQ_API_KEY')}"},
    )
    return data["choices"][0]["message"]["content"], data.get("model", model)


def chat_gemini_json(model: str, prompt: str) -> tuple[dict, str]:
    """Appel en mode JSON, température 0. Renvoie (objet JSON, version exacte du modèle)."""
    data = _post(
        f"{GEMINI_URL}/{model}:generateContent",
        {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
        },
        {"x-goog-api-key": _key("GOOGLE_AI_API_KEY")},
    )
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(text), data.get("modelVersion", model)
