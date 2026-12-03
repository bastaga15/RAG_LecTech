"""
Découpe les articles Markdown, calcule leurs embeddings avec Gemini (gemini-embedding-001)
et écrit data/embeddings.json (utilisé par l'API) et public/embeddings-map.json (carte).

Usage :
  pip install -r scripts/requirements.txt
  GOOGLE_AI_API_KEY dans l'environnement ou dans .env
  python scripts/build-embeddings.py
"""

import json

import numpy as np
from sklearn.decomposition import PCA

from corpus import ROOT, load_chunks
from llm_api import embed_texts

OUTPUT = ROOT / "data" / "embeddings.json"
OUTPUT_2D = ROOT / "public" / "embeddings-map.json"


def project_2d(chunks: list[dict]) -> list[dict]:
    """Projection PCA des embeddings, pour la carte affichée dans l'interface."""
    matrix = np.array([chunk["embedding"] for chunk in chunks])
    points = PCA(n_components=2).fit_transform(matrix)
    return [
        {
            "x": round(float(x), 6),
            "y": round(float(y), 6),
            "slug": chunk["slug"],
            "title": chunk["title"],
        }
        for chunk, (x, y) in zip(chunks, points)
    ]


def main() -> None:
    articles, chunks = load_chunks()
    print(f"{len(articles)} articles, {len(chunks)} passages")

    for chunk, vector in zip(chunks, embed_texts([chunk["text"] for chunk in chunks])):
        chunk["embedding"] = vector

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(chunks, ensure_ascii=False), encoding="utf-8")
    OUTPUT_2D.write_text(json.dumps(project_2d(chunks), ensure_ascii=False), encoding="utf-8")
    print(f"Écrit : {OUTPUT.relative_to(ROOT)}, {OUTPUT_2D.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
