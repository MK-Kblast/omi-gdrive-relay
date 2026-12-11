# Omi → Google Drive 중계기 (omi-gdrive-relay)

> **English summary** — A tiny self-hosted webhook relay that receives live audio (PCM16) and
> conversation transcripts from an [Omi](https://www.omi.me/) wearable/app and uploads them straight
> to *your own* Google Drive (`Omi/Audio/YYYY-MM-DD/*.wav`, `Omi/Transcripts/YYYY-MM-DD/*.md`).
> Nothing is kept on the server after upload. Runs in Docker with tight CPU/memory limits, uses the
> minimal `drive.file` OAuth scope, and protects the webhook with a path token.
> Setup: create an OAuth desktop client → `python auth.py` → put `credentials.json`/`token.json` in
> `secrets/` → `cp .env.example .env` → `docker compose up -d --build` → expose via Cloudflare Tunnel →
> register the two webhook URLs in Omi Developer Settings. Docs below are in Korean.

> 이 프로젝트는 개인이 만든 비공식 도구이며 Omi(Based Hardware)와 관계가 없습니다.
> 녹음·전사본에는 다른 사람의 목소리와 대화가 담길 수 있으니, 사용하는 곳의 법과 상대방 동의를 꼭 확인하세요.

Omi(웨어러블·앱)에서 나오는 **오디오와 대화 전사본**을 곧바로 내 Google Drive로 보내는
초경량 웹훅 서버입니다. 미니 PC·라즈베리파이 같은 저사양 홈서버에서 기존 서비스에 부담을 주지 않도록
메모리·CPU·로그·디스크 사용을 명시적으로 제한했습니다.

```
   Omi 기기/앱 ──실시간 PCM16──▶ POST /webhook/audio-bytes ─┐
   Omi 서버   ──대화 완료 JSON─▶ POST /webhook/conversation ─┤
                                                             ▼
                                     스풀(임시 파일) → 업로드 → **즉시 삭제**
                                                             │
                                            Google Drive: 내 드라이브/
                                              Omi/Audio/YYYY-MM-DD/*.wav
                                              Omi/Transcripts/YYYY-MM-DD/*.md
```

- 서버에는 녹음·전사본을 **쌓아두지 않습니다.** 오디오는 업로드가 끝나는 순간 임시 파일을 지웁니다.
- 오디오는 무음(청크 끊김) 타임아웃 또는 최대 길이에 도달하면 한 파일로 마무리합니다.
- 업로드에 실패하면 오디오를 지우지 않고 스풀에 보관했다가 자동 재시도합니다.

---

## 0. 먼저 알아 둘 것 (기대치 정리)

| 항목 | 사실 |
| --- | --- |
| **적용 범위** | Omi 웹훅은 **설정한 이후 새로 녹음되는 분량**부터 전송됩니다. 앱에 이미 쌓여 있는 **과거 녹음을 소급해서 올려 주지는 않습니다.** |
| **오디오** | Omi의 "Audio Bytes" 웹훅은 **실시간 청취(live listen) 세션에서만** 동작합니다. 기기에 저장했다가 나중에 업로드된 녹음은 이 웹훅으로 재생되지 않습니다. |
| **전사본** | 대화가 끝나고 Omi가 메모리(요약)를 만들 때 1회 전송됩니다. 아주 짧아서 버려진(`discarded`) 대화는 기본적으로 올리지 않습니다. |
| **개인 Gmail 드라이브** | 서비스 계정(Service Account)은 저장 용량이 없어 업로드가 거부됩니다. 그래서 이 중계기는 **OAuth 2.0 사용자 인증**(`credentials.json` → `token.json`)을 씁니다. |
| **파일 형식** | 오디오는 기본 WAV(16kHz·모노·PCM16). `AUDIO_FORMAT=mp3` + ffmpeg 를 켜면 MP3(기본 64kbps)로 올려 용량을 약 1/4로 줄입니다. |

---

## 1. 요구 사항

- Docker + Docker Compose v2 (`docker compose` 명령)
- Google 계정(Drive 사용) — 무료 15GB 안에서 동작
- 외부에서 접근 가능한 HTTPS 주소 — Cloudflare Tunnel(무료) 기준으로 설명
- 자원 사용(기본값): 메모리 **256MB 상한**, CPU **0.4 코어 상한**, 이미지 약 150MB(+ffmpeg 시 230MB),
  스풀 디스크 최대 `MAX_PENDING_MB`(기본 128MB, 업로드 후 즉시 비워짐)

---

## 2. 설치 순서 (요약)

1. Google Cloud Console 에서 OAuth 클라이언트(데스크톱 앱)를 만들고 `credentials.json` 을 받는다.
2. 브라우저가 있는 PC에서 `python auth.py` → `token.json` 생성.
3. 두 파일을 서버 `omi-gdrive-relay/secrets/` 에 넣고 `.env` 를 채운다.
4. `docker compose up -d --build`
5. Cloudflare Tunnel 로 `http://127.0.0.1:8080` 을 HTTPS 주소로 노출.
6. Omi 앱 → 설정 → Developer Mode → 웹훅 두 개 등록.

---

## 3. Google Cloud Console — OAuth 설정 (1회)

1. <https://console.cloud.google.com/> 접속 → 상단에서 **프로젝트 만들기**(예: `omi-drive-relay`).
2. **API 및 서비스 → 라이브러리** → `Google Drive API` 검색 → **사용 설정**.
3. **API 및 서비스 → OAuth 동의 화면**
   - User Type: **외부(External)** → 만들기
   - 앱 이름: `omi-drive-relay`, 사용자 지원 이메일: 본인 메일, 개발자 연락처: 본인 메일 → 저장
   - **범위(Scopes)** → 범위 추가 → `.../auth/drive.file` 추가
     (`drive.file` = 이 앱이 직접 만든 파일만 접근. 최소 권한이라 Google 심사가 필요 없습니다.)
   - **테스트 사용자** → 본인 Gmail 추가
4. **중요 — 게시 상태**: 좌측 "게시" 또는 OAuth 동의 화면 상단의 **앱 게시(PUBLISH APP)** 를 눌러
   상태를 **"프로덕션"** 으로 바꿉니다.
   - `drive.file` 은 비민감 범위라 심사 없이 게시됩니다.
   - **"테스트" 상태로 두면 refresh token 이 7일마다 만료되어 매주 다시 인증해야 합니다.**
5. **API 및 서비스 → 사용자 인증 정보 → 사용자 인증 정보 만들기 → OAuth 클라이언트 ID**
   - 애플리케이션 유형: **데스크톱 앱**
   - 만들기 → **JSON 다운로드** → 파일 이름을 `credentials.json` 으로 바꿔 보관

> 이미 `credentials.json` 이 있고 토큰만 새로 받으면 되는 경우 3~5단계는 건너뜁니다.

---

## 4. `token.json` 1회 발급 (`auth.py`)

`auth.py` 는 브라우저에서 동의를 받아 refresh token 이 담긴 `token.json` 을 만듭니다.

### 4-1. 브라우저가 있는 PC에서 — 가장 간단

```bash
cd omi-gdrive-relay
python3 -m venv .venv && source .venv/bin/activate     # 선택
pip install -r requirements.txt                        # google-auth-oauthlib 등

python auth.py --credentials credentials.json --token token.json
```

- 안내되는 URL 을 브라우저에서 열고, **본인 Google 계정**으로 로그인 → 권한 허용
  (여러 계정에 로그인돼 있으면 오른쪽 위에서 계정을 꼭 확인하세요)
- 끝나면 계정 주소, `Omi` 폴더 id, `https://drive.google.com/drive/folders/...` 링크가 출력됩니다.
- `token.json` 이 생깁니다.

### 4-2. 브라우저를 열 수 없는 서버에서 (수동 모드)

```bash
python3 auth.py --manual
```

출력된 URL 을 폰이나 노트북 브라우저에서 열고 동의하면
`http://localhost:8765/?code=...` 로 이동하며 "사이트에 연결할 수 없음"이 뜹니다(정상).
**주소창의 전체 URL(또는 `code` 값)을 복사해 터미널에 붙여넣으면** 토큰이 발급됩니다.

### 4-3. 서버로 복사

```bash
# 서버의 프로젝트 폴더에서
mkdir -p secrets
scp credentials.json token.json  <사용자>@<서버주소>:~/omi-gdrive-relay/secrets/
chmod 600 secrets/*.json
```

`token.json` 에는 refresh token 이 들어 있으므로 **절대 공개 저장소에 올리지 마세요.**
(`.gitignore` 에 이미 포함되어 있습니다.)

---

## 5. 설정 파일 `.env`

```bash
cp .env.example .env
```

가장 중요한 세 가지:

```ini
# 1) 외부인이 아무 파일이나 올리지 못하게 하는 토큰 (길고 무작위)
WEBHOOK_TOKEN=여기에-길고-무작위인-문자열

# 2) 인증 파일 위치 (컨테이너 안 경로, docker-compose 가 ./secrets 를 /secrets 로 마운트)
CREDENTIALS_FILE=/secrets/credentials.json
TOKEN_FILE=/secrets/token.json

# 3) 오디오 마감 규칙
AUDIO_FLUSH_IDLE_SEC=60      # 마지막 청크 후 60초 조용하면 한 파일로 마감
AUDIO_MAX_SEC=1800           # 한 파일 최대 30분
AUDIO_FORMAT=wav             # wav | mp3
```

> 토큰 만들기: `openssl rand -hex 24`

전체 항목은 [7. 환경 변수](#7-환경-변수-전체) 참고.

---

## 6. 실행

```bash
cd omi-gdrive-relay
docker compose up -d --build
docker compose logs -f --tail=50      # 로그 확인 (Ctrl+C 로 빠져나와도 컨테이너는 계속 실행)
```

정상 기동 로그 예:

```
INFO relay: omi-gdrive-relay v1.0.0 기동 (mock=False, tz=Asia/Seoul, idle=60s, max=1800s, format=wav)
INFO relay: Google Drive 자격 증명 확인 완료 (/secrets/token.json)
INFO relay: 마감 검사 스레드 시작 (5.0s 주기)
```

헬스체크:

```bash
curl -s http://127.0.0.1:8080/health | python3 -m json.tool
curl -s "http://127.0.0.1:8080/health?check=1" | python3 -m json.tool   # 드라이브 실제 연결까지 확인
```

컨테이너는 `127.0.0.1:8080` 에만 바인딩됩니다(외부에 직접 열리지 않음). 터널이 같은 호스트에서 붙습니다.

### MP3 로 저장하고 싶다면

`docker-compose.yml` 의 빌드 인자를 바꾸고 다시 빌드합니다.

```yaml
    build:
      context: .
      args:
        WITH_FFMPEG: "true"
```

```bash
# .env
AUDIO_FORMAT=mp3
AUDIO_MP3_BITRATE=64k
```
```bash
docker compose up -d --build
```

---

## 7. Cloudflare Tunnel — 외부 HTTPS 주소 만들기

Omi 는 **HTTPS 공인 주소**로만 웹훅을 보냅니다. 공유기 포트를 열지 않고 터널로 연결합니다.

### 7-1. 임시 주소로 빨리 테스트 (Quick Tunnel)

```bash
docker run -d --name omi-cf-tunnel --restart unless-stopped --network host \
  cloudflare/cloudflared:latest tunnel --url http://127.0.0.1:8080

docker logs omi-cf-tunnel 2>&1 | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com'
```

출력된 `https://<무작위>.trycloudflare.com` 이 중계기 주소입니다. **컨테이너를 재시작하면 주소가
바뀌므로** Omi 앱의 웹훅 URL 도 다시 넣어야 합니다. 테스트용으로만 쓰세요.

### 7-2. 고정 주소 (도메인이 있을 때 — 권장)

`example.com` 같은 본인 도메인이 Cloudflare 에 있으면 고정 주소를 쓸 수 있습니다.

```bash
# 1) Cloudflare 로그인 (브라우저 열림)
cloudflared tunnel login

# 2) 터널 생성 (이름: omi-relay) → 자격 증명 파일 생성
cloudflared tunnel create omi-relay

# 3) 도메인 연결
cloudflared tunnel route dns omi-relay omi.example.com
```

`~/.cloudflared/config.yml`:

```yaml
tunnel: omi-relay
credentials-file: /home/<사용자>/.cloudflared/<터널ID>.json

ingress:
  - hostname: omi.example.com
    service: http://127.0.0.1:8080
  - service: http_status:404
```

```bash
cloudflared tunnel run omi-relay
# 서비스로 등록하려면
sudo cloudflared service install
```

이제 `https://omi.example.com/health` 가 200 을 돌려주면 준비 완료입니다.

> 터널을 Docker 로 돌린다면 `--network host` 로 실행해야 `127.0.0.1:8080` 에 닿습니다.

---

## 8. Omi 앱에 웹훅 등록

Omi 앱(아이폰) → **Settings → Developer Mode 켜기 → Developer Settings**

| 항목 | 넣을 값 |
| --- | --- |
| **Audio Bytes Webhook** | `https://<주소>/hook/<WEBHOOK_TOKEN>/webhook/audio-bytes,10` |
| **Memory Creation Webhook** (Conversation Events) | `https://<주소>/hook/<WEBHOOK_TOKEN>/webhook/conversation` |

- 뒤의 `,10` 은 "10초마다 오디오 청크를 보내라"는 뜻입니다. (5~10초 권장)
  **쉼표와 숫자까지 정확히** 넣어야 합니다.
- 토큰을 URL **경로**에 넣는 이유: Omi 가 URL 뒤에 `?sample_rate=16000&uid=...` 를 자동으로
  덧붙이기 때문입니다. 경로형이면 그때도 인증이 깨지지 않습니다.
  (`?token=...` 쿼리와 `X-Webhook-Token` 헤더도 지원합니다.)
- `WEBHOOK_TOKEN` 을 비워 두면 검증하지 않습니다. 공개 터널에서는 반드시 채우세요.

### 8-1. 등록 확인

1. **대화 웹훅**: Omi 앱에서 아무 메모리를 열고 **⋮ → Developer Tools → Trigger webhook with existing data**
   → 몇 초 안에 드라이브 `Omi/Transcripts/<날짜>/` 에 `.md` 파일이 생기면 성공.
2. **오디오 웹훅**: Omi 기기를 착용하고 말을 한 뒤 60초 정도 기다리면
   `Omi/Audio/<날짜>/` 에 `.wav` 가 생깁니다.
   (기기 없이도 아래 curl 로 확인할 수 있습니다.)

### 8-2. curl 로 직접 확인

```bash
TOKEN=여기에-WEBHOOK_TOKEN
BASE=https://omi.example.com

# 1) 오디오 3초(16kHz 모노 PCM16) 보내기
python3 - <<'PY' > /tmp/test.pcm
import struct, sys
sys.stdout.buffer.write(b''.join(struct.pack('<h', (i % 20000) - 10000) for i in range(16000 * 3)))
PY
curl -s -X POST --data-binary @/tmp/test.pcm \
     -H 'Content-Type: application/octet-stream' \
     "$BASE/hook/$TOKEN/webhook/audio-bytes?sample_rate=16000&uid=curl-test"
# → {"status":"ok",...} , 60초 뒤 드라이브에 wav 등장

# 2) 대화 하나 보내기
curl -s -X POST -H 'Content-Type: application/json' \
     --data @tests/sample_memory.json \
     "$BASE/hook/$TOKEN/webhook/conversation?uid=curl-test"
# → {"status":"ok","file":"...md","folder":"Omi/Transcripts/2024-07-22",...}
```

---

## 9. 동작 방식

### 9-1. 오디오

1. Omi 가 `POST /webhook/audio-bytes?sample_rate=16000&uid=...` 로 raw PCM16(모노, 2바이트/샘플)을 보냅니다.
2. 중계기는 그 바이트를 **스풀 파일에 바로 append** 하고 200 을 즉시 돌려줍니다(기기 지연 없음).
3. 다음 중 하나가 되면 마무리합니다.
   - **무음/비활성**: 마지막 청크 후 `AUDIO_FLUSH_IDLE_SEC`(기본 60초) 동안 새 청크가 없음
   - **최대 길이**: `AUDIO_MAX_SEC`(기본 1800초 = 30분) 도달
   - **디스크 보호**: 스풀 총량이 `MAX_PENDING_MB` 초과
4. PCM 에 WAV 헤더를 붙여 `.wav` 로 만들고(청크 복사, 메모리 상수) **PCM 은 즉시 삭제**,
   Drive 업로드 성공 후 **WAV 도 즉시 삭제**합니다.
5. 업로드 실패 시: 3회 즉시 재시도 → 그래도 실패하면 `스풀/pending/` 에 보관하고
   `PENDING_RETRY_SEC`(기본 300초)부터 지수 백오프로 계속 재시도합니다. 파일은 지워지지 않습니다.

파일명: `omi_YYYYMMDD-HHMMSS-mmm_<uid8>.wav` (예: `omi_20261128-211629-248_smoke-us.wav`)
폴더: `Omi/Audio/YYYY-MM-DD/` (세션 **시작** 시각 기준, `TZ_NAME` 시간대)

### 9-2. 대화 전사본

Omi 의 `Memory Creation`(Conversation Events) 페이로드를 받아 다음을 담은 Markdown 을 만듭니다.

- YAML 머리말: `title`, `omi_conversation_id`, `started_at`, `finished_at`, `duration_seconds`,
  `category`, `omi_folder`, `language`, `speakers`, `omi_uid`
- 요약 표(시작·종료·길이·분류·화자·구간 수)와 한줄 요약(`gist`)
- `## 개요` (= `structured.overview`)
- `## 정리 노트` (= `structured.sections`, 자유 형식 노트)
- `## 인사이트` (= `structured.insights`, 하이라이트 역할)
- `## 할 일` (= `action_items`, 체크박스 + 담당/마감)
- `## 캘린더 일정` (= `events`)
- `## 참석자`
- `## 전체 전사` — 화자별로 묶고 `[00:10]` 형식 타임스탬프

화자 표기는 `speaker_name` → `is_user`(나) → `speaker_id`(화자 N) → `speaker`(`SPEAKER_0x`) 순으로 해석하며,
`speakerId`/`speakerName` 같은 옛 표기도 받아들입니다. 전사 구간의 시각이 epoch 초로 오는 경우
(가져오기·병합 대화) 대화 시작 시각을 빼서 상대 시각으로 바꿉니다.

같은 대화가 재전송되면(네트워크 재시도) `omi_conversation_id` 로 중복을 확인해 **한 번만** 올립니다
(`DEDUPE_TRANSCRIPTS=true`).

### 9-3. 드라이브 구조

```
내 드라이브/
└── Omi/
    ├── Audio/
    │   └── 2026-11-28/
    │       └── omi_20261128-211629-248_smoke-us.wav
    └── Transcripts/
        └── 2026-11-28/
            └── 20261128-211629_회의 제목.md
```

업로드한 파일에는 `appProperties`(`omi_kind`, `omi_conversation_id`, `omi_uid`, `omi_started_at` …)가
붙어 있어 나중에 검색·분류에 쓸 수 있습니다.

### 9-4. 재시작 안전성

- 처리 도중 컨테이너가 죽어 남은 `.pcm` 은 다음 기동 때 WAV 로 복구해 업로드 대기열에 넣습니다.
- `스풀/pending/*.wav` + 사이드카 `.json` 도 기동 시 자동으로 다시 올립니다.
- 6시간이 지난 고아 스풀 파일은 디스크 보호를 위해 정리합니다.

---

## 10. 보안

- `WEBHOOK_TOKEN` 검증: 경로(`/hook/<토큰>/...`) · 쿼리(`?token=`) · 헤더(`X-Webhook-Token`) 지원.
  비교는 `hmac.compare_digest`(타이밍 공격 방지).
- Drive 권한은 **`drive.file`** — 이 앱이 만든 파일만 다룹니다. 사용자의 다른 파일은 보이지 않습니다.
- `token.json` 은 `secrets/` 에 두고 커밋하지 마세요(`.gitignore` 포함). `auth.py` 는 0600 으로 저장합니다.
- 컨테이너: 비루트 사용자(uid 10001), `read_only` 루트 파일시스템, `no-new-privileges`, 포트는 로컬만.
- 헬스체크(`/health`)는 토큰 없이 열려 있지만 파일 목록이나 개인정보는 담지 않습니다.

---

## 11. 운영 · 문제 해결

| 증상 | 원인/해결 |
| --- | --- |
| 기동 직후 컨테이너가 계속 재시작 | `docker compose logs --tail=100 omi-gdrive-relay` 확인. 대개 `credentials.json`/`token.json` 경로 문제 또는 refresh token 만료. `python auth.py --force` 로 재인증. |
| 로그에 `invalid_grant` / `RefreshError` | 동의 화면이 "테스트" 상태여서 7일 만료, 또는 비밀번호 변경·권한 삭제. 앱을 "프로덕션"으로 게시 후 재인증. |
| 오디오가 안 올라옴 | ① Omi Developer Settings 의 Audio Bytes URL 에 `,10` 이 붙었는지 ② 말을 한 뒤 `AUDIO_FLUSH_IDLE_SEC`(60초) 이상 기다렸는지 ③ `/health` 의 `audio.active_sessions` 가 1 이상인지 ④ **과거 녹음은 전송되지 않습니다(실시간 세션만)** |
| 전사본이 안 올라옴 | Omi 앱 → 메모리 → ⋮ → Developer Tools → *Trigger webhook with existing data* 로 수동 전송해 확인. `discarded: true` 인 빈 대화는 기본적으로 건너뜁니다. |
| `401 unauthorized` | 토큰이 다르거나 Omi 가 URL 을 변형했을 수 있음. **경로형 토큰**을 쓰세요. |
| `502 drive upload failed` | Drive 용량 초과/네트워크. 오디오는 스풀에 보관되어 자동 재시도됩니다. |
| 디스크가 계속 참 | `curl /health` 의 `audio.spool_mb`, `pending_uploads` 확인. 실패 파일이 쌓였으면 로그의 `대기열` 메시지 확인. |
| CPU/메모리 상승 | `docker stats omi-gdrive-relay`. 기본 상한 256MB/0.4코어를 넘지 않습니다. MP3 변환은 CPU 를 쓰므로 필요할 때만 켜세요. |
| 같은 대화가 두 번 올라감 | `DEDUPE_TRANSCRIPTS=true` 인지 확인. 오디오는 세션마다 새 파일이라 정상입니다. |

자주 쓰는 명령:

```bash
docker compose ps
docker compose logs -f --tail=100
docker compose restart
docker compose down            # 중지 (스풀 볼륨은 남음)
docker stats --no-stream omi-gdrive-relay
curl -s http://127.0.0.1:8080/health | python3 -m json.tool
```

---

## 12. 개발 · 테스트

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt

python -m py_compile app.py auth.py relay/*.py
python -m pytest -q
```

테스트는 실제 Google 드라이브를 쓰지 않습니다(`MOCK_GDRIVE=true`, 임시 폴더에 기록).
검증 항목: 청크 버퍼링 → WAV 생성(헤더·샘플레이트·원본 바이트 일치) → 업로드 → **임시파일 0개**,
무음 타임아웃/최대 길이 분할, 샘플레이트 변경, MP3 경로(가짜 ffmpeg), 업로드 실패 시 보존·재시도,
디스크 보호, 재시작 복구, Markdown 생성(요약·할일·일정·전사·화자 표기 변형), 토큰 검증(쿼리/헤더/경로),
헬스체크, 설정 검증.

브라우저 없이 전체 흐름을 눈으로 확인하려면:

```bash
MOCK_GDRIVE=true MOCK_GDRIVE_DIR=./mock-drive SPOOL_DIR=./spool \
AUDIO_FLUSH_IDLE_SEC=5 WEBHOOK_TOKEN=dev python app.py
# 다른 터미널에서 위 8-2 의 curl 예시 실행 → ./mock-drive 아래에 파일 생성 확인
```

---

## 13. API

| 메서드 | 경로 | 설명 |
| --- | --- | --- |
| POST | `/webhook/audio-bytes?sample_rate=16000&uid=...` | raw PCM16(octet-stream) 수신. 즉시 200. |
| POST | `/webhook/conversation?uid=...` | 대화 JSON → Markdown → Drive |
| POST | `/webhook/memory` | 위와 동일(별칭) |
| GET | `/health` | 상태·스풀·설정 요약 (`?check=1` 이면 드라이브 연결 확인) |
| GET | `/` | 엔드포인트 목록 |

토큰을 켠 경우 위 POST 경로 앞에 `/hook/<토큰>` 을 붙이거나 `?token=` / `X-Webhook-Token` 을 씁니다.

응답 예:

```json
{"status":"ok","stored":32000,"uid":"abc","session_seconds":10.0,"queued_for_upload":false}
{"status":"ok","file":"20261128-211629_회의.md","folder":"Omi/Transcripts/2026-11-28","bytes":1564,"deduped":false,"id":"1AbC..."}
{"status":"skipped","reason":"discarded"}
```

---

## 14. 환경 변수 전체

| 변수 | 기본값 | 설명 |
| --- | --- | --- |
| `WEBHOOK_TOKEN` | (빈 값) | 비우면 검증 안 함. 공개 터널에서는 필수 |
| `DRIVE_ROOT` | `Omi` | 드라이브 최상위 폴더 |
| `AUDIO_DIR` | `Audio` | 오디오 하위 폴더 |
| `TRANSCRIPT_DIR` | `Transcripts` | 전사본 하위 폴더 |
| `SPOOL_DIR` | `/data/spool` | 임시 스풀(도커 볼륨) |
| `CREDENTIALS_FILE` | `/secrets/credentials.json` | OAuth 클라이언트 |
| `TOKEN_FILE` | `/secrets/token.json` | 발급 토큰(자동 갱신) |
| `MOCK_GDRIVE` | `false` | `true` 면 로컬 폴더에 저장(테스트) |
| `MOCK_GDRIVE_DIR` | `./mock-drive` | 목 저장 위치 |
| `AUDIO_FLUSH_IDLE_SEC` | `60` | 무음/비활성 타임아웃(초) |
| `AUDIO_MAX_SEC` | `1800` | 한 파일 최대 길이(초) |
| `AUDIO_FORMAT` | `wav` | `wav` \| `mp3` |
| `AUDIO_MP3_BITRATE` | `64k` | MP3 비트레이트 |
| `FFMPEG_BIN` | `ffmpeg` | ffmpeg 실행 파일 경로 |
| `MAX_CHUNK_MB` | `10` | 한 청크 최대 크기 |
| `MAX_PENDING_MB` | `128` | 스풀 총량 상한 |
| `UPLOAD_ATTEMPTS` | `3` | 즉시 재시도 횟수 |
| `PENDING_RETRY_SEC` | `300` | 실패 파일 재시도 시작 간격 |
| `SWEEP_INTERVAL_SEC` | `5` | 마감 검사 주기 |
| `SKIP_DISCARDED` | `true` | 빈 대화 건너뛰기 |
| `DEDUPE_TRANSCRIPTS` | `true` | 같은 대화 중복 방지 |
| `MAX_TRANSCRIPT_MB` | `25` | 전사본 최대 크기 |
| `TZ_NAME` | `Asia/Seoul` | 날짜 폴더·파일명 시간대 |
| `DRIVE_SCOPES` | `drive.file` | OAuth 범위(변경 비권장) |
| `LOG_LEVEL` | `INFO` | 로그 수준 |
| `PORT` | `8080` | 리슨 포트 |

---

## 15. 파일 구성

```
omi-gdrive-relay/
├── app.py                 Flask 앱·라우트·마감 스레드
├── auth.py                OAuth 최초 인증(token.json 발급)
├── relay/
│   ├── config.py          환경변수 → 설정·검증
│   ├── audio.py           PCM 스풀링·WAV/MP3·업로드·재시도·디스크 보호
│   ├── markdown.py        대화 페이로드 → Markdown
│   ├── drive.py           Google Drive(실제) / Mock 클라이언트
│   └── util.py            시간대·파일명·표기 유틸
├── tests/                 pytest 35개 + 샘플 페이로드
├── Dockerfile
├── docker-compose.yml     mem_limit 256m, cpus 0.4, 로그 로테이션
├── .env.example
├── requirements.txt / requirements-dev.txt
├── pytest.ini / conftest.py
└── README.md
```

---

## 라이선스

[MIT](LICENSE) — 자유롭게 쓰고 고쳐도 되며, 보증은 없습니다.
