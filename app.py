"""Omi → Google Drive 직행 초경량 웹훅 중계기.
Ultra-light webhook relay that sends Omi audio and conversations straight to Google Drive.

엔드포인트
  POST /webhook/audio-bytes   Omi 실시간 오디오 바이트(raw PCM16) 수신 → WAV/MP3 → Drive
  POST /webhook/conversation  대화 완료(메모리 생성) 이벤트 → Markdown → Drive
  GET  /health                헬스체크

보안 토큰(WEBHOOK_TOKEN)을 켜면 세 가지 중 하나로 검증한다:
  ?token=... / X-Webhook-Token 헤더 / 경로형 /hook/<토큰>/webhook/...
경로형은 Omi 가 URL 뒤에 sample_rate·uid 쿼리를 덧붙여도 깨지지 않아 권장된다.
"""

from __future__ import annotations

import atexit
import hmac
import logging
import os
import shutil
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, Optional

from flask import Flask, jsonify, request

from relay.audio import AudioManager
from relay.config import VERSION, Config, ConfigError
from relay.drive import DriveClient, build_drive_client
from relay.markdown import build_transcript_document

LOGGER_NAME = 'relay'


def setup_logging(level: str = 'INFO') -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)-7s %(name)s: %(message)s'))
        logger.addHandler(handler)
    logger.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    logger.propagate = False
    return logger


def create_app(config: Optional[Config] = None,
               drive: Optional[DriveClient] = None,
               start_sweeper: bool = True) -> Flask:
    cfg = config or Config.from_env()
    cfg.validate()
    log = setup_logging(cfg.log_level)
    log.info('omi-gdrive-relay v%s 기동 (mock=%s, tz=%s, idle=%.0fs, max=%.0fs, format=%s)',
             VERSION, cfg.mock_gdrive, cfg.tz, cfg.audio_flush_idle_sec,
             cfg.audio_max_sec, cfg.audio_format)
    if not cfg.webhook_token:
        log.warning('WEBHOOK_TOKEN 이 비어 있습니다 — 터널 주소를 아는 누구나 업로드할 수 있습니다.')

    drive_client = drive if drive is not None else build_drive_client(cfg, log)
    try:
        os.makedirs(cfg.spool_dir, exist_ok=True)
    except OSError as exc:  # pragma: no cover
        raise ConfigError(f'스풀 디렉터리를 만들 수 없습니다: {cfg.spool_dir} ({exc})') from exc
    audio = AudioManager(cfg, drive_client, logger=log)

    relay = SimpleNamespace(cfg=cfg, drive=drive_client, audio=audio, logger=log,
                            started_at=time.time(), stop_event=threading.Event(),
                            sweeper=None)
    app = Flask(__name__)
    app.config['RELAY'] = relay
    app.extensions['relay'] = relay

    # ---------- 공통 ----------
    def unauthorized() -> Any:
        return jsonify({'status': 'error', 'message': 'unauthorized'}), 401

    def authorized(path_token: Optional[str]) -> bool:
        expected = cfg.webhook_token
        if not expected:
            return True
        provided = (path_token or request.args.get('token')
                    or request.headers.get('X-Webhook-Token')
                    or request.headers.get('X-Omi-Token') or '')
        if not provided:
            return False
        return hmac.compare_digest(provided, expected)

    # ---------- 오디오 ----------
    @app.post('/webhook/audio-bytes')
    @app.post('/hook/<path_token>/webhook/audio-bytes')
    def receive_audio_bytes(path_token: Optional[str] = None):
        if not authorized(path_token):
            log.warning('오디오 웹훅 인증 실패 ip=%s', request.remote_addr)
            return unauthorized()
        data = request.get_data(cache=False)
        limit = int(cfg.max_chunk_mb * 1024 * 1024)
        if len(data) > limit:
            log.warning('청크가 너무 큽니다: %d bytes', len(data))
            return jsonify({'status': 'error', 'message': 'payload too large'}), 413
        if not data:
            return jsonify({'status': 'ok', 'stored': 0})

        sample_rate = request.args.get('sample_rate', type=int)
        uid = request.args.get('uid', '')
        info = audio.append(uid, sample_rate, data)
        return jsonify({'status': 'ok', **info})

    # ---------- 대화/메모리 ----------
    @app.post('/webhook/conversation')
    @app.post('/webhook/memory')
    @app.post('/hook/<path_token>/webhook/conversation')
    @app.post('/hook/<path_token>/webhook/memory')
    def receive_conversation(path_token: Optional[str] = None):
        if not authorized(path_token):
            log.warning('대화 웹훅 인증 실패 ip=%s', request.remote_addr)
            return unauthorized()

        payload = request.get_json(silent=True, force=True)
        if isinstance(payload, dict) and isinstance(payload.get('memory'), dict):
            payload = payload['memory']  # 이벤트 봉투로 감싸 보내는 경우
        if not isinstance(payload, dict) or not payload:
            log.warning('대화 웹훅 본문이 JSON 객체가 아닙니다.')
            return jsonify({'status': 'error', 'message': 'expected a JSON object'}), 400

        if payload.get('discarded') and cfg.skip_discarded:
            log.info('빈 대화(discarded) 건너뜀 id=%s', payload.get('id'))
            return jsonify({'status': 'skipped', 'reason': 'discarded'})

        uid = request.args.get('uid', '')
        document = build_transcript_document(payload, tz_name=cfg.tz, uid=uid)
        data = document.markdown.encode('utf-8')
        if len(data) > int(cfg.max_transcript_mb * 1024 * 1024):
            log.error('전사본이 너무 큽니다: %s (%.1fMB)', document.filename, len(data) / 1048576)
            return jsonify({'status': 'error', 'message': 'transcript too large'}), 413

        folder_parts = [cfg.drive_root, cfg.transcript_dir, document.folder_date]
        dedupe_key = None
        if cfg.dedupe_transcripts and document.conversation_id:
            dedupe_key = ('omi_conversation_id', document.conversation_id)
        try:
            result = drive_client.upload_bytes(
                data,
                folder_parts=folder_parts,
                name=document.filename,
                mime_type='text/markdown',
                app_properties=document.app_properties,
                dedupe_key=dedupe_key,
            )
        except Exception as exc:
            log.exception('전사본 업로드 실패: %s (%s)', document.filename, exc)
            return jsonify({'status': 'error', 'message': 'drive upload failed'}), 502

        log.info('전사본 업로드 %s: %s/%s (%d bytes, %.1f분)',
                 '건너뜀(중복)' if result.deduped else '완료',
                 '/'.join(folder_parts), document.filename, len(data),
                 (build_length(payload) or 0) / 60)
        return jsonify({
            'status': 'ok',
            'file': result.name or document.filename,
            'folder': '/'.join(folder_parts),
            'bytes': len(data),
            'deduped': result.deduped,
            'id': result.id,
        })

    # ---------- 헬스체크 ----------
    @app.get('/health')
    def health():
        stats = audio.stats()
        try:
            usage = shutil.disk_usage(cfg.spool_dir)
            free_mb = round(usage.free / 1048576, 1)
        except OSError:
            free_mb = None
        payload: Dict[str, Any] = {
            'status': 'ok',
            'version': VERSION,
            'uptime_sec': int(time.time() - relay.started_at),
            'mock_drive': cfg.mock_gdrive,
            'drive': drive_client.describe(),
            'config': {
                'audio_format': cfg.audio_format,
                'flush_idle_sec': cfg.audio_flush_idle_sec,
                'max_sec': cfg.audio_max_sec,
                'max_pending_mb': cfg.max_pending_mb,
                'tz': cfg.tz,
                'token_required': bool(cfg.webhook_token),
            },
            'audio': stats,
            'spool_free_mb': free_mb,
        }
        if request.args.get('check') in ('1', 'true', 'yes'):
            payload['drive_reachable'] = drive_client.check()
        return jsonify(payload)

    @app.get('/')
    def index():
        return jsonify({
            'name': 'omi-gdrive-relay',
            'version': VERSION,
            'endpoints': {
                'audio': 'POST /webhook/audio-bytes?sample_rate=16000&uid=...',
                'conversation': 'POST /webhook/conversation?uid=...',
                'health': 'GET /health',
            },
        })

    @app.errorhandler(404)
    def not_found(_error):  # pragma: no cover - 단순 응답
        return jsonify({'status': 'error', 'message': 'not found'}), 404

    @app.errorhandler(405)
    def method_not_allowed(_error):  # pragma: no cover
        return jsonify({'status': 'error', 'message': 'method not allowed'}), 405

    # ---------- 백그라운드 마감 스레드 ----------
    def sweeper_loop(stop_event: threading.Event) -> None:
        log.info('마감 검사 스레드 시작 (%.1fs 주기)', cfg.sweep_interval_sec)
        while not stop_event.wait(cfg.sweep_interval_sec):
            try:
                audio.sweep()
            except Exception:  # pragma: no cover - 방어적
                log.exception('마감 검사 중 오류')
        log.info('마감 검사 스레드 종료')

    if start_sweeper:
        thread = threading.Thread(target=sweeper_loop, args=(relay.stop_event,),
                                  name='omi-sweeper', daemon=True)
        thread.start()
        relay.sweeper = thread

        def _shutdown() -> None:
            relay.stop_event.set()
            try:
                audio.flush_all('shutdown')
            except Exception:  # pragma: no cover
                log.exception('종료 시 마감 실패')

        atexit.register(_shutdown)

    return app


def build_length(payload: Dict[str, Any]) -> Optional[float]:
    """페이로드의 시작/종료 시각 차이(초). 표시용."""
    from relay.util import parse_dt

    started = parse_dt(payload.get('started_at') or payload.get('created_at'))
    finished = parse_dt(payload.get('finished_at'))
    if started and finished:
        return max(0.0, (finished - started).total_seconds())
    return None


def main() -> None:
    cfg = Config.from_env()
    app = create_app(cfg)
    app.run(host=cfg.host, port=cfg.port, threaded=True, use_reloader=False)


if __name__ == '__main__':
    main()
