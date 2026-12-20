"""Deterministic offline fakes for backend unit and flow tests."""

from __future__ import annotations

import hashlib
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Pattern, Tuple, Union

import numpy as np

try:
    import psycopg2.errors

    _BaseInFailedSqlTransaction = psycopg2.errors.InFailedSqlTransaction
except Exception:  # pragma: no cover - fallback if psycopg2 is unavailable
    _BaseInFailedSqlTransaction = Exception


class InFailedSqlTransaction(_BaseInFailedSqlTransaction):
    """Simulated PostgreSQL InFailedSqlTransaction error."""


@dataclass
class _QueryRule:
    matcher: Union[str, Pattern[str], Callable[[str, Any], bool]]
    rows: List[Tuple[Any, ...]] = field(default_factory=list)
    rowcount: Optional[int] = None
    error: Optional[Exception] = None
    handler: Optional[Callable[[str, Any], Any]] = None

    def matches(self, sql: str, params: Any) -> bool:
        if callable(self.matcher):
            return bool(self.matcher(sql, params))
        if isinstance(self.matcher, re.Pattern):
            return bool(self.matcher.search(sql))
        return self.matcher.lower() in sql.lower()


class FakePGCursor:
    """In-memory fake DB cursor with transaction-abort and FOR UPDATE tracking."""

    def __init__(self, conn: "FakePGConnection") -> None:
        self._conn = conn
        self._results: List[Tuple[Any, ...]] = []
        self._idx: int = 0
        self.rowcount: int = -1
        self.closed: bool = False
        self.description: Optional[List[Any]] = None

    def __enter__(self) -> "FakePGCursor":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def execute(self, sql: str, params: Any = None) -> None:
        if self.closed:
            raise RuntimeError("Cursor is closed")
        if self._conn.closed:
            raise RuntimeError("Connection is closed")
        if self._conn._in_failed_tx:
            raise InFailedSqlTransaction(
                "current transaction is aborted, commands ignored until end of transaction block"
            )

        self._conn.executed_queries.append((sql, params))
        if re.search(r"\bFOR\s+UPDATE\b", sql, re.IGNORECASE):
            self._conn.for_update_queries.append(sql)

        self._results = []
        self._idx = 0
        self.rowcount = 0

        for rule in reversed(self._conn._rules):
            if rule.matches(sql, params):
                if rule.error is not None:
                    self._conn._in_failed_tx = True
                    raise rule.error
                if rule.handler is not None:
                    try:
                        out = rule.handler(sql, params)
                    except Exception:
                        self._conn._in_failed_tx = True
                        raise
                    if isinstance(out, dict):
                        self._results = list(out.get("rows", []))
                        self.rowcount = int(out.get("rowcount", len(self._results)))
                    elif isinstance(out, list):
                        self._results = list(out)
                        self.rowcount = len(self._results)
                    elif out is None:
                        self._results = []
                        self.rowcount = 0
                    else:
                        self._results = [out]
                        self.rowcount = 1
                else:
                    self._results = list(rule.rows)
                    self.rowcount = (
                        rule.rowcount if rule.rowcount is not None else len(self._results)
                    )
                return

    def fetchone(self) -> Optional[Tuple[Any, ...]]:
        if self._idx >= len(self._results):
            return None
        row = self._results[self._idx]
        self._idx += 1
        return row

    def fetchall(self) -> List[Tuple[Any, ...]]:
        if self._idx >= len(self._results):
            return []
        rows = self._results[self._idx :]
        self._idx = len(self._results)
        return rows

    def close(self) -> None:
        self.closed = True


class FakePGConnection:
    """In-memory fake DB connection simulating psycopg2/psycopg transaction semantics."""

    def __init__(self, rules: Optional[List[_QueryRule]] = None) -> None:
        self._rules: List[_QueryRule] = list(rules) if rules else []
        self._in_failed_tx: bool = False
        self.closed: bool = False
        self.autocommit: bool = False
        self.commits: int = 0
        self.rollbacks: int = 0
        self.executed_queries: List[Tuple[str, Any]] = []
        self.for_update_queries: List[str] = []

    def __enter__(self) -> "FakePGConnection":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if exc_type is not None:
            self.rollback()
        else:
            self.commit()

    def cursor(self) -> FakePGCursor:
        if self.closed:
            raise RuntimeError("Connection is closed")
        return FakePGCursor(self)

    def add_handler(
        self,
        matcher: Union[str, Pattern[str], Callable[[str, Any], bool]],
        *,
        rows: Optional[List[Tuple[Any, ...]]] = None,
        rowcount: Optional[int] = None,
        error: Optional[Exception] = None,
        handler: Optional[Callable[[str, Any], Any]] = None,
    ) -> None:
        """Register a query rule. Later rules take precedence over earlier ones."""
        self._rules.append(
            _QueryRule(
                matcher=matcher,
                rows=list(rows) if rows is not None else [],
                rowcount=rowcount,
                error=error,
                handler=handler,
            )
        )

    def commit(self) -> None:
        self.commits += 1
        self._in_failed_tx = False

    def rollback(self) -> None:
        self.rollbacks += 1
        self._in_failed_tx = False

    def close(self) -> None:
        self.closed = True


class FakeDBPool:
    """Fake connection pool compatible with psycopg2 SimpleConnectionPool and psycopg_pool."""

    def __init__(self, conn: Optional[FakePGConnection] = None) -> None:
        self._conn = conn or FakePGConnection()
        self.closed: bool = False
        self.getconn_calls: int = 0
        self.putconn_calls: int = 0

    @property
    def conn(self) -> FakePGConnection:
        return self._conn

    def add_handler(
        self,
        matcher: Union[str, Pattern[str], Callable[[str, Any], bool]],
        *,
        rows: Optional[List[Tuple[Any, ...]]] = None,
        rowcount: Optional[int] = None,
        error: Optional[Exception] = None,
        handler: Optional[Callable[[str, Any], Any]] = None,
    ) -> None:
        self._conn.add_handler(
            matcher,
            rows=rows,
            rowcount=rowcount,
            error=error,
            handler=handler,
        )

    def getconn(self) -> FakePGConnection:
        if self.closed:
            raise RuntimeError("Pool is closed")
        self.getconn_calls += 1
        return self._conn

    def putconn(self, conn: FakePGConnection) -> None:
        self.putconn_calls += 1

    @contextmanager
    def connection(self) -> Iterator[FakePGConnection]:
        conn = self.getconn()
        try:
            yield conn
        finally:
            self.putconn(conn)

    def closeall(self) -> None:
        self.closed = True
        self._conn.close()


class FakeLLMClient:
    """Scripted LLM fake that fails loudly on unscripted prompts."""

    def __init__(self) -> None:
        self._scripts: List[
            Tuple[
                Union[str, Pattern[str]],
                Union[Dict[str, Any], Callable[[str, str], Dict[str, Any]], Exception],
            ]
        ] = []
        self.calls: List[Dict[str, Any]] = []

    def add_response(
        self,
        pattern: Union[str, Pattern[str]],
        response: Union[Dict[str, Any], Callable[[str, str], Dict[str, Any]], Exception],
    ) -> None:
        """Register a scripted response or exception for prompts matching pattern."""
        self._scripts.append((pattern, response))

    async def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        model: Optional[str] = None,
        max_tokens: int = 1500,
        temperature: float = 0.1,
        org_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "model": model,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "org_id": org_id,
            }
        )
        combined = f"{system_prompt}\n{user_prompt}"
        for pattern, response in reversed(self._scripts):
            matched = (
                bool(pattern.search(combined))
                if isinstance(pattern, re.Pattern)
                else pattern.lower() in combined.lower()
            )
            if matched:
                if isinstance(response, Exception):
                    raise response
                if callable(response):
                    return response(system_prompt, user_prompt)
                return dict(response)

        raise AssertionError(
            f"FakeLLMClient received unscripted prompt: {user_prompt[:200]!r}"
        )


class FakeEmbeddingModel:
    """Deterministic hash-based 768-dim normalized embedding fake."""

    DIMENSION = 768

    def _embed_one(self, text: str) -> np.ndarray:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        seed = int.from_bytes(digest[:8], "big")
        rng = np.random.default_rng(seed)
        vec = rng.standard_normal(self.DIMENSION).astype(np.float32)
        norm = float(np.linalg.norm(vec))
        if norm > 0.0:
            vec = vec / norm
        return vec

    def encode(
        self,
        sentences: Union[str, Iterable[str]],
        **kwargs: Any,
    ) -> np.ndarray:
        if isinstance(sentences, str):
            return self._embed_one(sentences)
        texts = list(sentences)
        if not texts:
            return np.zeros((0, self.DIMENSION), dtype=np.float32)
        return np.vstack([self._embed_one(t) for t in texts])


class FakeAsyncResult:
    """Deterministic mock for Celery AsyncResult."""

    def __init__(
        self,
        task_id: str = "fake-task-id",
        state: str = "SUCCESS",
        result: Any = None,
        info: Any = None,
    ) -> None:
        self.id = task_id
        self.state = state
        self.result = result
        self.info = info

    @property
    def status(self) -> str:
        return self.state

    def ready(self) -> bool:
        return self.state in {"SUCCESS", "FAILURE", "REVOKED"}

    def successful(self) -> bool:
        return self.state == "SUCCESS"

    def failed(self) -> bool:
        return self.state == "FAILURE"

    def get(self, timeout: Optional[float] = None) -> Any:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result
