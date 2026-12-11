# Omi → Google Drive Relay (omi-gdrive-relay)

English | **[한국어](README.ko.md)**

> This is an unofficial personal project and is not affiliated with Omi (Based Hardware).
> Recordings and transcripts can contain other people's voices and conversations. Check the laws where you
> use it and get consent from the people you record.

A tiny self-hosted webhook server that sends **audio and conversation transcripts** from Omi (wearable and app)
straight to your own Google Drive. It is built to run on a low-power home server such as a mini PC or a
Raspberry Pi, with explicit limits on memory, CPU, logs and disk so it doesn't get in the way of other services.

```
 Omi device/app ──live PCM16────────▶ POST /webhook/audio-bytes   ─┐
 Omi server     ──conversation JSON─▶ POST /webhook/conversation ─┤
                                                                   ▼
                                      spool (temp file) → upload → **deleted right away**
                                                                   │
                                      Google Drive: My Drive/
                                        Omi/Audio/YYYY-MM-DD/*.wav
                                        Omi/Transcripts/YYYY-MM-DD/*.md
```

- Recordings and transcripts are **not kept on the server**. Audio temp files are deleted as soon as the upload finishes.
- Audio is closed into one file after a silence (no new chunks) timeout or when it reaches the maximum length.
- If an upload fails, the audio is kept in the spool and retried automatically instead of being deleted.

> Log messages, the generated Markdown headings and code comments are in Korean. Everything you need to
> set up and run the relay is explained in English below.

---

## 0. What to expect

| Item | Fact |
| --- | --- |
| **Scope** | Omi webhooks only send what is recorded **after** you set them up. Recordings already in the app are **not uploaded retroactively.** |
| **Audio** | Omi's "Audio Bytes" webhook works **only during live listen sessions**. Recordings stored on the device and synced later are not replayed through this webhook. |
| **Transcripts** | Sent once, when a conversation ends and Omi creates its memory (summary). Very short conversations that Omi discards (`discarded`) are skipped by default. |
| **Personal Gmail Drive** | Service accounts have no storage quota, so uploads to a personal Drive are rejected. This relay therefore uses **OAuth 2.0 user credentials** (`credentials.json` → `token.json`). |
| **File format** | Audio is WAV by default (16 kHz, mono, PCM16). With `AUDIO_FORMAT=mp3` and ffmpeg enabled it uploads MP3 (64 kbps by default), about 1/4 of the size. |

---

## 1. Requirements

- Docker + Docker Compose v2 (the `docker compose` command)
- A Google account with Drive (works within the free 15 GB)
- A public HTTPS address — this guide uses Cloudflare Tunnel (free)
- Resource use (defaults): memory **capped at 256 MB**, CPU **capped at 0.4 cores**, image about 150 MB
  (230 MB with ffmpeg), spool disk at most `MAX_PENDING_MB` (128 MB by default, emptied right after upload)

---

## 2. Setup at a glance

1. Create an OAuth client (desktop app) in Google Cloud Console and download `credentials.json`.
2. On a computer with a browser, run `python auth.py` → this creates `token.json`.
3. Put both files in `omi-gdrive-relay/secrets/` on the server and fill in `.env`.
4. `docker compose up -d --build`
5. Expose `http://127.0.0.1:8080` as an HTTPS address with Cloudflare Tunnel.
6. In the Omi app → Settings → Developer Mode, register the two webhooks.

---

## 3. Google Cloud Console — OAuth setup (once)

1. Open <https://console.cloud.google.com/> → **Create project** at the top (e.g. `omi-drive-relay`).
2. **APIs & Services → Library** → search `Google Drive API` → **Enable**.
3. **APIs & Services → OAuth consent screen**
   - User Type: **External** → Create
   - App name: `omi-drive-relay`, user support email: your email, developer contact: your email → Save
   - **Scopes** → Add scopes → add `.../auth/drive.file`
     (`drive.file` = the app can only see files it created itself. It is the minimum permission and needs no Google review.)
   - **Test users** → add your own Gmail
4. **Important — publishing status**: press **PUBLISH APP** (left "Publishing" menu or the top of the consent
   screen) to change the status to **"In production"**.
   - `drive.file` is a non-sensitive scope, so it is published without review.
   - **If you leave it in "Testing", the refresh token expires every 7 days and you must re-authorize weekly.**
5. **APIs & Services → Credentials → Create credentials → OAuth client ID**
   - Application type: **Desktop app**
   - Create → **Download JSON** → rename the file to `credentials.json`

> If you already have `credentials.json` and only need a new token, skip steps 3–5.

---

## 4. Get `token.json` once (`auth.py`)

`auth.py` asks for your consent in a browser and saves a `token.json` that contains a refresh token.

### 4-1. On a computer with a browser — easiest

```bash
cd omi-gdrive-relay
python3 -m venv .venv && source .venv/bin/activate   # optional
pip install -r requirements.txt                      # google-auth-oauthlib etc.

python auth.py --credentials credentials.json --token token.json
```

- Open the URL it prints in a browser, sign in with **your own Google account** and allow access
  (if you are signed in to several accounts, check the account in the top right).
- When it finishes it prints the account address, the `Omi` folder id and a
  `https://drive.google.com/drive/folders/...` link.
- `token.json` is created.

### 4-2. On a server with no browser (manual mode)

```bash
python3 auth.py --manual
```

Open the printed URL in a browser on your phone or laptop and give consent. The browser then goes to
`http://localhost:8765/?code=...` and shows "This site can't be reached" (that's expected).
**Copy the full URL from the address bar (or just the `code` value) and paste it into the terminal** to get the token.

### 4-3. Copy to the server

```bash
# in the project folder on the server
mkdir -p secrets
scp credentials.json token.json <user>@<server-address>:~/omi-gdrive-relay/secrets/
chmod 600 secrets/*.json
```

`token.json` contains a refresh token, so **never commit it to a public repository.**
(It is already in `.gitignore`.)

---

## 5. Configuration file `.env`

```bash
cp .env.example .env
```

The three most important settings:

```ini
# 1) Token that stops strangers from uploading files (long and random)
WEBHOOK_TOKEN=put-a-long-random-string-here

# 2) Credential file paths (inside the container; docker-compose mounts ./secrets as /secrets)
CREDENTIALS_FILE=/secrets/credentials.json
TOKEN_FILE=/secrets/token.json

# 3) Rules for closing audio files
AUDIO_FLUSH_IDLE_SEC=60     # close the file after 60 s with no new chunk
AUDIO_MAX_SEC=1800          # at most 30 minutes per file
AUDIO_FORMAT=wav            # wav | mp3
```

> To make a token: `openssl rand -hex 24`

See [14. All environment variables](#14-all-environment-variables) for the full list.

---

## 6. Run

```bash
cd omi-gdrive-relay
docker compose up -d --build
docker compose logs -f --tail=50     # watch the logs (Ctrl+C leaves; the container keeps running)
```

Example of a healthy start (log messages are in Korean):

```
INFO    relay: omi-gdrive-relay v1.0.0 기동 (mock=False, tz=Asia/Seoul, idle=60s, max=1800s, format=wav)
INFO    relay: Google Drive 자격 증명 확인 완료 (/secrets/token.json)
INFO    relay: 마감 검사 스레드 시작 (5.0s 주기)
```

(started / Google Drive credentials checked / sweeper thread started)

Health check:

```bash
curl -s http://127.0.0.1:8080/health | python3 -m json.tool
curl -s "http://127.0.0.1:8080/health?check=1" | python3 -m json.tool   # also checks the real Drive connection
```

The container binds only to `127.0.0.1:8080` (it is not exposed directly). The tunnel connects on the same host.

### To save MP3 instead

Change the build argument in `docker-compose.yml` and rebuild.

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

## 7. Cloudflare Tunnel — a public HTTPS address

Omi only sends webhooks to a **public HTTPS address**. Use a tunnel instead of opening router ports.

### 7-1. Quick test with a temporary address (Quick Tunnel)

```bash
docker run -d --name omi-cf-tunnel --restart unless-stopped --network host \
  cloudflare/cloudflared:latest tunnel --url http://127.0.0.1:8080

docker logs omi-cf-tunnel 2>&1 | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com'
```

The printed `https://<random>.trycloudflare.com` is your relay address. **The address changes whenever the
container restarts**, so you would have to update the webhook URLs in the Omi app. Use it for testing only.

### 7-2. Fixed address (if you have a domain — recommended)

If your own domain such as `example.com` is on Cloudflare, you can use a fixed address.

```bash
# 1) Log in to Cloudflare (opens a browser)
cloudflared tunnel login

# 2) Create the tunnel (name: omi-relay) → creates a credentials file
cloudflared tunnel create omi-relay

# 3) Connect the domain
cloudflared tunnel route dns omi-relay omi.example.com
```

`~/.cloudflared/config.yml`:

```yaml
tunnel: omi-relay
credentials-file: /home/<user>/.cloudflared/<tunnel-id>.json

ingress:
  - hostname: omi.example.com
    service: http://127.0.0.1:8080
  - service: http_status:404
```

```bash
cloudflared tunnel run omi-relay
# to install it as a service
sudo cloudflared service install
```

You're ready when `https://omi.example.com/health` returns 200.

> If you run the tunnel in Docker, use `--network host` so it can reach `127.0.0.1:8080`.

---

## 8. Register the webhooks in the Omi app

Omi app (iPhone) → **Settings → turn on Developer Mode → Developer Settings**

| Field | Value |
| --- | --- |
| **Audio Bytes Webhook** | `https://<address>/hook/<WEBHOOK_TOKEN>/webhook/audio-bytes,10` |
| **Memory Creation Webhook** (Conversation Events) | `https://<address>/hook/<WEBHOOK_TOKEN>/webhook/conversation` |

- The trailing `,10` means "send an audio chunk every 10 seconds" (5–10 s recommended).
  **Include the comma and the number exactly.**
- Why the token goes in the URL **path**: Omi appends `?sample_rate=16000&uid=...` to the URL automatically.
  A path token keeps authentication working when that happens.
  (`?token=...` in the query and an `X-Webhook-Token` header are also supported.)
- If `WEBHOOK_TOKEN` is empty, nothing is checked. Always set it on a public tunnel.

### 8-1. Check that it works

1. **Conversation webhook**: in the Omi app open any memory → **⋮ → Developer Tools → Trigger webhook with existing data**
   → it worked if a `.md` file appears in Drive under `Omi/Transcripts/<date>/` within a few seconds.
2. **Audio webhook**: wear the Omi device, speak, then wait about 60 seconds.
   A `.wav` appears under `Omi/Audio/<date>/`.
   (You can also check without a device using the curl commands below.)

### 8-2. Check directly with curl

```bash
TOKEN=your-WEBHOOK_TOKEN
BASE=https://omi.example.com

# 1) Send 3 seconds of audio (16 kHz mono PCM16)
python3 - <<'PY' > /tmp/test.pcm
import struct, sys
sys.stdout.buffer.write(b''.join(struct.pack('<h', (i % 20000) - 10000) for i in range(16000 * 3)))
PY
curl -s -X POST --data-binary @/tmp/test.pcm \
  -H 'Content-Type: application/octet-stream' \
  "$BASE/hook/$TOKEN/webhook/audio-bytes?sample_rate=16000&uid=curl-test"
# → {"status":"ok",...} , a wav appears in Drive after 60 s

# 2) Send one conversation
curl -s -X POST -H 'Content-Type: application/json' \
  --data @tests/sample_memory.json \
  "$BASE/hook/$TOKEN/webhook/conversation?uid=curl-test"
# → {"status":"ok","file":"...md","folder":"Omi/Transcripts/2024-07-22",...}
```

---

## 9. How it works

### 9-1. Audio

1. Omi sends raw PCM16 (mono, 2 bytes per sample) to `POST /webhook/audio-bytes?sample_rate=16000&uid=...`.
2. The relay **appends the bytes straight to a spool file** and returns 200 immediately (no delay on the device).
3. The file is closed when one of these happens:
   - **Silence/inactivity**: no new chunk for `AUDIO_FLUSH_IDLE_SEC` (60 s by default)
   - **Maximum length**: `AUDIO_MAX_SEC` reached (1800 s = 30 minutes by default)
   - **Disk protection**: total spool size exceeds `MAX_PENDING_MB`
4. A WAV header is added to the PCM to make a `.wav` (chunked copy, constant memory), the **PCM is deleted
   right away**, and the **WAV is deleted right after** a successful Drive upload.
5. If the upload fails: 3 immediate retries → if it still fails, the file is kept in `spool/pending/` and
   retried with exponential backoff starting at `PENDING_RETRY_SEC` (300 s by default). The file is not deleted.

File name: `omi_YYYYMMDD-HHMMSS-mmm_<uid8>.wav` (e.g. `omi_20261128-211629-248_smoke-us.wav`)
Folder: `Omi/Audio/YYYY-MM-DD/` (based on the session **start** time, in the `TZ_NAME` time zone)

### 9-2. Conversation transcripts

The relay turns Omi's `Memory Creation` (Conversation Events) payload into a Markdown file with:

- YAML front matter: `title`, `omi_conversation_id`, `started_at`, `finished_at`, `duration_seconds`,
  `category`, `omi_folder`, `language`, `speakers`, `omi_uid`
- A summary table (start, end, length, category, speakers, number of segments) and a one-line summary (`gist`)
- `## 개요` — overview (= `structured.overview`)
- `## 정리 노트` — notes (= `structured.sections`, free-form)
- `## 인사이트` — insights (= `structured.insights`, highlights)
- `## 할 일` — action items (= `action_items`, checkboxes with owner/due date)
- `## 캘린더 일정` — calendar events (= `events`)
- `## 참석자` — participants
- `## 전체 전사` — full transcript, grouped by speaker with `[00:10]`-style timestamps

(The generated headings are in Korean, as shown.)

Speakers are resolved in this order: `speaker_name` → `is_user` (me) → `speaker_id` (speaker N) →
`speaker` (`SPEAKER_0x`). Older spellings such as `speakerId`/`speakerName` are accepted too. When segment
times arrive as epoch seconds (imported or merged conversations), the conversation start time is subtracted
to make them relative.

If the same conversation is sent again (network retry), the relay checks `omi_conversation_id` and uploads
it **only once** (`DEDUPE_TRANSCRIPTS=true`).

### 9-3. Drive layout

```
My Drive/
└── Omi/
    ├── Audio/
    │   └── 2026-11-28/
    │       └── omi_20261128-211629-248_smoke-us.wav
    └── Transcripts/
        └── 2026-11-28/
            └── 20261128-211629_<meeting title>.md
```

Uploaded files carry `appProperties` (`omi_kind`, `omi_conversation_id`, `omi_uid`, `omi_started_at` …)
that you can use later for search and sorting.

### 9-4. Restart safety

- `.pcm` files left behind if the container dies mid-way are turned into WAV on the next start and queued for upload.
- `spool/pending/*.wav` files with their `.json` sidecars are re-uploaded automatically on start.
- Orphan spool files older than 6 hours are cleaned up to protect the disk.

---

## 10. Security

- `WEBHOOK_TOKEN` check: supported in the path (`/hook/<token>/...`), the query (`?token=`) and a header
  (`X-Webhook-Token`). Comparison uses `hmac.compare_digest` (protects against timing attacks).
- Drive permission is **`drive.file`** — the app only handles files it created. Your other files are not visible to it.
- Keep `token.json` in `secrets/` and don't commit it (it is in `.gitignore`). `auth.py` saves it with mode 0600.
- Container: non-root user (uid 10001), `read_only` root filesystem, `no-new-privileges`, port bound to localhost only.
- The health check (`/health`) is open without a token but contains no file lists or personal data.

---

## 11. Operations and troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| Container keeps restarting right after start | Check `docker compose logs --tail=100 omi-gdrive-relay`. Usually a wrong `credentials.json`/`token.json` path or an expired refresh token. Re-authorize with `python auth.py --force`. |
| `invalid_grant` / `RefreshError` in the logs | The consent screen is in "Testing" (7-day expiry), or the password changed / access was removed. Publish the app to "In production" and re-authorize. |
| Audio is not uploaded | ① Check that the Audio Bytes URL in Omi Developer Settings ends with `,10` ② Wait at least `AUDIO_FLUSH_IDLE_SEC` (60 s) after speaking ③ Check that `audio.active_sessions` in `/health` is 1 or more ④ **Past recordings are not sent (live sessions only)** |
| Transcripts are not uploaded | Send one manually: Omi app → memory → ⋮ → Developer Tools → *Trigger webhook with existing data*. Empty conversations with `discarded: true` are skipped by default. |
| `401 unauthorized` | The token differs, or Omi changed the URL. Use the **path token**. |
| `502 drive upload failed` | Drive is full or the network failed. Audio is kept in the spool and retried automatically. |
| Disk keeps filling up | Check `audio.spool_mb` and `pending_uploads` in `curl /health`. If failed files pile up, look for the upload queue (`대기열`) messages in the logs. |
| CPU/memory goes up | `docker stats omi-gdrive-relay`. It stays under the default 256 MB / 0.4 core caps. MP3 conversion uses CPU, so turn it on only when needed. |
| The same conversation is uploaded twice | Check `DEDUPE_TRANSCRIPTS=true`. For audio this is normal: each session is a new file. |

Common commands:

```bash
docker compose ps
docker compose logs -f --tail=100
docker compose restart
docker compose down          # stop (the spool volume stays)
docker stats --no-stream omi-gdrive-relay
curl -s http://127.0.0.1:8080/health | python3 -m json.tool
```

---

## 12. Development and tests

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt

python -m py_compile app.py auth.py relay/*.py
python -m pytest -q
```

Tests don't use a real Google Drive (`MOCK_GDRIVE=true`, writes to a temp folder).
They cover: chunk buffering → WAV creation (header, sample rate, identical raw bytes) → upload → **zero temp files**,
silence timeout / maximum-length splitting, sample-rate changes, the MP3 path (fake ffmpeg), keeping and retrying
on upload failure, disk protection, restart recovery, Markdown generation (summary, action items, events,
transcript, speaker label variants), token checks (query/header/path), the health check and config validation.

To see the whole flow without a browser:

```bash
MOCK_GDRIVE=true MOCK_GDRIVE_DIR=./mock-drive SPOOL_DIR=./spool \
AUDIO_FLUSH_IDLE_SEC=5 WEBHOOK_TOKEN=dev python app.py
# in another terminal run the curl examples from 8-2 → check the files under ./mock-drive
```

---

## 13. API

| Method | Path | Description |
| --- | --- | --- |
| POST | `/webhook/audio-bytes?sample_rate=16000&uid=...` | Receives raw PCM16 (octet-stream). Returns 200 immediately. |
| POST | `/webhook/conversation?uid=...` | Conversation JSON → Markdown → Drive |
| POST | `/webhook/memory` | Same as above (alias) |
| GET | `/health` | Status, spool and config summary (`?check=1` also checks the Drive connection) |
| GET | `/` | List of endpoints |

With a token enabled, prefix the POST paths with `/hook/<token>`, or use `?token=` / `X-Webhook-Token`.

Example responses:

```json
{"status":"ok","stored":32000,"uid":"abc","session_seconds":10.0,"queued_for_upload":false}
{"status":"ok","file":"20261128-211629_meeting.md","folder":"Omi/Transcripts/2026-11-28","bytes":1564,"deduped":false,"id":"1AbC..."}
{"status":"skipped","reason":"discarded"}
```

---

## 14. All environment variables

| Variable | Default | Description |
| --- | --- | --- |
| `WEBHOOK_TOKEN` | (empty) | No check when empty. Required on a public tunnel |
| `DRIVE_ROOT` | `Omi` | Top-level Drive folder |
| `AUDIO_DIR` | `Audio` | Audio subfolder |
| `TRANSCRIPT_DIR` | `Transcripts` | Transcript subfolder |
| `SPOOL_DIR` | `/data/spool` | Temporary spool (Docker volume) |
| `CREDENTIALS_FILE` | `/secrets/credentials.json` | OAuth client |
| `TOKEN_FILE` | `/secrets/token.json` | Issued token (refreshed automatically) |
| `MOCK_GDRIVE` | `false` | `true` saves to a local folder (testing) |
| `MOCK_GDRIVE_DIR` | `./mock-drive` | Mock storage location |
| `AUDIO_FLUSH_IDLE_SEC` | `60` | Silence/inactivity timeout (seconds) |
| `AUDIO_MAX_SEC` | `1800` | Maximum length of one file (seconds) |
| `AUDIO_FORMAT` | `wav` | `wav` \| `mp3` |
| `AUDIO_MP3_BITRATE` | `64k` | MP3 bitrate |
| `FFMPEG_BIN` | `ffmpeg` | Path to the ffmpeg binary |
| `MAX_CHUNK_MB` | `10` | Maximum size of one chunk |
| `MAX_PENDING_MB` | `128` | Spool size cap |
| `UPLOAD_ATTEMPTS` | `3` | Immediate retries |
| `PENDING_RETRY_SEC` | `300` | First retry interval for failed files |
| `SWEEP_INTERVAL_SEC` | `5` | How often to check for files to close |
| `SKIP_DISCARDED` | `true` | Skip empty conversations |
| `DEDUPE_TRANSCRIPTS` | `true` | Avoid uploading the same conversation twice |
| `MAX_TRANSCRIPT_MB` | `25` | Maximum transcript size |
| `TZ_NAME` | `Asia/Seoul` | Time zone for date folders and file names |
| `DRIVE_SCOPES` | `drive.file` | OAuth scope (changing it is not recommended) |
| `LOG_LEVEL` | `INFO` | Log level |
| `PORT` | `8080` | Listen port |

---

## 15. Files

```
omi-gdrive-relay/
├── app.py                 Flask app, routes, sweeper thread
├── auth.py                First-time OAuth (issues token.json)
├── relay/
│   ├── config.py          Environment variables → settings and validation
│   ├── audio.py           PCM spooling, WAV/MP3, upload, retry, disk protection
│   ├── markdown.py        Conversation payload → Markdown
│   ├── drive.py           Google Drive (real) / mock client
│   └── util.py            Time zone, file name and label helpers
├── tests/                 35 pytest tests + sample payload
├── Dockerfile
├── docker-compose.yml     mem_limit 256m, cpus 0.4, log rotation
├── .env.example
├── requirements.txt / requirements-dev.txt
├── pytest.ini / conftest.py
├── README.md              English
└── README.ko.md           Korean
```

---

## License

[MIT](LICENSE) — free to use and modify, with no warranty.
