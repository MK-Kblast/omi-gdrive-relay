# secrets/ — Google OAuth 파일 두 개를 이 폴더에 둡니다.
#            Put the two Google OAuth files in this folder.

```
secrets/
├── credentials.json   # Google Cloud Console 에서 받은 OAuth 클라이언트(데스크톱 앱) JSON
│                      # OAuth client (desktop app) JSON from Google Cloud Console
└── token.json         # python auth.py 로 1회 발급한 토큰(refresh token 포함)
                       # Token issued once with python auth.py (includes a refresh token)
```

권한 / Permissions:

```bash
chmod 600 secrets/*.json
```

`docker-compose.yml` 이 이 폴더를 컨테이너의 `/secrets` 로 마운트하며,
쓰기 권한이 필요한 이유는 `token.json` 의 access token 을 자동으로 갱신해 덮어쓰기 때문입니다.

`docker-compose.yml` mounts this folder as `/secrets` in the container. It needs write access
because the access token in `token.json` is refreshed and rewritten automatically.

이 폴더의 JSON 은 절대 공개 저장소에 올리지 마세요. (`.gitignore` 에서 제외됨)
Never put the JSON files in this folder into a public repository. (They are excluded in `.gitignore`.)
