from celery import Celery
from celery.signals import setup_logging

from app.core.config import get_settings
from app.core.logging import configure_logging


def make_celery() -> Celery:
    settings = get_settings()
    app = Celery(
        "datacore",
        broker=settings.redis_dsn(),
        include=[
            "app.workers.tasks",
            "app.workers.sql_tasks",
            "app.workers.transfer_tasks",
            "app.workers.migration_tasks",
            "app.workers.retention_tasks",
            "app.workers.monitoring_tasks",
            "app.workers.settings_tasks",
        ],
    )
    app.conf.update(
        task_serializer="json",
        accept_content=["json"],  # never pickle
        result_backend=None,  # job state lives in the metadata DB, not the broker
        task_ignore_result=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        worker_concurrency=2,  # bounded (SPEC §10); tune per queue later
        task_time_limit=3600,
        task_soft_time_limit=3300,
        broker_connection_retry_on_startup=True,
        worker_hijack_root_logger=False,
        # Run by the `scheduler` container (celery beat). Payload: system actor (D-043).
        # Interactive page reads get their own queue so long jobs can't hold them up (D-052).
        task_routes={
            "datacore.postgres.read": {"queue": "interactive"},
            "datacore.postgres.change": {"queue": "interactive"},
            "datacore.clickhouse.read": {"queue": "interactive"},
            "datacore.redis.read": {"queue": "interactive"},
            "datacore.kafka.read": {"queue": "interactive"},
            "datacore.clickhouse.change": {"queue": "interactive"},
            "datacore.redis.change": {"queue": "interactive"},
            "datacore.kafka.change": {"queue": "interactive"},
            # SQL workspace queries may run for minutes: their own queue and worker (D-071).
            "datacore.sql.query": {"queue": "sql"},
            "datacore.sql.cancel": {"queue": "interactive"},
            "datacore.sql.reap": {"queue": "interactive"},
            "datacore.transfer.run": {"queue": "transfer"},
            "datacore.transfer.preview": {"queue": "interactive"},
            "datacore.transfer.tables": {"queue": "interactive"},
            "datacore.migration.dry_run": {"queue": "interactive"},
            "datacore.migration.schema": {"queue": "interactive"},
            "datacore.migration.run": {"queue": "migration"},
            "datacore.retention.read": {"queue": "interactive"},
            "datacore.retention.change": {"queue": "interactive"},
            "datacore.retention.policy_run": {"queue": "interactive"},
            "datacore.monitoring.prometheus": {"queue": "interactive"},
            "datacore.monitoring.labels": {"queue": "interactive"},
            "datacore.settings.describe": {"queue": "interactive"},
            "datacore.settings.test": {"queue": "interactive"},
            # Scheduled policy runs may take a while: the long-job worker (D-088).
            "datacore.retention.policies": {"queue": "transfer"},
        },
        beat_schedule={
            "endpoint-health-sweep": {
                "task": "datacore.endpoint.health_sweep",
                "schedule": float(settings.health_interval_seconds),
                "args": [{"actor_kind": "system"}],
                "options": {"expires": float(settings.health_interval_seconds)},
            },
            "retention-policies": {
                "task": "datacore.retention.policies",
                "schedule": 3600.0,
                "args": [{"actor_kind": "system"}],
                "options": {"expires": 3000.0},
            },
            "sql-stuck-queries": {
                "task": "datacore.sql.reap",
                "schedule": 600.0,
                "args": [{"actor_kind": "system"}],
                "options": {"expires": 540.0},
            },
            "sql-history-purge": {
                "task": "datacore.sql.purge",
                "schedule": 86400.0,
                "args": [{"actor_kind": "system"}],
                "options": {"expires": 3600.0},
            },
        },
    )
    return app


@setup_logging.connect
def _configure_logging(**_: object) -> None:
    configure_logging(get_settings().log_level)


celery_app = make_celery()
