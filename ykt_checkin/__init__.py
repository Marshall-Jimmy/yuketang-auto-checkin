"""yuketang-auto-checkin — 雨课堂自动签到（免扫码 source=91）."""

from .client import (
    NO_SCAN_SOURCE,
    QR_SOURCE,
    RainClassroomClient,
    CheckinResult,
    OnLesson,
    SessionExpiredError,
    YktError,
    build_checkin_payload,
    validate_source,
)

__version__ = "0.1.0"
__all__ = [
    "NO_SCAN_SOURCE",
    "QR_SOURCE",
    "RainClassroomClient",
    "CheckinResult",
    "OnLesson",
    "SessionExpiredError",
    "YktError",
    "build_checkin_payload",
    "validate_source",
    "__version__",
]
