"""설정 로딩과 자격 증명 검사."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from relay.config import Config, ConfigError
from relay.drive import build_drive_client


def test_config_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv('WEBHOOK_TOKEN', '  tok  ')
    monkeypatch.setenv('AUDIO_FLUSH_IDLE_SEC', '90')
    monkeypatch.setenv('AUDIO_MAX_SEC', '600')
    monkeypatch.setenv('AUDIO_FORMAT', 'MP3')
    monkeypatch.setenv('MOCK_GDRIVE', 'true')
    monkeypatch.setenv('MAX_PENDING_MB', '64')
    monkeypatch.setenv('TZ_NAME', 'Asia/Seoul')
    cfg = Config.from_env()
    assert cfg.webhook_token == 'tok'
    assert cfg.audio_flush_idle_sec == 90
    assert cfg.audio_max_sec == 600
    assert cfg.audio_format == 'mp3'
    assert cfg.mock_gdrive is True
    assert cfg.max_pending_mb == 64


def test_config_rejects_bad_values():
    with pytest.raises(ConfigError):
        Config(audio_format='ogg').validate()
    with pytest.raises(ConfigError):
        Config(audio_flush_idle_sec=0).validate()
    with pytest.raises(ConfigError):
        Config(upload_attempts=0).validate()
    Config().validate()  # 기본값은 통과


def test_token_is_masked_in_dump():
    cfg = Config(webhook_token='secret-value')
    assert cfg.as_dict()['webhook_token'] == '***'


def test_mock_drive_writes_to_disk(tmp_path):
    cfg = Config(mock_gdrive=True, mock_dir=str(tmp_path / 'drive'))
    client = build_drive_client(cfg)
    result = client.upload_bytes(b'hello', folder_parts=['Omi', 'Transcripts', '2026-01-01'],
                                 name='a.md', mime_type='text/markdown')
    assert (tmp_path / 'drive' / 'Omi' / 'Transcripts' / '2026-01-01' / 'a.md').exists()
    assert result.size == 5


def test_real_client_requires_credentials(tmp_path):
    cfg = Config(mock_gdrive=False, credentials_file=str(tmp_path / 'nope.json'),
                 token_file=str(tmp_path / 'token.json'))
    with pytest.raises(ConfigError) as exc:
        build_drive_client(cfg)
    assert 'OAuth' in str(exc.value)


def test_real_client_requires_token(tmp_path):
    creds = tmp_path / 'credentials.json'
    creds.write_text(json.dumps({'installed': {'client_id': 'x', 'client_secret': 'y',
                                               'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
                                               'token_uri': 'https://oauth2.googleapis.com/token',
                                               'redirect_uris': ['http://localhost']}}))
    cfg = Config(mock_gdrive=False, credentials_file=str(creds),
                 token_file=str(tmp_path / 'missing-token.json'))
    with pytest.raises(ConfigError) as exc:
        build_drive_client(cfg)
    assert 'auth.py' in str(exc.value)
