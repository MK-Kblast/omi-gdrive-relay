"""pytest 공통 픽스처."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from relay.config import Config  # noqa: E402
from relay.drive import MockDriveClient  # noqa: E402


def make_config(tmp_path: Path, **overrides) -> Config:
    base = dict(
        webhook_token='',
        drive_root='Omi',
        audio_dir='Audio',
        transcript_dir='Transcripts',
        spool_dir=str(tmp_path / 'spool'),
        audio_flush_idle_sec=60.0,
        audio_max_sec=1800.0,
        audio_format='wav',
        max_pending_mb=128.0,
        upload_attempts=1,
        pending_retry_sec=300.0,
        sweep_interval_sec=5.0,
        mock_gdrive=True,
        mock_dir=str(tmp_path / 'drive'),
        dedupe_transcripts=True,
        skip_discarded=True,
        tz='Asia/Seoul',
        log_level='WARNING',
    )
    base.update(overrides)
    return Config(**base)


@pytest.fixture
def cfg(tmp_path):
    return make_config(tmp_path)


@pytest.fixture
def relay_app(cfg):
    drive = MockDriveClient(cfg.mock_dir)
    app = create_app(cfg, drive=drive, start_sweeper=False)
    app.config['TEST_DRIVE'] = drive
    yield app


@pytest.fixture
def client(relay_app):
    return relay_app.test_client()


@pytest.fixture
def relay(relay_app):
    return relay_app.config['RELAY']


@pytest.fixture
def drive(relay_app):
    return relay_app.config['TEST_DRIVE']


@pytest.fixture
def sample_memory() -> dict:
    with open(Path(__file__).parent / 'sample_memory.json', encoding='utf-8') as fh:
        return json.load(fh)


def pcm_bytes(seconds: float = 1.0, rate: int = 16000) -> bytes:
    """16kHz 모노 PCM16 샘플 데이터(값은 단조 증가하는 16비트)."""
    count = int(rate * seconds)
    out = bytearray()
    for i in range(count):
        value = (i % 30000) - 15000
        out += int(value).to_bytes(2, 'little', signed=True)
    return bytes(out)


def uploads(mock_root: Path, pattern: str = '*') -> list:
    return sorted(str(p) for p in Path(mock_root).rglob(pattern))


def spool_files(spool_dir: Path) -> list:
    return sorted(str(p) for p in Path(spool_dir).rglob('*') if p.is_file())
