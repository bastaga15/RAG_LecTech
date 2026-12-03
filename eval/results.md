# Résultats de l'évaluation

Lancement du 2026-12-03 · 48 questions (34 factuelles, 6 de synthèse sur deux articles, 8 hors corpus) · embeddings `gemini-embedding-001` · top-5 passages.

## Recherche des passages

Une question est réussie si un passage de l'article attendu figure parmi les passages retenus. Recall@5 : part des articles attendus retrouvés (compte pour les questions de synthèse). MRR@10 : inverse du rang du premier bon passage.

| Méthode | Taille de passage | Passages | Hit@1 | Hit@5 | Recall@5 | MRR@10 | Hit@5 factuelles | Hit@5 synthèse |
|---|---|---|---|---|---|---|---|---|
| BM25 | 600 car. | 94 | 90% | 95% | 95% | 0.92 | 94% | 100% |
| Embeddings | 600 car. | 94 | 98% | 100% | 99% | 0.99 | 100% | 100% |
| Hybride (RRF) | 600 car. | 94 | 98% | 100% | 100% | 0.98 | 100% | 100% |
| BM25 | 1200 car. | 50 | 90% | 98% | 98% | 0.93 | 97% | 100% |
| Embeddings (prod) | 1200 car. | 50 | 92% | 100% | 99% | 0.95 | 100% | 100% |
| Hybride (RRF) | 1200 car. | 50 | 95% | 100% | 99% | 0.97 | 100% | 100% |
| BM25 | 2000 car. | 28 | 92% | 98% | 98% | 0.94 | 97% | 100% |
| Embeddings | 2000 car. | 28 | 90% | 100% | 99% | 0.94 | 100% | 100% |
| Hybride (RRF) | 2000 car. | 28 | 98% | 100% | 100% | 0.98 | 100% | 100% |
