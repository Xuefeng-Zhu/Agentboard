"""AgentBoard: shared coordination graph for parallel coding agents."""

from agentboard.db_thread import DBWorker
from agentboard.store import Board, DEFAULT_STORE_PATH

__version__ = "0.1.0"

__all__ = ["Board", "DBWorker", "DEFAULT_STORE_PATH", "__version__"]
