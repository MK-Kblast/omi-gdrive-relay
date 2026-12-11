"""대화(메모리 생성) 웹훅: Markdown 생성과 업로드 검증."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from relay.markdown import build_transcript_document

from conftest import spool_files, uploads


def post_memory(client, payload):
    return client.post('/webhook/conversation?uid=test-uid', json=payload)


def test_conversation_markdown_is_uploaded(client, relay, cfg, sample_memory):
    response = post_memory(client, sample_memory)
    assert response.status_code == 200, response.get_data(as_text=True)
    body = response.get_json()
    assert body['status'] == 'ok'
    assert body['deduped'] is False
    # 시작 시각 22:34 UTC → KST 07:34 (다음 날) 이므로 날짜 폴더가 하루 넘어간다
    assert body['folder'] == 'Omi/Transcripts/2024-07-22'
    assert body['file'] == '20240722-073443_Project Timeline Discussion.md'

    files = uploads(cfg.mock_dir, '*.md')
    assert len(files) == 1
    text = Path(files[0]).read_text(encoding='utf-8')

    assert text.startswith('---\n')
    assert 'omi_conversation_id: "memory_abc123"' in text
    assert 'duration_seconds: 60' in text
    assert '# 📅 Project Timeline Discussion' in text
    assert '> **한줄 요약:** iOS first, proposal by Friday' in text
    assert '## 개요' in text
    assert 'The team agreed to start with the iOS app' in text
    assert '## 정리 노트' in text
    assert '### 결정 사항' in text
    assert '## 인사이트' in text
    assert '지난 회의에서도 iOS 우선이 논의되었다.' in text
    assert '## 할 일' in text
    assert '- [ ] Send project proposal by Friday  (담당: John, 마감: 2024-07-26 (금) 18:00)' in text
    assert '- [x] Share meeting notes' in text
    assert '## 캘린더 일정' in text
    assert '**Kickoff**' in text
    assert '## 참석자' in text
    assert 'John(Acme / PM)' in text

    # 전사: 이름/나/번호 화자, epoch 초 → 상대 시간 변환
    assert '## 전체 전사' in text
    assert '**00:10 · John**' in text
    assert "Let's discuss the project timeline." in text
    assert '**00:16 · 나**' in text
    assert '**00:30 · 화자 2**' in text

    assert spool_files(cfg.spool_dir) == []


def test_conversation_payload_deduped(client, cfg, sample_memory):
    first = post_memory(client, sample_memory)
    second = post_memory(client, sample_memory)
    assert first.status_code == 200 and second.status_code == 200
    assert first.get_json()['deduped'] is False
    assert second.get_json()['deduped'] is True
    assert len(uploads(cfg.mock_dir, '*.md')) == 1


def test_conversation_dedupe_can_be_disabled(tmp_path, sample_memory):
    from app import create_app
    from relay.drive import MockDriveClient
    from conftest import make_config

    cfg = make_config(tmp_path, dedupe_transcripts=False)
    app = create_app(cfg, drive=MockDriveClient(cfg.mock_dir), start_sweeper=False)
    client = app.test_client()
    post_memory(client, sample_memory)
    second = post_memory(client, sample_memory)
    assert second.get_json()['deduped'] is False


def test_discarded_conversation_is_skipped(client, cfg, sample_memory):
    payload = dict(sample_memory)
    payload['discarded'] = True
    response = post_memory(client, payload)
    assert response.status_code == 200
    assert response.get_json()['reason'] == 'discarded'
    assert uploads(cfg.mock_dir, '*.md') == []


def test_envelope_payload_is_unwrapped(client, cfg, sample_memory):
    response = client.post('/webhook/memory?uid=u', json={'type': 'memory_created', 'memory': sample_memory})
    assert response.status_code == 200
    assert len(uploads(cfg.mock_dir, '*.md')) == 1


def test_invalid_json_returns_400(client):
    response = client.post('/webhook/conversation', data='not-json',
                           content_type='application/json')
    assert response.status_code == 400


def test_empty_transcript_still_produces_document(sample_memory):
    payload = dict(sample_memory)
    payload['transcript_segments'] = []
    doc = build_transcript_document(payload)
    assert '_전사 구간이 없습니다._' in doc.markdown
    assert '| 전사 | 0개 구간 |' in doc.markdown


def test_title_is_sanitized_for_filename(sample_memory):
    payload = dict(sample_memory)
    payload['structured'] = dict(payload['structured'])
    payload['structured']['title'] = 'A/B: "C" <D> | 2026*?'
    doc = build_transcript_document(payload)
    for forbidden in ('/', ':', '"', '<', '>', '|', '*', '?'):
        assert forbidden not in doc.filename
    assert doc.filename.endswith('.md')


def test_missing_timestamps_fall_back_to_now(sample_memory):
    payload = dict(sample_memory)
    payload.pop('started_at', None)
    payload.pop('finished_at', None)
    payload.pop('created_at', None)
    doc = build_transcript_document(payload)
    assert doc.started.year >= 2024
    assert doc.filename.endswith('.md')


def test_speaker_name_variants(sample_memory):
    """예전 페이로드(speakerId/speakerName)와 새 페이로드(speaker_id) 모두 처리."""
    payload = dict(sample_memory)
    payload['transcript_segments'] = [
        {'text': 'old style', 'speakerId': 3, 'speakerName': 'Alice', 'is_user': False, 'start': 1.0, 'end': 2.0},
        {'text': 'id only', 'speaker_id': 4, 'is_user': False, 'start': 3.0, 'end': 4.0},
        {'text': 'label only', 'speaker': 'SPEAKER_05', 'is_user': False, 'start': 5.0, 'end': 6.0},
    ]
    doc = build_transcript_document(payload)
    assert 'Alice' in doc.markdown
    assert '화자 5' in doc.markdown
    assert '화자 6' in doc.markdown
