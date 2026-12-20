from unittest.mock import MagicMock, patch

from src.backend.app import main as main_module
from src.backend.app.config import Settings
from src.backend.worker import tasks as worker_tasks
from src.backend.worker.celery_app import celery_app


def test_settings_builds_authenticated_redis_urls_when_password_set():
    """Settings should derive authenticated Celery URLs from REDIS_HOST/PORT/PASSWORD."""
    cfg = Settings(
        _env_file=None,
        REDIS_HOST="redis",
        REDIS_PORT=6379,
        REDIS_PASSWORD="s3cr3t/pass@word",
        CELERY_BROKER_URL="",
        CELERY_RESULT_BACKEND="",
    )
    expected = "redis://:s3cr3t%2Fpass%40word@redis:6379/0"
    assert cfg.build_redis_url(db=0) == expected
    assert cfg.celery_broker_url == expected
    assert cfg.celery_result_backend == expected


def test_settings_builds_unauthenticated_redis_urls_when_password_empty():
    """Settings should omit credentials when REDIS_PASSWORD is empty."""
    cfg = Settings(
        _env_file=None,
        REDIS_HOST="localhost",
        REDIS_PORT=6379,
        REDIS_PASSWORD="",
        CELERY_BROKER_URL="",
        CELERY_RESULT_BACKEND="",
    )
    assert cfg.build_redis_url(db=0) == "redis://localhost:6379/0"
    assert cfg.celery_broker_url == "redis://localhost:6379/0"
    assert cfg.celery_result_backend == "redis://localhost:6379/0"


def test_settings_preserves_explicit_celery_urls():
    """Explicitly configured CELERY_BROKER_URL and CELERY_RESULT_BACKEND are preserved."""
    cfg = Settings(
        _env_file=None,
        REDIS_HOST="redis",
        REDIS_PORT=6379,
        REDIS_PASSWORD="ignored",
        CELERY_BROKER_URL="redis://:custom@redis-host:6380/1",
        CELERY_RESULT_BACKEND="redis://:custom@redis-host:6380/2",
    )
    assert cfg.celery_broker_url == "redis://:custom@redis-host:6380/1"
    assert cfg.celery_result_backend == "redis://:custom@redis-host:6380/2"


def test_check_redis_passes_configured_password(monkeypatch):
    """_check_redis should authenticate with settings.redis_password when set."""
    monkeypatch.setattr(main_module.settings, "redis_host", "redis")
    monkeypatch.setattr(main_module.settings, "redis_port", 6379)
    monkeypatch.setattr(main_module.settings, "redis_password", "top-secret")

    mock_client = MagicMock()
    mock_client.ping.return_value = True

    with patch("src.backend.app.main.redis.Redis", return_value=mock_client) as mock_redis_cls:
        assert main_module._check_redis() is True

    mock_redis_cls.assert_called_once_with(
        host="redis",
        port=6379,
        password="top-secret",
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    mock_client.ping.assert_called_once()


def test_migrate_local_contracts_lock_uses_redis_password(monkeypatch):
    """migrate_local_contracts_task should pass redis_password when acquiring its lock."""
    monkeypatch.setattr(worker_tasks.settings, "r2_auto_migrate_enabled", True)
    monkeypatch.setattr(worker_tasks.settings, "redis_host", "redis")
    monkeypatch.setattr(worker_tasks.settings, "redis_port", 6379)
    monkeypatch.setattr(worker_tasks.settings, "redis_password", "lock-secret")

    mock_lock = MagicMock()
    mock_lock.acquire.return_value = True
    mock_client = MagicMock()
    mock_client.lock.return_value = mock_lock

    fake_summary = MagicMock(r2_healthy=True, scanned=0, migrated=0, skipped=0, failed=0)

    with patch("redis.Redis", return_value=mock_client) as mock_redis_cls, patch(
        "src.backend.worker.tasks.migrate_local_contracts_to_r2", return_value=fake_summary
    ):
        res = worker_tasks.migrate_local_contracts_task()

    assert res["status"] == "ok"
    mock_redis_cls.assert_called_once_with(
        host="redis",
        port=6379,
        password="lock-secret",
        db=0,
    )
    mock_lock.acquire.assert_called_once_with(blocking=False)
    mock_lock.release.assert_called_once()


def test_celery_app_low_redis_command_configuration():
    """Celery app should disable remote control/events and raise BRPOP polling interval."""
    assert celery_app.conf.worker_enable_remote_control is False
    assert celery_app.conf.worker_send_task_events is False
    assert celery_app.conf.result_expires == 3600
    assert celery_app.conf.broker_transport_options["polling_interval"] >= 30
    assert celery_app.conf.broker_transport_options["visibility_timeout"] == 3600
    assert worker_tasks.migrate_local_contracts_task.ignore_result is True
