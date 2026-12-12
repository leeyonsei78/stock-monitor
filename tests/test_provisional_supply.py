"""
장중 외국인·기관 추정가집계(TR HHPTJ04160200) 연동 테스트 (2026-12-12 추가)

배경
  - 2026-12-12 실계좌 KIS API 전환과 함께, 정규장 중 당일 수급이 비어 있던 문제를 장중
    **가집계**(추정치)로 채우기로 했다(논문 V2 구간, 12/14~).
  - 여기서 고정하는 것:
      1) 확정치가 이미 당일 행으로 있으면 가집계를 부르지 않는다(확정 우선).
      2) 당일 확정치가 미집계면 장중에 한해 가집계로 대체하고 source="provisional"로 남긴다.
      3) 가집계가 비었거나/오류면 기존 동작(is_stale=True, 전일치)으로 조용히 폴백한다.
      4) 주말·장외에는 가집계 호출 자체를 하지 않는다.
      5) Slack에 (가집계)/(수급 미집계)가 구분되어 표시된다.
      6) Supabase 토큰 캐시가 모의/실전 환경을 섞지 않는다.
      7) 실험 구간(V1/V2) 태그가 날짜 경계대로 붙는다.

네트워크·Supabase·KIS API를 쓰지 않는다(_get/store를 대체).
실행: 저장소 루트에서 `python -m unittest discover -s tests -v`
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(REPO_ROOT)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.api.kis_api import KISApi
from src.analysis.signal_generator import SignalType, TradeSignal
from src.monitor.realtime_monitor import RealtimeMonitor
from src.utils.experiment import PHASE_V1, PHASE_V2, experiment_phase, phase_short

KST = ZoneInfo("Asia/Seoul")

TODAY_ROW = {"stck_bsop_date": "20261211", "frgn_ntby_qty": "0", "orgn_ntby_qty": "0", "prsn_ntby_qty": "0"}
PREV_ROW = {"stck_bsop_date": "20261210", "frgn_ntby_qty": "-12000", "orgn_ntby_qty": "3400", "prsn_ntby_qty": "8600"}
OLDER_ROW = {"stck_bsop_date": "20261209", "frgn_ntby_qty": "5000", "orgn_ntby_qty": "1200", "prsn_ntby_qty": "-6200"}
# 당일 행이 채워진 경우(장마감 후 확정)
TODAY_FILLED = {"stck_bsop_date": "20261211", "frgn_ntby_qty": "8300", "orgn_ntby_qty": "-2100", "prsn_ntby_qty": "-6200"}

EST_ROWS = [
    {"bsop_hour_gb": "1", "frgn_fake_ntby_qty": "1000", "orgn_fake_ntby_qty": "0", "sum_fake_ntby_qty": "1000"},
    {"bsop_hour_gb": "4", "frgn_fake_ntby_qty": "7200", "orgn_fake_ntby_qty": "-1800", "sum_fake_ntby_qty": "5400"},
]


def make_api(investor_rows, estimate_rows=None, enabled=True, window=True, expected_slot=5):
    """KISApi.__init__ 없이 _get만 대체한 객체 (config/네트워크 불필요)."""
    api = object.__new__(KISApi)
    api._quote_url = "https://openapi.koreainvestment.com:9443"
    api._provisional_enabled = enabled
    api._in_provisional_window = lambda now=None: window  # 인스턴스 속성으로 오버라이드
    api._expected_provisional_slot = lambda now=None: expected_slot

    calls = []

    def fake_get(path, tr_id, params, base=None):
        calls.append(tr_id)
        if tr_id == "FHKST01010900":
            return {"output": investor_rows}
        if tr_id == "HHPTJ04160200":
            if isinstance(estimate_rows, Exception):
                raise estimate_rows
            return {"output2": estimate_rows or []}
        raise AssertionError(f"예상치 못한 TR: {tr_id}")

    api._get = fake_get
    return api, calls


class TestProvisionalSupply(unittest.TestCase):
    def test_confirmed_today_skips_estimate(self):
        api, calls = make_api([TODAY_FILLED, PREV_ROW])
        cur, _ = api.get_investor_data("005930")
        self.assertEqual(cur["source"], "confirmed")
        self.assertFalse(cur["is_stale"])
        self.assertEqual(cur["foreign"], 8300)
        self.assertNotIn("HHPTJ04160200", calls)  # 확정치가 있으면 가집계 호출 없음

    def test_stale_overlaid_with_provisional(self):
        api, calls = make_api([TODAY_ROW, PREV_ROW, OLDER_ROW], EST_ROWS)
        cur, hist = api.get_investor_data("005930")
        self.assertEqual(cur["source"], "provisional")
        self.assertFalse(cur["is_stale"])
        self.assertEqual(cur["foreign"], 7200)       # 최신 입력구분(4→13:20) 행
        self.assertEqual(cur["institution"], -1800)
        self.assertEqual(cur["individual"], 0)       # 가집계는 개인 미제공 → 중립
        self.assertEqual(cur["provisional_slot"], "13:20")
        self.assertEqual(cur["provisional_sum"], 5400)
        self.assertIn("HHPTJ04160200", calls)
        # 히스토리는 확정치 그대로 유지(추세 계산 오염 없음)
        self.assertEqual([h["date"] for h in hist], ["20261209", "20261210"])

    def test_empty_estimate_falls_back_to_stale(self):
        api, _ = make_api([TODAY_ROW, PREV_ROW], [])
        cur, _ = api.get_investor_data("005930")
        self.assertEqual(cur["source"], "stale")
        self.assertTrue(cur["is_stale"])
        self.assertEqual(cur["foreign"], -12000)     # 전일 확정치 유지

    def test_estimate_error_falls_back_to_stale(self):
        api, _ = make_api([TODAY_ROW, PREV_ROW], RuntimeError("EGW00201 초당 거래건수 초과"))
        cur, _ = api.get_investor_data("005930")
        self.assertEqual(cur["source"], "stale")
        self.assertTrue(cur["is_stale"])

    def test_outside_window_skips_estimate(self):
        api, calls = make_api([TODAY_ROW, PREV_ROW], EST_ROWS, window=False)
        cur, _ = api.get_investor_data("005930")
        self.assertEqual(cur["source"], "stale")
        self.assertNotIn("HHPTJ04160200", calls)

    def test_provisional_disabled_skips_estimate(self):
        api, calls = make_api([TODAY_ROW, PREV_ROW], EST_ROWS, enabled=False)
        cur, _ = api.get_investor_data("005930")
        self.assertEqual(cur["source"], "stale")
        self.assertNotIn("HHPTJ04160200", calls)

    def test_all_zero_investor_rows(self):
        # 확정 응답이 전부 0이라 "당일 확정"이라고 부를 수 없는 경우 → 가집계 시도
        api, calls = make_api([TODAY_ROW], EST_ROWS)
        cur, _ = api.get_investor_data("005930")
        self.assertIn("HHPTJ04160200", calls)
        self.assertEqual(cur["source"], "provisional")
        self.assertEqual(cur["foreign"], 7200)

    def test_all_zero_without_estimate_reports_none(self):
        api, _ = make_api([TODAY_ROW], [])
        cur, _ = api.get_investor_data("005930")
        self.assertEqual(cur["source"], "none")
        self.assertEqual(cur["foreign"], 0)

    def test_window_calculation(self):
        self.assertTrue(KISApi._in_provisional_window(datetime(2026, 12, 14, 9, 40, tzinfo=KST)))
        self.assertTrue(KISApi._in_provisional_window(datetime(2026, 12, 14, 15, 30, tzinfo=KST)))
        # 개장 직후(첫 입력 09:30 전후)엔 호출하지 않는다 — 전일 가집계 오인 방지(2026-12-12 실측)
        self.assertFalse(KISApi._in_provisional_window(datetime(2026, 12, 14, 9, 0, tzinfo=KST)))
        self.assertFalse(KISApi._in_provisional_window(datetime(2026, 12, 14, 8, 0, tzinfo=KST)))
        self.assertFalse(KISApi._in_provisional_window(datetime(2026, 12, 14, 15, 40, tzinfo=KST)))
        # 2026-12-12 은 토요일 — 주말엔 호출하지 않는다
        self.assertFalse(KISApi._in_provisional_window(datetime(2026, 12, 12, 10, 0, tzinfo=KST)))

    def test_expected_slot_by_time(self):
        self.assertEqual(KISApi._expected_provisional_slot(datetime(2026, 12, 14, 9, 45, tzinfo=KST)), 1)
        self.assertEqual(KISApi._expected_provisional_slot(datetime(2026, 12, 14, 10, 15, tzinfo=KST)), 2)
        self.assertEqual(KISApi._expected_provisional_slot(datetime(2026, 12, 14, 14, 50, tzinfo=KST)), 5)

    def test_previous_session_slot_is_rejected(self):
        # 09:45(기대 1구간)에 4구간(13:20) 값이 오면 직전 거래일 데이터로 보고 쓰지 않는다
        api, _ = make_api([TODAY_ROW, PREV_ROW], EST_ROWS, expected_slot=1)
        cur, _ = api.get_investor_data("005930")
        self.assertEqual(cur["source"], "stale")
        self.assertTrue(cur["is_stale"])
        self.assertEqual(cur["foreign"], -12000)   # 전일 확정치 유지

    def test_estimate_slot_label_max_row(self):
        api, _ = make_api([TODAY_ROW, PREV_ROW], EST_ROWS)
        est = api.get_investor_estimate("005930")
        self.assertTrue(est["available"])
        self.assertEqual(est["slot"], "13:20")
        self.assertEqual(est["slot_num"], 4)
        self.assertEqual(est["rows"], 2)


class _FakeStore:
    def __init__(self, token=None, expires=None):
        self.token, self.expires = token, expires
        self.get_args, self.save_args = None, None

    def get_access_token(self, env_tag=None):
        self.get_args = env_tag
        return self.token, self.expires

    def save_access_token(self, token, expires_at, env_tag=None):
        self.save_args = env_tag


class TestTokenEnvIsolation(unittest.TestCase):
    def test_real_env_reads_cache_with_real_tag(self):
        unlimited = datetime.now(timezone.utc) + timedelta(hours=5)
        store = _FakeStore(token="cached-token", expires=unlimited)
        api = object.__new__(KISApi)
        api._store = store
        api._access_token = None
        api._token_expires_at = None
        api._env_tag = "real"
        api._is_mock = False
        self.assertEqual(api._get_token(), "cached-token")
        self.assertEqual(store.get_args, "real")   # 모의투자 토큰을 재사용하지 않도록 태그 전달


def make_signal(signal_type=SignalType.BUY):
    return TradeSignal(
        ticker="005930", name="삼성전자", signal_type=signal_type, score=0.412,
        current_price=71300, tech_score=0.51, investor_score=0.33,
        take_profit_pct=4.1, stop_loss_pct=-2.4, expected_return_pct=3.2,
        reason="종합점수 매수선 통과", indicators={"day_return": 0.024},
        investor_detail={"current": {}, "history": {}},
    )


def make_monitor():
    m = object.__new__(RealtimeMonitor)
    m._disclosures = {}
    m._vkospi = None
    return m


CURRENT_INFO = {"change_pct": 2.4, "market_name": "코스피"}
REC = {"action": "매수", "buy_price": 71300, "qty": 14, "target": 74200,
       "target_pct": 4.1, "stop_loss": 69600, "stop_loss_pct": -2.4}


class TestSlackSupplyTag(unittest.TestCase):
    def test_provisional_shows_gajipgye_badge_and_marker(self):
        cur = {"foreign": 7200, "institution": -1800, "program": 0, "individual": 0,
               "is_stale": False, "source": "provisional", "provisional_slot": "13:20"}
        msg = make_monitor()._format_slack_message(
            signal=make_signal(), current_info=CURRENT_INFO, investor_current=cur,
            investor_history={"foreign_streak": 2, "institution_streak": -1}, rec=REC,
        )
        self.assertIn("수급 가집계(13:20)", msg)
        self.assertIn("(가집계)", msg)
        self.assertNotIn("수급 미집계", msg)

    def test_stale_shows_missing_badge(self):
        cur = {"foreign": -12000, "institution": 3400, "program": 0, "individual": 8600,
               "is_stale": True, "source": "stale"}
        msg = make_monitor()._format_slack_message(
            signal=make_signal(), current_info=CURRENT_INFO, investor_current=cur,
            investor_history={"foreign_streak": -1, "institution_streak": 1}, rec=REC,
        )
        self.assertIn("수급 미집계", msg)
        self.assertNotIn("(가집계)", msg)

    def test_confirmed_has_no_supply_badge(self):
        cur = {"foreign": 8300, "institution": -2100, "program": 0, "individual": -6200,
               "is_stale": False, "source": "confirmed"}
        msg = make_monitor()._format_slack_message(
            signal=make_signal(), current_info=CURRENT_INFO, investor_current=cur,
            investor_history={"foreign_streak": 2, "institution_streak": -1}, rec=REC,
        )
        self.assertNotIn("수급 미집계", msg)
        self.assertNotIn("가집계", msg)


class TestScanSummarySupplyCount(unittest.TestCase):
    def test_summary_header_counts_provisional(self):
        sig = make_signal()
        sig.investor_detail = {"current": {"raw": {"source": "provisional"}}, "history": {}}
        sig.indicators["market_name"] = "코스피"
        msg = make_monitor().build_scan_summary({"005930": sig}, 1)
        self.assertIn("수급 가집계 1/1", msg)

    def test_summary_header_omits_count_when_no_provisional(self):
        sig = make_signal()
        sig.investor_detail = {"current": {"raw": {"source": "stale"}}, "history": {}}
        msg = make_monitor().build_scan_summary({"005930": sig}, 1)
        self.assertNotIn("수급 가집계", msg)


class TestExperimentPhase(unittest.TestCase):
    def test_phase_boundary(self):
        self.assertEqual(experiment_phase(datetime(2026, 12, 12, 23, 59, tzinfo=KST)), PHASE_V1)
        self.assertEqual(experiment_phase(datetime(2026, 12, 13, 12, 0, tzinfo=KST)), PHASE_V1)
        self.assertEqual(experiment_phase(datetime(2026, 12, 14, 9, 0, tzinfo=KST)), PHASE_V2)
        self.assertEqual(phase_short(PHASE_V2), "V2")
        self.assertEqual(phase_short(PHASE_V1), "V1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
