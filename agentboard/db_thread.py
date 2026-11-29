"""Dedicated single-thread DB worker owning the Relate connection.

Relate connections are thread-affine (calling a connection from another thread
raises ProgrammingError with kind WrongThread), while the MCP server is async.
DBWorker runs one thread that opens, operates on, and closes the Board.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import queue
import threading
from pathlib import Path
from typing import Any, Callable

from agentboard.embeddings import Embedder
from agentboard.store import Board, DEFAULT_STORE_PATH

_WorkItem = tuple[
    str | Callable[..., Any],
    tuple[Any, ...],
    dict[str, Any],
    Callable[[Any], None],
    Callable[[BaseException], None],
]


class DBWorker:
    """Single-threaded executor that owns one Relate Board connection."""

    def __init__(
        self,
        store_path: str | Path = DEFAULT_STORE_PATH,
        *,
        read_only: bool = False,
        embedder: Embedder | None = None,
        lease_seconds: int | None = None,
    ) -> None:
        self._store_path = Path(store_path) if str(store_path) != ":memory:" else ":memory:"
        self._read_only = read_only
        self._embedder = embedder
        self._lease_seconds = lease_seconds
        self._queue: queue.Queue[_WorkItem | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._start_error: BaseException | None = None
        self._lock = threading.Lock()
        self._closed = False

    @property
    def store_path(self) -> str | Path:
        return self._store_path

    @property
    def read_only(self) -> bool:
        return self._read_only

    @property
    def thread_id(self) -> int | None:
        return self._thread_id

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._closed

    def start(self) -> "DBWorker":
        """Start the DB thread and open the Relate store on it."""
        with self._lock:
            if self._thread is not None:
                if self._closed:
                    raise RuntimeError("DBWorker has already been closed")
                return self
            self._ready.clear()
            self._start_error = None
            self._thread = threading.Thread(
                target=self._run,
                name="agentboard-db",
                daemon=True,
            )
            self._thread.start()

        self._ready.wait()
        if self._start_error is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
            raise self._start_error
        return self

    def _run(self) -> None:
        self._thread_id = threading.get_ident()
        board: Board | None = None
        try:
            board = Board.open(
                self._store_path,
                read_only=self._read_only,
                embedder=self._embedder,
                lease_seconds=self._lease_seconds,
            )
        except BaseException as exc:  # pragma: no cover - surfaced to start()
            self._start_error = exc
            self._ready.set()
            return

        self._ready.set()
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                target, args, kwargs, on_result, on_error = item
                try:
                    # A Relate read-only directory connection pins its opening
                    # snapshot. Give each dashboard request a current snapshot.
                    if self._read_only and isinstance(self._store_path, Path) and self._store_path.is_dir():
                        board.close()
                        board = Board.open(self._store_path, read_only=True, embedder=self._embedder,
                                           lease_seconds=self._lease_seconds)
                    if isinstance(target, str):
                        fn = getattr(board, target)
                        res = fn(*args, **kwargs)
                    else:
                        res = target(board, *args, **kwargs)
                except BaseException as exc:
                    on_error(exc)
                else:
                    on_result(res)
        finally:
            if board is not None:
                board.close()

    def _ensure_running(self) -> None:
        if self._closed:
            raise RuntimeError("DBWorker is closed")
        if self._thread is None:
            self.start()

    def call(
        self,
        target: str | Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """Synchronously invoke a Board method (or callable taking Board) on the DB thread."""
        self._ensure_running()
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._queue.put((target, args, kwargs, fut.set_result, fut.set_exception))
        return fut.result()

    async def acall(
        self,
        target: str | Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """Asynchronously invoke a Board method (or callable taking Board) on the DB thread."""
        self._ensure_running()
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()

        def _set_result(value: Any) -> None:
            if not fut.done():
                loop.call_soon_threadsafe(fut.set_result, value)

        def _set_exception(exc: BaseException) -> None:
            if not fut.done():
                loop.call_soon_threadsafe(fut.set_exception, exc)

        self._queue.put((target, args, kwargs, _set_result, _set_exception))
        return await fut

    def close(self) -> None:
        """Shut down the DB thread and checkpoint/close the Relate store."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            thread = self._thread
        if thread is not None:
            self._queue.put(None)
            thread.join(timeout=10.0)

    def __enter__(self) -> "DBWorker":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    async def __aenter__(self) -> "DBWorker":
        self.start()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
