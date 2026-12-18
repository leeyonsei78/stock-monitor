"""
GitHub Actions용 단일 실행 스크립트
한 번 스캔 후 종료 (Supabase로 쿨다운 관리)
"""
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo
import holidays as kr_cal

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.monitor.realtime_monitor import RealtimeMonitor
from src.monitor.supabase_store import SupabaseSignalStore
from src.utils.logger import setup_logger

logger = setup_logger("run_once")

MARKET_OPEN  = (8, 0)    # 장전 시간외 시작 (08:00 버퍼 트리거 포함)
MARKET_CLOSE = (18, 0)   # 시간외 종료 (수동 실행 상한)

# 자동 스케줄(schedule) 실행 상한 — 정규장 마감 15:30 KST
# 마감 이후 자동 실행은 슬랙 알림을 보내지 않고 즉시 정상 종료한다(2026-12-07).
# 수동 실행(workflow_dispatch)은 16:00 마감 정시 비교 등을 위해 MARKET_CLOSE까지 그대로 동작한다.
SCHEDULE_CLOSE = (15, 30)


def should_skip_scheduled_run(event_name: str | None, now: datetime) -> bool:
    """자동 스케줄 실행이면 정규장 마감(SCHEDULE_CLOSE, KST) 이후 슬랙 알림 없이 건너뛴다.

    event_name: GitHub Actions의 GITHUB_EVENT_NAME (schedule / workflow_dispatch / 없음)
    now:        KST 기준 현재 시각
    """
    if event_name != "schedule":
        return False
    return (now.hour, now.minute) >= SCHEDULE_CLOSE


def is_after_schedule_close() -> bool:
    """현재 실행이 '마감 이후 자동 스케줄'인지 (환경변수·현재 시각으로 판단)."""
    return should_skip_scheduled_run(
        os.getenv("GITHUB_EVENT_NAME"), datetime.now(ZoneInfo("Asia/Seoul"))
    )


def is_market_open() -> bool:
    now = datetime.now(ZoneInfo("Asia/Seoul"))
    if now.weekday() >= 5:
        return False
    # 한국 공휴일·대체공휴일 체크 (광복절 대체공휴일 등 포함)
    if now.date() in kr_cal.KR(years=now.year):
        return False
    t = (now.hour, now.minute)
    return MARKET_OPEN <= t < MARKET_CLOSE


def main():
    # 1) 자동 스케줄은 정규장 마감(15:30 KST) 이후 알림 중단 — 수동 실행은 영향 없음
    #    (2026-12-07: cron이 17:50 KST까지 남아 있어 마감 후 슬랙 알림이 오던 문제)
    if is_after_schedule_close():
        now_kst = datetime.now(ZoneInfo("Asia/Seoul"))
        logger.info(
            f"정규장 마감 이후 스케줄 실행 ({now_kst.strftime('%H:%M KST')}, "
            f"event={os.getenv('GITHUB_EVENT_NAME')}) - 슬랙 알림 없이 종료"
        )
        return

    # 2) 장 시간 체크 (GitHub Actions 크론이 UTC 기준이라 코드에서도 확인)
    if not is_market_open():
        logger.info(f"장 외 시간 ({datetime.now(ZoneInfo('Asia/Seoul')).strftime('%H:%M KST')}) - 종료")
        return

    supabase_url = os.getenv("SUPABASE_URL")
    supabase_key = os.getenv("SUPABASE_KEY")

    store = None
    if supabase_url and supabase_key:
        store = SupabaseSignalStore(supabase_url, supabase_key)
        logger.info("Supabase 연결 완료")
    else:
        logger.warning("SUPABASE 환경변수 없음 - 쿨다운 in-memory 사용")

    monitor = RealtimeMonitor(store=store)
    result = monitor.run_once()

    # V3 Arm 0 원장(2026-12-19): 스캔 직후 유니버스 50종목 신호를 data/arm0_ledger/ 에 append.
    # best-effort — 원장 기록이 실패해도 스캔·슬래그 알림 동작에는 영향 없음.
    try:
        from src.monitor import arm0_ledger

        now_kst = datetime.now(ZoneInfo("Asia/Seoul"))
        n = arm0_ledger.record_run(result, now=now_kst)
        logger.info(
            f"[arm0_ledger] Arm 0 원장 {n}행 기록 (slot_id={arm0_ledger.slot_info(now_kst)['slot_id']}, "
            f"slot_status={arm0_ledger.slot_info(now_kst)['slot_status']})"
        )
    except Exception as e:  # noqa: BLE001
        logger.error(f"[arm0_ledger] 원장 기록 실패(무시): {e}")

    logger.info("스캔 완료")


if __name__ == "__main__":
    main()
