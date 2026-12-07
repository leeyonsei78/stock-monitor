"""
정규장 마감(15:30 KST) 이후 자동 스케줄 실행 차단 검증 (2026-12-07 추가)

배경: stock_monitor.yml의 cron이 17:50 KST까지 남아 있어 마감 후에도 슬랙 모니터링 알림이 갔다.
워크플로 파일은 GitHub 연결 권한(Workflows) 때문에 푸시할 수 없어, 실행 스크립트에서
`GITHUB_EVENT_NAME == "schedule"` 인 실행만 15:30 KST 이후 즉시 정상 종료하도록 막았다.
중요: workflow_dispatch(수동) 실행은 16:00 마감 정시 비교 등에 쓰므로 15:30 이후에도 그대로 동작해야 한다.

네트워크·Supabase·KIS API를 전혀 쓰지 않는다 — 판단 함수만 직접 호출한다.
실행: 저장소 루트에서 `python -m unittest discover -s tests -v`
"""
import os
import sys
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(REPO_ROOT)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import run_monitor_once as run_once

KST = ZoneInfo("Asia/Seoul")


def kst(hh, mm, day=7):
    # 2026-12-07(월) 기준
    return datetime(2026, 12, day, hh, mm, tzinfo=KST)


class ScheduleGateTest(unittest.TestCase):
    def test_schedule_before_close_runs_normally(self):
        for hh, mm in [(8, 0), (9, 0), (12, 30), (15, 0), (15, 10), (15, 20)]:
            with self.subTest(time=f"{hh:02d}:{mm:02d}"):
                self.assertFalse(run_once.should_skip_scheduled_run("schedule", kst(hh, mm)))

    def test_schedule_at_and_after_close_is_skipped(self):
        for hh, mm in [(15, 30), (15, 40), (15, 50), (16, 0), (16, 10), (17, 50)]:
            with self.subTest(time=f"{hh:02d}:{mm:02d}"):
                self.assertTrue(run_once.should_skip_scheduled_run("schedule", kst(hh, mm)))

    def test_manual_dispatch_after_close_not_skipped(self):
        # 16:00 마감 정시 비교용 수동 실행은 반드시 정상 동작해야 한다
        for hh, mm in [(15, 30), (16, 0), (16, 10), (17, 50)]:
            with self.subTest(time=f"{hh:02d}:{mm:02d}"):
                self.assertFalse(run_once.should_skip_scheduled_run("workflow_dispatch", kst(hh, mm)))

    def test_local_or_unknown_event_not_skipped(self):
        for event in [None, "", "push", "workflow_call"]:
            with self.subTest(event=event):
                self.assertFalse(run_once.should_skip_scheduled_run(event, kst(16, 0)))

    def test_env_var_drives_decision(self):
        """is_after_schedule_close()가 GITHUB_EVENT_NAME을 실제로 읽는지."""
        old = os.environ.get("GITHUB_EVENT_NAME")
        try:
            os.environ["GITHUB_EVENT_NAME"] = "workflow_dispatch"
            self.assertFalse(run_once.is_after_schedule_close())
            os.environ["GITHUB_EVENT_NAME"] = "schedule"
            # 현재 시각이 15:30 이전이면 False, 이후면 True — 실제 시각 기준으로 일치해야 한다
            now = datetime.now(KST)
            expected = (now.hour, now.minute) >= run_once.SCHEDULE_CLOSE
            self.assertEqual(run_once.is_after_schedule_close(), expected)
        finally:
            if old is None:
                os.environ.pop("GITHUB_EVENT_NAME", None)
            else:
                os.environ["GITHUB_EVENT_NAME"] = old

    def test_close_constants_ordered(self):
        self.assertLess(run_once.MARKET_OPEN, run_once.SCHEDULE_CLOSE)
        self.assertLess(run_once.SCHEDULE_CLOSE, run_once.MARKET_CLOSE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
