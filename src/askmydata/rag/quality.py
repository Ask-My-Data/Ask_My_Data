"""Measures the schema search on hand-written questions about the demo datasets.

    uv run --group embeddings --env-file .env python -m askmydata.rag.quality

The questions are written for this measure only: never taken from the benchmark corpus (#68) or
from `docs/evaluation/`, so tuning the search cannot leak the benchmark.
"""

import asyncio
from collections.abc import Sequence

import psycopg

from askmydata.connectors import PostgresConnector
from askmydata.rag.accounts import index_conninfo, search_conninfo
from askmydata.rag.embeddings import E5Embedder, Embedder
from askmydata.rag.schema_index import index_schema
from askmydata.rag.schema_search import Mode, search_schema

SOURCE = "quality"
TOP = 3
MODES: tuple[Mode, ...] = ("vector", "keyword", "hybrid")

QUESTIONS: tuple[tuple[str, frozenset[str]], ...] = tuple(
    (question, frozenset(tables))
    for question, tables in (
        (
            "Quel est le chiffre d'affaires par catégorie de produit ?",
            {"ecommerce.order_items", "ecommerce.products"},
        ),
        ("Combien de commandes par ville de client ?", {"ecommerce.orders", "ecommerce.customers"}),
        ("Quels clients se sont inscrits en 2024 ?", {"ecommerce.customers"}),
        ("Répartition des commandes par canal de vente", {"ecommerce.orders"}),
        ("Quels produits coûtent plus de 100 euros ?", {"ecommerce.products"}),
        ("Quantité moyenne d'articles par commande", {"ecommerce.order_items"}),
        ("Combien de commandes ont été annulées ?", {"ecommerce.orders"}),
        (
            "Top 10 des clients par montant dépensé",
            {"ecommerce.customers", "ecommerce.orders", "ecommerce.order_items"},
        ),
        ("Quel pays a le plus de clients ?", {"ecommerce.customers"}),
        ("Which products were never ordered?", {"ecommerce.products", "ecommerce.order_items"}),
        ("Consommation électrique totale par site", {"energy.readings"}),
        ("Quel est l'effet de la température sur la consommation ?", {"energy.readings"}),
        ("Consommation moyenne des sites de type bureau à Lyon", {"energy.readings"}),
        ("Daily kWh per site in January", {"energy.readings"}),
        ("Quel site consomme le plus d'énergie ?", {"energy.readings"}),
        ("Combien d'employés par département ?", {"hr.employees", "hr.departments"}),
        ("Quel est le budget annuel de chaque département ?", {"hr.departments"}),
        ("Salaire moyen par intitulé de poste", {"hr.employees"}),
        ("Qui est le manager de chaque employé ?", {"hr.employees"}),
        ("Combien de salariés ont quitté l'entreprise cette année ?", {"hr.employees"}),
        ("Répartition des types de contrat", {"hr.employees"}),
        ("Où se situe chaque département ?", {"hr.departments"}),
        ("Average salary per department location", {"hr.employees", "hr.departments"}),
        ("Embauches par mois depuis 2022", {"hr.employees"}),
    )
)


def recall(found: Sequence[str], expected: frozenset[str]) -> float:
    """Share of the expected tables among the tables of the results."""
    return len(expected & set(found)) / len(expected)


def reciprocal_rank(found: Sequence[str], expected: frozenset[str]) -> float:
    """`1 / rank` of the first result on an expected table, 0 when there is none."""
    return next((1 / rank for rank, table in enumerate(found, 1) if table in expected), 0.0)


async def measure(embedder: Embedder) -> dict[Mode, tuple[float, float]]:
    """Recall@`TOP` and mean reciprocal rank of each mode, on the Compose PostgreSQL."""
    connector = await PostgresConnector.open()
    try:
        await index_schema(connector, SOURCE, embedder, index_conninfo())
    finally:
        await connector.aclose()
    try:
        scores: dict[Mode, tuple[float, float]] = {}
        for mode in MODES:
            recalls, ranks = [], []
            for question, expected in QUESTIONS:
                results = await search_schema(
                    question, SOURCE, embedder, search_conninfo(), limit=TOP, mode=mode
                )
                found = [result.item.table for result in results]
                recalls.append(recall(found, expected))
                ranks.append(reciprocal_rank(found, expected))
            scores[mode] = (sum(recalls) / len(recalls), sum(ranks) / len(ranks))
        return scores
    finally:
        with psycopg.connect(index_conninfo()) as connection:
            connection.execute("DELETE FROM rag.schema_items WHERE source = %s", [SOURCE])


def main() -> None:
    scores = asyncio.run(measure(E5Embedder()))
    print(f"{len(QUESTIONS)} questions, top {TOP}")
    print(f"| Search | Recall@{TOP} | MRR |\n|---|---|---|")
    for mode, (mean_recall, mrr) in scores.items():
        print(f"| {mode} | {mean_recall:.2f} | {mrr:.2f} |")


if __name__ == "__main__":
    main()
