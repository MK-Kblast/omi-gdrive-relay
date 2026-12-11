"""omi-gdrive-relay 내부 패키지.
Internal package of omi-gdrive-relay.

- config   : 환경변수 → 설정
- audio    : PCM 스풀링·WAV/MP3·업로드·재시도
- markdown : Omi 대화 페이로드 → Markdown
- drive    : Google Drive(실제) / Mock 업로드
- util     : 시간대·파일명 유틸
"""

from .config import VERSION

__all__ = ['VERSION']
