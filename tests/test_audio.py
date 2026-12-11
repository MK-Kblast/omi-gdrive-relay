"""오디오 웹훅: 청크 버퍼링 → WAV 생성 → 업로드 → 임시파일 삭제 검증."""

from __future__ import annotations

import os
import stat
import time
import wave
from pathlib import Path

import pytest

from app import create_app
from relay.drive import MockDriveClient

from conftest import make_config, pcm_bytes, spool_files, uploads


def post_chunks(client, chunks, rate=16000, uid='user-123'):
    responses = []
    for chunk in chunks:
        responses.append(client.post(
            f'/webhook/audio-bytes?sample_rate={rate}&uid={uid}',
            data=chunk, content_type='application/octet-stream'))
    return responses


def read_wav(path):
    with wave.open(path, 'rb') as wav:
        params = (wav.getnchannels(), wav.getsampwidth(), wav.getframerate())
        frames = wav.readframes(wav.getnframes())
    return params, frames


def test_chunks_are_buffered_then_flushed_as_wav_and_spool_is_emptied(client, relay, cfg):
    chunks = [pcm_bytes(1.0), pcm_bytes(1.0), pcm_bytes(0.5)]
    for response, chunk in zip(post_chunks(client, chunks), chunks):
        assert response.status_code == 200
        body = response.get_json()
        assert body['status'] == 'ok'
        assert body['stored'] == len(chunk)

    # 마감 전에는 드라이브에 아무것도 올라가지 않는다.
    assert uploads(cfg.mock_dir, '*.wav') == []
    stats = relay.audio.stats()
    assert stats['active_sessions'] == 1
    assert stats['sessions'][0]['seconds'] == pytest.approx(2.5, abs=0.05)

    flushed = relay.audio.sweep(now=time.time() + cfg.audio_flush_idle_sec + 5)
    assert flushed == 1

    files = uploads(cfg.mock_dir, '*.wav')
    assert len(files) == 1
    assert f'{os.sep}Omi{os.sep}Audio{os.sep}' in files[0]

    params, frames = read_wav(files[0])
    assert params == (1, 2, 16000)
    assert frames == b''.join(chunks)

    # 업로드 후 서버 임시 파일은 하나도 남지 않는다.
    assert spool_files(cfg.spool_dir) == []
    assert relay.audio.stats()['uploaded'] == 1


def test_idle_timeout_measured_from_last_chunk(client, relay, cfg):
    post_chunks(client, [pcm_bytes(0.2)])
    # 아직 조용한 시간이 짧다 → 마감되지 않음
    assert relay.audio.sweep(now=time.time() + cfg.audio_flush_idle_sec / 2) == 0
    assert uploads(cfg.mock_dir, '*.wav') == []
    # 마지막 청크 후 idle 을 넘기면 마감
    assert relay.audio.sweep(now=time.time() + cfg.audio_flush_idle_sec + 1) == 1
    assert len(uploads(cfg.mock_dir, '*.wav')) == 1


def test_max_seconds_splits_into_new_file(tmp_path):
    cfg = make_config(tmp_path, audio_max_sec=2.0, audio_flush_idle_sec=600.0)
    drive = MockDriveClient(cfg.mock_dir)
    app = create_app(cfg, drive=drive, start_sweeper=False)
    client = app.test_client()
    audio = app.config['RELAY'].audio

    post_chunks(client, [pcm_bytes(1.0)], uid='u1')
    response = client.post('/webhook/audio-bytes?sample_rate=16000&uid=u1',
                           data=pcm_bytes(1.5), content_type='application/octet-stream')
    assert response.get_json()['queued_for_upload'] is True
    assert audio.stats()['active_sessions'] == 0
    assert audio.sweep(now=time.time()) == 1
    files = uploads(cfg.mock_dir, '*.wav')
    assert len(files) == 1
    _params, frames = read_wav(files[0])
    assert len(frames) == (16000 + 24000) * 2  # 1.0s + 1.5s = 2.5s (최대치를 조금 넘김)

    # 새 세션은 새 파일이 된다
    post_chunks(client, [pcm_bytes(0.5)], uid='u1')
    assert audio.sweep(now=time.time() + 1000) == 1
    assert len(uploads(cfg.mock_dir, '*.wav')) == 2
    assert spool_files(cfg.spool_dir) == []


def test_sample_rate_change_starts_new_file(tmp_path):
    cfg = make_config(tmp_path, audio_max_sec=1800.0)
    drive = MockDriveClient(cfg.mock_dir)
    app = create_app(cfg, drive=drive, start_sweeper=False)
    client = app.test_client()
    audio = app.config['RELAY'].audio

    post_chunks(client, [pcm_bytes(0.5, rate=16000)], rate=16000, uid='dev1')
    post_chunks(client, [pcm_bytes(0.5, rate=8000)], rate=8000, uid='dev1')
    assert audio.sweep(now=time.time() + 10000) == 2

    rates = sorted(read_wav(p)[0][2] for p in uploads(cfg.mock_dir, '*.wav'))
    assert rates == [8000, 16000]


def test_missing_sample_rate_defaults_to_16000(client, relay, cfg):
    response = client.post('/webhook/audio-bytes?uid=device',
                           data=pcm_bytes(0.25), content_type='application/octet-stream')
    assert response.status_code == 200
    relay.audio.sweep(now=time.time() + 10000)
    files = uploads(cfg.mock_dir, '*.wav')
    assert len(files) == 1
    assert read_wav(files[0])[0][2] == 16000


def test_empty_body_is_ignored(client, relay, cfg):
    response = client.post('/webhook/audio-bytes?sample_rate=16000&uid=empty',
                           data=b'', content_type='application/octet-stream')
    assert response.status_code == 200
    assert response.get_json()['stored'] == 0
    assert relay.audio.stats()['active_sessions'] == 0
    assert spool_files(cfg.spool_dir) == []


def test_oversized_chunk_is_rejected(cfg, tmp_path):
    cfg.max_chunk_mb = 0.001  # 1KB
    drive = MockDriveClient(cfg.mock_dir)
    app = create_app(cfg, drive=drive, start_sweeper=False)
    client = app.test_client()
    response = client.post('/webhook/audio-bytes?sample_rate=16000&uid=big',
                           data=b'\x00\x00' * 5000, content_type='application/octet-stream')
    assert response.status_code == 413


def test_mp3_conversion_and_cleanup(tmp_path):
    """ffmpeg 가 없어도 코드 경로를 검증하도록 가짜 ffmpeg 를 쓴다."""
    fake = tmp_path / 'fake-ffmpeg'
    fake.write_text('#!/bin/sh\nfor last; do :; done\nprintf "ID3FAKE" > "$last"\n')
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    cfg = make_config(tmp_path, audio_format='mp3', ffmpeg_bin=str(fake))
    drive = MockDriveClient(cfg.mock_dir)
    app = create_app(cfg, drive=drive, start_sweeper=False)
    client = app.test_client()
    audio = app.config['RELAY'].audio

    post_chunks(client, [pcm_bytes(1.0)])
    audio.sweep(now=time.time() + 10000)

    files = uploads(cfg.mock_dir, '*.mp3')
    assert len(files) == 1
    assert Path(files[0]).read_bytes() == b'ID3FAKE'
    assert uploads(cfg.mock_dir, '*.wav') == []
    assert spool_files(cfg.spool_dir) == []


class FlakyDrive(MockDriveClient):
    def __init__(self, root):
        super().__init__(root)
        self.failing = True

    def upload(self, *args, **kwargs):
        if self.failing:
            raise RuntimeError('drive down')
        return super().upload(*args, **kwargs)


def test_failed_upload_keeps_file_and_retries(tmp_path):
    cfg = make_config(tmp_path, upload_attempts=1, pending_retry_sec=60.0)
    drive = FlakyDrive(cfg.mock_dir)
    app = create_app(cfg, drive=drive, start_sweeper=False)
    client = app.test_client()
    audio = app.config['RELAY'].audio

    post_chunks(client, [pcm_bytes(1.0)])
    audio.sweep(now=time.time() + 10000)

    stats = audio.stats()
    assert stats['pending_uploads'] == 1
    # 스풀 루트에는 PCM/WAV 가 남지 않고, pending 폴더에 보존된다
    assert [p for p in spool_files(cfg.spool_dir) if f'{os.sep}spool{os.sep}pending{os.sep}' not in p] == []
    pending_files = [p for p in spool_files(cfg.spool_dir) if p.endswith('.wav')]
    assert len(pending_files) == 1

    drive.failing = False
    audio.sweep(now=time.time() + cfg.pending_retry_sec + 5)
    assert audio.stats()['pending_uploads'] == 0
    assert len(uploads(cfg.mock_dir, '*.wav')) == 1
    assert spool_files(cfg.spool_dir) == []


def test_disk_guard_forces_early_flush(tmp_path):
    cfg = make_config(tmp_path, max_pending_mb=0.01)  # 약 10KB
    drive = MockDriveClient(cfg.mock_dir)
    app = create_app(cfg, drive=drive, start_sweeper=False)
    client = app.test_client()
    audio = app.config['RELAY'].audio

    post_chunks(client, [pcm_bytes(1.0)])  # 32KB > 10KB
    stats = audio.stats()
    assert stats['active_sessions'] == 0
    assert stats['queued_sessions'] == 1
    assert audio.sweep(now=time.time()) == 1
    assert len(uploads(cfg.mock_dir, '*.wav')) == 1
    assert spool_files(cfg.spool_dir) == []


def test_restart_recovers_orphan_pcm(tmp_path):
    """크래시로 남은 PCM 을 재기동 시 WAV 로 복구해 업로드 대기열에 넣는다."""
    import json

    cfg = make_config(tmp_path)
    spool = Path(cfg.spool_dir)
    spool.mkdir(parents=True, exist_ok=True)
    pcm_path = spool / 'omi_deadbeef_1_0001.pcm'
    data = pcm_bytes(0.5)
    pcm_path.write_bytes(data)
    (spool / 'omi_deadbeef_1_0001.pcm.meta.json').write_text(
        json.dumps({'uid': 'deadbeef', 'sample_rate': 16000, 'started_at': time.time() - 30}))

    drive = MockDriveClient(cfg.mock_dir)
    app = create_app(cfg, drive=drive, start_sweeper=False)
    audio = app.config['RELAY'].audio

    assert not pcm_path.exists()
    assert audio.stats()['pending_uploads'] == 1
    audio.sweep(now=time.time() + cfg.pending_retry_sec + 5)
    files = uploads(cfg.mock_dir, '*.wav')
    assert len(files) == 1
    _params, frames = read_wav(files[0])
    assert frames == data
    assert spool_files(cfg.spool_dir) == []
