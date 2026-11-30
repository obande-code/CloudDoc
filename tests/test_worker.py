from __future__ import annotations


def test_celery_app_is_configured_for_json_tasks():
    from app.worker import celery_app

    assert celery_app.conf.task_serializer == "json"
    assert celery_app.conf.accept_content == ["json"]
    assert celery_app.conf.enable_utc is True
    assert "clouddoc.ping" in celery_app.tasks


def test_ping_task_returns_pong():
    from app.worker import ping

    assert ping.run() == "pong"
