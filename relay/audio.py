"""PCM16 오디오 청크 버퍼링 → WAV(선택 MP3) → Google Drive 업로드 → 즉시 삭제.
PCM16 audio chunk buffering → WAV (optional MP3) → Google Drive upload → immediate deletion.

설계 요점
- 서버 RAM/디스크에 오래 남기지 않는다. 청크는 스풀 파일에 바로 흘려 쓰고,
  마감(무음 타임아웃/최대 길이) 시 WAV 로 바꿔 업로드한 뒤 임시 파일을 모두 지운다.
- 큰 파일도 청크 단위 복사로 처리해 메모리 사용을 수십 MB 이하로 유지한다.
- 업로드에 실패하면 오디오를 지우지 않고 스풀/pending 으로 옮겨 재시도한다.
- MAX_PENDING_MB 를 넘으면 디스크 보호를 위해 세션을 강제 마감하고,
  그래도 넘으면 가장 오래된 실패 파일을 경고와 함께 버린다.
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import shutil
import struct
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Dict, List, Optional

from .config import Config
from .drive import DriveClient
from .util import fmt_kst, human_duration, local_dt, safe_uid

PCM_BYTES_PER_SAMPLE = 2
CHANNELS = 1
DEFAULT_SAMPLE_RATE = 16000
MIN_SAMPLE_RATE = 1000
MAX_SAMPLE_RATE = 192000
COPY_CHUNK = 1024 * 1024
WAV_MIME = 'audio/wav'
MP3_MIME = 'audio/mpeg'
ORPHAN_MAX_AGE_SEC = 6 * 3600


def _ms(ts: float) -> int:
    """같은 초에 시작된 두 세션이 같은 파일명으로 겹치지 않게 밀리초를 뽑는다."""
    return int(round((float(ts) - int(float(ts))) * 1000)) % 1000


def wav_header(data_size: int, sample_rate: int, channels: int = CHANNELS,
               sampwidth: int = PCM_BYTES_PER_SAMPLE) -> bytes:
    """표준 44바이트 RIFF/WAVE 헤더를 만든다."""
    byte_rate = sample_rate * channels * sampwidth
    block_align = channels * sampwidth
    return struct.pack(
        '<4sI4s4sIHHIIHH4sI',
        b'RIFF', 36 + data_size, b'WAVE',
        b'fmt ', 16, 1, channels, sample_rate, byte_rate, block_align, sampwidth * 8,
        b'data', data_size,
    )


def write_wav_from_pcm(pcm_path: str, wav_path: str, sample_rate: int) -> int:
    """PCM16 원본에 헤더를 붙여 WAV 를 만든다(청크 복사, 메모리 상수)."""
    data_size = os.path.getsize(pcm_path)
    with open(pcm_path, 'rb') as src, open(wav_path, 'wb') as dst:
        dst.write(wav_header(data_size, sample_rate))
        while True:
            chunk = src.read(COPY_CHUNK)
            if not chunk:
                break
            dst.write(chunk)
    return os.path.getsize(wav_path)


@dataclass
class AudioSession:
    uid: str
    sample_rate: int
    started_at: float
    pcm_path: str
    fh: BinaryIO
    last_write: float
    nbytes: int = 0
    chunk_count: int = 0

    @property
    def duration(self) -> float:
        if self.sample_rate <= 0:
            return 0.0
        return self.nbytes / float(self.sample_rate * PCM_BYTES_PER_SAMPLE)

    @property
    def meta_path(self) -> str:
        return self.pcm_path + '.meta.json'


@dataclass
class PendingUpload:
    path: str
    folder_parts: List[str]
    name: str
    mime_type: str
    app_properties: Dict[str, str] = field(default_factory=dict)
    tries: int = 0
    next_try: float = 0.0
    reason: str = ''

    @property
    def sidecar_path(self) -> str:
        return self.path + '.json'

    def to_json(self) -> str:
        return json.dumps({
            'folder_parts': self.folder_parts,
            'name': self.name,
            'mime_type': self.mime_type,
            'app_properties': self.app_properties,
            'tries': self.tries,
            'next_try': self.next_try,
            'reason': self.reason,
        }, ensure_ascii=False)


class AudioManager:
    """uid 별 PCM 스풀 세션과 업로드 대기열을 관리한다."""

    def __init__(self, cfg: Config, drive: DriveClient,
                 logger: Optional[logging.Logger] = None, clock=time.time):
        self.cfg = cfg
        self.drive = drive
        self.log = logger or logging.getLogger('relay.audio')
        self._clock = clock
        self._lock = threading.RLock()
        self._sweep_lock = threading.Lock()
        self._sessions: Dict[str, AudioSession] = {}
        self._forced: List[AudioSession] = []
        self._pending: List[PendingUpload] = []
        self._counter = itertools.count(1)
        self.uploaded = 0
        self.failed_attempts = 0
        self.dropped = 0
        self._ensure_dirs()
        self._load_pending()
        self._recover_orphans()

    # ---------- 디렉터리 ----------
    @property
    def spool_dir(self) -> str:
        return os.path.abspath(self.cfg.spool_dir)

    @property
    def pending_dir(self) -> str:
        return os.path.join(self.spool_dir, 'pending')

    def _ensure_dirs(self) -> None:
        os.makedirs(self.spool_dir, exist_ok=True)
        os.makedirs(self.pending_dir, exist_ok=True)

    # ---------- 수신 ----------
    def append(self, uid: str, sample_rate: Optional[int], data: bytes) -> Dict[str, Any]:
        uid = (uid or 'unknown').strip() or 'unknown'
        sample_rate = int(sample_rate) if sample_rate else DEFAULT_SAMPLE_RATE
        if sample_rate < MIN_SAMPLE_RATE or sample_rate > MAX_SAMPLE_RATE:
            self.log.warning('비정상 샘플레이트 %s → %s 로 처리합니다. uid=%s',
                             sample_rate, DEFAULT_SAMPLE_RATE, uid)
            sample_rate = DEFAULT_SAMPLE_RATE
        if not data:
            return {'stored': 0, 'uid': uid}

        now = self._clock()
        queued = False
        duration = 0.0
        with self._lock:
            session = self._sessions.get(uid)
            if session is not None and session.sample_rate != sample_rate:
                self.log.info('샘플레이트 변경(%d→%d): 기존 세션 마감 예약 uid=%s',
                              session.sample_rate, sample_rate, uid)
                self._sessions.pop(uid, None)
                self._forced.append(session)
                session = None
            if session is None:
                session = self._new_session(uid, sample_rate, now)
                self._sessions[uid] = session
            try:
                session.fh.write(data)
                session.fh.flush()
            except OSError as exc:
                self.log.error('스풀 쓰기 실패 uid=%s: %s', uid, exc)
                return {'stored': 0, 'uid': uid, 'error': 'spool_write_failed'}
            session.nbytes += len(data)
            session.chunk_count += 1
            session.last_write = now
            duration = session.duration
            if self.cfg.audio_max_sec > 0 and duration >= self.cfg.audio_max_sec:
                self._sessions.pop(uid, None)
                self._forced.append(session)
                queued = True

        self._enforce_disk_guard()
        return {
            'stored': len(data),
            'uid': uid,
            'session_seconds': round(duration, 1),
            'queued_for_upload': queued,
        }

    def _new_session(self, uid: str, sample_rate: int, now: float) -> AudioSession:
        name = f'omi_{safe_uid(uid)}_{int(now)}_{next(self._counter):04d}.pcm'
        pcm_path = os.path.join(self.spool_dir, name)
        fh = open(pcm_path, 'wb')
        session = AudioSession(uid=uid, sample_rate=sample_rate, started_at=now,
                               pcm_path=pcm_path, fh=fh, last_write=now)
        try:
            with open(session.meta_path, 'w', encoding='utf-8') as meta:
                json.dump({'uid': uid, 'sample_rate': sample_rate, 'started_at': now}, meta)
        except OSError:  # 메타가 없으면 재시작 복구 시 기본 레이트를 쓴다
            self.log.warning('세션 메타 기록 실패: %s', session.meta_path)
        self.log.info('오디오 세션 시작: uid=%s rate=%d (%s)', uid, sample_rate, os.path.basename(pcm_path))
        return session

    # ---------- 마감 ----------
    def sweep(self, now: Optional[float] = None) -> int:
        """무음 타임아웃/최대 길이에 닿은 세션을 마감하고 실패 업로드를 재시도한다."""
        if not self._sweep_lock.acquire(blocking=False):
            return 0
        try:
            now = self._clock() if now is None else now
            due: List[AudioSession] = []
            retry: List[PendingUpload] = []
            with self._lock:
                for uid, session in list(self._sessions.items()):
                    idle = now - session.last_write
                    if session.nbytes > 0 and idle >= self.cfg.audio_flush_idle_sec:
                        due.append(self._sessions.pop(uid))
                if self._forced:
                    due.extend(self._forced)
                    self._forced = []
                retry = [p for p in list(self._pending) if p.next_try <= now]
            flushed = 0
            for session in due:
                if self._flush_session(session):
                    flushed += 1
            for pending in retry:
                self._retry_pending(pending, now)
            return flushed
        finally:
            self._sweep_lock.release()

    def _flush_session(self, session: AudioSession) -> bool:
        pcm = session.pcm_path
        meta = session.meta_path
        try:
            session.fh.close()
        except Exception:  # pragma: no cover - 이미 닫힘
            pass
        if session.nbytes <= 0:
            self._unlink(pcm)
            self._unlink(meta)
            return False

        started = local_dt(session.started_at, self.cfg.tz)
        folder_parts = [self.cfg.drive_root, self.cfg.audio_dir, started.strftime('%Y-%m-%d')]
        wav_path = pcm[:-4] + '.wav'
        upload_path = ''
        wav_created = False
        try:
            write_wav_from_pcm(pcm, wav_path, session.sample_rate)
            wav_created = True
            upload_path, ext, mime = wav_path, '.wav', WAV_MIME
            if self.cfg.audio_format == 'mp3':
                mp3_path = self._to_mp3(wav_path)
                if mp3_path:
                    upload_path, ext, mime = mp3_path, '.mp3', MP3_MIME
            name = f'omi_{started:%Y%m%d-%H%M%S}-{_ms(session.started_at):03d}_{safe_uid(session.uid)}{ext}'
            properties = {
                'omi_kind': 'audio',
                'omi_uid': session.uid,
                'omi_started_at': started.isoformat(),
                'omi_sample_rate': str(session.sample_rate),
                'omi_seconds': str(int(round(session.duration))),
            }
            self._upload_with_retry(upload_path, folder_parts, name, mime, properties)
            self.uploaded += 1
            size = os.path.getsize(upload_path)
            self.log.info('오디오 업로드 완료: %s/%s (%s, %.1fMB, %s)',
                          '/'.join(folder_parts), name, human_duration(session.duration),
                          size / 1048576, fmt_kst(started))
            return True
        except Exception as exc:
            self.log.error('오디오 업로드 실패, 재시도 대기열로 이동: %s (%s)', os.path.basename(pcm), exc)
            self._queue_failed(upload_path or wav_path, folder_parts,
                               os.path.basename(upload_path or wav_path),
                               MP3_MIME if upload_path.endswith('.mp3') else WAV_MIME)
            return False
        finally:
            # 성공이든 대기열 이동이든 스풀에 PCM/WAV 를 남기지 않는다.
            # (WAV 생성 자체가 실패하면 PCM 을 남겨 재시작 복구에 맡긴다.)
            if wav_created:
                self._unlink(pcm)
                self._unlink(meta)
            self._unlink(wav_path)
            if upload_path and upload_path != wav_path:
                self._unlink(upload_path)

    def _to_mp3(self, wav_path: str) -> Optional[str]:
        ffmpeg = shutil.which(self.cfg.ffmpeg_bin)
        if not ffmpeg:
            self.log.warning('ffmpeg 를 찾지 못해 WAV 로 저장합니다(MP3 변환 생략).')
            return None
        mp3_path = wav_path[:-4] + '.mp3'
        cmd = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-y',
               '-i', wav_path, '-codec:a', 'libmp3lame', '-b:a', self.cfg.audio_mp3_bitrate,
               mp3_path]
        try:
            subprocess.run(cmd, check=True, timeout=300, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE)
        except Exception as exc:
            self.log.warning('MP3 변환 실패, WAV 로 저장합니다: %s', exc)
            self._unlink(mp3_path)
            return None
        self._unlink(wav_path)
        return mp3_path

    def _upload_with_retry(self, local_path: str, folder_parts: List[str], name: str,
                           mime_type: str, properties: Dict[str, str]) -> None:
        attempts = max(1, self.cfg.upload_attempts)
        last_exc: Optional[Exception] = None
        for attempt in range(1, attempts + 1):
            try:
                self.drive.upload(local_path, folder_parts=folder_parts, name=name,
                                  mime_type=mime_type, app_properties=properties)
                return
            except Exception as exc:
                last_exc = exc
                self.failed_attempts += 1
                self.log.warning('오디오 업로드 시도 %d/%d 실패: %s', attempt, attempts, exc)
                if attempt < attempts:
                    time.sleep(min(4.0, 0.5 * (2 ** (attempt - 1))))
        raise last_exc  # type: ignore[misc]

    def _queue_failed(self, path: str, folder_parts: List[str], name: str, mime_type: str) -> None:
        if not os.path.exists(path):
            return
        target = os.path.join(self.pending_dir, os.path.basename(path))
        if os.path.abspath(target) != os.path.abspath(path):
            try:
                shutil.move(path, target)
            except OSError as exc:  # pragma: no cover
                self.log.error('대기열 이동 실패: %s', exc)
                return
        pending = PendingUpload(path=target, folder_parts=list(folder_parts), name=name,
                                mime_type=mime_type,
                                app_properties={'omi_kind': 'audio'},
                                tries=1,
                                next_try=self._clock() + self.cfg.pending_retry_sec,
                                reason='upload_failed')
        self._write_sidecar(pending)
        with self._lock:
            self._pending.append(pending)
        self.log.warning('업로드 대기열에 보관: %s (재시도 간격 %.0fs)', target, self.cfg.pending_retry_sec)

    def _retry_pending(self, pending: PendingUpload, now: float) -> None:
        if not os.path.exists(pending.path):
            self._drop_pending(pending, reason='file_missing')
            return
        try:
            self.drive.upload(pending.path, folder_parts=pending.folder_parts,
                              name=pending.name, mime_type=pending.mime_type,
                              app_properties=pending.app_properties)
            self.uploaded += 1
            self.log.info('대기열 업로드 성공: %s', pending.name)
            self._drop_pending(pending, reason='uploaded')
        except Exception as exc:
            pending.tries += 1
            backoff = min(3600.0, self.cfg.pending_retry_sec * (2 ** min(pending.tries - 1, 4)))
            pending.next_try = now + backoff
            self.failed_attempts += 1
            self._write_sidecar(pending)
            self.log.warning('대기열 재시도 실패(%d회, 다음 %.0fs 후): %s (%s)',
                             pending.tries, backoff, pending.name, exc)

    def _drop_pending(self, pending: PendingUpload, reason: str) -> None:
        with self._lock:
            if pending in self._pending:
                self._pending.remove(pending)
        self._unlink(pending.path)
        self._unlink(pending.sidecar_path)

    # ---------- 디스크 보호 ----------
    def _pending_bytes_locked(self) -> int:
        total = sum(s.nbytes for s in self._sessions.values())
        total += sum(s.nbytes for s in self._forced)
        for pending in self._pending:
            try:
                total += os.path.getsize(pending.path)
            except OSError:
                pass
        return total

    def _enforce_disk_guard(self) -> None:
        limit = int(self.cfg.max_pending_mb * 1024 * 1024)
        with self._lock:
            if self._pending_bytes_locked() <= limit:
                return
            for session in sorted(self._sessions.values(), key=lambda s: s.started_at):
                if self._pending_bytes_locked() <= limit:
                    break
                if self._sessions.pop(session.uid, None) is not None:
                    self._forced.append(session)
                    self.log.warning('디스크 보호: 세션 강제 마감 예약 uid=%s (%.1fMB)',
                                     session.uid, session.nbytes / 1048576)
            while self._pending and self._pending_bytes_locked() > limit:
                victim = max(self._pending, key=lambda p: self._file_size(p.path))
                self.log.error('디스크 보호: 미전송 파일을 버립니다 %s (%d bytes)',
                               victim.name, self._file_size(victim.path))
                self.dropped += 1
                self._drop_pending(victim, reason='disk_guard')

    @staticmethod
    def _file_size(path: str) -> int:
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    def _is_pending(self, path: str) -> bool:
        return os.path.abspath(path).startswith(os.path.abspath(self.pending_dir) + os.sep)

    # ---------- 재시작 복구 ----------
    def _recover_orphans(self) -> None:
        """크래시로 남은 *.pcm / *.wav / *.mp3 를 대기열로 옮긴다."""
        try:
            entries = sorted(os.listdir(self.spool_dir))
        except OSError:
            return
        now = self._clock()
        for entry in entries:
            path = os.path.join(self.spool_dir, entry)
            if not os.path.isfile(path) or entry.startswith('.'):
                continue
            if entry.endswith('.meta.json') or entry.endswith('.json'):
                continue
            ext = os.path.splitext(entry)[1].lower()
            if ext not in ('.pcm', '.wav', '.mp3'):
                continue
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if now - mtime > ORPHAN_MAX_AGE_SEC:
                self.log.warning('오래된 스풀 파일 정리: %s', entry)
                self._unlink(path)
                self._unlink(path + '.meta.json')
                continue
            if ext == '.pcm':
                meta_path = path + '.meta.json'
                sample_rate, uid, started_at = DEFAULT_SAMPLE_RATE, 'unknown', mtime
                try:
                    with open(meta_path, 'r', encoding='utf-8') as fh:
                        meta = json.load(fh)
                    sample_rate = int(meta.get('sample_rate') or DEFAULT_SAMPLE_RATE)
                    uid = str(meta.get('uid') or 'unknown')
                    started_at = float(meta.get('started_at') or mtime)
                except Exception:
                    self.log.warning('PCM 메타 없음, 기본 %dHz 로 복구: %s', sample_rate, entry)
                wav_path = path[:-4] + '.wav'
                try:
                    write_wav_from_pcm(path, wav_path, sample_rate)
                except OSError as exc:
                    self.log.error('스풀 복구 실패: %s', exc)
                    continue
                self._unlink(path)
                self._unlink(meta_path)
                self._queue_failed(wav_path, self._orphan_folder(started_at),
                                   self._orphan_name(started_at, uid, '.wav'), WAV_MIME)
                self.log.warning('재시작 전 녹음 복구: %s', os.path.basename(wav_path))
            else:
                started_at = mtime
                self._queue_failed(path, self._orphan_folder(started_at),
                                   entry, MP3_MIME if ext == '.mp3' else WAV_MIME)

    def _orphan_folder(self, started_at: float) -> List[str]:
        started = local_dt(started_at, self.cfg.tz)
        return [self.cfg.drive_root, self.cfg.audio_dir, started.strftime('%Y-%m-%d')]

    def _orphan_name(self, started_at: float, uid: str, ext: str) -> str:
        started = local_dt(started_at, self.cfg.tz)
        return f'omi_{started:%Y%m%d-%H%M%S}-{_ms(started_at):03d}_{safe_uid(uid)}{ext}'

    def _load_pending(self) -> None:
        try:
            entries = os.listdir(self.pending_dir)
        except OSError:
            return
        now = self._clock()
        for entry in entries:
            if not entry.endswith('.json'):
                continue
            sidecar = os.path.join(self.pending_dir, entry)
            data_path = sidecar[:-5]
            try:
                with open(sidecar, 'r', encoding='utf-8') as fh:
                    data = json.load(fh)
            except Exception:
                self._unlink(sidecar)
                continue
            if not os.path.exists(data_path):
                self._unlink(sidecar)
                continue
            pending = PendingUpload(
                path=data_path,
                folder_parts=list(data.get('folder_parts') or self._orphan_folder(now)),
                name=data.get('name') or entry[:-5],
                mime_type=data.get('mime_type') or WAV_MIME,
                app_properties=dict(data.get('app_properties') or {}),
                tries=int(data.get('tries') or 0),
                next_try=now,
                reason=str(data.get('reason') or ''),
            )
            self._pending.append(pending)
        if self._pending:
            self.log.warning('미전송 파일 %d개를 대기열에 올렸습니다 (재시도 예정).', len(self._pending))

    def _write_sidecar(self, pending: PendingUpload) -> None:
        try:
            with open(pending.sidecar_path, 'w', encoding='utf-8') as fh:
                fh.write(pending.to_json())
        except OSError as exc:  # pragma: no cover
            self.log.warning('대기열 메타 기록 실패: %s', exc)

    # ---------- 종료/상태 ----------
    def flush_all(self, reason: str = 'shutdown') -> int:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
            sessions.extend(self._forced)
            self._forced = []
        count = 0
        for session in sessions:
            try:
                session.fh.close()
            except Exception:
                pass
            if self._flush_session(session):
                count += 1
        self.log.info('%s: 남은 세션 %d개 마감 시도', reason, len(sessions))
        return count

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            sessions = [
                {'uid': s.uid, 'seconds': round(s.duration, 1), 'mb': round(s.nbytes / 1048576, 2)}
                for s in self._sessions.values()
            ]
            pending = [{'name': p.name, 'tries': p.tries} for p in self._pending]
            forced = len(self._forced)
        return {
            'active_sessions': len(sessions),
            'sessions': sessions,
            'queued_sessions': forced,
            'pending_uploads': len(pending),
            'pending': pending,
            'spool_mb': round(self._pending_bytes_locked() / 1048576, 2),
            'uploaded': self.uploaded,
            'failed_attempts': self.failed_attempts,
            'dropped': self.dropped,
        }

    @staticmethod
    def _unlink(path: Optional[str]) -> None:
        if not path:
            return
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError:  # pragma: no cover
            pass
