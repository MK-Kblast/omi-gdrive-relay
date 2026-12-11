# Omi → Google Drive 중계기 (저사양 홈서버용)
# Omi → Google Drive relay (for low-power home servers)
# 설치되는 패키지를 최소화한다. ffmpeg 는 MP3 변환이 필요할 때만 넣는다.
# Installs as few packages as possible. ffmpeg is added only when MP3 conversion is needed.
FROM python:3.12-slim

ARG WITH_FFMPEG=false

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN if [ "$WITH_FFMPEG" = "true" ]; then \
        apt-get update && \
        apt-get install -y --no-install-recommends ffmpeg && \
        rm -rf /var/lib/apt/lists/*; \
    fi

WORKDIR /app

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY app.py auth.py ./
COPY relay ./relay

RUN useradd --uid 10001 --create-home --home-dir /home/relay --shell /usr/sbin/nologin relay \
    && mkdir -p /data/spool /secrets \
    && chown -R relay:relay /data /app /secrets

USER relay

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=3).status==200 else 1)"

# 오디오 세션은 프로세스 메모리에 있으므로 워커는 반드시 1개. 동시성은 스레드로 처리한다.
# Audio sessions live in process memory, so there must be exactly 1 worker. Concurrency uses threads.
CMD ["gunicorn", "--workers", "1", "--threads", "4", "--timeout", "120", \
     "--graceful-timeout", "30", "--access-logfile", "-", "--error-logfile", "-", \
     "--bind", "0.0.0.0:8080", "app:create_app()"]
