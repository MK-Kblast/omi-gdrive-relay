"""토큰 검증(쿼리/헤더/경로)과 헬스체크."""

from __future__ import annotations

import time

from app import create_app
from relay.drive import MockDriveClient

from conftest import make_config, pcm_bytes, uploads


def build_token_app(tmp_path, token='s3cret-token'):
    cfg = make_config(tmp_path, webhook_token=token)
    return create_app(cfg, drive=MockDriveClient(cfg.mock_dir), start_sweeper=False), cfg


def test_audio_requires_token_when_configured(tmp_path):
    app, _cfg = build_token_app(tmp_path)
    client = app.test_client()
    chunk = pcm_bytes(0.1)

    response = client.post('/webhook/audio-bytes?sample_rate=16000&uid=u',
                           data=chunk, content_type='application/octet-stream')
    assert response.status_code == 401

    response = client.post('/webhook/audio-bytes?sample_rate=16000&uid=u&token=wrong',
                           data=chunk, content_type='application/octet-stream')
    assert response.status_code == 401

    response = client.post('/webhook/audio-bytes?sample_rate=16000&uid=u&token=s3cret-token',
                           data=chunk, content_type='application/octet-stream')
    assert response.status_code == 200

    response = client.post('/webhook/audio-bytes?sample_rate=16000&uid=u',
                           data=chunk, content_type='application/octet-stream',
                           headers={'X-Webhook-Token': 's3cret-token'})
    assert response.status_code == 200


def test_path_token_survives_omi_query_appending(tmp_path, sample_memory):
    """Omi 는 등록한 URL 뒤에 ?sample_rate=..&uid=.. 를 덧붙인다.
    경로형 토큰이면 그때도 인증이 깨지지 않는다."""
    app, cfg = build_token_app(tmp_path)
    client = app.test_client()

    response = client.post('/hook/s3cret-token/webhook/audio-bytes?sample_rate=16000&uid=u1',
                           data=pcm_bytes(0.2), content_type='application/octet-stream')
    assert response.status_code == 200

    response = client.post('/hook/s3cret-token/webhook/conversation?uid=u1', json=sample_memory)
    assert response.status_code == 200
    assert len(uploads(cfg.mock_dir, '*.md')) == 1

    response = client.post('/hook/not-the-token/webhook/conversation?uid=u1', json=sample_memory)
    assert response.status_code == 401


def test_conversation_requires_token(tmp_path, sample_memory):
    app, _cfg = build_token_app(tmp_path)
    client = app.test_client()
    assert client.post('/webhook/conversation', json=sample_memory).status_code == 401
    assert client.post('/webhook/conversation?token=s3cret-token', json=sample_memory).status_code == 200


def test_health_does_not_require_token(tmp_path):
    app, _cfg = build_token_app(tmp_path)
    client = app.test_client()
    response = client.get('/health')
    assert response.status_code == 200
    assert response.get_json()['config']['token_required'] is True


def test_no_token_configured_allows_requests(client):
    response = client.post('/webhook/audio-bytes?sample_rate=16000&uid=free',
                           data=pcm_bytes(0.1), content_type='application/octet-stream')
    assert response.status_code == 200


def test_health_reports_state(client, relay, cfg):
    client.post('/webhook/audio-bytes?sample_rate=16000&uid=health',
                data=pcm_bytes(0.3), content_type='application/octet-stream')
    body = client.get('/health').get_json()
    assert body['status'] == 'ok'
    assert body['mock_drive'] is True
    assert body['audio']['active_sessions'] == 1
    assert body['audio']['spool_mb'] > 0
    assert body['spool_free_mb'] is not None
    assert body['config']['flush_idle_sec'] == cfg.audio_flush_idle_sec
    assert body['uptime_sec'] >= 0


def test_index_lists_endpoints(client):
    body = client.get('/').get_json()
    assert body['name'] == 'omi-gdrive-relay'
    assert 'audio' in body['endpoints']


def test_unknown_path_returns_json_404(client):
    response = client.get('/nope')
    assert response.status_code == 404
    assert response.get_json()['status'] == 'error'
