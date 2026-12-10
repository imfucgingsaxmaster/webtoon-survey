"""Display successful collection separately from a start time or login status."""
import json
from datetime import datetime,timezone,timedelta
from pathlib import Path


def _stamp(value):
    try:
        parsed=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return parsed if parsed.tzinfo else None
    except (ValueError,TypeError):return None


def refresh_health(root,metadata,now=None):
    now=now or datetime.now(timezone.utc)
    try:status=json.loads((Path(root)/'refresh_status.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):status={}
    if not isinstance(status,dict):status={}
    verification=metadata.get('runs',{}).get('weekly_verification',{})
    completed=_stamp(status.get('last_success_at') or (status.get('completed_at') if status.get('state')=='complete' else ''))
    if completed is None and verification.get('state')=='complete':completed=_stamp(verification.get('verified_at'))
    label='최근 공개 지표 확인 '+completed.astimezone(timezone(timedelta(hours=9))).strftime('%Y.%m.%d %H:%M') if completed else '공개 갱신 완료 기록 확인 중'
    warning=''
    if status.get('state')=='running':
        label+=' · 갱신 진행 중'
        started=_stamp(status.get('updated_at') or status.get('refresh_since'))
        if started and now-started>timedelta(hours=6):warning='갱신 진행 기록이 오래되었습니다. 저장된 자료를 표시하며 다음 자동 확인에서 재개합니다.'
    elif status.get('state')=='failed':warning='최근 자동 갱신이 완료되지 않았습니다. 이전 자료를 유지하며 다음 자동 확인에서 이어서 수집합니다.'
    if not warning and completed and now-completed>timedelta(hours=36):warning='최근 공개 지표 확인 후 36시간이 지났습니다. 작품별 기준 시각을 확인해 주세요.'
    return {'label':label,'warning':warning,'completed_at':completed.isoformat() if completed else None}
