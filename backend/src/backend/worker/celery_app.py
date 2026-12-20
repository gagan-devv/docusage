from celery import Celery
from src.backend.app.config import settings

celery_app = Celery(
    "docusage",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["src.backend.worker.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_soft_time_limit=300,
    task_time_limit=600,
    worker_enable_remote_control=False,
    worker_send_task_events=False,
    result_expires=3600,
    broker_transport_options={
        "visibility_timeout": 3600,
        "polling_interval": 30,
    },
)

if settings.r2_auto_migrate_enabled:
    celery_app.conf.beat_schedule = {
        "migrate-local-contracts-to-r2": {
            "task": "src.backend.worker.tasks.migrate_local_contracts_task",
            "schedule": max(30, settings.r2_migration_interval_seconds),
        }
    }