from datetime import datetime, timedelta

from sqlalchemy import case, func, select

from .models import (
    Commission, CommissionSyncState, CommissionTenantNotification,
    ErpOutboxOperation, ErpOutboxState, TicketAiJob, TicketMirror,
)
from .utils import ensure_utc, parse_datetime


class SyncWindow:
    days = 20

    def __init__(self, now: datetime):
        self.now = ensure_utc(now)
        self.start = self.now - timedelta(days=self.days)

    def includes(self, column):
        return column.between(self.start, self.now)

    def mobile_entries(self, entries):
        for entry in entries:
            timestamp = parse_datetime(entry.get("created_at"))
            if timestamp is not None and self.start <= timestamp <= self.now:
                yield entry

    def commission_errors(self):
        failed_operation = (
            select(func.max(ErpOutboxOperation.created_at))
            .where(
                ErpOutboxOperation.commission_id == Commission.id,
                ErpOutboxOperation.state == ErpOutboxState.FAILED.value,
            )
            .correlate(Commission)
            .scalar_subquery()
        )
        return (
            (Commission.erp_sync_state == CommissionSyncState.FAILED.value)
            & self.includes(func.coalesce(failed_operation, Commission.synced_at)),
            Commission.document_sync_error.is_not(None)
            & self.includes(func.coalesce(
                Commission.document_sync_failed_at, Commission.document_synced_at, Commission.synced_at,
            )),
            Commission.media_sync_error.is_not(None)
            & self.includes(func.coalesce(Commission.media_synced_at, Commission.synced_at)),
        )

    def tenant_notifications(self):
        notification = CommissionTenantNotification
        return case(
            (notification.state == "sent", notification.sent_at),
            else_=func.coalesce(notification.locked_at, notification.available_at),
        ) >= self.start

    def ticket_analysis(self):
        return func.coalesce(
            TicketAiJob.locked_at, TicketAiJob.available_at, TicketMirror.updated_at,
        ) >= self.start
