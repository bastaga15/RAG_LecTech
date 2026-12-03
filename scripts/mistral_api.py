"""Client minimal de l'API Mistral (https://docs.mistral.ai/api/), sans SDK."""

import json
import os
import sys
import time
import urllib.error
import urllib.request

API_URL = "https://api.mistral.ai/v1"
EMBEDDING_MODEL = "mistral-embed"
BATCH_SIZE = 32


def _post(path: str, payload: dict, retries: int = 5) -> dict:
    api_key = os.environ.get("MISTRAL_API_KEY")
    if not api_key:
        sys.exit("MISTRAL_API_KEY n'est pas défini.")
    request = urllib.request.Request(
        f"{API_URL}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            # 429 (limite de débit) et 5xx : on réessaie avec une attente croissante.
            if error.code == 429 or error.code >= 500:
                time.sleep(2**attempt)
                continue
            raise RuntimeError(f"Mistral {path} : HTTP {error.code} {error.read()[:300]!r}") from error
    raise RuntimeError(f"Mistral {path} : échec après {retries} tentatives")


def embed_texts(texts: list[str]) -> list[list[float]]:
    vectors: list[list[float]] = []
    for start in range(0, len(texts), BATCH_SIZE):
        batch = texts[start : start + BATCH_SIZE]
        data = _post("/embeddings", {"model": EMBEDDING_MODEL, "input": batch})["data"]
        vectors.extend(item["embedding"] for item in sorted(data, key=lambda d: d["index"]))
        time.sleep(1)  # reste sous la limite de débit des petits paliers
    return vectors


def chat(model: str, messages: list[dict], temperature: float = 0.3, max_tokens: int = 1024,
         json_mode: bool = False) -> tuple[str, str]:
    """Renvoie (texte de la réponse, identifiant exact du modèle qui a répondu)."""
    payload = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    data = _post("/chat/completions", payload)
    return data["choices"][0]["message"]["content"], data.get("model", model)
