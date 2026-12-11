"""공통 유틸: 시간대 변환, 안전한 파일명, 시간 표기.

Shared helpers: time zone conversion, safe file names, time formatting.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Windows/드라이브에서 문제가 되는 문자 + 경로 구분자 + 제어문자
_FORBIDDEN = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
_UID_SAFE = re.compile(r'[^0-9A-Za-z_-]')

WEEKDAYS_KO = ('월', '화', '수', '목', '금', '토', '일')


def tzinfo(tz_name: str) -> ZoneInfo:
    """ZoneInfo 를 얻는다. tzdata 가 없으면 UTC 로 대체한다."""
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):  # pragma: no cover - 환경 의존
        return ZoneInfo('UTC')


def local_dt(ts: float, tz_name: str) -> datetime:
    """epoch 초를 지정 시간대의 aware datetime 으로 바꾼다."""
    return datetime.fromtimestamp(float(ts), tzinfo(tz_name))


def parse_dt(value: Any, tz_name: str = 'UTC') -> Optional[datetime]:
    """Omi 페이로드의 ISO 8601 문자열을 aware datetime 으로 파싱한다.

    - 'Z' 접미사와 소수점 이하 6자리까지 허용
    - 시간대가 없는 값은 UTC 로 본다 (Omi 백엔드는 UTC 로 내려준다)
    """
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith(('Z', 'z')):
        text = text[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def parse_dt_local(value: Any, tz_name: str) -> Optional[datetime]:
    dt = parse_dt(value, tz_name)
    if dt is None:
        return None
    return dt.astimezone(tzinfo(tz_name))


def safe_filename(name: Optional[str], maxlen: int = 60, fallback: str = 'omi') -> str:
    """드라이브 파일명으로 쓸 수 있게 다듬는다. 경로 구분자는 제거한다."""
    if not name:
        return fallback
    text = _FORBIDDEN.sub(' ', str(name))
    text = re.sub(r'\s+', ' ', text).strip(' .')
    if not text:
        return fallback
    if len(text) > maxlen:
        text = text[:maxlen].rstrip(' .')
    return text or fallback


def safe_uid(uid: Optional[str], keep: int = 8) -> str:
    """uid 를 파일명에 쓸 수 있는 짧은 조각으로 만든다."""
    if not uid:
        return 'unknown'
    cleaned = _UID_SAFE.sub('', str(uid))
    if not cleaned:
        return 'unknown'
    return cleaned[:keep]


def human_duration(seconds: Optional[float]) -> str:
    """초를 '1시간 2분 3초' 형태로 바꾼다."""
    if seconds is None:
        return '-'
    total = int(round(float(seconds)))
    if total < 0:
        total = 0
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    parts = []
    if hours:
        parts.append(f'{hours}시간')
    if minutes:
        parts.append(f'{minutes}분')
    if secs or not parts:
        parts.append(f'{secs}초')
    return ' '.join(parts)


def fmt_offset(seconds: Optional[float]) -> str:
    """전사본 타임스탬프: 1시간 미만은 MM:SS, 이상은 H:MM:SS."""
    if seconds is None:
        return '--:--'
    total = max(0, int(round(float(seconds))))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f'{hours}:{minutes:02d}:{secs:02d}'
    return f'{minutes:02d}:{secs:02d}'


def fmt_kst(dt: Optional[datetime]) -> str:
    """'2026-07-22 (수) 07:34' 형태의 사람이 읽는 표기."""
    if dt is None:
        return '-'
    return f'{dt:%Y-%m-%d} ({WEEKDAYS_KO[dt.weekday()]}) {dt:%H:%M}'
