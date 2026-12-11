"""Google Drive 업로드 클라이언트 (실제 / MOCK 두 가지).
Google Drive upload client (real and mock).

실제 클라이언트는 OAuth 2.0 사용자 인증(credentials.json → token.json)을 쓴다.
서비스 계정은 개인 Gmail 드라이브에 저장 용량이 없어 쓸 수 없다.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import time
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .config import Config, ConfigError

FOLDER_MIME = 'application/vnd.google-apps.folder'
DEFAULT_SCOPES = ['https://www.googleapis.com/auth/drive.file']


@dataclass
class UploadResult:
    id: str
    name: str
    size: Optional[int] = None
    location: str = ''
    deduped: bool = False


def _quote(value: str) -> str:
    """Drive 쿼리 문자열용 이스케이프."""
    return str(value).replace('\\', '\\\\').replace("'", "\\'")


class DriveClient:
    """두 구현이 공유하는 인터페이스."""

    def upload(
        self,
        local_path: str,
        folder_parts: Sequence[str],
        name: str,
        mime_type: str,
        app_properties: Optional[Dict[str, str]] = None,
        dedupe_key: Optional[Tuple[str, str]] = None,
    ) -> UploadResult:
        raise NotImplementedError

    def upload_bytes(
        self,
        data: bytes,
        folder_parts: Sequence[str],
        name: str,
        mime_type: str,
        app_properties: Optional[Dict[str, str]] = None,
        dedupe_key: Optional[Tuple[str, str]] = None,
    ) -> UploadResult:
        raise NotImplementedError

    def check(self) -> bool:
        """자격 증명이 실제로 쓸 수 있는지 확인(헬스체크용)."""
        return True

    def describe(self) -> str:
        return 'drv'


class MockDriveClient(DriveClient):
    """MOCK_GDRIVE=true 일 때: 드라이브 폴더 구조 그대로 로컬에 저장한다."""

    def __init__(self, root_dir: str, logger: Optional[logging.Logger] = None):
        self.root_dir = os.path.abspath(root_dir)
        self.log = logger or logging.getLogger('relay.drive')
        self.uploads: List[Dict[str, Any]] = []
        self._index: Dict[Tuple[str, str], str] = {}
        os.makedirs(self.root_dir, exist_ok=True)

    def describe(self) -> str:
        return 'mock'

    def _target_dir(self, folder_parts: Sequence[str]) -> str:
        safe_parts = [p for p in folder_parts if p not in ('', '.', '..')]
        path = os.path.join(self.root_dir, *safe_parts)
        os.makedirs(path, exist_ok=True)
        return path

    @staticmethod
    def _unique_target(target_dir: str, name: str) -> str:
        """같은 이름이 이미 있으면 -2, -3 … 을 붙여 덮어쓰지 않는다."""
        target = os.path.join(target_dir, name)
        if not os.path.exists(target):
            return target
        stem, ext = os.path.splitext(name)
        index = 2
        while True:
            candidate = os.path.join(target_dir, f'{stem}-{index}{ext}')
            if not os.path.exists(candidate):
                return candidate
            index += 1

    def _dedupe_hit(self, dedupe_key: Optional[Tuple[str, str]], target: str) -> Optional[str]:
        if not dedupe_key:
            return None
        if dedupe_key in self._index:
            existing = self._index[dedupe_key]
            if os.path.exists(existing):
                return existing
            self._index.pop(dedupe_key, None)
        if os.path.exists(target):
            self._index[dedupe_key] = target
            return target
        return None

    def upload(self, local_path, folder_parts, name, mime_type, app_properties=None, dedupe_key=None):
        target_dir = self._target_dir(folder_parts)
        hit = self._dedupe_hit(dedupe_key, os.path.join(target_dir, name))
        if hit:
            self.log.info('[MOCK] 중복 건너뜀: %s', hit)
            return UploadResult(id=f'mock:{os.path.relpath(hit, self.root_dir)}', name=os.path.basename(hit),
                                size=os.path.getsize(hit), location=hit, deduped=True)
        target = self._unique_target(target_dir, name)
        shutil.copyfile(local_path, target)
        if dedupe_key:
            self._index[dedupe_key] = target
        size = os.path.getsize(target)
        rel = os.path.relpath(target, self.root_dir)
        self.uploads.append({'path': rel, 'bytes': size, 'mime': mime_type,
                             'app_properties': dict(app_properties or {})})
        self.log.info('[MOCK] 저장: %s (%d bytes)', rel, size)
        return UploadResult(id=f'mock:{rel}', name=name, size=size, location=target)

    def upload_bytes(self, data, folder_parts, name, mime_type, app_properties=None, dedupe_key=None):
        target_dir = self._target_dir(folder_parts)
        hit = self._dedupe_hit(dedupe_key, os.path.join(target_dir, name))
        if hit:
            self.log.info('[MOCK] 중복 건너뜀: %s', hit)
            return UploadResult(id=f'mock:{os.path.relpath(hit, self.root_dir)}', name=os.path.basename(hit),
                                size=os.path.getsize(hit), location=hit, deduped=True)
        target = self._unique_target(target_dir, name)
        with open(target, 'wb') as fh:
            fh.write(data)
        if dedupe_key:
            self._index[dedupe_key] = target
        rel = os.path.relpath(target, self.root_dir)
        self.uploads.append({'path': rel, 'bytes': len(data), 'mime': mime_type,
                             'app_properties': dict(app_properties or {})})
        self.log.info('[MOCK] 저장: %s (%d bytes)', rel, len(data))
        return UploadResult(id=f'mock:{rel}', name=name, size=len(data), location=target)


class GoogleDriveClient(DriveClient):
    """OAuth 2.0 사용자 자격 증명으로 동작하는 실제 드라이브 클라이언트."""

    def __init__(self, cfg: Config, logger: Optional[logging.Logger] = None):
        self.cfg = cfg
        self.log = logger or logging.getLogger('relay.drive')
        self._service_obj = None
        self._creds = None
        self._folder_cache: Dict[str, str] = {}
        self._dedupe_cache: Dict[Tuple[str, str], str] = {}

    def describe(self) -> str:
        return f'drive({os.path.basename(self.cfg.token_file)})'

    # ---------- 인증 ----------
    @property
    def scopes(self) -> List[str]:
        raw = (self.cfg.drive_scopes or '').replace(',', ' ').split()
        return raw or list(DEFAULT_SCOPES)

    def _load_credentials(self):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        if not os.path.exists(self.cfg.credentials_file):
            raise ConfigError(
                f'Google OAuth 클라이언트 파일이 없습니다: {self.cfg.credentials_file}\n'
                'Google Cloud Console 에서 OAuth 클라이언트(데스크톱 앱)를 만들어 내려받은 JSON 을 두세요.'
            )
        if not os.path.exists(self.cfg.token_file):
            raise ConfigError(
                f'토큰 파일이 없습니다: {self.cfg.token_file}\n'
                '먼저 `python auth.py` 로 1회 인증해 token.json 을 만들어 주세요.'
            )
        creds = Credentials.from_authorized_user_file(self.cfg.token_file, self.scopes)
        if not creds.valid:
            if creds.expired and creds.refresh_token:
                try:
                    creds.refresh(Request())
                except Exception as exc:  # RefreshError 포함
                    raise ConfigError(
                        f'저장된 토큰을 갱신하지 못했습니다({exc}). `python auth.py` 로 다시 인증하거나, '
                        'OAuth 동의 화면이 "테스트" 상태라면 7일마다 refresh token 이 만료됩니다. '
                        '"프로덕션" 상태로 게시하면 만료되지 않습니다.'
                    ) from exc
                self._save_credentials(creds)
            else:
                raise ConfigError(
                    '토큰이 만료되었고 refresh token 이 없습니다. `python auth.py` 로 다시 인증해 주세요.'
                )
        return creds

    def _save_credentials(self, creds) -> None:
        path = self.cfg.token_file
        tmp = f'{path}.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as fh:
                fh.write(creds.to_json())
            os.replace(tmp, path)
            try:
                os.chmod(path, 0o600)
            except OSError:  # pragma: no cover
                pass
        except OSError as exc:  # 읽기 전용 마운트 등
            self.log.warning('token.json 저장 실패(읽기 전용?): %s', exc)

    @property
    def service(self):
        if self._service_obj is None:
            from googleapiclient.discovery import build

            self._creds = self._load_credentials()
            self._service_obj = build('drive', 'v3', credentials=self._creds,
                                      cache_discovery=False, static_discovery=False)
        return self._service_obj

    def check(self) -> bool:
        try:
            self.service.about().get(fields='user').execute(num_retries=1)
            return True
        except Exception as exc:
            self.log.warning('드라이브 연결 확인 실패: %s', exc)
            return False

    # ---------- 폴더 ----------
    def _find_folder(self, parent_id: str, name: str) -> Optional[str]:
        q = (f"name = '{_quote(name)}' and mimeType = '{FOLDER_MIME}' "
             f"and '{_quote(parent_id)}' in parents and trashed = false")
        resp = self.service.files().list(
            q=q, spaces='drive', fields='files(id,name)', pageSize=10,
            includeItemsFromAllDrives=False, supportsAllDrives=False,
        ).execute(num_retries=self.cfg.upload_attempts)
        files = resp.get('files', [])
        return files[0]['id'] if files else None

    def _create_folder(self, parent_id: str, name: str) -> str:
        body = {'name': name, 'mimeType': FOLDER_MIME, 'parents': [parent_id]}
        created = self.service.files().create(
            body=body, fields='id', supportsAllDrives=False,
        ).execute(num_retries=self.cfg.upload_attempts)
        return created['id']

    def ensure_folder(self, folder_parts: Sequence[str]) -> str:
        parent = 'root'
        for index, part in enumerate(folder_parts):
            key = '/'.join(folder_parts[:index + 1])
            if key in self._folder_cache:
                parent = self._folder_cache[key]
                continue
            folder_id = self._find_folder(parent, part) or self._create_folder(parent, part)
            self._folder_cache[key] = folder_id
            parent = folder_id
        return parent

    # ---------- 중복 확인 ----------
    def _find_by_property(self, key: str, value: str) -> Optional[Dict[str, Any]]:
        q = (f"appProperties has {{ key='{_quote(key)}' and value='{_quote(value)}' }} "
             'and trashed = false')
        resp = self.service.files().list(
            q=q, spaces='drive', fields='files(id,name,size,webViewLink)', pageSize=5,
            includeItemsFromAllDrives=False, supportsAllDrives=False,
        ).execute(num_retries=self.cfg.upload_attempts)
        files = resp.get('files', [])
        return files[0] if files else None

    def _dedupe_lookup(self, dedupe_key: Optional[Tuple[str, str]]) -> Optional[UploadResult]:
        if not dedupe_key:
            return None
        cached = self._dedupe_cache.get(dedupe_key)
        if cached:
            return UploadResult(id=cached, name='', deduped=True)
        found = self._find_by_property(*dedupe_key)
        if not found:
            return None
        self._dedupe_cache[dedupe_key] = found['id']
        return UploadResult(id=found['id'], name=found.get('name', ''),
                            size=int(found['size']) if found.get('size') else None,
                            location=found.get('webViewLink', ''), deduped=True)

    # ---------- 업로드 ----------
    def _create_with_media(self, folder_id: str, name: str, media, app_properties) -> Dict[str, Any]:
        body: Dict[str, Any] = {'name': name, 'parents': [folder_id]}
        if app_properties:
            body['appProperties'] = {k: str(v) for k, v in app_properties.items()}
        request = self.service.files().create(
            body=body, media_body=media, fields='id,name,size,webViewLink',
            supportsAllDrives=False,
        )
        return request.execute(num_retries=self.cfg.upload_attempts)

    def _with_retries(self, fn):
        attempts = max(1, self.cfg.upload_attempts)
        last_exc = None
        for attempt in range(1, attempts + 1):
            try:
                return fn()
            except Exception as exc:  # HttpError, TransportError 등
                last_exc = exc
                status = getattr(getattr(exc, 'resp', None), 'status', None)
                retryable = status is None or status in (408, 429, 500, 502, 503, 504)
                self.log.warning('드라이브 업로드 실패(%d/%d, status=%s): %s', attempt, attempts, status, exc)
                if not retryable or attempt == attempts:
                    break
                time.sleep(min(4.0, 0.5 * (2 ** (attempt - 1))))
        raise last_exc  # type: ignore[misc]

    def upload(self, local_path, folder_parts, name, mime_type, app_properties=None, dedupe_key=None):
        from googleapiclient.http import MediaFileUpload

        deduped = self._dedupe_lookup(dedupe_key)
        if deduped:
            self.log.info('이미 올라간 파일이라 건너뜀: %s', name)
            return deduped
        folder_id = self.ensure_folder(folder_parts)
        size = os.path.getsize(local_path)
        result = self._with_retries(lambda: self._create_with_media(
            folder_id, name,
            MediaFileUpload(local_path, mimetype=mime_type, resumable=size > 5 * 1024 * 1024,
                            chunksize=4 * 1024 * 1024),
            app_properties,
        ))
        if dedupe_key:
            self._dedupe_cache[dedupe_key] = result['id']
        return UploadResult(id=result['id'], name=result.get('name', name),
                            size=int(result['size']) if result.get('size') else size,
                            location=result.get('webViewLink', ''))

    def upload_bytes(self, data, folder_parts, name, mime_type, app_properties=None, dedupe_key=None):
        from googleapiclient.http import MediaIoBaseUpload

        deduped = self._dedupe_lookup(dedupe_key)
        if deduped:
            self.log.info('이미 올라간 파일이라 건너뜀: %s', name)
            return deduped
        folder_id = self.ensure_folder(folder_parts)
        result = self._with_retries(lambda: self._create_with_media(
            folder_id, name,
            MediaIoBaseUpload(io.BytesIO(data), mimetype=mime_type, resumable=False),
            app_properties,
        ))
        if dedupe_key:
            self._dedupe_cache[dedupe_key] = result['id']
        return UploadResult(id=result['id'], name=result.get('name', name),
                            size=len(data), location=result.get('webViewLink', ''))


def build_drive_client(cfg: Config, logger: Optional[logging.Logger] = None) -> DriveClient:
    """설정에 따라 MOCK 또는 실제 클라이언트를 만든다(실제는 기동 시 자격 증명 확인)."""
    log = logger or logging.getLogger('relay.drive')
    if cfg.mock_gdrive:
        log.warning('MOCK_GDRIVE=true — 드라이브 대신 %s 에 저장합니다.', cfg.mock_dir)
        return MockDriveClient(cfg.mock_dir, log)
    client = GoogleDriveClient(cfg, log)
    # 기동 시점에 자격 증명 문제를 바로 드러낸다(조용히 데이터를 잃는 것보다 낫다).
    client._load_credentials()  # noqa: SLF001 - 팩토리 내부 확인
    log.info('Google Drive 자격 증명 확인 완료 (%s)', cfg.token_file)
    return client
