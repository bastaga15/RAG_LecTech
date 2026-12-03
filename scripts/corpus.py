"""Lecture et découpage des articles, partagés par l'index et l'évaluation."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ARTICLES_DIR = ROOT / "content" / "articles"

CHUNK_SIZE = 1200  # caractères, soit environ 300 tokens


def parse_article(path: Path) -> dict:
    """Sépare l'en-tête YAML (titre, date) du corps de l'article."""
    raw = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", raw, re.DOTALL)
    if not match:
        raise ValueError(f"En-tête manquant dans {path.name}")
    header, body = match.groups()

    def field(name: str) -> str:
        found = re.search(rf'^{name}:\s*"(.*?)"\s*$', header, re.MULTILINE | re.DOTALL)
        return found.group(1).strip() if found else ""

    return {
        "slug": path.stem,
        "title": field("title"),
        "date": field("date"),
        "body": body.strip(),
    }


def chunk_article(article: dict, chunk_size: int = CHUNK_SIZE) -> list[dict]:
    """Regroupe les paragraphes en passages d'au plus chunk_size caractères."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", article["body"]) if p.strip()]
    passages: list[str] = []
    current = ""
    for paragraph in paragraphs:
        if current and len(current) + len(paragraph) > chunk_size:
            passages.append(current)
            current = paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        passages.append(current)

    # Le titre est répété dans chaque passage : il porte souvent le sujet de l'article.
    return [
        {
            "slug": article["slug"],
            "title": article["title"],
            "date": article["date"],
            "text": f"{article['title']}\n\n{passage}",
        }
        for passage in passages
    ]


def load_chunks(chunk_size: int = CHUNK_SIZE) -> tuple[list[dict], list[dict]]:
    """Renvoie (articles, passages) pour tout le corpus."""
    articles = [parse_article(path) for path in sorted(ARTICLES_DIR.glob("*.md"))]
    chunks = [chunk for article in articles for chunk in chunk_article(article, chunk_size)]
    return articles, chunks
