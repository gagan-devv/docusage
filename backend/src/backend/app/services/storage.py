from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from src.backend.app.config import settings
from src.backend.app.services.circuit_breaker import (
    CircuitOpenError,
    get_circuit_breaker,
    is_rate_limit_exceeded_error,
)
from src.backend.app.utils.db import get_db_connection, release_db_connection
from src.backend.app.utils.security import (
    CredentialDecryptionError,
    decrypt_bytes,
    encrypt_bytes,
    is_encrypted_bytes,
)

logger = logging.getLogger("docusage.storage")

R2_SCHEME = "r2://"
LOCAL_CONTRACTS_DIR = "data/contracts"
STREAM_CHUNK_SIZE = 64 * 1024

CONTENT_TYPE_BY_EXT = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain; charset=utf-8",
}


class StorageError(RuntimeError):
    """Raised when contract storage fails and fallback is unavailable."""


class StorageTransientError(StorageError):
    """Raised on transient object storage errors suitable for retry."""


class StorageNotFoundError(FileNotFoundError):
    """Raised when a stored contract object or file does not exist."""


@dataclass(frozen=True)
class StorageResult:
    file_path: str
    backend: str
    fallback_used: bool


@dataclass
class MigrationSummary:
    scanned: int = 0
    migrated: int = 0
    skipped: int = 0
    failed: int = 0
    r2_healthy: bool = False
    details: list[dict[str, Any]] = field(default_factory=list)


def is_r2_uri(file_path: Optional[str]) -> bool:
    return bool(file_path and file_path.startswith(R2_SCHEME))


def r2_key_from_uri(file_path: str) -> str:
    if not is_r2_uri(file_path):
        raise ValueError(f"Not an R2 URI: {file_path}")
    key = file_path[len(R2_SCHEME) :].lstrip("/")
    if not key or ".." in Path(key).parts:
        raise ValueError(f"Invalid R2 object key: {file_path}")
    return key


def content_type_for_extension(ext: str) -> str:
    return CONTENT_TYPE_BY_EXT.get(ext.lower(), "application/octet-stream")


def resolve_local_contract_path(file_path: str) -> Path:
    """Resolve a local contract path and enforce containment within data/contracts/."""
    base_dir = Path(LOCAL_CONTRACTS_DIR).resolve()
    target = Path(file_path).resolve()
    if target == base_dir or not target.is_relative_to(base_dir):
        logger.error("Rejected contract path outside %s: %s", LOCAL_CONTRACTS_DIR, file_path)
        raise PermissionError(f"File path {file_path} is outside allowed contracts directory.")
    return target


_PLACEHOLDER_VALUES = {
    "your_cloudflare_account_id",
    "your_r2_access_key_id",
    "your_r2_secret_access_key",
}


def _is_configured_value(value: str) -> bool:
    cleaned = value.strip()
    if not cleaned:
        return False
    lowered = cleaned.lower()
    if lowered in _PLACEHOLDER_VALUES or lowered.startswith("your_"):
        return False
    if cleaned.startswith("<") and cleaned.endswith(">"):
        return False
    return True


def _resolve_r2_endpoint() -> str:
    endpoint_url = settings.r2_endpoint_url.strip()
    if _is_configured_value(endpoint_url):
        return endpoint_url
    account_id = settings.r2_account_id.strip()
    if _is_configured_value(account_id):
        return f"https://{account_id}.r2.cloudflarestorage.com"
    return ""


def is_r2_configured() -> bool:
    return (
        settings.storage_backend.strip().lower() == "r2"
        and bool(_resolve_r2_endpoint())
        and _is_configured_value(settings.r2_access_key_id.get_secret_value())
        and _is_configured_value(settings.r2_secret_access_key.get_secret_value())
        and _is_configured_value(settings.r2_bucket_name)
    )


def validate_r2_production_config() -> None:
    """Verify R2 configuration in production and log or raise when unconfigured."""
    if (
        settings.environment.strip().lower() == "production"
        and settings.storage_backend.strip().lower() == "r2"
        and not is_r2_configured()
    ):
        if not settings.r2_fallback_enabled:
            logger.error(
                "Cloudflare R2 is required in production when R2_FALLBACK_ENABLED=false, "
                "but R2 credentials or endpoint are missing or set to placeholder values."
            )
            raise StorageError("Cloudflare R2 is not configured for production and fallback is disabled")
        logger.warning(
            "Production environment has STORAGE_BACKEND=r2 without valid R2 configuration; "
            "falling back to local storage."
        )


def get_r2_client():
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=_resolve_r2_endpoint(),
        aws_access_key_id=settings.r2_access_key_id.get_secret_value(),
        aws_secret_access_key=settings.r2_secret_access_key.get_secret_value(),
        region_name="auto",
        config=Config(
            signature_version="s3v4",
            connect_timeout=5,
            read_timeout=15,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    )


def _is_not_found_client_error(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    code = str(response.get("Error", {}).get("Code", ""))
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code in {"404", "NoSuchKey", "NotFound"} or status == 404


def check_r2_health() -> bool:
    if not is_r2_configured():
        return False
    try:
        def _head() -> bool:
            client = get_r2_client()
            client.head_bucket(Bucket=settings.r2_bucket_name)
            return True

        return get_circuit_breaker("storage").call(_head)
    except CircuitOpenError:
        return False
    except Exception as exc:
        if is_rate_limit_exceeded_error(exc):
            raise
        logger.warning("Cloudflare R2 health check failed: %s", exc)
        return False


def store_contract_file(
    contract_id: str,
    ext: str,
    temp_file_path: str,
    content_type: Optional[str] = None,
) -> StorageResult:
    """Upload contract to Cloudflare R2, falling back to data/contracts/ on failure."""
    object_key = f"contracts/{contract_id}{ext}"
    resolved_content_type = content_type or content_type_for_extension(ext)
    r2_wanted = settings.storage_backend.strip().lower() == "r2"
    fallback_used = False

    if is_r2_configured():
        try:
            def _upload() -> None:
                client = get_r2_client()
                client.upload_file(
                    temp_file_path,
                    settings.r2_bucket_name,
                    object_key,
                    ExtraArgs={"ContentType": resolved_content_type},
                )

            get_circuit_breaker("storage").call(_upload)
            return StorageResult(
                file_path=f"{R2_SCHEME}{object_key}",
                backend="r2",
                fallback_used=False,
            )
        except CircuitOpenError:
            raise
        except Exception as exc:
            if is_rate_limit_exceeded_error(exc):
                raise
            logger.warning("R2 upload failed for %s (%s): %s", contract_id, object_key, exc)
            if not settings.r2_fallback_enabled:
                raise StorageError(f"R2 upload failed and fallback is disabled: {exc}") from exc
            fallback_used = True
    elif r2_wanted:
        validate_r2_production_config()
        if not settings.r2_fallback_enabled:
            raise StorageError("Cloudflare R2 is not configured and fallback is disabled")
        logger.warning("R2 not configured; falling back to local storage for %s", contract_id)
        fallback_used = True

    try:
        os.makedirs(LOCAL_CONTRACTS_DIR, exist_ok=True)
        local_rel_path = f"{LOCAL_CONTRACTS_DIR}/{contract_id}{ext}"
        with open(temp_file_path, "rb") as src_f:
            plaintext = src_f.read()
        encrypted = encrypt_bytes(plaintext)
        with open(local_rel_path, "wb") as dst_f:
            dst_f.write(encrypted)
    except OSError as exc:
        logger.error("Local contract storage failed for %s: %s", contract_id, exc)
        raise StorageError(f"Failed to store contract locally: {exc}") from exc
    return StorageResult(
        file_path=local_rel_path,
        backend="local",
        fallback_used=fallback_used,
    )


@contextmanager
def materialize_contract_for_reading(file_path: str) -> Iterator[str]:
    """Yield a readable local file path for ingestion, downloading from R2 if needed."""
    if is_r2_uri(file_path):
        key = r2_key_from_uri(file_path)
        ext = os.path.splitext(key)[1] or ".bin"
        tmp = tempfile.NamedTemporaryFile(suffix=ext, delete=False)
        tmp_path = tmp.name
        tmp.close()
        try:
            def _download() -> None:
                client = get_r2_client()
                client.download_file(settings.r2_bucket_name, key, tmp_path)

            get_circuit_breaker("storage").call(_download)
        except CircuitOpenError:
            Path(tmp_path).unlink(missing_ok=True)
            raise
        except Exception as exc:
            Path(tmp_path).unlink(missing_ok=True)
            if is_rate_limit_exceeded_error(exc):
                raise
            if _is_not_found_client_error(exc):
                raise StorageNotFoundError(f"Contract object not found in R2: {file_path}") from exc
            raise StorageTransientError(f"Failed to download contract from R2: {exc}") from exc

        try:
            yield tmp_path
        finally:
            Path(tmp_path).unlink(missing_ok=True)
        return

    target = resolve_local_contract_path(file_path)
    if target.is_file():
        raw = target.read_bytes()
        if is_encrypted_bytes(raw):
            try:
                plaintext = decrypt_bytes(raw)
            except CredentialDecryptionError as exc:
                raise StorageError(f"Failed to decrypt local contract {file_path}: {exc}") from exc
            ext = target.suffix or ".bin"
            tmp = tempfile.NamedTemporaryFile(suffix=ext, delete=False)
            tmp_path = tmp.name
            try:
                tmp.write(plaintext)
            finally:
                tmp.close()
            try:
                yield tmp_path
            finally:
                Path(tmp_path).unlink(missing_ok=True)
            return
    yield str(target)


def open_contract_stream(file_path: str) -> tuple[Iterator[bytes], Optional[int]]:
    """Return a byte-chunk iterator and optional content length for downloading a contract."""
    if is_r2_uri(file_path):
        key = r2_key_from_uri(file_path)
        try:
            def _get_obj() -> Any:
                client = get_r2_client()
                return client.get_object(Bucket=settings.r2_bucket_name, Key=key)

            response = get_circuit_breaker("storage").call(_get_obj)
        except CircuitOpenError:
            raise
        except Exception as exc:
            if is_rate_limit_exceeded_error(exc):
                raise
            if _is_not_found_client_error(exc):
                raise StorageNotFoundError(f"Contract object not found in R2: {file_path}") from exc
            raise StorageTransientError(f"Failed to stream contract from R2: {exc}") from exc

        body = response["Body"]
        content_length = response.get("ContentLength")

        def _r2_chunks() -> Iterator[bytes]:
            try:
                for chunk in body.iter_chunks(chunk_size=STREAM_CHUNK_SIZE):
                    if chunk:
                        yield chunk
            finally:
                close_fn = getattr(body, "close", None)
                if callable(close_fn):
                    close_fn()

        return _r2_chunks(), content_length

    target = resolve_local_contract_path(file_path)
    if not target.is_file():
        raise StorageNotFoundError(f"Local contract file not found: {file_path}")

    raw = target.read_bytes()
    try:
        plaintext = decrypt_bytes(raw)
    except CredentialDecryptionError as exc:
        raise StorageError(f"Failed to decrypt local contract {file_path}: {exc}") from exc

    size = len(plaintext)

    def _local_chunks() -> Iterator[bytes]:
        for offset in range(0, size, STREAM_CHUNK_SIZE):
            yield plaintext[offset : offset + STREAM_CHUNK_SIZE]

    return _local_chunks(), size


def delete_stored_contract(file_path: Optional[str]) -> None:
    """Remove stored contract from R2 or local data/contracts/ directory."""
    if not file_path:
        return
    if is_r2_uri(file_path):
        try:
            key = r2_key_from_uri(file_path)

            def _delete() -> None:
                client = get_r2_client()
                client.delete_object(Bucket=settings.r2_bucket_name, Key=key)

            get_circuit_breaker("storage").call(_delete)
        except CircuitOpenError:
            raise
        except Exception as exc:
            if is_rate_limit_exceeded_error(exc):
                raise
            logger.warning("Failed to delete R2 object %s: %s", file_path, exc)
        return

    try:
        target = resolve_local_contract_path(file_path)
        if target.is_file():
            target.unlink(missing_ok=True)
    except (PermissionError, OSError) as exc:
        logger.warning("Skipping local contract file deletion for %s: %s", file_path, exc)


def _parse_metadata(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {}


def migrate_local_contracts_to_r2(dry_run: bool = False, limit: int = 100) -> MigrationSummary:
    """Migrate locally stored contracts (data/contracts/...) to Cloudflare R2."""
    summary = MigrationSummary()
    if not check_r2_health():
        summary.r2_healthy = False
        return summary
    summary.r2_healthy = True

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, file_path, metadata
            FROM contracts
            WHERE file_path LIKE %s
            ORDER BY created_at ASC
            LIMIT %s
            """,
            (f"{LOCAL_CONTRACTS_DIR}/%", limit),
        )
        rows = cursor.fetchall()
        summary.scanned = len(rows)

        client = None if dry_run else get_r2_client()

        for contract_id, local_path, raw_meta in rows:
            cid = str(contract_id)
            try:
                target = resolve_local_contract_path(local_path)
            except PermissionError:
                summary.skipped += 1
                summary.details.append({"id": cid, "status": "skipped", "reason": "invalid_path"})
                continue

            if not target.is_file():
                summary.skipped += 1
                summary.details.append({"id": cid, "status": "skipped", "reason": "file_missing"})
                continue

            ext = target.suffix.lower()
            object_key = f"contracts/{cid}{ext}"
            r2_uri = f"{R2_SCHEME}{object_key}"

            if dry_run:
                summary.migrated += 1
                summary.details.append({"id": cid, "status": "dry_run", "from": local_path, "to": r2_uri})
                continue

            tmp_upload_path: Optional[str] = None
            try:
                assert client is not None
                upload_source = str(target)
                raw = target.read_bytes()
                if is_encrypted_bytes(raw):
                    plaintext = decrypt_bytes(raw)
                    tmp = tempfile.NamedTemporaryFile(suffix=ext or ".bin", delete=False)
                    tmp_upload_path = tmp.name
                    try:
                        tmp.write(plaintext)
                    finally:
                        tmp.close()
                    upload_source = tmp_upload_path
                client.upload_file(
                    upload_source,
                    settings.r2_bucket_name,
                    object_key,
                    ExtraArgs={"ContentType": content_type_for_extension(ext)},
                )
                updated_meta = _parse_metadata(raw_meta)
                updated_meta.update(
                    {
                        "storage_backend": "r2",
                        "fallback_used": False,
                        "migrated_from_local": True,
                        "migrated_at": datetime.now(timezone.utc).isoformat(),
                    }
                )
                cursor.execute(
                    "UPDATE contracts SET file_path = %s, metadata = %s::jsonb WHERE id = %s AND file_path = %s",
                    (r2_uri, json.dumps(updated_meta), cid, local_path),
                )
                conn.commit()
            except Exception as exc:
                conn.rollback()
                logger.error("Failed to migrate contract %s to R2: %s", cid, exc)
                summary.failed += 1
                summary.details.append({"id": cid, "status": "failed", "error": str(exc)})
                continue
            finally:
                if tmp_upload_path:
                    Path(tmp_upload_path).unlink(missing_ok=True)

            target.unlink(missing_ok=True)
            summary.migrated += 1
            summary.details.append({"id": cid, "status": "migrated", "to": r2_uri})

        cursor.close()
        return summary
    finally:
        release_db_connection(conn)
