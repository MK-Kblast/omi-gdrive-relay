"""Omi 대화(Memory Creation / Conversation Events) 페이로드 → Markdown 문서.

Omi conversation (Memory Creation / Conversation Events) payload → Markdown document.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .util import (fmt_kst, fmt_offset, human_duration, local_dt, parse_dt,
                   safe_filename, tzinfo)

_SECTION_SIDE = 'side_notes'


@dataclass
class TranscriptDocument:
    markdown: str
    title: str
    started: datetime          # 시간대가 적용된 aware datetime
    folder_date: str           # YYYY-MM-DD (드라이브 날짜 폴더)
    filename: str
    conversation_id: str
    app_properties: Dict[str, str] = field(default_factory=dict)


def _text(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _as_int(value: Any) -> Optional[int]:
    try:
        if value is None or value == '':
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> Optional[float]:
    try:
        if value is None or value == '':
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _speaker_label(segment: Dict[str, Any], uid: str = '') -> str:
    """Omi 세그먼트의 화자 표기를 사람이 읽는 이름으로 바꾼다.

    실제 페이로드 변형을 모두 받아들인다:
    speaker_name / speakerName, is_user, speaker_id / speakerId, speaker('SPEAKER_01').
    """
    name = _text(segment.get('speaker_name') or segment.get('speakerName'))
    if name:
        return name
    is_user = segment.get('is_user', segment.get('isUser'))
    if is_user is True:
        return '나'
    speaker_id = _as_int(segment.get('speaker_id', segment.get('speakerId')))
    if speaker_id is not None and speaker_id >= 0:
        return f'화자 {speaker_id + 1}'
    speaker = _text(segment.get('speaker'))
    if speaker:
        match = re.search(r'(\d+)\s*$', speaker)
        if match:
            return f'화자 {int(match.group(1)) + 1}'
        return speaker
    return '화자 ?'


def _segment_offsets(segments: List[Dict[str, Any]], started: Optional[datetime]
                     ) -> List[Tuple[str, Optional[float], str]]:
    """(화자, 시작 오프셋 초, 텍스트) 목록으로 정규화한다.

    Omi 는 보통 대화 시작 기준 초를 주지만, 가져오기/병합된 대화는 epoch 초를 준다.
    둘 다 처리한다.
    """
    base_ts = started.timestamp() if started else None
    result: List[Tuple[str, Optional[float], str]] = []
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        text = _text(segment.get('text'))
        if not text:
            continue
        start = _as_float(segment.get('start'))
        offset: Optional[float] = None
        if start is not None:
            if base_ts and start > 1_000_000_000:  # epoch 초
                offset = max(0.0, start - base_ts)
            else:
                offset = max(0.0, start)
        result.append((_speaker_label(segment), offset, text))
    return result


def _group_segments(items: List[Tuple[str, Optional[float], str]]
                    ) -> List[Tuple[str, Optional[float], List[str]]]:
    """연속된 같은 화자 구간을 묶는다."""
    blocks: List[Tuple[str, Optional[float], List[str]]] = []
    for speaker, offset, text in items:
        if blocks and blocks[-1][0] == speaker:
            blocks[-1][2].append(text)
        else:
            blocks.append((speaker, offset, [text]))
    return blocks


def _yaml_str(value: Any) -> str:
    """YAML 에서 안전한 큰따옴표 스칼라(JSON 문자열은 YAML 1.2 부분집합)."""
    return json.dumps('' if value is None else str(value), ensure_ascii=False)


def _format_action_items(items: Any, tz_name: str = 'Asia/Seoul') -> List[str]:
    lines: List[str] = []
    if not isinstance(items, list):
        return lines
    for item in items:
        if isinstance(item, str):
            lines.append(f'- [ ] {item.strip()}')
            continue
        if not isinstance(item, dict):
            continue
        description = _text(item.get('description') or item.get('text'))
        if not description:
            continue
        checked = 'x' if item.get('completed') else ' '
        extras: List[str] = []
        owner = _text(item.get('owner_name'))
        if owner:
            extras.append(f'담당: {owner}')
        due = item.get('due_at')
        if not due:
            legacy_due = item.get('due')
            due = legacy_due if isinstance(legacy_due, str) else None
        if due:
            due_dt = parse_dt(due, tz_name)
            if due_dt is not None:
                extras.append(f'마감: {fmt_kst(due_dt.astimezone(tzinfo(tz_name)))}')
            else:
                extras.append(f'마감: {_text(due)}')
        if item.get('due_certainty') == 'tentative':
            extras.append('미확정')
        context = _text(item.get('context'))
        if context:
            extras.append(context)
        suffix = f'  ({", ".join(extras)})' if extras else ''
        lines.append(f'- [{checked}] {description}{suffix}')
    return lines


def _format_events(events: Any, tz_name: str) -> List[str]:
    lines: List[str] = []
    if not isinstance(events, list):
        return lines
    for event in events:
        if not isinstance(event, dict):
            continue
        title = _text(event.get('title'))
        if not title:
            continue
        start_dt = parse_dt(event.get('start'), tz_name)
        when = fmt_kst(start_dt.astimezone(tzinfo(tz_name))) if start_dt else '-'
        minutes = _as_int(event.get('duration'))
        duration = f' ({minutes}분)' if minutes else ''
        description = _text(event.get('description'))
        tail = f' — {description}' if description else ''
        lines.append(f'- **{title}** · {when}{duration}{tail}')
    return lines


def build_transcript_document(payload: Dict[str, Any], tz_name: str = 'Asia/Seoul',
                              uid: str = '', now: Optional[datetime] = None,
                              source: str = 'omi-conversation-webhook') -> TranscriptDocument:
    """대화 페이로드를 Markdown 문서로 만든다."""
    structured: Dict[str, Any] = payload.get('structured') if isinstance(payload.get('structured'), dict) else {}
    conversation_id = _text(payload.get('id') or payload.get('conversation_id') or payload.get('conversationId'))

    started_raw = payload.get('started_at') or payload.get('created_at')
    started_dt = parse_dt(started_raw, tz_name)
    if started_dt is None:
        started_dt = now or datetime.now(timezone.utc)
    started_local = started_dt.astimezone(tzinfo(tz_name))

    finished_dt = parse_dt(payload.get('finished_at'), tz_name)
    duration_sec: Optional[float] = None
    if finished_dt:
        duration_sec = max(0.0, (finished_dt - started_dt).total_seconds())

    segments = payload.get('transcript_segments')
    segments = segments if isinstance(segments, list) else []
    items = _segment_offsets(segments, started_dt)
    blocks = _group_segments(items)
    speakers: List[str] = []
    for speaker, _offset, _texts in blocks:
        if speaker not in speakers:
            speakers.append(speaker)

    title = _text(structured.get('title')) or '제목 없는 대화'
    emoji = _text(structured.get('emoji'))
    heading = f'{emoji} {title}'.strip()
    category = _text(structured.get('category'))
    folder_name = _text(payload.get('folder_name') or payload.get('folderName'))
    language = _text(payload.get('language'))
    source_value = _text(payload.get('source'))
    visibility = _text(payload.get('visibility'))
    gist = _text(structured.get('gist'))
    overview = _text(structured.get('overview'))
    meeting_type = _text(structured.get('meeting_type'))

    folder_date = started_local.strftime('%Y-%m-%d')
    slug = safe_filename(title, 50)
    filename = f'{started_local:%Y%m%d-%H%M%S}_{slug}.md'

    app_properties = {'omi_kind': 'transcript', 'omi_started_at': started_local.isoformat()}
    if conversation_id:
        app_properties['omi_conversation_id'] = conversation_id
    if uid:
        app_properties['omi_uid'] = uid

    lines: List[str] = []
    lines.append('---')
    lines.append(f'title: {_yaml_str(title)}')
    if conversation_id:
        lines.append(f'omi_conversation_id: {_yaml_str(conversation_id)}')
    lines.append(f'started_at: {_yaml_str(started_local.isoformat())}')
    if finished_dt:
        lines.append(f'finished_at: {_yaml_str(finished_dt.astimezone(tzinfo(tz_name)).isoformat())}')
    if duration_sec is not None:
        lines.append(f'duration_seconds: {int(round(duration_sec))}')
    if category:
        lines.append(f'category: {_yaml_str(category)}')
    if folder_name:
        lines.append(f'omi_folder: {_yaml_str(folder_name)}')
    if source_value:
        lines.append(f'omi_source: {_yaml_str(source_value)}')
    if language:
        lines.append(f'language: {_yaml_str(language)}')
    if speakers:
        lines.append(f'speakers: {json.dumps(speakers, ensure_ascii=False)}')
    if uid:
        lines.append(f'omi_uid: {_yaml_str(uid)}')
    lines.append(f'generated_by: {_yaml_str(source)}')
    lines.append(f'generated_at: {_yaml_str((now or datetime.now(timezone.utc)).astimezone(tzinfo(tz_name)).isoformat())}')
    lines.append('---')
    lines.append('')
    lines.append(f'# {heading}')
    lines.append('')

    # 요약 정보 표
    lines.append('| 항목 | 값 |')
    lines.append('| --- | --- |')
    lines.append(f'| 시작 | {fmt_kst(started_local)} |')
    if finished_dt:
        lines.append(f'| 종료 | {fmt_kst(finished_dt.astimezone(tzinfo(tz_name)))} |')
    if duration_sec is not None:
        lines.append(f'| 길이 | {human_duration(duration_sec)} |')
    meta_bits = []
    if category:
        meta_bits.append(f'분류 {category}')
    if meeting_type:
        meta_bits.append(f'유형 {meeting_type}')
    if folder_name:
        meta_bits.append(f'폴더 {folder_name}')
    if language:
        meta_bits.append(f'언어 {language}')
    if visibility:
        meta_bits.append(f'공개범위 {visibility}')
    if meta_bits:
        lines.append(f'| 정보 | {" · ".join(meta_bits)} |')
    if speakers:
        lines.append(f'| 화자 | {", ".join(speakers)} ({len(speakers)}명) |')
    lines.append(f'| 전사 | {len(items)}개 구간 |')
    lines.append('')

    if gist:
        lines.append(f'> **한줄 요약:** {gist}')
        lines.append('')

    if overview:
        lines.append('## 개요')
        lines.append('')
        lines.append(overview)
        lines.append('')

    # Omi 노트 섹션 (자유 형식)
    sections = structured.get('sections')
    if isinstance(sections, list) and sections:
        main_sections = []
        side_sections = []
        for section in sections:
            if not isinstance(section, dict):
                continue
            body = _text(section.get('body_markdown') or section.get('body'))
            heading_text = _text(section.get('heading')) or '정리'
            if not body and not heading_text:
                continue
            if section.get('kind') == _SECTION_SIDE:
                side_sections.append((heading_text, body))
            else:
                main_sections.append((heading_text, body))
        if main_sections:
            lines.append('## 정리 노트')
            lines.append('')
            for heading_text, body in main_sections:
                lines.append(f'### {heading_text}')
                lines.append('')
                if body:
                    lines.append(body)
                    lines.append('')
        if side_sections:
            lines.append('## 참고 메모')
            lines.append('')
            for heading_text, body in side_sections:
                lines.append(f'### {heading_text}')
                lines.append('')
                if body:
                    lines.append(body)
                    lines.append('')

    # 인사이트(=하이라이트)
    insights = structured.get('insights')
    if isinstance(insights, list) and insights:
        insight_lines = []
        for insight in insights:
            if isinstance(insight, dict):
                text = _text(insight.get('text'))
                kind = _text(insight.get('kind'))
                if text:
                    insight_lines.append(f'- {text}' + (f'  ({kind})' if kind else ''))
            elif isinstance(insight, str) and insight.strip():
                insight_lines.append(f'- {insight.strip()}')
        if insight_lines:
            lines.append('## 인사이트')
            lines.append('')
            lines.extend(insight_lines)
            lines.append('')

    action_lines = _format_action_items(structured.get('action_items'), tz_name)
    if action_lines:
        lines.append('## 할 일')
        lines.append('')
        lines.extend(action_lines)
        lines.append('')

    event_lines = _format_events(structured.get('events'), tz_name)
    if event_lines:
        lines.append('## 캘린더 일정')
        lines.append('')
        lines.extend(event_lines)
        lines.append('')

    participants = structured.get('participants')
    if isinstance(participants, list) and participants:
        participant_bits = []
        for participant in participants:
            if not isinstance(participant, dict):
                continue
            name = _text(participant.get('name'))
            if not name:
                continue
            detail = ' / '.join(x for x in (_text(participant.get('organization')),
                                            _text(participant.get('role'))) if x)
            participant_bits.append(f'{name}({detail})' if detail else name)
        if participant_bits:
            lines.append('## 참석자')
            lines.append('')
            lines.append(', '.join(participant_bits))
            lines.append('')

    if blocks:
        lines.append(f'## 전체 전사')
        lines.append('')
        for speaker, offset, texts in blocks:
            stamp = fmt_offset(offset) if offset is not None else '--:--'
            lines.append(f'**{stamp} · {speaker}**')
            lines.append('')
            lines.extend(texts)
            lines.append('')
    else:
        lines.append('## 전체 전사')
        lines.append('')
        lines.append('_전사 구간이 없습니다._')
        lines.append('')

    lines.append('---')
    lines.append('')
    lines.append(f'<sub>{source} · {started_local:%Y-%m-%d %H:%M} {started_local.strftime("%Z")}</sub>')
    lines.append('')

    markdown = '\n'.join(lines)
    return TranscriptDocument(
        markdown=markdown,
        title=title,
        started=started_local,
        folder_date=folder_date,
        filename=filename,
        conversation_id=conversation_id,
        app_properties=app_properties,
    )
