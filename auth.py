"""Google Drive OAuth 2.0 최초 1회 인증 스크립트.
One-time Google Drive OAuth 2.0 setup script (creates token.json).

개인 Gmail Drive 는 서비스 계정에 저장 공간이 없으므로, 사용자 본인 계정으로
동의를 받아 token.json(refresh token 포함)을 만든다. 이후 중계기는 이 파일로
스스로 갱신하며 동작한다.

사용 예
  # 브라우저가 있는 PC에서
  python auth.py --credentials credentials.json --token token.json

  # 브라우저를 열 수 없는 서버에서 (URL 을 다른 기기에서 열고 code 를 붙여넣기)
  python auth.py --manual

발급한 token.json 은 서버의 /secrets/token.json 으로 복사한다.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import List, Optional
from urllib.parse import parse_qs, urlparse

from relay.config import Config, ConfigError
from relay.drive import DEFAULT_SCOPES, GoogleDriveClient


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Omi 중계기용 Google Drive OAuth 인증')
    parser.add_argument('--credentials', default=os.environ.get('CREDENTIALS_FILE', './credentials.json'),
                        help='Google Cloud Console 에서 받은 OAuth 클라이언트 JSON 경로')
    parser.add_argument('--token', default=os.environ.get('TOKEN_FILE', './token.json'),
                        help='저장할 토큰 파일 경로')
    parser.add_argument('--port', type=int, default=8765, help='로컬 리디렉션 포트')
    parser.add_argument('--manual', action='store_true',
                        help='브라우저를 열 수 없을 때: URL 을 직접 열고 결과 code 를 붙여넣기')
    parser.add_argument('--force', action='store_true', help='이미 토큰이 있어도 다시 인증')
    parser.add_argument('--scopes', default=os.environ.get('DRIVE_SCOPES', ' '.join(DEFAULT_SCOPES)),
                        help='공백/쉼표 구분 스코프 (기본: drive.file)')
    return parser.parse_args(argv)


def _extract_code(raw: str) -> str:
    text = (raw or '').strip().strip('"\'')
    if not text:
        raise SystemExit('code 가 비어 있습니다.')
    if 'code=' in text:
        parsed = urlparse(text)
        values = parse_qs(parsed.query).get('code')
        if values:
            return values[0]
    return text


def _save_token(token_path: str, credentials) -> None:
    directory = os.path.dirname(os.path.abspath(token_path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = f'{token_path}.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write(credentials.to_json())
    os.replace(tmp, token_path)
    try:
        os.chmod(token_path, 0o600)
    except OSError:
        pass


def _describe_user(client: GoogleDriveClient) -> None:
    try:
        about = client.service.about().get(fields='user(emailAddress,displayName)').execute(num_retries=2)
        user = about.get('user', {})
        print(f"  계정      : {user.get('emailAddress', '?')} ({user.get('displayName', '?')})")
    except Exception as exc:  # pragma: no cover - 네트워크 의존
        print(f'  계정 확인 실패: {exc}')
    try:
        folder_id = client.ensure_folder(['Omi'])
        print(f'  드라이브 폴더: 내 드라이브/Omi (id={folder_id})')
        print('                  → https://drive.google.com/drive/folders/' + folder_id)
    except Exception as exc:  # pragma: no cover
        print(f'  폴더 확인 실패: {exc}')
        print('  (권한은 받았지만 폴더를 확인하지 못했습니다. 나중에 중계기가 다시 시도합니다.)')


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    log = logging.getLogger('auth')

    scopes = [s for s in args.scopes.replace(',', ' ').split() if s]

    if not os.path.exists(args.credentials):
        print(f'[오류] OAuth 클라이언트 파일이 없습니다: {args.credentials}', file=sys.stderr)
        print('       Google Cloud Console → 사용자 인증 정보 → OAuth 클라이언트 ID 만들기(데스크톱 앱)', file=sys.stderr)
        print('       → JSON 다운로드 → credentials.json 으로 저장', file=sys.stderr)
        return 2

    cfg = Config.from_env()
    cfg.credentials_file = args.credentials
    cfg.token_file = args.token
    cfg.mock_gdrive = False

    if os.path.exists(args.token) and not args.force:
        print(f'이미 토큰 파일이 있습니다: {args.token}')
        try:
            client = GoogleDriveClient(cfg, log)
            client.check()
            _describe_user(client)
            print('정상 동작합니다. 다시 인증하려면 --force 를 붙이세요.')
            return 0
        except ConfigError as exc:
            print(f'저장된 토큰을 쓸 수 없습니다: {exc}')
            print('다시 인증을 진행합니다.')

    from google_auth_oauthlib.flow import InstalledAppFlow

    try:
        flow = InstalledAppFlow.from_client_secrets_file(args.credentials, scopes)
    except Exception as exc:
        print(f'[오류] 클라이언트 파일을 읽지 못했습니다: {exc}', file=sys.stderr)
        return 2

    credentials = None
    if args.manual:
        flow.redirect_uri = f'http://localhost:{args.port}/'
        auth_url, _state = flow.authorization_url(access_type='offline', prompt='consent',
                                                 include_granted_scopes='true')
        print('\n1) 아래 URL 을 브라우저(폰/노트북 어디든)에서 여세요.\n')
        print(auth_url)
        print('\n2) 본인 Google 계정으로 로그인 → 권한 허용')
        print(f'3) 브라우저가 http://localhost:{args.port}/?code=... 로 이동하며 "연결할 수 없음"이 떠도 정상입니다.')
        print('   주소창의 전체 URL(또는 code 값만)을 아래에 붙여넣으세요.\n')
        try:
            raw = input('리디렉션 URL 또는 code: ')
        except EOFError:
            print('[오류] 입력이 없습니다.', file=sys.stderr)
            return 2
        flow.fetch_token(code=_extract_code(raw))
        credentials = flow.credentials
    else:
        print(f'브라우저를 열어 Google 계정으로 로그인하세요 (포트 {args.port}).')
        credentials = flow.run_local_server(
            port=args.port,
            open_browser=False,
            access_type='offline',
            prompt='consent',
            authorization_prompt_message='아래 URL 을 브라우저에서 여세요:\n{url}',
            success_message='인증 완료. 이 창은 닫아도 됩니다.',
        )

    if credentials is None or not getattr(credentials, 'refresh_token', None):
        print('\n[경고] refresh token 이 없습니다. 중계기가 1시간 뒤 멈출 수 있습니다.', file=sys.stderr)
        print('       https://myaccount.google.com/permissions 에서 이 앱 접근을 삭제한 뒤 --force 로 다시 인증하세요.',
              file=sys.stderr)
    else:
        print('\nrefresh token 을 포함해 저장했습니다.')

    _save_token(args.token, credentials)
    print(f'  토큰 파일  : {os.path.abspath(args.token)}')

    try:
        client = GoogleDriveClient(cfg, log)
        client.check()
        _describe_user(client)
    except Exception as exc:
        print(f'[경고] 인증 후 확인 중 문제: {exc}')

    print('\n완료. 서버에서는 이 파일을 /secrets/token.json 으로 두고 컨테이너를 재시작하세요.')
    print('참고: OAuth 동의 화면이 "테스트" 상태이면 refresh token 이 7일마다 만료됩니다.')
    print('      "프로덕션" 상태로 게시(비민감 스코프 drive.file 은 심사 불필요)하면 만료되지 않습니다.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
