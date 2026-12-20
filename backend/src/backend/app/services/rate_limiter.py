import logging
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from src.backend.app.config import settings

logger = logging.getLogger("docusage.rate_limiter")


class FundingMode(str, Enum):
    """Explicit workspace funding mode for LLM/embedding/audit execution."""

    PLATFORM = "platform"
    BYOK = "byok"


@dataclass(frozen=True)
class RateLimitContext:
    """Bundled rate-limit identity and funding metadata."""

    funding_mode: FundingMode | str
    workspace_id: Optional[str] = None
    user_id: Optional[str] = None
    provider: str = "default"

    @property
    def mode(self) -> FundingMode:
        return self.funding_mode if isinstance(self.funding_mode, FundingMode) else FundingMode(self.funding_mode)


def _resolve_context(
    ctx: Optional[RateLimitContext],
    *,
    funding_mode: Optional[FundingMode | str] = None,
    workspace_id: Optional[str] = None,
    user_id: Optional[str] = None,
    provider: str = "default",
) -> RateLimitContext:
    if ctx is not None:
        return ctx
    if funding_mode is None:
        raise ValueError("Either ctx or funding_mode must be provided")
    return RateLimitContext(
        funding_mode=funding_mode,
        workspace_id=workspace_id,
        user_id=user_id,
        provider=provider,
    )


def resolve_funding_mode(
    active_setting: Optional[Dict[str, Any]] = None,
    *,
    provider: Optional[str] = None,
    has_api_key: Optional[bool] = None,
    api_key: Optional[str] = None,
) -> FundingMode:
    """Resolve whether a workspace runs in 'byok' or 'platform' funding mode.

    - 'byok': local/ollama providers, or cloud providers with a workspace-supplied API key.
    - 'platform': cloud providers using platform-funded credentials.
    """
    setting = active_setting if isinstance(active_setting, dict) else {}
    resolved_provider = str(provider or setting.get("provider") or "local").strip().lower()

    if resolved_provider in ("local", "ollama"):
        return FundingMode.BYOK

    workspace_has_key = (
        bool(has_api_key)
        or bool(api_key)
        or bool(setting.get("has_api_key"))
        or bool(setting.get("api_key"))
    )
    if workspace_has_key:
        return FundingMode.BYOK

    return FundingMode.PLATFORM


class RateLimitExceededError(RuntimeError):
    """Raised when a platform quota or BYOK provider concurrency cap is exceeded."""

    error_code: str = "RATE_LIMIT_EXCEEDED"

    def __init__(
        self,
        *,
        limit_type: str,
        available_at: str,
        retry_after_seconds: int,
        funding_mode: str,
        detail: Optional[str] = None,
    ) -> None:
        self.limit_type = limit_type
        self.available_at = available_at
        self.retry_after_seconds = max(1, int(retry_after_seconds))
        self.funding_mode = str(
            funding_mode.value if isinstance(funding_mode, FundingMode) else funding_mode
        )
        self.error_code = "RATE_LIMIT_EXCEEDED"

        if detail:
            message = detail
        elif self.funding_mode == FundingMode.PLATFORM.value:
            message = f"Platform rate limit reached ({limit_type}), available again at {available_at}"
        else:
            message = f"BYOK concurrency limit reached ({limit_type}), available again at {available_at}"

        super().__init__(message)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_available_at(now: datetime, retry_after_seconds: int) -> Tuple[str, int]:
    seconds = max(1, int(retry_after_seconds))
    target = (now + timedelta(seconds=seconds)).replace(microsecond=0)
    return target.isoformat().replace("+00:00", "Z"), seconds


def _seconds_until_next_minute(now: datetime) -> int:
    return max(1, 60 - now.second)


def _seconds_until_next_utc_day(now: datetime) -> int:
    next_day = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((next_day - now).total_seconds()))


class RateLimiter:
    """Rate limiter supporting Redis with clean in-memory fallback."""

    _CONCURRENCY_TTL_SECONDS = 300
    _CONCURRENCY_RETRY_SECONDS = 5
    _REDIS_RECONNECT_COOLDOWN_SECONDS = 30.0

    def __init__(
        self,
        redis_client: Any = None,
        use_redis: bool = True,
        redis_reconnect_cooldown_seconds: float = _REDIS_RECONNECT_COOLDOWN_SECONDS,
    ) -> None:
        self._redis_client = redis_client
        self._use_redis = use_redis
        self._redis_reconnect_cooldown_seconds = float(redis_reconnect_cooldown_seconds)
        self._redis_last_attempt_ts: Optional[float] = None
        self._lock = threading.RLock()
        self._mem_counters: Dict[str, Tuple[int, float]] = {}
        self._mem_concurrency: Dict[str, int] = {}

    def reset(self) -> None:
        """Clear in-memory counters and concurrency state (primarily for tests)."""
        with self._lock:
            self._mem_counters.clear()
            self._mem_concurrency.clear()
            self._redis_last_attempt_ts = None

    def _get_redis(self) -> Any:
        if not self._use_redis:
            return None
        if self._redis_client is not None:
            return self._redis_client
        with self._lock:
            if self._redis_client is not None:
                return self._redis_client
            now = time.monotonic()
            if (
                self._redis_last_attempt_ts is not None
                and (now - self._redis_last_attempt_ts) < self._redis_reconnect_cooldown_seconds
            ):
                return None
            self._redis_last_attempt_ts = now
            try:
                import redis

                client = redis.Redis(
                    host=settings.redis_host,
                    port=settings.redis_port,
                    password=settings.redis_password or None,
                    socket_connect_timeout=0.5,
                    socket_timeout=0.5,
                    decode_responses=True,
                )
                client.ping()
                self._redis_client = client
                return self._redis_client
            except Exception as exc:
                logger.debug("Redis connection unavailable, using in-memory fallback: %s", exc)
                return None

    def _mem_get_counter(self, key: str, now_ts: float) -> int:
        with self._lock:
            entry = self._mem_counters.get(key)
            if not entry:
                return 0
            val, expires_at = entry
            if now_ts >= expires_at:
                del self._mem_counters[key]
                return 0
            return val

    def _mem_incr_counter(self, key: str, amount: int, ttl_seconds: int, now_ts: float) -> int:
        with self._lock:
            current = self._mem_get_counter(key, now_ts)
            entry = self._mem_counters.get(key)
            expires_at = entry[1] if entry else (now_ts + ttl_seconds)
            new_val = current + amount
            self._mem_counters[key] = (new_val, expires_at)
            return new_val

    def _get_counter(self, key: str, now_ts: float) -> int:
        client = self._get_redis()
        if client is not None:
            try:
                raw = client.get(key)
                return int(raw) if raw is not None else 0
            except Exception as exc:
                logger.debug("Redis get failed, falling back to in-memory: %s", exc)
        return self._mem_get_counter(key, now_ts)

    def _incr_counter(self, key: str, amount: int, ttl_seconds: int, now_ts: float) -> int:
        client = self._get_redis()
        if client is not None:
            try:
                val = int(client.incrby(key, amount))
                if val == amount:
                    client.expire(key, ttl_seconds)
                return val
            except Exception as exc:
                logger.debug("Redis incrby failed, falling back to in-memory: %s", exc)
        return self._mem_incr_counter(key, amount, ttl_seconds, now_ts)

    def _acquire_conc_key(self, key: str, limit: int) -> bool:
        if limit <= 0:
            return False
        client = self._get_redis()
        if client is not None:
            try:
                val = int(client.incr(key))
                if val == 1:
                    client.expire(key, self._CONCURRENCY_TTL_SECONDS)
                if val > limit:
                    new_val = int(client.decr(key))
                    if new_val <= 0:
                        client.delete(key)
                    return False
                return True
            except Exception as exc:
                logger.debug("Redis concurrency acquire failed, falling back to in-memory: %s", exc)

        with self._lock:
            current = self._mem_concurrency.get(key, 0)
            if current >= limit:
                return False
            self._mem_concurrency[key] = current + 1
            return True

    def _release_conc_key(self, key: str) -> None:
        client = self._get_redis()
        if client is not None:
            try:
                val = int(client.decr(key))
                if val <= 0:
                    client.delete(key)
                return
            except Exception as exc:
                logger.debug("Redis concurrency release failed, falling back to in-memory: %s", exc)

        with self._lock:
            current = self._mem_concurrency.get(key, 0)
            if current <= 1:
                self._mem_concurrency.pop(key, None)
            else:
                self._mem_concurrency[key] = current - 1

    def check_and_consume_request(
        self,
        ctx: Optional[RateLimitContext] = None,
        *,
        funding_mode: Optional[FundingMode | str] = None,
        workspace_id: Optional[str] = None,
        user_id: Optional[str] = None,
        estimated_tokens: int = 0,
    ) -> None:
        """Enforce RPM and TPD quotas for platform-funded requests.

        BYOK requests are never subjected to platform RPM/TPD quotas.
        """
        rl_ctx = _resolve_context(
            ctx,
            funding_mode=funding_mode,
            workspace_id=workspace_id,
            user_id=user_id,
        )
        mode = rl_ctx.mode
        if mode == FundingMode.BYOK:
            return

        ws_id = rl_ctx.workspace_id
        usr_id = rl_ctx.user_id

        now = _utc_now()
        now_ts = now.timestamp()
        minute_bucket = int(now_ts // 60)
        day_bucket = now.strftime("%Y-%m-%d")

        ws_rpm_limit = int(settings.platform_rpm_limit_workspace)
        user_rpm_limit = int(settings.platform_rpm_limit_user)
        ws_tpd_limit = int(settings.platform_tpd_limit_workspace)
        user_tpd_limit = int(settings.platform_tpd_limit_user)

        ws_rpm_key = f"docusage:rl:rpm:ws:{ws_id}:{minute_bucket}" if ws_id else None
        user_rpm_key = f"docusage:rl:rpm:usr:{usr_id}:{minute_bucket}" if usr_id else None
        ws_tpd_key = f"docusage:rl:tpd:ws:{ws_id}:{day_bucket}" if ws_id else None
        user_tpd_key = f"docusage:rl:tpd:usr:{usr_id}:{day_bucket}" if usr_id else None

        # 1. Check RPM limits before consuming any quota
        if ws_rpm_key and self._get_counter(ws_rpm_key, now_ts) >= ws_rpm_limit:
            available_at, retry_after = _format_available_at(now, _seconds_until_next_minute(now))
            raise RateLimitExceededError(
                limit_type="rpm",
                available_at=available_at,
                retry_after_seconds=retry_after,
                funding_mode=mode,
            )

        if user_rpm_key and self._get_counter(user_rpm_key, now_ts) >= user_rpm_limit:
            available_at, retry_after = _format_available_at(now, _seconds_until_next_minute(now))
            raise RateLimitExceededError(
                limit_type="rpm",
                available_at=available_at,
                retry_after_seconds=retry_after,
                funding_mode=mode,
            )

        # 2. Check TPD limits before consuming RPM
        if ws_tpd_key and self._get_counter(ws_tpd_key, now_ts) >= ws_tpd_limit:
            available_at, retry_after = _format_available_at(now, _seconds_until_next_utc_day(now))
            raise RateLimitExceededError(
                limit_type="tpd",
                available_at=available_at,
                retry_after_seconds=retry_after,
                funding_mode=mode,
            )

        if user_tpd_key and self._get_counter(user_tpd_key, now_ts) >= user_tpd_limit:
            available_at, retry_after = _format_available_at(now, _seconds_until_next_utc_day(now))
            raise RateLimitExceededError(
                limit_type="tpd",
                available_at=available_at,
                retry_after_seconds=retry_after,
                funding_mode=mode,
            )

        # 3. Consume RPM (and optional estimated tokens)
        if ws_rpm_key:
            self._incr_counter(ws_rpm_key, 1, 60, now_ts)
        if user_rpm_key:
            self._incr_counter(user_rpm_key, 1, 60, now_ts)
        if estimated_tokens > 0:
            self.record_token_usage(rl_ctx, tokens=estimated_tokens)

    def record_token_usage(
        self,
        ctx: Optional[RateLimitContext] = None,
        *,
        funding_mode: Optional[FundingMode | str] = None,
        workspace_id: Optional[str] = None,
        user_id: Optional[str] = None,
        tokens: int,
    ) -> None:
        """Record token usage against platform TPD quotas (no-op for BYOK)."""
        rl_ctx = _resolve_context(
            ctx,
            funding_mode=funding_mode,
            workspace_id=workspace_id,
            user_id=user_id,
        )
        mode = rl_ctx.mode
        if mode == FundingMode.BYOK or tokens <= 0:
            return

        now = _utc_now()
        now_ts = now.timestamp()
        day_bucket = now.strftime("%Y-%m-%d")

        if rl_ctx.workspace_id:
            self._incr_counter(f"docusage:rl:tpd:ws:{rl_ctx.workspace_id}:{day_bucket}", int(tokens), 86400, now_ts)
        if rl_ctx.user_id:
            self._incr_counter(f"docusage:rl:tpd:usr:{rl_ctx.user_id}:{day_bucket}", int(tokens), 86400, now_ts)

    def acquire_concurrency(
        self,
        ctx: Optional[RateLimitContext] = None,
        *,
        funding_mode: Optional[FundingMode | str] = None,
        workspace_id: Optional[str] = None,
        user_id: Optional[str] = None,
        provider: str = "default",
        kind: str = "audit",
    ) -> List[str]:
        """Acquire concurrency slots and return acquired keys for guaranteed release."""
        rl_ctx = _resolve_context(
            ctx,
            funding_mode=funding_mode,
            workspace_id=workspace_id,
            user_id=user_id,
            provider=provider,
        )
        mode = rl_ctx.mode
        acquired: List[str] = []
        now = _utc_now()

        if mode == FundingMode.BYOK:
            if kind != "provider":
                return acquired
            prov_key = f"docusage:rl:conc:byok:{rl_ctx.workspace_id or 'default'}:{rl_ctx.provider or 'default'}"
            limit = int(settings.byok_max_concurrent_per_provider)
            if not self._acquire_conc_key(prov_key, limit):
                available_at, retry_after = _format_available_at(now, self._CONCURRENCY_RETRY_SECONDS)
                raise RateLimitExceededError(
                    limit_type="concurrency",
                    available_at=available_at,
                    retry_after_seconds=retry_after,
                    funding_mode=mode,
                )
            acquired.append(prov_key)
            return acquired

        # Platform mode: enforce per-workspace and per-user concurrent audit caps
        if kind != "audit":
            return acquired

        try:
            if rl_ctx.workspace_id:
                ws_key = f"docusage:rl:conc:ws:{rl_ctx.workspace_id}"
                ws_limit = int(settings.platform_max_concurrent_audits_workspace)
                if not self._acquire_conc_key(ws_key, ws_limit):
                    available_at, retry_after = _format_available_at(now, self._CONCURRENCY_RETRY_SECONDS)
                    raise RateLimitExceededError(
                        limit_type="concurrency",
                        available_at=available_at,
                        retry_after_seconds=retry_after,
                        funding_mode=mode,
                    )
                acquired.append(ws_key)

            if rl_ctx.user_id:
                user_key = f"docusage:rl:conc:usr:{rl_ctx.user_id}"
                user_limit = int(settings.platform_max_concurrent_audits_user)
                if not self._acquire_conc_key(user_key, user_limit):
                    available_at, retry_after = _format_available_at(now, self._CONCURRENCY_RETRY_SECONDS)
                    raise RateLimitExceededError(
                        limit_type="concurrency",
                        available_at=available_at,
                        retry_after_seconds=retry_after,
                        funding_mode=mode,
                    )
                acquired.append(user_key)
        except Exception:
            self.release_concurrency(acquired)
            raise

        return acquired

    def release_concurrency(self, keys: List[str]) -> None:
        """Release all acquired concurrency keys."""
        for key in reversed(keys):
            try:
                self._release_conc_key(key)
            except Exception as exc:
                logger.debug("Failed to release concurrency key %s: %s", key, exc)

    @asynccontextmanager
    async def audit_slot(
        self,
        ctx: Optional[RateLimitContext] = None,
        *,
        funding_mode: Optional[FundingMode | str] = None,
        workspace_id: Optional[str] = None,
        user_id: Optional[str] = None,
        provider: str = "default",
    ):
        """Acquire an audit concurrency slot and always release it in finally."""
        rl_ctx = _resolve_context(
            ctx,
            funding_mode=funding_mode,
            workspace_id=workspace_id,
            user_id=user_id,
            provider=provider,
        )
        acquired = self.acquire_concurrency(rl_ctx, kind="audit")
        try:
            yield
        finally:
            self.release_concurrency(acquired)

    @asynccontextmanager
    async def provider_slot(
        self,
        ctx: Optional[RateLimitContext] = None,
        *,
        funding_mode: Optional[FundingMode | str] = None,
        workspace_id: Optional[str] = None,
        user_id: Optional[str] = None,
        provider: str = "default",
    ):
        """Acquire a provider concurrency slot (BYOK cap) and always release in finally."""
        rl_ctx = _resolve_context(
            ctx,
            funding_mode=funding_mode,
            workspace_id=workspace_id,
            user_id=user_id,
            provider=provider,
        )
        acquired = self.acquire_concurrency(rl_ctx, kind="provider")
        try:
            yield
        finally:
            self.release_concurrency(acquired)

    @contextmanager
    def sync_provider_slot(
        self,
        ctx: Optional[RateLimitContext] = None,
        *,
        funding_mode: Optional[FundingMode | str] = None,
        workspace_id: Optional[str] = None,
        user_id: Optional[str] = None,
        provider: str = "default",
    ):
        """Synchronous provider concurrency slot context manager."""
        rl_ctx = _resolve_context(
            ctx,
            funding_mode=funding_mode,
            workspace_id=workspace_id,
            user_id=user_id,
            provider=provider,
        )
        acquired = self.acquire_concurrency(rl_ctx, kind="provider")
        try:
            yield
        finally:
            self.release_concurrency(acquired)


rate_limiter = RateLimiter()
