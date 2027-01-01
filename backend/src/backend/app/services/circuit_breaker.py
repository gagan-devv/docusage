from __future__ import annotations

import asyncio
import logging
import random
import threading
import time
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, Optional, TypeVar

from src.backend.app.config import settings

logger = logging.getLogger("docusage.circuit_breaker")

T = TypeVar("T")

SUPPORTED_DEPENDENCIES = ("llm", "embedding", "storage", "database")


class CircuitState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitOpenError(RuntimeError):
    """Raised when a dependency circuit breaker is open and fast-failing."""

    def __init__(self, dependency: str, retry_after_seconds: float) -> None:
        self.dependency = dependency
        self.retry_after_seconds = max(0.0, float(retry_after_seconds))
        self.error_code = "CIRCUIT_OPEN"
        super().__init__(
            f"Circuit breaker open for {self.dependency}; "
            f"retry after {self.retry_after_seconds:.1f}s"
        )


def is_rate_limit_exceeded_error(exc: BaseException) -> bool:
    """Return True if exc is a Package G RateLimitExceededError (must never be retried or trip breaker)."""
    return (
        type(exc).__name__ == "RateLimitExceededError"
        or getattr(exc, "error_code", None) == "RATE_LIMIT_EXCEEDED"
    )


def _extract_http_status(exc: BaseException) -> Optional[int]:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    if response is not None:
        resp_status = getattr(response, "status_code", None)
        if isinstance(resp_status, int):
            return resp_status
        if isinstance(response, dict):
            meta_status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if isinstance(meta_status, int):
                return meta_status
    return None


def is_non_retryable_error(exc: BaseException) -> bool:
    """Return True for client 4xx, credential/config, or bad-request errors that must not retry or trip."""
    if isinstance(exc, CircuitOpenError) or is_rate_limit_exceeded_error(exc):
        return True

    if getattr(exc, "retryable", None) is False:
        return True

    if isinstance(exc, (ValueError, TypeError, KeyError, PermissionError, FileNotFoundError)):
        return True

    status_code = _extract_http_status(exc)
    if isinstance(status_code, int):
        if status_code in (408, 429) or 500 <= status_code < 600:
            return False
        if 400 <= status_code < 500:
            return True

    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        err_code = str(response.get("Error", {}).get("Code", ""))
        if err_code in {
            "SlowDown",
            "Throttling",
            "ThrottlingException",
            "ServiceUnavailable",
            "InternalError",
            "RequestTimeout",
        }:
            return False
        if err_code in {
            "AccessDenied",
            "InvalidAccessKeyId",
            "SignatureDoesNotMatch",
            "NoSuchKey",
            "NoSuchBucket",
            "NotFound",
            "404",
            "403",
            "401",
            "400",
            "BadRequest",
        }:
            return True

    exc_name = type(exc).__name__
    non_tripping_classes = {
        "ProgrammingError",
        "DataError",
        "IntegrityError",
        "NotSupportedError",
        "PoolError",
        "LLMResponseError",
        "CredentialDecryptionError",
        "AuthenticationError",
        "AuthorizationError",
    }
    if any(cls.__name__ in non_tripping_classes for cls in type(exc).__mro__):
        return True

    if exc_name in {"LLMUnavailableError", "EmbeddingError"}:
        msg = str(exc).lower()
        if any(
            marker in msg
            for marker in (
                "not configured",
                "missing",
                "unsupported",
                "disallowed",
                "dimension mismatch",
                "count mismatch",
                "invalid embedding",
            )
        ):
            return True

    return False


def _in_running_event_loop() -> bool:
    """Return True if called on a thread with a running asyncio event loop."""
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


class CircuitBreaker:
    """Thread-safe and async-safe per-dependency circuit breaker with jittered exponential backoff."""

    def __init__(
        self,
        dependency: str,
        *,
        failure_threshold: Optional[int] = None,
        cooldown_seconds: Optional[float] = None,
        max_retries: Optional[int] = None,
        base_backoff_seconds: Optional[float] = None,
        max_backoff_seconds: Optional[float] = None,
        clock_fn: Optional[Callable[[], float]] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
        async_sleep_fn: Optional[Callable[[float], Awaitable[None]]] = None,
        random_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self.dependency = dependency
        self._failure_threshold = failure_threshold
        self._cooldown_seconds = cooldown_seconds
        self._max_retries = max_retries
        self._base_backoff_seconds = base_backoff_seconds
        self._max_backoff_seconds = max_backoff_seconds

        self._clock = clock_fn or time.monotonic
        self._sleep = sleep_fn or time.sleep
        self._async_sleep = async_sleep_fn or asyncio.sleep
        self._random = random_fn or random.random

        self._lock = threading.Lock()
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._opened_at: Optional[float] = None
        self._half_open_in_flight = False

    @property
    def failure_threshold(self) -> int:
        if self._failure_threshold is not None:
            return self._failure_threshold
        return int(getattr(settings, "circuit_breaker_failure_threshold", 5))

    @property
    def cooldown_seconds(self) -> float:
        if self._cooldown_seconds is not None:
            return self._cooldown_seconds
        return float(getattr(settings, "circuit_breaker_cooldown_seconds", 30.0))

    @property
    def max_retries(self) -> int:
        if self._max_retries is not None:
            return self._max_retries
        return int(getattr(settings, "circuit_breaker_max_retries", 2))

    @property
    def base_backoff_seconds(self) -> float:
        if self._base_backoff_seconds is not None:
            return self._base_backoff_seconds
        return float(getattr(settings, "circuit_breaker_base_backoff_seconds", 0.5))

    @property
    def max_backoff_seconds(self) -> float:
        if self._max_backoff_seconds is not None:
            return self._max_backoff_seconds
        return float(getattr(settings, "circuit_breaker_max_backoff_seconds", 8.0))

    @property
    def state(self) -> CircuitState:
        with self._lock:
            return self._state

    @property
    def failure_count(self) -> int:
        with self._lock:
            return self._failure_count

    def reset(self) -> None:
        """Reset breaker back to CLOSED state."""
        with self._lock:
            self._state = CircuitState.CLOSED
            self._failure_count = 0
            self._opened_at = None
            self._half_open_in_flight = False

    def _compute_backoff(self, retry_attempt: int) -> float:
        cap = min(
            self.max_backoff_seconds,
            self.base_backoff_seconds * (2 ** retry_attempt),
        )
        if cap <= 0:
            return 0.0
        # Equal jitter: bounded in [0.5 * cap, cap]
        return cap * (0.5 + 0.5 * float(self._random()))

    def _before_call(self) -> bool:
        """Check circuit state and return True if this caller is the single HALF_OPEN trial."""
        with self._lock:
            if self._state == CircuitState.OPEN:
                opened_at = self._opened_at or 0.0
                elapsed = self._clock() - opened_at
                cooldown = self.cooldown_seconds
                if elapsed < cooldown:
                    raise CircuitOpenError(self.dependency, cooldown - elapsed)
                self._state = CircuitState.HALF_OPEN
                self._half_open_in_flight = True
                logger.info("Circuit breaker '%s' transitioned OPEN -> HALF_OPEN", self.dependency)
                return True

            if self._state == CircuitState.HALF_OPEN:
                if self._half_open_in_flight:
                    raise CircuitOpenError(self.dependency, self.cooldown_seconds)
                self._half_open_in_flight = True
                return True

            return False

    def _on_success(self, is_trial: bool) -> None:
        with self._lock:
            prev = self._state
            self._state = CircuitState.CLOSED
            self._failure_count = 0
            self._opened_at = None
            self._half_open_in_flight = False
            if prev != CircuitState.CLOSED or is_trial:
                logger.info("Circuit breaker '%s' transitioned %s -> CLOSED", self.dependency, prev.value)

    def _on_failure(self, is_trial: bool) -> None:
        with self._lock:
            if is_trial or self._state == CircuitState.HALF_OPEN:
                self._state = CircuitState.OPEN
                self._opened_at = self._clock()
                self._half_open_in_flight = False
                self._failure_count = self.failure_threshold
                logger.warning("Circuit breaker '%s' trial failed; HALF_OPEN -> OPEN", self.dependency)
                return

            self._failure_count += 1
            if self._failure_count >= self.failure_threshold:
                self._state = CircuitState.OPEN
                self._opened_at = self._clock()
                self._half_open_in_flight = False
                logger.warning(
                    "Circuit breaker '%s' tripped CLOSED -> OPEN after %d failures",
                    self.dependency,
                    self._failure_count,
                )

    def _on_neutral(self, is_trial: bool) -> None:
        """Release HALF_OPEN trial slot without tripping on non-breaker errors (e.g. 4xx / rate limit)."""
        if not is_trial:
            return
        with self._lock:
            self._half_open_in_flight = False

    def call(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Execute a synchronous callable through the circuit breaker with bounded jittered retries."""
        is_trial = self._before_call()
        attempts = 1 if is_trial else (1 + max(0, self.max_retries))
        completed = False

        try:
            for attempt in range(attempts):
                try:
                    result = fn(*args, **kwargs)
                    self._on_success(is_trial)
                    completed = True
                    return result
                except CircuitOpenError:
                    self._on_neutral(is_trial)
                    completed = True
                    raise
                except Exception as exc:
                    if is_rate_limit_exceeded_error(exc) or is_non_retryable_error(exc):
                        self._on_neutral(is_trial)
                        completed = True
                        raise

                    if attempt < attempts - 1:
                        delay = self._compute_backoff(attempt)
                        logger.warning(
                            "Transient error on '%s' (attempt %d/%d): %s; retrying in %.2fs",
                            self.dependency,
                            attempt + 1,
                            attempts,
                            exc,
                            delay,
                        )
                        if delay > 0:
                            if _in_running_event_loop():
                                logger.debug(
                                    "Skipping synchronous backoff sleep (%.2fs) on '%s' in running asyncio event loop",
                                    delay,
                                    self.dependency,
                                )
                            else:
                                self._sleep(delay)
                        continue

                    self._on_failure(is_trial)
                    completed = True
                    raise
        finally:
            if is_trial and not completed:
                self._on_neutral(is_trial)

        raise RuntimeError(f"Unreachable retry loop exit for '{self.dependency}'")

    async def acall(self, fn: Callable[..., Awaitable[T]], *args: Any, **kwargs: Any) -> T:
        """Execute an asynchronous callable through the circuit breaker with bounded jittered retries."""
        is_trial = self._before_call()
        attempts = 1 if is_trial else (1 + max(0, self.max_retries))
        completed = False

        try:
            for attempt in range(attempts):
                try:
                    result = await fn(*args, **kwargs)
                    self._on_success(is_trial)
                    completed = True
                    return result
                except CircuitOpenError:
                    self._on_neutral(is_trial)
                    completed = True
                    raise
                except Exception as exc:
                    if is_rate_limit_exceeded_error(exc) or is_non_retryable_error(exc):
                        self._on_neutral(is_trial)
                        completed = True
                        raise

                    if attempt < attempts - 1:
                        delay = self._compute_backoff(attempt)
                        logger.warning(
                            "Transient error on '%s' (attempt %d/%d): %s; retrying in %.2fs",
                            self.dependency,
                            attempt + 1,
                            attempts,
                            exc,
                            delay,
                        )
                        if delay > 0:
                            await self._async_sleep(delay)
                        continue

                    self._on_failure(is_trial)
                    completed = True
                    raise
        finally:
            if is_trial and not completed:
                self._on_neutral(is_trial)

        raise RuntimeError(f"Unreachable retry loop exit for '{self.dependency}'")


_registry_lock = threading.Lock()
_breakers: Dict[str, CircuitBreaker] = {}


def get_circuit_breaker(dependency: str) -> CircuitBreaker:
    """Return the singleton CircuitBreaker for a dependency ('llm', 'embedding', 'storage', 'database')."""
    key = dependency.strip().lower()
    with _registry_lock:
        if key not in _breakers:
            _breakers[key] = CircuitBreaker(key)
        return _breakers[key]


def reset_all_circuit_breakers() -> None:
    """Reset all registered circuit breakers to CLOSED (intended for tests)."""
    with _registry_lock:
        for breaker in _breakers.values():
            breaker.reset()
