"""AgentBoard: shared coordination graph for parallel coding agents."""

from agentboard.db_thread import DBWorker
from agentboard.embeddings import (
    Embedder,
    HashEmbedder,
    OpenAICompatEmbedder,
    get_default_embedder,
)
from agentboard.store import Board, DEFAULT_STORE_PATH

__version__ = "0.2.0"

__all__ = [
    "Board",
    "DBWorker",
    "DEFAULT_STORE_PATH",
    "Embedder",
    "HashEmbedder",
    "OpenAICompatEmbedder",
    "get_default_embedder",
    "__version__",
]
