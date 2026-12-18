"""Arm 0(결정론적 퀀트) 픽 단위 원장 — V3 논문용 '종목별·시각별 신호 + 지평별 평가'.

배경 (2027-01 V3 재정비, 2026-12-19)
  - 2026년 12월 파일럿에서 Arm 0(`stock-monitor`, 투자자 수급 + 기술지표)은 주간 요약뿐이고
    **시각별 5픽 원장이 없어** 논문의 중심 비교 H1(LLM vs 전통 퀀트)이 성립하지 않았다.
  - 그래서 매 정시 실행마다 유니버스 50종목(=`config.yaml monitor.watchlist`, `universe_50.json`과 동일)의
    신호를 `data/arm0_ledger/signals.jsonl` 에 append 하고, 지평별 결과(1h·1d·3d·5d·10d·20d)를
    `evaluations.jsonl` 에 append 하며, 슬롯별 상위 5픽 평탄화 뷰를 `arm0_picks_ledger.csv` 로 낸다.
  - 기존 슬랙 알림·스캔·주간 리포트 동작은 **건드리지 않는다** — 모든 호출은 try/except 가드 안에서 best-effort.

파일 (레포 루트 기준)
  data/arm0_ledger/signals.jsonl        append-only · (slot_id, ticker) 1행 — 첫 실행이 정본(중복 슬롯 스킵)
  data/arm0_ledger/evaluations.jsonl    append-only · (slot_id, ticker, horizon) 1행
  data/arm0_ledger/arm0_picks_ledger.csv 파생 뷰 · 슬롯별 Arm 0 상위 5픽 + 지평 수익률

Arm 0 Track B 5픽 규칙(사전 고정, EXPERIMENT_PROTOCOL_V3 §7)
  유니버스 50종목을 score 내림차순 → 상위 5종목(universe_rank 1~5, is_top5=true).
  신호가 '매수'/'강한 매수'면 pick_action='매수(분할)', 그 외(관심·보유·매도·강한 매도)는 '관망'(현금).
  rank·score·원 신호를 모두 원장에 남기므로 다른 5픽 규칙은 사후 파생할 수 있다.

슬롯 ID
  slot_id = 실행 시각(KST)을 정시 00분으로 내림 (예 2027-01-04T09:00+09:00)
  slot_status = canonical(정시±10분) / ad_hoc, slot_type = regular(09~15시) / close(16시) / ...
  → `stock_analyzer/research/slot_utils.py` 와 같은 정의. 09:00~16:00 슬롯만 원장에 기록한다.
"""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")

SCHEMA_SIGNAL = "arm0_ledger/1"
SCHEMA_EVAL = "arm0_ledger_eval/1"

SLOT_TOLERANCE_MIN = 10
KR_REGULAR_HOURS = range(9, 16)   # 09:00 ~ 15:00
KR_CLOSE_HOUR = 16

# 지평: "1d" = 추천일 다음 거래일의 공식 종가 (LLM arm 채점 정의와 동일)
DAILY_HORIZONS = (1, 3, 5, 10, 20)
HORIZON_LABELS = {1: "1d", 3: "3d", 5: "5d", 10: "10d", 20: "20d"}
COST_PCT = 0.20  # 왕복 거래비용(%) — 실수익(net_hit) 판정선

BUY_SIGNALS = ("강한 매수", "매수")
HOLD_PICK_ACTION = "관망"
BUY_PICK_ACTION = "매수(분할)"

LEDGER_SUBDIR = Path("data") / "arm0_ledger"


# --------------------------------------------------------------------------- 경로
def repo_root() -> Path:
    """저장소 루트 = 이 파일(src/monitor/arm0_ledger.py)의 두 단계 위."""
    return Path(__file__).resolve().parents[2]


def ledger_dir(root: Optional[Path] = None) -> Path:
    base = Path(root) if root is not None else Path(os.getcwd())
    return base / LEDGER_SUBDIR


def signals_path(root: Optional[Path] = None) -> Path:
    return ledger_dir(root) / "signals.jsonl"


def evaluations_path(root: Optional[Path] = None) -> Path:
    return ledger_dir(root) / "evaluations.jsonl"


def picks_csv_path(root: Optional[Path] = None) -> Path:
    return ledger_dir(root) / "arm0_picks_ledger.csv"


# --------------------------------------------------------------------------- 슬롯 ID
def slot_info(now: datetime, tolerance_min: float = SLOT_TOLERANCE_MIN) -> dict:
    """실행 시각 → 슬롯 메타데이터 (stock_analyzer/research/slot_utils.py 와 같은 정의)."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=KST)
    k = now.astimezone(KST)
    start = k.replace(minute=0, second=0, microsecond=0)
    offset = (k - start).total_seconds() / 60.0
    hour = k.hour
    if hour in KR_REGULAR_HOURS:
        stype = "regular"
    elif hour == KR_CLOSE_HOUR:
        stype = "close"
    elif hour == 8:
        stype = "premarket"
    else:
        stype = "off_hours"
    canonical = offset <= tolerance_min
    return {
        "slot_id": start.isoformat(timespec="minutes"),
        "slot_hour": hour,
        "slot_minute_offset": int(round(offset)),
        "slot_status": "canonical" if canonical else "ad_hoc",
        "ad_hoc": not canonical,
        "slot_type": stype,
    }


def _parse_slot_id(slot_id: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(slot_id).astimezone(KST)
    except (ValueError, TypeError):
        return None


# --------------------------------------------------------------------------- 신호 행 생성
def _attr(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _signal_value(signal) -> str:
    st = _attr(signal, "signal_type")
    return getattr(st, "value", str(st)) if st is not None else ""


def _investor_raw(signal) -> dict:
    detail = _attr(signal, "investor_detail") or {}
    if isinstance(detail, dict):
        cur = detail.get("current") or {}
        raw = cur.get("raw") if isinstance(cur, dict) else None
        if isinstance(raw, dict):
            return raw
    return {}


def _round(v, nd=3):
    try:
        if v is None:
            return None
        return round(float(v), nd)
    except (TypeError, ValueError):
        return None


def build_slot_signal_rows(
    scan_signals: dict,
    now: datetime,
    *,
    universe_tickers: Iterable[str],
    market: str = "KR_REGULAR",
) -> list[dict]:
    """한 실행(스캔)의 신호 dict → 유니버스 50종목 신호 행 목록(점수 순위·top5 포함)."""
    info = slot_info(now)
    universe = [str(t) for t in universe_tickers]
    universe_set = set(universe)

    picked = []
    for ticker, sig in (scan_signals or {}).items():
        if str(ticker) not in universe_set:
            continue
        picked.append((str(ticker), sig))

    # 점수 내림차순(동점이면 티커 오름차순) — 사전 고정된 결정론적 순위
    def _score_key(item):
        sc = _attr(item[1], "score", 0.0)
        try:
            sc = float(sc)
        except (TypeError, ValueError):
            sc = 0.0
        return (-sc, item[0])

    picked.sort(key=_score_key)
    rank_by_ticker = {t: i + 1 for i, (t, _) in enumerate(picked)}

    rows: list[dict] = []
    for ticker, sig in picked:
        signal_val = _signal_value(sig)
        ind = _attr(sig, "indicators") or {}
        ind = ind if isinstance(ind, dict) else {}
        raw = _investor_raw(sig)
        detail = _attr(sig, "investor_detail") or {}
        supply_source = detail.get("source") if isinstance(detail, dict) else None
        if supply_source is None:
            supply_source = raw.get("source")
        rank = rank_by_ticker[ticker]
        is_top5 = rank <= 5
        action = BUY_PICK_ACTION if signal_val in BUY_SIGNALS else HOLD_PICK_ACTION

        day_return = ind.get("day_return")
        day_pct = None
        if isinstance(day_return, (int, float)):
            day_pct = round(float(day_return) * 100.0, 3)

        rows.append(
            {
                "schema": SCHEMA_SIGNAL,
                "slot_id": info["slot_id"],
                "slot_status": info["slot_status"],
                "slot_minute_offset": info["slot_minute_offset"],
                "slot_type": info["slot_type"],
                "ad_hoc": info["ad_hoc"],
                "recorded_at_kst": now.astimezone(KST).isoformat(timespec="seconds"),
                "market": market,
                "ticker": ticker,
                "name": str(_attr(sig, "name", "") or ""),
                "signal": signal_val,
                "score": _round(_attr(sig, "score"), 4),
                "price": int(_attr(sig, "current_price", 0) or 0),
                "expected_return_pct": _round(_attr(sig, "expected_return_pct"), 2),
                "day_change_pct": day_pct,
                "rsi": _round(ind.get("rsi"), 2),
                "macd_histogram": _round(ind.get("macd_histogram"), 2),
                "bb_pct": _round(ind.get("bb_pct"), 3),
                "ma5": _round(ind.get("ma5"), 1),
                "ma20": _round(ind.get("ma20"), 1),
                "ma60": _round(ind.get("ma60"), 1),
                "volume_ratio": _round(ind.get("volume_ratio"), 2),
                "atr_pct": _round(ind.get("atr_pct"), 3),
                "tech_score": _round(_attr(sig, "tech_score"), 4),
                "investor_score": _round(_attr(sig, "investor_score"), 4),
                "foreign_net": raw.get("foreign"),
                "institution_net": raw.get("institution"),
                "individual_net": raw.get("individual"),
                "program_net": raw.get("program"),
                "supply_source": supply_source,
                "experiment_phase": (detail.get("phase") if isinstance(detail, dict) else None),
                "in_universe_50": True,
                "universe_rank": rank,
                "is_top5": is_top5,
                "pick_action": action,
                "watch_blocked_by": list(_attr(sig, "watch_blocked_by") or []),
            }
        )
    return rows


# --------------------------------------------------------------------------- JSONL I/O
def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _append_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- 원장 기록
def record_slot(rows: list[dict], root: Optional[Path] = None) -> int:
    """신호 행을 signals.jsonl 에 append. 이미 (slot_id, ticker) 가 있으면 그 행은 건너뛴다.

    → 같은 정시 슬롯에 10분 간격 실행이 여러 번 돌아도 **첫 실행이 정본**이 된다(중복 방지).
    반환: 새로 쓴 행 수.
    """
    if not rows:
        return 0
    path = signals_path(root)
    existing = {(r.get("slot_id"), r.get("ticker")) for r in _read_jsonl(path)}
    fresh = [r for r in rows if (r.get("slot_id"), r.get("ticker")) not in existing]
    if fresh:
        _append_jsonl(path, fresh)
    return len(fresh)


def _existing_eval_keys(root: Optional[Path] = None) -> set[tuple[str, str, str]]:
    return {
        (r.get("slot_id"), r.get("ticker"), r.get("horizon"))
        for r in _read_jsonl(evaluations_path(root))
    }


def _judge(return_pct: Optional[float], pick_action: str) -> tuple[Optional[bool], Optional[bool], Optional[bool]]:
    """(direction hit, net_hit(매수만), hold_defense(관망만)) — eval_common 표준과 동일한 정의."""
    if return_pct is None:
        return None, None, None
    if pick_action == BUY_PICK_ACTION:
        return (return_pct > 0.0), (return_pct > COST_PCT), None
    return (return_pct <= 0.0), None, (return_pct <= 0.0)


def _eval_row(sig_row: dict, horizon: str, target_price: float, target_date: str, target_source: str,
              now: datetime) -> Optional[dict]:
    entry = sig_row.get("price")
    if not entry or not target_price:
        return None
    try:
        ret = round((float(target_price) - float(entry)) / float(entry) * 100.0, 3)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    action = sig_row.get("pick_action") or HOLD_PICK_ACTION
    hit, net_hit, hold_def = _judge(ret, action)
    return {
        "schema": SCHEMA_EVAL,
        "slot_id": sig_row.get("slot_id"),
        "slot_status": sig_row.get("slot_status"),
        "slot_type": sig_row.get("slot_type"),
        "ticker": sig_row.get("ticker"),
        "signal": sig_row.get("signal"),
        "pick_action": action,
        "horizon": horizon,
        "evaluated_at_kst": now.astimezone(KST).isoformat(timespec="seconds"),
        "entry_price": entry,
        "target_date": target_date,
        "target_price": target_price,
        "target_source": target_source,
        "return_pct": ret,
        "hit": hit,
        "net_hit": net_hit,
        "hold_defense": hold_def,
    }


def evaluate_1h(root: Optional[Path] = None, now: Optional[datetime] = None) -> int:
    """1시간 지평 평가 — 다음 정시 슬롯의 원장 가격(첫 실행 가격)이 있으면 채운다.

    · 09:00~14:00 슬롯 → 다음 정시 슬롯의 `price` (target_source='next_slot_quote')
    · 15:00 슬롯 → 당일 공식 종가 (target_source='official_close') — `evaluate_daily()` 가 채운다
      (여기서는 다음 슬롯 16:00 'close' 행을 1h 목표로 쓰지 않는다 — NXT/애프터마켓 혼입 방지)
    """
    now = now or datetime.now(KST)
    rows = _read_jsonl(signals_path(root))
    done = _existing_eval_keys(root)

    # (slot_id, ticker) → 행
    by_slot_ticker = {(r.get("slot_id"), r.get("ticker")): r for r in rows}
    slots = sorted({r.get("slot_id") for r in rows if r.get("slot_id")})

    new_rows: list[dict] = []
    for r in rows:
        slot_id = r.get("slot_id")
        ticker = r.get("ticker")
        if r.get("slot_type") != "regular":
            continue
        if (slot_id, ticker, "1h") in done:
            continue
        sd = _parse_slot_id(slot_id)
        if sd is None:
            continue
        if sd.hour == 15:
            continue  # 15:00 슬롯의 1h 목표 = 당일 공식 종가 → evaluate_daily()
        next_slot = (sd + timedelta(hours=1)).isoformat(timespec="minutes")
        nxt = by_slot_ticker.get((next_slot, ticker))
        if not nxt:
            continue  # 다음 슬롯 기록 전 → 다음 실행에서 재시도
        nxt_price = nxt.get("price")
        if not nxt_price:
            continue
        ev = _eval_row(r, "1h", nxt_price, next_slot, "next_slot_quote", now)
        if ev:
            new_rows.append(ev)

    if new_rows:
        _append_jsonl(evaluations_path(root), new_rows)
        export_pick_ledger_csv(root)
    return len(new_rows)


def evaluate_daily(api=None, root: Optional[Path] = None, now: Optional[datetime] = None,
                   ohlcv_fn: Optional[Callable[[str], list]] = None,
                   period: int = 90) -> int:
    """1d·3d·5d·10d·20d 지평(공식 종가) + 15:00 슬롯의 1h(당일 공식 종가) 평가.

    api: KISApi 인스턴스(기본). `api.get_daily_ohlcv(ticker, period=period)` 사용.
    ohlcv_fn: 테스트용 주입(티커 → [{"date": "YYYYMMDD", "close": number}, ...]).
    """
    now = now or datetime.now(KST)
    rows = _read_jsonl(signals_path(root))
    done = _existing_eval_keys(root)

    if ohlcv_fn is None:
        if api is None:
            raise ValueError("api 또는 ohlcv_fn 이 필요합니다")
        def ohlcv_fn(ticker: str):
            return api.get_daily_ohlcv(ticker, period=period)

    # 티커별로 평가가 필요한 행만 모아 일봉을 한 번씩만 받는다
    needed: dict[str, list[dict]] = {}
    for r in rows:
        ticker = r.get("ticker")
        slot_id = r.get("slot_id")
        if not ticker or not slot_id:
            continue
        sd = _parse_slot_id(slot_id)
        if sd is None:
            continue
        horizons = []
        if r.get("slot_type") == "regular" and sd.hour == 15 and (slot_id, ticker, "1h") not in done:
            horizons.append("1h")
        for n in DAILY_HORIZONS:
            if (slot_id, ticker, HORIZON_LABELS[n]) not in done:
                horizons.append(HORIZON_LABELS[n])
        if horizons:
            needed.setdefault(ticker, []).append(r)

    new_rows: list[dict] = []
    for ticker, ticker_rows in needed.items():
        try:
            bars = ohlcv_fn(ticker) or []
        except Exception:  # noqa: BLE001 — 일봉 조회 실패는 다음 실행에서 재시도
            continue
        dates = sorted({str(b.get("date")): b for b in bars if b.get("date")}.items())
        date_list = [d for d, _ in dates]
        close_map = {str(b.get("date")): b.get("close") for b in bars if b.get("date")}
        if not date_list:
            continue
        idx_map = {d: i for i, d in enumerate(date_list)}

        for r in ticker_rows:
            slot_id = r.get("slot_id")
            sd = _parse_slot_id(slot_id)
            if sd is None:
                continue
            sig_date = sd.strftime("%Y%m%d")
            i = idx_map.get(sig_date)
            if i is None:
                continue  # 조회 기간 밖(또는 비거래일) — 다음 실행에서 재시도
            if r.get("slot_type") == "regular" and sd.hour == 15 and (slot_id, ticker, "1h") not in done:
                close = close_map.get(sig_date)
                if close:
                    ev = _eval_row(r, "1h", close, f"{sd.strftime('%Y-%m-%d')} official close", "official_close", now)
                    if ev:
                        new_rows.append(ev)
            for n in DAILY_HORIZONS:
                label = HORIZON_LABELS[n]
                if (slot_id, ticker, label) in done:
                    continue
                j = i + n
                if j >= len(date_list):
                    continue  # 아직 성숙 전
                tdate = date_list[j]
                close = close_map.get(tdate)
                if not close:
                    continue
                ev = _eval_row(r, label, close, tdate, "official_close", now)
                if ev:
                    new_rows.append(ev)

    if new_rows:
        _append_jsonl(evaluations_path(root), new_rows)
        export_pick_ledger_csv(root)
    return len(new_rows)


# --------------------------------------------------------------------------- 파생 CSV
CSV_COLUMNS = [
    "slot_id", "recorded_at_kst", "slot_status", "slot_type", "universe_rank",
    "ticker", "name", "signal", "pick_action", "score", "price", "day_change_pct",
    "rsi", "volume_ratio", "foreign_net", "institution_net",
    "return_1h", "hit_1h", "return_1d", "hit_1d", "return_3d", "hit_3d",
    "return_5d", "hit_5d", "return_10d", "hit_10d", "return_20d", "hit_20d",
]


def build_pick_ledger_rows(root: Optional[Path] = None) -> list[dict]:
    """signals(상위 5픽) + evaluations → 슬롯×픽 1행의 평탄화 목록."""
    rows = _read_jsonl(signals_path(root))
    evals = _read_jsonl(evaluations_path(root))
    ev_index = {(e.get("slot_id"), e.get("ticker"), e.get("horizon")): e for e in evals}
    out = []
    for r in rows:
        if not r.get("is_top5"):
            continue
        row = {c: r.get(c) for c in ("slot_id", "recorded_at_kst", "slot_status", "slot_type",
                                      "universe_rank", "ticker", "name", "signal", "pick_action",
                                      "score", "price", "day_change_pct", "rsi", "volume_ratio",
                                      "foreign_net", "institution_net")}
        for h in ("1h", "1d", "3d", "5d", "10d", "20d"):
            ev = ev_index.get((r.get("slot_id"), r.get("ticker"), h))
            row[f"return_{h}"] = ev.get("return_pct") if ev else None
            row[f"hit_{h}"] = ev.get("hit") if ev else None
        out.append(row)
    out.sort(key=lambda x: (x.get("slot_id") or "", x.get("universe_rank") or 0))
    return out


def export_pick_ledger_csv(root: Optional[Path] = None) -> Path:
    path = picks_csv_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = build_pick_ledger_rows(root)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


# --------------------------------------------------------------------------- 실행 훅
def load_universe_from_config(config_path: str = "config/config.yaml") -> list[str]:
    """유니버스 50종목 = config.yaml monitor.watchlist (universe_50.json 과 동일 집합)."""
    try:
        import yaml

        with open(config_path, "r", encoding="utf-8") as fh:
            cfg = yaml.safe_load(fh) or {}
        wl = ((cfg.get("monitor") or {}).get("watchlist")) or []
        return [str(t) for t in wl]
    except Exception:  # noqa: BLE001
        return []


def record_run(scan_result: Optional[dict], now: Optional[datetime] = None,
               root: Optional[Path] = None, config_path: str = "config/config.yaml") -> int:
    """run_monitor_once 가 스캔 직후 호출하는 훅.

    scan_result: {"signals": {ticker: TradeSignal}, "total": int, "processed": int}
    09:00~16:00 KST 슬롯만 기록한다(08:00 프리마켓·장외는 원장 대상 아님).
    반환: 새로 쓴 신호 행 수(오류 시 0).
    """
    if not scan_result:
        return 0
    now = now or datetime.now(KST)
    info = slot_info(now)
    if info["slot_type"] not in ("regular", "close"):
        return 0
    signals = scan_result.get("signals") or {}
    if not signals:
        return 0
    universe = load_universe_from_config(config_path) if root is None else load_universe_from_config(
        str(Path(root) / config_path)
    )
    if not universe:
        universe = list(signals.keys())  # 설정을 못 읽으면 스캔된 종목 전체를 유니버스로 간주
    rows = build_slot_signal_rows(signals, now, universe_tickers=universe)
    n = record_slot(rows, root)
    # 같은 슬롯의 이전 시간대 1h 평가도 함께 시도(네트워크 불필요)
    try:
        evaluate_1h(root, now)
    except Exception:  # noqa: BLE001
        pass
    return n
