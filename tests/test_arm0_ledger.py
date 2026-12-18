"""Arm 0 픽 단위 원장(arm0_ledger) 단위 테스트 — V3 (2026-12-19).

네트워크·Supabase·KIS API를 전혀 쓰지 않는다(일봉은 ohlcv_fn 주입).
실행: 저장소 루트에서 `python -m pytest tests -q` 또는 `python -m unittest discover -s tests -v`
"""
import csv
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(REPO_ROOT)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.monitor import arm0_ledger as ledger  # noqa: E402

KST = ZoneInfo("Asia/Seoul")


def kst(y, m, d, hh, mm=0, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=KST)


def make_signal(ticker, name, signal_value, score, price, *, day_return=0.01, rsi=55.0,
                volume_ratio=1.3, foreign=100, institution=-50, source="provisional"):
    return SimpleNamespace(
        ticker=ticker,
        name=name,
        signal_type=SimpleNamespace(value=signal_value),
        score=score,
        current_price=price,
        expected_return_pct=1.5,
        tech_score=score,
        investor_score=0.1,
        watch_blocked_by=[],
        indicators={"rsi": rsi, "volume_ratio": volume_ratio, "day_return": day_return,
                    "ma5": price * 0.99, "ma20": price * 0.97, "ma60": price * 0.95,
                    "macd_histogram": 1.0, "bb_pct": 0.6, "atr_pct": 1.2},
        investor_detail={"score": 0.1, "source": source,
                         "current": {"raw": {"foreign": foreign, "institution": institution,
                                             "individual": 10, "program": 0}}},
    )


UNIVERSE = ["A", "B", "C", "D", "E", "F"]


def _scan(prices=None, signal_values=None):
    prices = prices or {"A": 100, "B": 200, "C": 300, "D": 400, "E": 500, "F": 600}
    signal_values = signal_values or {"A": "강한 매수", "B": "매수", "C": "관심", "D": "보유",
                                      "E": "매도", "F": "관심"}
    scores = {"A": 0.9, "B": 0.8, "C": 0.7, "D": 0.6, "E": 0.5, "F": 0.4}
    sigs = {
        t: make_signal(t, f"종목{t}", signal_values[t], scores[t], prices[t])
        for t in UNIVERSE
    }
    sigs["ZZZ"] = make_signal("ZZZ", "유니버스밖", "강한 매수", 0.99, 1000)  # 유니버스 밖 → 제외
    return {"signals": sigs, "total": len(sigs), "processed": len(sigs), "errors": 0, "skipped": 0}


class TestSlotInfo(unittest.TestCase):
    def test_regular_canonical(self):
        info = ledger.slot_info(kst(2027, 1, 4, 9, 2, 10))
        self.assertEqual(info["slot_id"], "2027-01-04T09:00+09:00")
        self.assertEqual(info["slot_status"], "canonical")
        self.assertEqual(info["slot_type"], "regular")
        self.assertEqual(info["slot_minute_offset"], 2)

    def test_ad_hoc_after_10_minutes(self):
        info = ledger.slot_info(kst(2027, 1, 4, 9, 11))
        self.assertEqual(info["slot_status"], "ad_hoc")
        self.assertTrue(info["ad_hoc"])

    def test_close_and_premarket(self):
        self.assertEqual(ledger.slot_info(kst(2027, 1, 4, 16, 1))["slot_type"], "close")
        self.assertEqual(ledger.slot_info(kst(2027, 1, 4, 8, 1))["slot_type"], "premarket")
        self.assertEqual(ledger.slot_info(kst(2027, 1, 4, 15, 59))["slot_type"], "regular")


class TestBuildRows(unittest.TestCase):
    def test_rows_rank_and_pick_action(self):
        rows = ledger.build_slot_signal_rows(_scan()["signals"], kst(2027, 1, 4, 9, 3),
                                             universe_tickers=UNIVERSE)
        self.assertEqual(len(rows), 6)                       # ZZZ(유니버스 밖) 제외
        by_t = {r["ticker"]: r for r in rows}
        self.assertEqual(by_t["A"]["universe_rank"], 1)
        self.assertTrue(by_t["A"]["is_top5"])
        self.assertEqual(by_t["A"]["pick_action"], "매수(분할)")
        self.assertEqual(by_t["B"]["pick_action"], "매수(분할)")
        self.assertEqual(by_t["C"]["pick_action"], "관망")    # 관심 → 관망(현금)
        self.assertEqual(by_t["E"]["pick_action"], "관망")    # 매도 → 관망
        self.assertEqual(by_t["F"]["universe_rank"], 6)
        self.assertFalse(by_t["F"]["is_top5"])
        a = by_t["A"]
        self.assertEqual(a["slot_id"], "2027-01-04T09:00+09:00")
        self.assertEqual(a["price"], 100)
        self.assertAlmostEqual(a["day_change_pct"], 1.0)
        self.assertEqual(a["rsi"], 55.0)
        self.assertEqual(a["foreign_net"], 100)
        self.assertEqual(a["supply_source"], "provisional")
        self.assertEqual(a["schema"], "arm0_ledger/1")

    def test_top5_rule_deterministic_with_ties(self):
        sigs = {t: make_signal(t, t, "관심", 0.5, 100 + i) for i, t in enumerate(UNIVERSE)}
        rows = ledger.build_slot_signal_rows(sigs, kst(2027, 1, 4, 10, 1), universe_tickers=UNIVERSE)
        top5 = sorted(r["ticker"] for r in rows if r["is_top5"])
        self.assertEqual(top5, ["A", "B", "C", "D", "E"])   # 동점 → 티커 오름차순


class TestRecordAndEvaluate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = ledger.Path(self.tmp.name)
        (self.root / "config").mkdir(parents=True)
        (self.root / "config" / "config.yaml").write_text(
            "monitor:\n  watchlist:\n" + "".join(f"    - {t}\n" for t in UNIVERSE), encoding="utf-8"
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _read(self, name):
        p = ledger.ledger_dir(self.root) / name
        if not p.exists():
            return []
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]

    def test_record_slot_dedupes_same_slot_ticker(self):
        rows = ledger.build_slot_signal_rows(_scan()["signals"], kst(2027, 1, 4, 9, 2),
                                             universe_tickers=UNIVERSE)
        self.assertEqual(ledger.record_slot(rows, self.root), 6)
        self.assertEqual(ledger.record_slot(rows, self.root), 0)     # 같은 슬롯 중복 → 스킵
        self.assertEqual(len(self._read("signals.jsonl")), 6)

    def test_record_run_skips_premarket_and_records_regular(self):
        self.assertEqual(ledger.record_run(_scan(), now=kst(2027, 1, 4, 8, 5), root=self.root), 0)
        self.assertEqual(ledger.record_run(_scan(), now=kst(2027, 1, 4, 9, 2), root=self.root), 6)
        self.assertEqual(self._read("signals.jsonl")[0]["slot_id"], "2027-01-04T09:00+09:00")

    def test_evaluate_1h_uses_next_slot_quote(self):
        # 09:00 슬롯
        ledger.record_run(_scan(prices={"A": 100, "B": 200, "C": 300, "D": 400, "E": 500, "F": 600}),
                          now=kst(2027, 1, 4, 9, 2), root=self.root)
        # 10:00 슬롯: A +1%, B -1%
        ledger.record_run(_scan(prices={"A": 101, "B": 198, "C": 300, "D": 400, "E": 500, "F": 600}),
                          now=kst(2027, 1, 4, 10, 1), root=self.root)
        # record_run 끝에서 직전 슬롯 1h 평가가 이미 채워진다(중복 호출은 0건)
        self.assertEqual(ledger.evaluate_1h(self.root, now=kst(2027, 1, 4, 10, 2)), 0)
        ev = {e["ticker"]: e for e in self._read("evaluations.jsonl") if e["slot_id"] == "2027-01-04T09:00+09:00"}
        self.assertEqual(len(ev), 6)
        self.assertEqual(ev["A"]["horizon"], "1h")
        self.assertEqual(ev["A"]["target_source"], "next_slot_quote")
        self.assertAlmostEqual(ev["A"]["return_pct"], 1.0)
        self.assertTrue(ev["A"]["hit"])
        self.assertTrue(ev["A"]["net_hit"])
        self.assertAlmostEqual(ev["B"]["return_pct"], -1.0)
        self.assertFalse(ev["B"]["hit"])          # 매수인데 하락
        # C 는 '관심' → pick_action 관망: 하락하면 적중
        self.assertIsNone(ev["C"]["net_hit"])
        self.assertTrue(ev["C"]["hold_defense"])
        # 10:00 슬롯은 다음 슬롯(11:00)이 없으므로 미평가
        self.assertFalse(any(e["slot_id"] == "2027-01-04T10:00+09:00" for e in self._read("evaluations.jsonl")))

    def test_15h_slot_1h_does_not_use_16h_close_row(self):
        ledger.record_run(_scan(prices={"A": 100, "B": 200, "C": 300, "D": 400, "E": 500, "F": 600}),
                          now=kst(2027, 1, 4, 15, 2), root=self.root)
        ledger.record_run(_scan(prices={"A": 105, "B": 210, "C": 310, "D": 410, "E": 510, "F": 610}),
                          now=kst(2027, 1, 4, 16, 1), root=self.root)
        # evaluate_1h 는 15:00 슬롯을 건너뛴다(16:00 NXT 행을 쓰지 않음)
        self.assertEqual(ledger.evaluate_1h(self.root, now=kst(2027, 1, 4, 16, 2)), 0)
        # evaluate_daily 가 당일 공식 종가로 15:00 슬롯 1h 를 채운다
        bars = [{"date": "20270104", "close": 102}, {"date": "20270105", "close": 103}]
        n = ledger.evaluate_daily(root=self.root, now=kst(2027, 1, 5, 18, 10),
                                  ohlcv_fn=lambda t: bars)
        ev = {e["ticker"]: e for e in self._read("evaluations.jsonl")
              if e["slot_id"] == "2027-01-04T15:00+09:00" and e["horizon"] == "1h"}
        self.assertEqual(n, 6 + 6 + 6)   # regular 15:00: 1h 6 + 1d 6; close 16:00: 1d 6
        self.assertEqual(ev["A"]["target_source"], "official_close")
        self.assertAlmostEqual(ev["A"]["return_pct"], 2.0)     # (102-100)/100

    def test_evaluate_daily_horizons_and_maturity(self):
        # 2027-01-04 부터 6거래일 치 일봉: 1d(01-05) · 3d(01-07) · 5d(01-11) 성숙, 10d·20d 미성숙
        dates = ["20270104", "20270105", "20270106", "20270107", "20270108", "20270111"]
        closes = [100, 101, 102, 104, 105, 106]
        bars = [{"date": d, "close": c} for d, c in zip(dates, closes)]
        self._reset_signals()
        ledger.record_run(_scan(prices={"A": 100, "B": 100, "C": 100, "D": 100, "E": 100, "F": 100}),
                          now=kst(2027, 1, 4, 9, 2), root=self.root)
        ledger.evaluate_daily(root=self.root, now=kst(2027, 1, 11, 18, 10), ohlcv_fn=lambda t: bars)
        ev = {(e["ticker"], e["horizon"]): e for e in self._read("evaluations.jsonl")}
        self.assertAlmostEqual(ev[("A", "1d")]["return_pct"], 1.0)
        self.assertAlmostEqual(ev[("A", "3d")]["return_pct"], 4.0)
        self.assertEqual(ev[("A", "5d")]["target_date"], "20270111")
        self.assertAlmostEqual(ev[("A", "5d")]["return_pct"], 6.0)
        self.assertNotIn(("A", "10d"), ev)
        self.assertNotIn(("A", "20d"), ev)

    def _reset_signals(self):
        p = ledger.signals_path(self.root)
        if p.exists():
            p.unlink()
        pe = ledger.evaluations_path(self.root)
        if pe.exists():
            pe.unlink()

    def test_export_csv_has_top5_and_returns(self):
        ledger.record_run(_scan(prices={"A": 100, "B": 200, "C": 300, "D": 400, "E": 500, "F": 600}),
                          now=kst(2027, 1, 4, 9, 2), root=self.root)
        ledger.record_run(_scan(prices={"A": 101, "B": 198, "C": 300, "D": 400, "E": 500, "F": 600}),
                          now=kst(2027, 1, 4, 10, 1), root=self.root)
        ledger.evaluate_1h(self.root, now=kst(2027, 1, 4, 10, 2))
        path = ledger.picks_csv_path(self.root)
        self.assertTrue(path.exists())
        with path.open(encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        slot09 = [r for r in rows if r["slot_id"] == "2027-01-04T09:00+09:00"]
        self.assertEqual(len(slot09), 5)                    # 상위 5픽만
        self.assertEqual([r["ticker"] for r in slot09], ["A", "B", "C", "D", "E"])
        a = next(r for r in slot09 if r["ticker"] == "A")
        self.assertEqual(a["pick_action"], "매수(분할)")
        self.assertEqual(a["return_1h"], "1.0")
        self.assertEqual(a["hit_1h"], "True")
        f = next((r for r in rows if r["ticker"] == "F"), None)
        self.assertIsNone(f)                                # 상위 5픽 밖(F, rank 6)은 픽 원장 CSV 에 없다


if __name__ == "__main__":
    unittest.main(verbosity=2)
