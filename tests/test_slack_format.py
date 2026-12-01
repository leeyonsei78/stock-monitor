"""
슬랙 메시지 포맷 검증 테스트 (2026-12-01 추가)

배경: 사용자 요청("슬랙 전송을 최대한 요약, 결과만 딱")으로 realtime_monitor 상세 알림·스캔 요약,
가상매매 청산, evaluate_signals 일일 평가, weekly_accuracy_report 주간 리포트 포맷을 전면 축약했다.
이 테스트는 (1) 핵심 수치(종목명·코드·현재가·등락률·점수·목표/손절)가 빠지지 않았는지,
(2) 예전의 장황한 섹션(시장 레짐·기술지표 전문·매매이유 목록·구분선)이 다시 들어오지 않았는지,
(3) 메시지 길이·줄 수가 늘어나지 않았는지를 고정한다.

네트워크·Supabase·KIS API를 전혀 쓰지 않는다 — 포맷 함수만 직접 호출한다.
실행: 저장소 루트에서 `python -m unittest discover -s tests -v`
(config/config.yaml을 상대경로로 읽는 setup_logger 때문에 작업 디렉터리를 저장소 루트로 고정한다)
"""
import os
import re
import sys
import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(REPO_ROOT)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.analysis.signal_generator import TradeSignal, SignalType
from src.monitor.realtime_monitor import RealtimeMonitor
from src.monitor.virtual_trader import VirtualTrader
import evaluate_signals as evaluate
import weekly_accuracy_report as weekly

KST = ZoneInfo("Asia/Seoul")


# ── 헬퍼 ────────────────────────────────────────────────────────
class _CaptureNotifier:
    def __init__(self):
        self.sent: list[str] = []

    def send_sync(self, message, blocks=None):
        self.sent.append(message)


def make_monitor(vkospi=None) -> RealtimeMonitor:
    """__init__(config·KISApi 생성)을 건너뛰고 포맷에 필요한 속성만 채운다."""
    m = object.__new__(RealtimeMonitor)
    m._vkospi = vkospi
    m._futures = None
    m._global_market = None
    m._disclosures = {}
    m._short_interest = {}
    m._sector_rs = {}
    m._budget_per_stock = 1_000_000
    m._notifier = _CaptureNotifier()
    return m


def make_signal(signal_type=SignalType.BUY, ticker="005930", name="삼성전자",
                price=71300, score=0.412, day_return=0.024, market_name="코스피") -> TradeSignal:
    return TradeSignal(
        ticker=ticker, name=name, signal_type=signal_type, score=score,
        current_price=price, tech_score=0.51, investor_score=0.33,
        take_profit_pct=4.1, stop_loss_pct=-2.4,
        expected_return_pct=3.2 if signal_type in (SignalType.BUY, SignalType.STRONG_BUY, SignalType.WATCH) else -3.2,
        expected_return_basis="ATR 2.8% × 신호강도 0.41 (경험적 추정, 검증 중)",
        reason="종합점수 0.41 매수선 통과, 거래량 2.1배",
        indicators={"rsi": 28.4, "macd_histogram": 120.5, "bb_pct": 0.12, "volume_ratio": 2.1,
                    "ma5": 70500, "ma20": 71200, "ma60": 72800, "day_return": day_return,
                    "market_name": market_name},
        investor_detail={"current": {}, "history": {}},
    )


CURRENT_INFO = {"change_pct": 2.40, "volume": 12_345_678, "market_name": "코스피", "per": 12.4, "pbr": 1.3}
INVESTOR_CURRENT = {"foreign": 1_234_567, "institution": -234_567, "program": 0,
                    "individual": -1_000_000, "is_stale": False}
INVESTOR_HISTORY = {"foreign_streak": 2, "institution_streak": -1}
OPINION = {"minute_momentum": {"description": "상승 추세 유지", "change_rates": [0.1, 0.2]},
           "intraday_change_pct": 2.4, "five_min_change_pct": 0.3,
           "opinion": "수급 개선으로 단기 매수 우위", "confidence": "보통", "confidence_emoji": "🟡"}
ORDER_BOOK = {"total_bid_qty": 52000, "total_ask_qty": 41000, "bid_ask_ratio": 1.27}


def buy_rec():
    return {"action": "매수", "buy_price": 71300, "sell_price": None, "qty": 14,
            "target": 74223, "stop_loss": 69589, "target_pct": 4.1, "stop_loss_pct": -2.4}


# ── 실시간 종목 상세 알림 ────────────────────────────────────────
class TestDetailAlertFormat(unittest.TestCase):
    def _format(self, monitor, signal, rec, **kw):
        return monitor._format_slack_message(
            signal=signal, current_info=CURRENT_INFO, investor_current=INVESTOR_CURRENT,
            investor_history=INVESTOR_HISTORY, rec=rec, opinion_data=OPINION,
            order_book=ORDER_BOOK, execution_strength=112.3,
            search_rank_info={"rank": 3}, **kw)

    def test_buy_alert_is_three_compact_lines(self):
        msg = self._format(make_monitor(), make_signal(), buy_rec())
        lines = msg.split("\n")
        self.assertEqual(len(lines), 3, msg)
        # 핵심 결과값 유지
        for token in ("삼성전자", "005930", "71,300원", "+2.40%", "+0.412",
                      "매수 71,300원 × 14주", "목표 74,223원(+4.1%)", "손절 69,589원(-2.4%)", "예상 +3.2%"):
            self.assertIn(token, msg)
        self.assertRegex(msg, r"\d{2}:\d{2}")  # 실행 시각
        self.assertLessEqual(len(msg), 400, f"상세 알림이 너무 길다: {len(msg)}자")

    def test_no_verbose_sections_return(self):
        msg = self._format(make_monitor(), make_signal(), buy_rec())
        for banned in ("VKOSPI", "코스피200 선물", "S&P500", "PER ", "PBR", "매매 이유",
                       "종합 의견", "분봉", "실시간 호가", "투자자 동향", "기술적 지표",
                       "──", "프로그램*"):
            self.assertNotIn(banned, msg, f"축약 대상 문구가 남아 있음: {banned}")

    def test_watch_alert_shows_unmet_reason(self):
        rec = {"action": "관심", "buy_price": 71300, "sell_price": None, "qty": None,
               "target": None, "stop_loss": None,
               "unmet_reason": "매수선 통과했으나 RSI 과열(72.1), 거래량 부족(0.8x)"}
        msg = self._format(make_monitor(), make_signal(SignalType.WATCH, score=0.34), rec)
        self.assertIn("관심(매수 보류)", msg)
        self.assertIn("RSI 과열", msg)

    def test_sell_alert_shows_reference_price(self):
        rec = {"action": "매도", "buy_price": None, "sell_price": 71300, "qty": None,
               "target": None, "stop_loss": None}
        msg = self._format(make_monitor(), make_signal(SignalType.SELL, score=-0.31), rec)
        self.assertIn("매도 기준 71,300원", msg)
        self.assertIn("예상 -3.2%", msg)

    def test_badges_after_hours_and_stale(self):
        stale = dict(INVESTOR_CURRENT, is_stale=True)
        msg = make_monitor()._format_slack_message(
            signal=make_signal(), current_info=CURRENT_INFO, investor_current=stale,
            investor_history=INVESTOR_HISTORY, rec=buy_rec(), is_after_hours=True)
        self.assertIn("⏰시간외", msg)
        self.assertIn("⚠️수급 미집계", msg)

    def test_long_reason_is_truncated(self):
        sig = make_signal()
        sig.reason = "사유" * 400
        msg = self._format(make_monitor(), sig, buy_rec())
        self.assertLessEqual(len(msg), 400)


# ── 스캔 요약 ───────────────────────────────────────────────────
class TestScanSummaryFormat(unittest.TestCase):
    def test_none_when_only_hold(self):
        m = make_monitor()
        self.assertIsNone(m.build_scan_summary({"005930": make_signal(SignalType.HOLD)}, 10))

    def test_header_and_group_lines(self):
        m = make_monitor(vkospi={"value": 18.4, "change_pct": -2.2})
        signals = {
            "005930": make_signal(SignalType.BUY, score=0.42),
            "247540": make_signal(SignalType.STRONG_BUY, ticker="247540", name="에코프로비엠",
                                  price=184000, score=0.61, day_return=0.051, market_name="코스닥"),
            "000660": make_signal(SignalType.SELL, ticker="000660", name="SK하이닉스",
                                  price=198500, score=-0.35, day_return=-0.012),
            "035420": make_signal(SignalType.HOLD, ticker="035420", name="NAVER"),
        }
        msg = m.build_scan_summary(signals, 110)
        lines = msg.split("\n")
        head = lines[0]
        self.assertIn("110종목", head)
        self.assertIn("신호 3건", head)
        self.assertIn("VKOSPI 18.4", head)
        self.assertNotIn("보유", msg)  # HOLD 건수는 표시하지 않음

        stock_lines = [l for l in lines if l.startswith("•")]
        self.assertEqual(len(stock_lines), 3)
        for line in stock_lines:
            self.assertRegex(line, r"^\• .+ \(\d{6}[·가-힣A-Z]*\) [\d,]+원 [+-]\d+\.\d% · 점수 [+-]\d\.\d{2}$")
        # 코스피는 반복 표기를 생략하고, 코스닥만 시장을 붙인다
        self.assertNotIn("코스피", msg)
        self.assertIn("247540·코스닥", msg)
        # 강한매수 그룹이 매수보다 위 (매수 계열 우선, 점수 내림차순)
        self.assertLess(msg.index("에코프로비엠"), msg.index("삼성전자"))

    def test_send_uses_built_message(self):
        m = make_monitor()
        m._send_scan_summary({"005930": make_signal()}, 10)
        self.assertEqual(len(m._notifier.sent), 1)
        self.assertIn("삼성전자", m._notifier.sent[0])


# ── 가상매매 청산 ───────────────────────────────────────────────
class _FakeStore:
    def __init__(self):
        self.closed = None

    def close_virtual_position(self, *args):
        self.closed = args


class TestVirtualTraderCloseFormat(unittest.TestCase):
    def test_close_message_two_lines(self):
        vt = object.__new__(VirtualTrader)
        vt._store = _FakeStore()
        vt._notifier = _CaptureNotifier()
        pos = {"id": 1, "ticker": "005930", "name": "삼성전자",
               "entry_price": 71300, "qty": 14, "signal_type": "BUY",
               "entry_at": "2026-11-24T00:12:00+00:00"}
        now = datetime(2026, 12, 1, 5, 32, tzinfo=timezone.utc)
        vt._close(pos, 74223, "target_hit", now)
        msg = vt._notifier.sent[0]
        self.assertEqual(len(msg.split("\n")), 2, msg)
        for token in ("삼성전자", "005930", "익절", "+4.1%", "5거래일",
                      "71,300원 → 74,223원", "2026-12-01 14:32 KST"):
            self.assertIn(token, msg)


# ── 일일 신호 성과 평가 (evaluate_signals) ──────────────────────
class TestEvaluateSummaryFormat(unittest.TestCase):
    def _row(self, signal_type, ret, expected):
        return {"signal_type": signal_type, "return_pct": ret, "expected_return_pct": expected}

    def test_compact_lines(self):
        rows_1d = [self._row(SignalType.BUY.value, 1.0, 0.5), self._row(SignalType.BUY.value, -0.5, 1.0),
                   self._row(SignalType.SELL.value, -1.2, -0.8)]
        msg = evaluate.build_summary(rows_1d, [], now=datetime(2026, 12, 1, 15, 30, tzinfo=KST))
        lines = msg.split("\n")
        self.assertEqual(len(lines), 3, msg)
        self.assertIn("1일차 3건", msg)
        self.assertIn("매수 1/2 (50%) 평균 +0.25%", msg)
        self.assertIn("매도 1/1 (100%) 평균 -1.20%", msg)
        self.assertIn("예상 2/3 (67%)", msg)
        self.assertNotIn("방향적중", msg)  # 장문 표기 제거
        self.assertIn("3일차 대상 없음", msg)


# ── 주간 리포트 (weekly_accuracy_report) ────────────────────────
class TestWeeklyReportFormat(unittest.TestCase):
    def _rows(self):
        base = "2026-11-25T01:00:00+00:00"  # 11/25(화) 10:00 KST
        rows = []
        for i, (stype, ret1, ret3, exp, score) in enumerate([
            (SignalType.BUY.value, 1.5, 2.0, 1.0, 0.42),
            (SignalType.BUY.value, -1.0, 0.5, 0.8, 0.35),
            (SignalType.BUY.value, 0.4, 1.2, 0.6, 0.31),
            (SignalType.BUY.value, -2.0, -1.0, 0.9, 0.44),
            (SignalType.BUY.value, 0.8, 0.2, 0.7, 0.38),
            (SignalType.BUY.value, -0.6, 0.1, 0.5, 0.33),
            (SignalType.SELL.value, -1.1, -1.5, -0.6, -0.22),
            (SignalType.SELL.value, 0.7, -0.2, -0.5, -0.28),
            (SignalType.SELL.value, -0.9, -1.1, -0.7, -0.31),
            (SignalType.WATCH.value, 0.3, 0.9, 0.4, 0.30),
        ]):
            rows.append({
                "signal_type": stype, "return_1d_pct": ret1, "return_3d_pct": ret3,
                "expected_return_pct": exp, "score": score, "reason": "종합 점수 낮음",
                "alerted_at": base,
            })
        return rows

    def _vt_rows(self):
        rows = []
        for i, (reason, ret, hold) in enumerate([
            ("target_hit", 4.1, 3), ("stop_hit", -2.4, 2), ("timeout", 0.5, 10),
            ("stop_hit", -2.6, 1), ("reversal_sell", -1.2, 4), ("target_hit", 4.4, 2),
        ]):
            rows.append({"exit_reason": reason, "return_pct": ret, "hold_days": hold,
                         "expected_return_pct": 2.0, "exit_at": f"2026-11-2{4 + i % 3}T05:00:00Z"})
        return rows

    def test_compact_report(self):
        msg = weekly.build_report(self._rows(), self._vt_rows(),
                                  now=datetime(2026, 11, 27, 18, 30, tzinfo=KST))
        lines = msg.split("\n")
        self.assertLessEqual(len(lines), 20, f"주간 리포트가 너무 길다({len(lines)}줄):\n{msg}")
        self.assertLessEqual(max(len(l) for l in lines), 400, msg)
        self.assertIn("주간 신호 정확도", lines[0])
        self.assertIn("이번 주", msg)
        self.assertIn("매수 3/6 (50%) 평균 -0.1%", msg)   # 매수 적중 3/6
        self.assertIn("매도 2/3 (67%)", msg)
        self.assertIn("관심 1건 중 상승 1", msg)
        # 한 주치뿐이면 이번 주 = 누적이므로 누적 블록을 중복 출력하지 않는다
        self.assertNotIn("*누적* 10건", msg)
        self.assertIn("1일→3일", msg)
        self.assertIn("MAE", msg)
        self.assertIn("가상매매", msg)
        self.assertIn("익절 2 · 손절 2", msg)
        # 장문 표기가 돌아오지 않았는지
        for banned in ("적중(평균", "방향적중", "예측 방향적중", "  •"):
            self.assertNotIn(banned, msg)

    def test_thin_data_message(self):
        msg = weekly.build_report(self._rows()[:2], [], now=datetime(2026, 11, 27, 18, 30, tzinfo=KST))
        self.assertIn("수집 중", msg)
        self.assertIn("가상매매", msg)

    def test_multi_week_shows_trend_and_total(self):
        rows = self._rows()
        prev = [dict(r, alerted_at="2026-11-18T01:00:00+00:00") for r in rows[:4]]
        msg = weekly.build_report(rows + prev, self._vt_rows(),
                                  now=datetime(2026, 11, 27, 18, 30, tzinfo=KST))
        self.assertIn("*주별*", msg)
        self.assertIn("11/16주 4건", msg)
        self.assertIn("*누적* 14건", msg)
        self.assertLessEqual(len(msg.split("\n")), 20, msg)

    def test_report_is_deterministic(self):
        a = weekly.build_report(self._rows(), self._vt_rows(), now=datetime(2026, 11, 27, 18, 30, tzinfo=KST))
        b = weekly.build_report(self._rows(), self._vt_rows(), now=datetime(2026, 11, 27, 18, 30, tzinfo=KST))
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main(verbosity=2)
