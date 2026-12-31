from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class WowiportPause:
    start: time
    end: time
    zone: ZoneInfo

    @classmethod
    def configured(cls) -> WowiportPause:
        from .extensions import db
        from .models import AppSetting
        from .settings import SettingKeys

        start = SettingKeys.WOWI_WORKER_PAUSE_START
        end = SettingKeys.WOWI_WORKER_PAUSE_END
        zone = SettingKeys.WOWI_WORKER_PAUSE_ZONE
        values = dict(db.session.execute(
            db.select(AppSetting.key, AppSetting.value_text).where(
                AppSetting.key.in_((start.key, end.key, zone.key))
            )
        ).all())
        return cls(
            time.fromisoformat(values.get(start.key) or start.default),
            time.fromisoformat(values.get(end.key) or end.default),
            ZoneInfo(values.get(zone.key) or zone.default),
        )

    def active(self, now: datetime | None = None) -> bool:
        instant = now if now is not None else datetime.now(timezone.utc)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        local_time = instant.astimezone(self.zone).time()
        if self.start > self.end:
            return local_time >= self.start or local_time < self.end
        return self.start <= local_time < self.end
