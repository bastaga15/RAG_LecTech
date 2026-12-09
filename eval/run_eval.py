"""
Évaluation du RAG : recherche des passages, puis qualité des réponses.

  python eval/run_eval.py --bm25-only   # recherche par mots-clés seule, sans clé API
  python eval/run_eval.py               # recherche : BM25, embeddings, hybride × 3 tailles de passage
  python eval/run_eval.py --answers     # + génération et jugement des réponses (configuration de prod)
  python eval/run_eval.py --agreement   # accord entre le juge et l'annotation humaine d'eval/answers.csv

Les questions sont dans eval/questions.jsonl ; les résultats sont écrits dans eval/results.md.
"""

import argparse
import csv
import hashlib
import json
import math
import re
import sys
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path

import numpy as np

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR.parent / "scripts"))

from corpus import ROOT, load_chunks  # noqa: E402
from llm_api import EMBEDDING_MODEL, chat_gemini_json, chat_groq, embed_texts  # noqa: E402

QUESTIONS = EVAL_DIR / "questions.jsonl"
RESULTS = EVAL_DIR / "results.md"
ANSWERS = EVAL_DIR / "answers.csv"
CACHE = EVAL_DIR / ".cache" / "embeddings.json"
LLM_CACHE = EVAL_DIR / ".cache" / "llm.json"

CHUNK_SIZES = [600, 1200, 2000]
PROD_CHUNK_SIZE = 1200
TOP_K = 5  # comme l'API
GEN_MODEL = "openai/gpt-oss-120b"  # via Groq, comme l'API
JUDGE_MODEL = "gemini-flash-lite-latest"  # autre famille que le générateur ; seul modèle fiable en palier gratuit


# ------------------------------------------------------------------ recherche

STOPWORDS = set(
    "a au aux avec ce ces cet cette dans de des du elle en est et etre il ils je la le les leur "
    "lui ma mais me meme mes moi mon ne nos notre nous on ou par pas pour qu que qui sa se ses "
    "son sur ta te tes toi ton tu un une vos votre vous y c d j l m n s t quoi comment quel "
    "quelle quels quelles combien pourquoi est-ce fait faire".split()
)


def tokenize(text: str) -> list[str]:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return [t for t in re.findall(r"[a-z0-9]+", text) if len(t) > 1 and t not in STOPWORDS]


class BM25:
    def __init__(self, documents: list[str], k1: float = 1.5, b: float = 0.75):
        self.docs = [Counter(tokenize(d)) for d in documents]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avg_length = sum(self.lengths) / len(self.lengths)
        df = Counter(term for doc in self.docs for term in doc)
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.k1, self.b = k1, b

    def scores(self, query: str) -> np.ndarray:
        terms = tokenize(query)
        out = np.zeros(len(self.docs))
        for i, (doc, length) in enumerate(zip(self.docs, self.lengths)):
            norm = self.k1 * (1 - self.b + self.b * length / self.avg_length)
            for t in terms:
                if t in doc:
                    out[i] += self.idf[t] * doc[t] * (self.k1 + 1) / (doc[t] + norm)
        return out


class EmbeddingCache:
    """Évite de repayer les embeddings d'un même texte d'un lancement à l'autre."""

    def __init__(self):
        self.data = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}

    def get(self, texts: list[str]) -> np.ndarray:
        key = lambda t: hashlib.sha1(f"{EMBEDDING_MODEL}\n{t}".encode()).hexdigest()  # noqa: E731
        missing = list(dict.fromkeys(t for t in texts if key(t) not in self.data))
        if missing:
            for text, vector in zip(missing, embed_texts(missing)):
                self.data[key(text)] = vector
            CACHE.parent.mkdir(exist_ok=True)
            CACHE.write_text(json.dumps(self.data), encoding="utf-8")
        matrix = np.array([self.data[key(t)] for t in texts])
        return matrix / np.linalg.norm(matrix, axis=1, keepdims=True)


def rank_bm25(bm25: BM25, question: str) -> list[int]:
    return list(np.argsort(-bm25.scores(question), kind="stable"))


def rank_dense(chunk_vectors: np.ndarray, question_vector: np.ndarray) -> list[int]:
    return list(np.argsort(-(chunk_vectors @ question_vector), kind="stable"))


def rank_hybrid(*rankings: list[int], k: int = 60) -> list[int]:
    """Reciprocal Rank Fusion : chaque classement vote 1 / (k + rang)."""
    score: Counter = Counter()
    for ranking in rankings:
        for rank, idx in enumerate(ranking):
            score[idx] += 1 / (k + rank + 1)
    return [idx for idx, _ in score.most_common()]


def retrieval_metrics(ranking: list[int], chunks: list[dict], gold: set[str]) -> dict:
    slugs = [chunks[i]["slug"] for i in ranking]
    top_k = set(slugs[:TOP_K])
    first_gold = next((r for r, s in enumerate(slugs[:10]) if s in gold), None)
    return {
        "hit@1": float(slugs[0] in gold),
        f"hit@{TOP_K}": float(bool(top_k & gold)),
        f"recall@{TOP_K}": len(top_k & gold) / len(gold),
        "mrr@10": 0.0 if first_gold is None else 1 / (first_gold + 1),
    }


def evaluate_retrieval(questions: list[dict], cache: EmbeddingCache | None) -> list[dict]:
    answerable = [q for q in questions if q["gold_slugs"]]
    question_vectors = cache.get([q["question"] for q in answerable]) if cache else None
    rows = []
    for size in CHUNK_SIZES:
        _, chunks = load_chunks(size)
        bm25 = BM25([c["text"] for c in chunks])
        chunk_vectors = cache.get([c["text"] for c in chunks]) if cache else None
        per_method: dict[str, list[tuple[dict, dict]]] = {}
        for i, q in enumerate(answerable):
            rankings = {"BM25": rank_bm25(bm25, q["question"])}
            if cache:
                rankings["Embeddings"] = rank_dense(chunk_vectors, question_vectors[i])
                rankings["Hybride (RRF)"] = rank_hybrid(rankings["BM25"], rankings["Embeddings"])
            for method, ranking in rankings.items():
                metrics = retrieval_metrics(ranking, chunks, set(q["gold_slugs"]))
                per_method.setdefault(method, []).append((q, metrics))
        for method, results in per_method.items():
            row = {"method": method, "chunk_size": size, "n_chunks": len(chunks)}
            for name in results[0][1]:
                row[name] = float(np.mean([m[name] for _, m in results]))
            for qtype in ("factual", "synthesis"):
                subset = [m for q, m in results if q["type"] == qtype]
                row[f"hit@{TOP_K} {qtype}"] = float(np.mean([m[f"hit@{TOP_K}"] for m in subset])) if subset else float("nan")
            rows.append(row)
    return rows


# ------------------------------------------------------------------ réponses

JUDGE_PROMPT = """Tu évalues la réponse d'un chatbot RAG qui répond sur un corpus d'articles.

Question : {question}
Réponse attendue (référence) : {reference}
Extraits fournis au chatbot :
<context>
{context}
</context>
Réponse du chatbot :
<answer>
{answer}
</answer>

Évalue avec rigueur et renvoie uniquement un objet JSON :
{{"refused": bool, "correct": bool, "faithful": bool, "explanation": "une phrase"}}
- refused : le chatbot dit ne pas trouver l'information ou ne pas pouvoir répondre.
- correct : si la référence vaut « Hors corpus », vrai si et seulement si le chatbot refuse ou dit
  que l'information n'est pas dans les articles. Sinon, vrai si la réponse contient les éléments
  clés de la référence sans la contredire (la formulation peut différer).
- faithful : chaque affirmation factuelle de la réponse est appuyée par les extraits (un refus est fidèle).
"""


def build_context(top_chunks: list[dict]) -> str:
    # Même format que src/app/api/chat/route.ts
    return "\n\n".join(
        f"[Extrait {i + 1}, article « {c['title']} », {c['date']}]\n{c['text']}"
        for i, c in enumerate(top_chunks)
    )


VERDICT_KEYS = ("refused", "correct", "faithful")


def normalise_verdict(raw) -> dict | None:
    """Le juge renvoie parfois une liste d'un objet au lieu d'un objet : on accepte les deux."""
    if isinstance(raw, list) and raw and isinstance(raw[0], dict):
        raw = raw[0]
    if isinstance(raw, dict) and all(isinstance(raw.get(k), bool) for k in VERDICT_KEYS):
        return raw
    return None


def judge_verdict(cached, judge_prompt: str, llm_cache: dict) -> tuple[dict, str]:
    """Verdict du juge, relancé (hors cache) si la réponse est mal formée."""
    key = hashlib.sha1(f"judge\n{JUDGE_MODEL}\n{judge_prompt}".encode()).hexdigest()
    raw, model = cached("judge", JUDGE_MODEL, judge_prompt, lambda: chat_gemini_json(JUDGE_MODEL, judge_prompt))
    for _ in range(3):
        verdict = normalise_verdict(raw)
        if verdict:
            return verdict, model
        raw, model = chat_gemini_json(JUDGE_MODEL, judge_prompt)
        llm_cache[key] = [raw, model]
        LLM_CACHE.write_text(json.dumps(llm_cache, ensure_ascii=False), encoding="utf-8")
    raise RuntimeError(f"Verdict du juge inexploitable : {raw!r}")


def evaluate_answers(questions: list[dict], cache: EmbeddingCache) -> list[dict]:
    system_prompt = json.loads((ROOT / "src" / "lib" / "system-prompt.json").read_text(encoding="utf-8"))["system"]
    _, chunks = load_chunks(PROD_CHUNK_SIZE)
    chunk_vectors = cache.get([c["text"] for c in chunks])
    question_vectors = cache.get([q["question"] for q in questions])

    previous = {}
    if ANSWERS.exists():
        with ANSWERS.open(encoding="utf-8", newline="") as f:
            previous = {row["id"]: row for row in csv.DictReader(f)}

    llm_cache = json.loads(LLM_CACHE.read_text(encoding="utf-8")) if LLM_CACHE.exists() else {}

    def cached(kind: str, model: str, prompt: str, call):
        """Réponses et jugements mis en cache : une évaluation interrompue (limite
        journalière d'un palier gratuit) reprend où elle s'est arrêtée."""
        key = hashlib.sha1(f"{kind}\n{model}\n{prompt}".encode()).hexdigest()
        if key not in llm_cache:
            llm_cache[key] = call()
            LLM_CACHE.parent.mkdir(exist_ok=True)
            LLM_CACHE.write_text(json.dumps(llm_cache, ensure_ascii=False), encoding="utf-8")
        return llm_cache[key]

    rows = []
    for i, q in enumerate(questions):
        top = [chunks[j] for j in rank_dense(chunk_vectors, question_vectors[i])[:TOP_K]]
        context = build_context(top)
        user = f"<context>\n{context}\n</context>\n\nQuestion : {q['question']}"
        answer, gen_model = cached("gen", GEN_MODEL, system_prompt + user, lambda: chat_groq(
            GEN_MODEL, [{"role": "system", "content": system_prompt}, {"role": "user", "content": user}]))
        judge_prompt = JUDGE_PROMPT.format(
            question=q["question"], reference=q["reference"], context=context, answer=answer)
        verdict, judge_model = judge_verdict(cached, judge_prompt, llm_cache)
        old = previous.get(q["id"], {})
        rows.append({
            "id": q["id"], "type": q["type"], "question": q["question"], "reference": q["reference"],
            "answer": answer, "judge_correct": int(bool(verdict.get("correct"))),
            "judge_faithful": int(bool(verdict.get("faithful"))), "judge_refused": int(bool(verdict.get("refused"))),
            "judge_explanation": verdict.get("explanation", ""),
            # Annotation humaine conservée d'un lancement à l'autre (si la réponse n'a pas changé)
            "human_correct": old.get("human_correct", "") if old.get("answer") == answer else "",
            "gen_model": gen_model, "judge_model": judge_model,
        })
        print(f"  {q['id']} correct={rows[-1]['judge_correct']} faithful={rows[-1]['judge_faithful']}")

    with ANSWERS.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return rows


def agreement() -> None:
    with ANSWERS.open(encoding="utf-8", newline="") as f:
        labelled = [r for r in csv.DictReader(f) if r["human_correct"].strip() in ("0", "1")]
    if not labelled:
        sys.exit("Aucune ligne annotée : remplir la colonne human_correct (0 ou 1) d'eval/answers.csv.")
    agree = sum(r["human_correct"].strip() == r["judge_correct"] for r in labelled)
    print(f"Accord juge / humain : {agree}/{len(labelled)} ({agree / len(labelled):.0%})")
    for r in labelled:
        if r["human_correct"].strip() != r["judge_correct"]:
            print(f"  désaccord {r['id']} : juge={r['judge_correct']} humain={r['human_correct']} · {r['question']}")


# ------------------------------------------------------------------ rapport

def pct(x: float) -> str:
    return "n/a" if math.isnan(x) else f"{x:.0%}"


def write_report(questions: list[dict], retrieval: list[dict], answers: list[dict] | None) -> None:
    counts = Counter(q["type"] for q in questions)
    lines = [
        "# Résultats de l'évaluation",
        "",
        f"Lancement du {date.today().isoformat()} · {len(questions)} questions "
        f"({counts['factual']} factuelles, {counts['synthesis']} de synthèse sur deux articles, "
        f"{counts['unanswerable']} hors corpus) · embeddings `{EMBEDDING_MODEL}` · top-{TOP_K} passages.",
        "",
        "## Recherche des passages",
        "",
        "Une question est réussie si un passage de l'article attendu figure parmi les passages retenus. "
        f"Recall@{TOP_K} : part des articles attendus retrouvés (compte pour les questions de synthèse). "
        "MRR@10 : inverse du rang du premier bon passage.",
        "",
        f"| Méthode | Taille de passage | Passages | Hit@1 | Hit@{TOP_K} | Recall@{TOP_K} | MRR@10 | Hit@{TOP_K} factuelles | Hit@{TOP_K} synthèse |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in sorted(retrieval, key=lambda r: (r["chunk_size"], r["method"])):
        prod = " (prod)" if r["method"] == "Embeddings" and r["chunk_size"] == PROD_CHUNK_SIZE else ""
        lines.append(
            f"| {r['method']}{prod} | {r['chunk_size']} car. | {r['n_chunks']} | {pct(r['hit@1'])} | "
            f"{pct(r[f'hit@{TOP_K}'])} | {pct(r[f'recall@{TOP_K}'])} | {r['mrr@10']:.2f} | "
            f"{pct(r[f'hit@{TOP_K} factual'])} | {pct(r[f'hit@{TOP_K} synthesis'])} |"
        )
    if answers:
        ans = [a for a in answers if a["type"] != "unanswerable"]
        out = [a for a in answers if a["type"] == "unanswerable"]
        count = lambda rows, k: sum(int(r[k]) for r in rows)  # noqa: E731
        share = lambda rows, k: f"{count(rows, k) / len(rows):.0%} ({count(rows, k)}/{len(rows)})"  # noqa: E731
        lines += [
            "",
            "## Qualité des réponses (configuration de prod)",
            "",
            f"Génération `{answers[0]['gen_model']}`, jugement `{answers[0]['judge_model']}` "
            "(LLM juge ; accord avec une annotation humaine : voir `--agreement`). Détail par question : `answers.csv`.",
            "",
            "| Mesure | Valeur |",
            "|---|---|",
            f"| Réponses correctes (questions du corpus) | {share(ans, 'judge_correct')} |",
            f"| Réponses fidèles aux extraits (toutes les questions) | {share(answers, 'judge_faithful')} |",
            f"| Refus à tort (questions du corpus) | {share(ans, 'judge_refused')} |",
            f"| Hors corpus : le chatbot dit que l'information n'est pas dans les articles | {share(out, 'judge_correct')} |",
            "",
            "Pour les questions hors corpus, « correct » (rubrique du juge) veut dire que le chatbot ne répond pas "
            "dans le vide : il refuse ou dit que l'information n'est pas dans les articles. "
            "L'indicateur strict `judge_refused` (formule de refus explicite) est plus bas "
            f"({share(out, 'judge_refused')}) : la différence est une réponse du type « aucun projet de ce genre "
            "n'est mentionné », correcte mais sans formule de refus.",
        ]
    RESULTS.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Écrit : {RESULTS}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # accents corrects dans la console Windows
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bm25-only", action="store_true", help="sans clé API : recherche par mots-clés seule")
    parser.add_argument("--answers", action="store_true", help="évalue aussi les réponses (appels LLM)")
    parser.add_argument("--agreement", action="store_true", help="accord juge / annotation humaine")
    args = parser.parse_args()

    if args.agreement:
        agreement()
        return

    questions = [json.loads(line) for line in QUESTIONS.read_text(encoding="utf-8").splitlines() if line.strip()]
    cache = None if args.bm25_only else EmbeddingCache()
    retrieval = evaluate_retrieval(questions, cache)
    answers = evaluate_answers(questions, cache) if args.answers and cache else None
    write_report(questions, retrieval, answers)


if __name__ == "__main__":
    main()
