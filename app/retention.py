"""Scheduled clean-up. Run daily (cron / scheduler) with the owner role:

    python -m app.retention

Conversations are deleted after CONVERSATION_RETENTION_DAYS (default 90).
The audit log is kept; its retention period is pending legal confirmation."""
from __future__ import annotations

from sqlalchemy import Engine, create_engine, text

from app.settings import get_settings


def purge_old_conversations(engine: Engine, days: int | None = None) -> int:
    days = get_settings().conversation_retention_days if days is None else days
    with engine.begin() as conn:
        return conn.execute(
            text(
                "DELETE FROM analytics.conversations"
                " WHERE created_at < now() - make_interval(days => :d)"
                " AND NOT EXISTS (SELECT 1 FROM analytics.messages m"
                "   WHERE m.conversation_id = conversations.id"
                "   AND m.created_at >= now() - make_interval(days => :d))"
            ),
            {"d": days},
        ).rowcount  # messages go with them (ON DELETE CASCADE)


if __name__ == "__main__":
    deleted = purge_old_conversations(create_engine(get_settings().db_url_migrate))
    print(f"deleted {deleted} conversations")
