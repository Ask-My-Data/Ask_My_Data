"""Retrieval over the schema of the sources (technical RAG) and the business documentation."""

from askmydata.rag.accounts import index_conninfo, search_conninfo
from askmydata.rag.business_chunks import BusinessChunk, business_chunks
from askmydata.rag.business_docs import (
    BUSINESS_DOCS_DIR,
    BusinessDocument,
    FileIssue,
    IngestionReport,
    Section,
    read_business_docs,
)
from askmydata.rag.business_index import (
    BusinessDocsMissingError,
    BusinessIndexReport,
    index_business_docs,
)
from askmydata.rag.business_search import BusinessSearchResult, search_business_docs
from askmydata.rag.embeddings import (
    EMBEDDING_DIMENSIONS,
    EMBEDDING_MODEL,
    EMBEDDING_MODEL_REVISION,
    E5Embedder,
    Embedder,
)
from askmydata.rag.hybrid_search import fused_score
from askmydata.rag.schema_index import index_schema, remove_source
from askmydata.rag.schema_items import SchemaItem, schema_items
from askmydata.rag.schema_search import SearchResult, search_schema

__all__ = [
    "BUSINESS_DOCS_DIR",
    "BusinessDocument",
    "FileIssue",
    "IngestionReport",
    "Section",
    "read_business_docs",
    "BusinessChunk",
    "business_chunks",
    "BusinessDocsMissingError",
    "BusinessIndexReport",
    "index_business_docs",
    "BusinessSearchResult",
    "search_business_docs",
    "EMBEDDING_DIMENSIONS",
    "EMBEDDING_MODEL",
    "EMBEDDING_MODEL_REVISION",
    "E5Embedder",
    "Embedder",
    "SchemaItem",
    "SearchResult",
    "fused_score",
    "index_conninfo",
    "index_schema",
    "remove_source",
    "schema_items",
    "search_conninfo",
    "search_schema",
]
