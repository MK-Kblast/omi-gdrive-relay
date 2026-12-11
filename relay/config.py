"""환경변수(.env) → Config 변환과 검증.

Environment variables (.env) → Config, with validation.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from typing import Any, Dict

VERSION = '1.0.0'

_TRUTHY = {'1', 'true', 't', 'yes', 'y', 'on'}


class ConfigError(RuntimeError):
    """설정이 잘못되어 기동할 수 없을 때."""


def _env_str(name: str, default: str = '') -> str:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in _TRUTHY


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(float(raw.strip()))
    except ValueError as exc:
        raise ConfigError(f'{name} 값이 숫자가 아닙니다: {raw!r}') from exc


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError as exc:
        raise ConfigError(f'{name} 값이 숫자가 아닙니다: {raw!r}') from exc


@dataclass
class Config:
    """중계기 전체 설정. 테스트에서는 직접 생성해 넘긴다."""

    # --- 보안 ---
    webhook_token: str = ''            # WEBHOOK_TOKEN: 비어 있으면 검증 없음
    # --- 저장 위치 ---
    drive_root: str = 'Omi'            # DRIVE_ROOT: 드라이브 최상위 폴더
    audio_dir: str = 'Audio'           # AUDIO_DIR
    transcript_dir: str = 'Transcripts'  # TRANSCRIPT_DIR
    spool_dir: str = './spool'         # SPOOL_DIR: 임시 스풀(업로드 후 즉시 삭제)
    # --- 오디오 버퍼링 ---
    audio_flush_idle_sec: float = 60.0     # AUDIO_FLUSH_IDLE_SEC: 무음/비활성 타임아웃
    audio_max_sec: float = 1800.0          # AUDIO_MAX_SEC: 한 파일 최대 길이
    audio_format: str = 'wav'              # AUDIO_FORMAT: wav | mp3
    audio_mp3_bitrate: str = '64k'         # AUDIO_MP3_BITRATE
    ffmpeg_bin: str = 'ffmpeg'             # FFMPEG_BIN
    max_chunk_mb: float = 10.0             # MAX_CHUNK_MB: 한 번에 받는 최대 바이트
    max_pending_mb: float = 128.0          # MAX_PENDING_MB: 스풀 전체 상한(디스크 보호)
    upload_attempts: int = 3               # UPLOAD_ATTEMPTS
    pending_retry_sec: float = 300.0       # PENDING_RETRY_SEC: 실패 업로드 재시도 간격
    sweep_interval_sec: float = 5.0        # SWEEP_INTERVAL_SEC: 마감 검사 주기
    # --- Google Drive 인증 ---
    credentials_file: str = './credentials.json'  # CREDENTIALS_FILE
    token_file: str = './token.json'              # TOKEN_FILE
    mock_gdrive: bool = False                     # MOCK_GDRIVE=true → 로컬 폴더에 기록
    mock_dir: str = './mock-drive'                # MOCK_GDRIVE_DIR
    drive_scopes: str = 'https://www.googleapis.com/auth/drive.file'  # DRIVE_SCOPES
    # --- 대화 웹훅 ---
    skip_discarded: bool = True            # SKIP_DISCARDED: 빈 대화(discarded)는 올리지 않음
    dedupe_transcripts: bool = True        # DEDUPE_TRANSCRIPTS: 같은 대화 중복 업로드 방지
    max_transcript_mb: float = 25.0        # MAX_TRANSCRIPT_MB
    # --- 기타 ---
    tz: str = 'Asia/Seoul'                 # TZ_NAME: 폴더 날짜·파일명 기준 시간대
    log_level: str = 'INFO'                # LOG_LEVEL
    host: str = '0.0.0.0'                  # HOST
    port: int = 8080                       # PORT

    @classmethod
    def from_env(cls) -> 'Config':
        return cls(
            webhook_token=_env_str('WEBHOOK_TOKEN'),
            drive_root=_env_str('DRIVE_ROOT', 'Omi'),
            audio_dir=_env_str('AUDIO_DIR', 'Audio'),
            transcript_dir=_env_str('TRANSCRIPT_DIR', 'Transcripts'),
            spool_dir=_env_str('SPOOL_DIR', './spool'),
            audio_flush_idle_sec=_env_float('AUDIO_FLUSH_IDLE_SEC', 60.0),
            audio_max_sec=_env_float('AUDIO_MAX_SEC', 1800.0),
            audio_format=_env_str('AUDIO_FORMAT', 'wav').lower(),
            audio_mp3_bitrate=_env_str('AUDIO_MP3_BITRATE', '64k'),
            ffmpeg_bin=_env_str('FFMPEG_BIN', 'ffmpeg'),
            max_chunk_mb=_env_float('MAX_CHUNK_MB', 10.0),
            max_pending_mb=_env_float('MAX_PENDING_MB', 128.0),
            upload_attempts=_env_int('UPLOAD_ATTEMPTS', 3),
            pending_retry_sec=_env_float('PENDING_RETRY_SEC', 300.0),
            sweep_interval_sec=_env_float('SWEEP_INTERVAL_SEC', 5.0),
            credentials_file=_env_str('CREDENTIALS_FILE', './credentials.json'),
            token_file=_env_str('TOKEN_FILE', './token.json'),
            mock_gdrive=_env_bool('MOCK_GDRIVE', False),
            mock_dir=_env_str('MOCK_GDRIVE_DIR', './mock-drive'),
            drive_scopes=_env_str('DRIVE_SCOPES', 'https://www.googleapis.com/auth/drive.file'),
            skip_discarded=_env_bool('SKIP_DISCARDED', True),
            dedupe_transcripts=_env_bool('DEDUPE_TRANSCRIPTS', True),
            max_transcript_mb=_env_float('MAX_TRANSCRIPT_MB', 25.0),
            tz=_env_str('TZ_NAME', _env_str('TZ', 'Asia/Seoul')),
            log_level=_env_str('LOG_LEVEL', 'INFO').upper(),
            host=_env_str('HOST', '0.0.0.0'),
            port=_env_int('PORT', 8080),
        )

    def validate(self) -> None:
        if self.audio_format not in ('wav', 'mp3'):
            raise ConfigError(f'AUDIO_FORMAT 은 wav 또는 mp3 여야 합니다: {self.audio_format!r}')
        if self.audio_flush_idle_sec <= 0:
            raise ConfigError('AUDIO_FLUSH_IDLE_SEC 는 0보다 커야 합니다.')
        if self.audio_max_sec <= 0:
            raise ConfigError('AUDIO_MAX_SEC 는 0보다 커야 합니다.')
        if self.audio_max_sec < self.audio_flush_idle_sec:
            # 무음 타임아웃보다 최대 길이가 짧으면 항상 최대 길이로 잘린다 — 막지는 않는다.
            pass
        if self.max_pending_mb <= 0:
            raise ConfigError('MAX_PENDING_MB 는 0보다 커야 합니다.')
        if self.sweep_interval_sec <= 0:
            raise ConfigError('SWEEP_INTERVAL_SEC 는 0보다 커야 합니다.')
        if self.max_chunk_mb <= 0:
            raise ConfigError('MAX_CHUNK_MB 는 0보다 커야 합니다.')
        if self.upload_attempts < 1:
            raise ConfigError('UPLOAD_ATTEMPTS 는 1 이상이어야 합니다.')
        if not self.spool_dir:
            raise ConfigError('SPOOL_DIR 가 비어 있습니다.')

    def as_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if f.name == 'webhook_token' and value:
                data[f.name] = '***'
            else:
                data[f.name] = value
        return data
