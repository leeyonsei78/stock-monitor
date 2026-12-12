"""
논문 실험 구간(V1/V2) 태그 헬퍼 (2026-12-12 추가)

배경
  - 2026-12-12 토요일, 사용자가 한국투자증권 **실계좌** Open API 키를 GitHub Secrets에 등록하고
    `stock-monitor`를 모의투자 도메인(KIS_IS_MOCK=true)에서 실전 도메인으로 전환하기로 결정.
  - 같은 결정으로 장중 외국인·기관 **추정가집계**(TR `HHPTJ04160200`)를 붙이기로 함(안 B).
  - 그러면 12/1~12/12 구간(V1: 장중 수급 미집계 → 당일 수급 성분 중립 처리)과
    12/14~ 구간(V2: 장중 가집계 수급 반영)은 **입력 조건이 다르므로** 논문 표본을 섞으면 안 된다.
    이 모듈은 "그 신호가 어느 구간에서 나왔는지"를 로그/DB/Slack에서 바로 구분할 수 있게 한다.

원칙
  - 날짜 경계는 **KST 기준**. GitHub Actions 러너는 UTC라서 naive datetime.now()를 쓰면 하루가 밀린다.
  - 이 값은 **기록용 태그**일 뿐 신호 판정에는 쓰지 않는다(구간이 바뀌어도 점수 계산식은 동일).
"""
from datetime import date, datetime
from typing import Optional
from zoneinfo import ZoneInfo

# V2(장중 가집계 수급 반영) 시작일 — 월요일 정규장 개장분부터
V2_START_DATE = date(2026, 12, 14)

PHASE_V1 = "v1_confirmed_only"          # 12/01~12/12: 장중 수급 없음(확정치/전일치만)
PHASE_V2 = "v2_provisional_supply"      # 12/14~    : 장중 외국인·기관 추정가집계 반영

# 수급 데이터 출처(신호 1건 단위) — experiment_phase(날짜 구간)와 별개로 실제 사용된 값을 남긴다
SUPPLY_SOURCE_CONFIRMED = "confirmed"        # 장마감 후 확정치(FHKST01010900 당일 행)
SUPPLY_SOURCE_PROVISIONAL = "provisional"    # 장중 추정가집계(HHPTJ04160200)
SUPPLY_SOURCE_STALE = "stale"                # 당일 데이터 없음 → 전일 확정치 대체(가집계도 실패)
SUPPLY_SOURCE_NONE = "none"                  # 투자자 데이터 자체를 못 받음


def experiment_phase(now: Optional[datetime] = None) -> str:
    """KST 날짜 기준 실험 구간 코드를 돌려준다."""
    if now is None:
        now = datetime.now(ZoneInfo("Asia/Seoul"))
    elif now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo("Asia/Seoul"))
    day = now.astimezone(ZoneInfo("Asia/Seoul")).date()
    return PHASE_V2 if day >= V2_START_DATE else PHASE_V1


def phase_short(phase: Optional[str] = None) -> str:
    """Slack 등에 붙일 짧은 라벨 — V1 / V2."""
    phase = phase or experiment_phase()
    return "V2" if phase == PHASE_V2 else "V1"
