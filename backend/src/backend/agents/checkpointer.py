import asyncio
import logging
from typing import Any, AsyncIterator, Dict, Iterator, Optional, Sequence, Tuple
from urllib.parse import quote_plus

from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg_pool import ConnectionPool

from src.backend.app.config import settings

logger = logging.getLogger("docusage.checkpointer")


class CheckpointStoreError(RuntimeError):
    """Raised when the persistent checkpoint store is unavailable or fails."""


class CheckpointCorruptedError(RuntimeError):
    """Raised when persisted checkpoint state cannot be deserialized."""


class StrictJsonPlusSerializer(JsonPlusSerializer):
    """JsonPlusSerializer with pickle_fallback disabled and fail-closed deserialization."""

    def __init__(self) -> None:
        super().__init__(pickle_fallback=False)

    def loads_typed(self, data: Tuple[str, bytes]) -> Any:
        try:
            return super().loads_typed(data)
        except CheckpointCorruptedError:
            raise
        except Exception as exc:
            raise CheckpointCorruptedError(
                f"Failed to deserialize typed checkpoint payload: {exc}"
            ) from exc

    def loads(self, data: bytes) -> Any:
        try:
            return super().loads(data)
        except CheckpointCorruptedError:
            raise
        except Exception as exc:
            raise CheckpointCorruptedError(
                f"Failed to deserialize checkpoint payload: {exc}"
            ) from exc


class PostgresCheckpointSaver(BaseCheckpointSaver):
    """Fault-tolerant persistent checkpointer wrapper that fails closed on DB or serde errors."""

    def __init__(self, saver: BaseCheckpointSaver, pool: Any = None) -> None:
        serde = getattr(saver, "serde", None) or StrictJsonPlusSerializer()
        super().__init__(serde=serde)
        self._saver = saver
        self._pool = pool

    def _wrap_call(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (CheckpointStoreError, CheckpointCorruptedError):
            raise
        except Exception as exc:
            raise CheckpointStoreError(f"Checkpoint store operation failed: {exc}") from exc

    def get_tuple(self, config: Dict[str, Any]) -> Optional[CheckpointTuple]:
        return self._wrap_call(self._saver.get_tuple, config)

    def put(
        self,
        config: Dict[str, Any],
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> Dict[str, Any]:
        return self._wrap_call(self._saver.put, config, checkpoint, metadata, new_versions)

    def put_writes(
        self,
        config: Dict[str, Any],
        writes: Sequence[Tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        self._wrap_call(self._saver.put_writes, config, writes, task_id, task_path)

    def list(
        self,
        config: Optional[Dict[str, Any]],
        *,
        filter: Optional[Dict[str, Any]] = None,
        before: Optional[Dict[str, Any]] = None,
        limit: Optional[int] = None,
    ) -> Iterator[CheckpointTuple]:
        try:
            yield from self._saver.list(config, filter=filter, before=before, limit=limit)
        except (CheckpointStoreError, CheckpointCorruptedError):
            raise
        except Exception as exc:
            raise CheckpointStoreError(f"Checkpoint store list failed: {exc}") from exc

    def get_next_version(self, current: Optional[str], channel: None) -> str:
        return self._saver.get_next_version(current, channel)

    def delete_thread(self, thread_id: str) -> None:
        if hasattr(self._saver, "delete_thread"):
            self._wrap_call(self._saver.delete_thread, thread_id)

    async def aget_tuple(self, config: Dict[str, Any]) -> Optional[CheckpointTuple]:
        try:
            if isinstance(self._saver, PostgresSaver):
                return await asyncio.to_thread(self._saver.get_tuple, config)
            return await self._saver.aget_tuple(config)
        except NotImplementedError:
            return await asyncio.to_thread(self.get_tuple, config)
        except (CheckpointStoreError, CheckpointCorruptedError):
            raise
        except Exception as exc:
            raise CheckpointStoreError(f"Async checkpoint get_tuple failed: {exc}") from exc

    async def aput(
        self,
        config: Dict[str, Any],
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> Dict[str, Any]:
        try:
            if isinstance(self._saver, PostgresSaver):
                return await asyncio.to_thread(
                    self._saver.put, config, checkpoint, metadata, new_versions
                )
            return await self._saver.aput(config, checkpoint, metadata, new_versions)
        except NotImplementedError:
            return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)
        except (CheckpointStoreError, CheckpointCorruptedError):
            raise
        except Exception as exc:
            raise CheckpointStoreError(f"Async checkpoint put failed: {exc}") from exc

    async def aput_writes(
        self,
        config: Dict[str, Any],
        writes: Sequence[Tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        try:
            if isinstance(self._saver, PostgresSaver):
                await asyncio.to_thread(self._saver.put_writes, config, writes, task_id, task_path)
                return
            await self._saver.aput_writes(config, writes, task_id, task_path)
        except NotImplementedError:
            await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)
        except (CheckpointStoreError, CheckpointCorruptedError):
            raise
        except Exception as exc:
            raise CheckpointStoreError(f"Async checkpoint put_writes failed: {exc}") from exc

    async def alist(
        self,
        config: Optional[Dict[str, Any]],
        *,
        filter: Optional[Dict[str, Any]] = None,
        before: Optional[Dict[str, Any]] = None,
        limit: Optional[int] = None,
    ) -> AsyncIterator[CheckpointTuple]:
        try:
            if isinstance(self._saver, PostgresSaver):
                items = await asyncio.to_thread(
                    lambda: list(self._saver.list(config, filter=filter, before=before, limit=limit))
                )
                for item in items:
                    yield item
                return
            async for item in self._saver.alist(config, filter=filter, before=before, limit=limit):
                yield item
        except NotImplementedError:
            items = await asyncio.to_thread(
                lambda: list(self.list(config, filter=filter, before=before, limit=limit))
            )
            for item in items:
                yield item
        except (CheckpointStoreError, CheckpointCorruptedError):
            raise
        except Exception as exc:
            raise CheckpointStoreError(f"Async checkpoint list failed: {exc}") from exc

    async def adelete_thread(self, thread_id: str) -> None:
        try:
            if isinstance(self._saver, PostgresSaver):
                await asyncio.to_thread(self._saver.delete_thread, thread_id)
                return
            await self._saver.adelete_thread(thread_id)
        except NotImplementedError:
            await asyncio.to_thread(self.delete_thread, thread_id)
        except (CheckpointStoreError, CheckpointCorruptedError):
            raise
        except Exception as exc:
            raise CheckpointStoreError(f"Async checkpoint delete_thread failed: {exc}") from exc

    def close(self) -> None:
        if self._pool is not None and hasattr(self._pool, "close"):
            try:
                self._pool.close()
            except Exception as exc:
                logger.warning("Error closing checkpointer connection pool: %s", exc)


def build_postgres_conn_string() -> str:
    """Build a safely URL-escaped PostgreSQL DSN from application settings."""
    user = quote_plus(settings.db_user)
    password = quote_plus(settings.db_password)
    return f"postgresql://{user}:{password}@{settings.db_host}:{settings.db_port}/{settings.db_name}"


def create_postgres_checkpointer(
    conn_string: Optional[str] = None,
    *,
    pool: Any = None,
    setup: bool = True,
) -> PostgresCheckpointSaver:
    """Create and initialize a persistent PostgreSQL checkpointer; never falls back to MemorySaver."""
    created_pool = None
    try:
        if pool is None:
            dsn = conn_string or build_postgres_conn_string()
            created_pool = ConnectionPool(
                conninfo=dsn,
                min_size=1,
                max_size=10,
                kwargs={"autocommit": True, "prepare_threshold": 0},
                open=True,
            )
            pool = created_pool

        saver = PostgresSaver(pool, serde=StrictJsonPlusSerializer())
        if setup:
            saver.setup()
        return PostgresCheckpointSaver(saver, pool=created_pool)
    except CheckpointStoreError:
        if created_pool is not None:
            try:
                created_pool.close()
            except Exception:
                pass
        raise
    except Exception as exc:
        if created_pool is not None:
            try:
                created_pool.close()
            except Exception:
                pass
        raise CheckpointStoreError(
            f"Failed to initialize PostgreSQL checkpointer: {exc}"
        ) from exc
