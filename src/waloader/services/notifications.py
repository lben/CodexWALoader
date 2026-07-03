"""Crash-only, deduplicated owner notification delivery."""

from __future__ import annotations

import html
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from waloader.config import AppConfig
from waloader.db import Database
from waloader.domain import RuntimeState
from waloader.services.uv import redact_text


class MailAdapter(Protocol):
    def send_mail(
        self,
        subject: str,
        sender: str,
        recipients: Sequence[str],
        html_body: str,
    ) -> None: ...


class NullMailAdapter:
    """Default adapter that intentionally performs no external action."""

    def send_mail(
        self,
        subject: str,
        sender: str,
        recipients: Sequence[str],
        html_body: str,
    ) -> None:
        del subject, sender, recipients, html_body


class UnavailableMailAdapter:
    """Fails clearly when corporate delivery was enabled but not wired."""

    def send_mail(
        self,
        subject: str,
        sender: str,
        recipients: Sequence[str],
        html_body: str,
    ) -> None:
        del subject, sender, recipients, html_body
        raise RuntimeError("corporate mail adapter is not configured")


class CorporateMailAdapter:
    """Adapter for the documented corporate send_mail function shape."""

    def __init__(
        self,
        function: Callable[[str, str, Sequence[str], str], None],
    ) -> None:
        self.function = function

    def send_mail(
        self,
        subject: str,
        sender: str,
        recipients: Sequence[str],
        html_body: str,
    ) -> None:
        self.function(subject, sender, recipients, html_body)


@dataclass(frozen=True, slots=True)
class NotificationResult:
    status: str
    event_key: str | None = None
    error: str = ""


class CrashNotificationService:
    def __init__(
        self,
        database: Database,
        config: AppConfig,
        *,
        adapter: MailAdapter | None = None,
    ) -> None:
        self.database = database
        self.config = config
        if adapter is not None:
            self.adapter = adapter
        elif config.notifications.adapter == "corporate":
            self.adapter = UnavailableMailAdapter()
        else:
            self.adapter = NullMailAdapter()

    def observe_transition(
        self,
        app_id: int,
        previous: RuntimeState,
        current: RuntimeState,
        *,
        now: datetime | None = None,
    ) -> NotificationResult:
        """Send only for a healthy-running app's later genuine failure."""
        if previous is not RuntimeState.RUNNING or current is not RuntimeState.FAILED:
            return NotificationResult("not_crash")
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT a.name, a.slug, u.email, rp.last_healthy_at,
                       rp.last_failed_at, rp.failure_reason
                FROM apps AS a
                JOIN users AS u ON u.id = a.owner_id
                LEFT JOIN runtime_processes AS rp ON rp.app_id = a.id
                WHERE a.id = ? AND a.deleted_at IS NULL
                """,
                (app_id,),
            ).fetchone()
        if row is None:
            return NotificationResult("missing_app")
        last_healthy = _parse_time(row["last_healthy_at"])
        if last_healthy is not None and current_time - last_healthy < timedelta(
            seconds=self.config.health.production_grace_seconds
        ):
            return NotificationResult("grace_period")
        failed_at = _parse_time(row["last_failed_at"]) or current_time
        event_key = f"app:{app_id}:crash:{_time(failed_at)}"
        if not self.config.notifications.enabled:
            return NotificationResult("disabled", event_key)
        if self.config.notifications.adapter == "null":
            return NotificationResult("disabled", event_key)

        recipient = str(row["email"])
        cooldown_start = current_time - timedelta(
            minutes=self.config.notifications.cooldown_minutes
        )
        with self.database.transaction(immediate=True) as connection:
            existing = connection.execute(
                "SELECT status FROM notifications WHERE failure_event_key = ?",
                (event_key,),
            ).fetchone()
            if existing is not None:
                return NotificationResult("duplicate", event_key)
            recent = connection.execute(
                """
                SELECT 1 FROM notifications
                WHERE app_id = ? AND kind = 'crash' AND status = 'sent'
                  AND sent_at >= ?
                LIMIT 1
                """,
                (app_id, _time(cooldown_start)),
            ).fetchone()
            status = "suppressed" if recent is not None else "pending"
            connection.execute(
                """
                INSERT INTO notifications(
                    app_id, failure_event_key, kind, status, recipient
                ) VALUES (?, ?, 'crash', ?, ?)
                """,
                (app_id, event_key, status, recipient),
            )
            Database.touch_state(connection)
        if status == "suppressed":
            return NotificationResult(status, event_key)

        subject = _safe_subject(f"WALoader app crashed: {row['name']}")
        reason = html.escape(str(row["failure_reason"] or "process exited"))
        body = (
            "<p>A WALoader application that was previously healthy has failed.</p>"
            f"<dl><dt>Application</dt><dd>{html.escape(str(row['name']))}</dd>"
            f"<dt>Slug</dt><dd>{html.escape(str(row['slug']))}</dd>"
            f"<dt>Detected</dt><dd>{html.escape(_time(current_time))}</dd>"
            f"<dt>Reason</dt><dd>{reason}</dd></dl>"
            "<p>Open WALoader to inspect redacted diagnostics and recovery actions.</p>"
        )
        try:
            self.adapter.send_mail(
                subject,
                self.config.notifications.sender_email,
                [recipient],
                body,
            )
        except Exception as exc:
            error = _safe_error(exc)
            self._finish(event_key, status="failed", error=error, sent_at=None)
            return NotificationResult("failed", event_key, error)
        self._finish(
            event_key,
            status="sent",
            error="",
            sent_at=current_time,
        )
        return NotificationResult("sent", event_key)

    def _finish(
        self,
        event_key: str,
        *,
        status: str,
        error: str,
        sent_at: datetime | None,
    ) -> None:
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE notifications
                SET status = ?, error = ?, sent_at = ?
                WHERE failure_event_key = ?
                """,
                (
                    status,
                    error or None,
                    _time(sent_at) if sent_at is not None else None,
                    event_key,
                ),
            )
            Database.touch_state(connection)


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _safe_subject(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ")[:200]


def _safe_error(error: Exception) -> str:
    return redact_text(str(error)).replace("\r", " ").replace("\n", " ")[:1000]
