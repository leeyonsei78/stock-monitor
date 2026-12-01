"""
주간 신호 정확도 추이 리포트
stock_signal_log에 쌓인 1일차 평가 완료 신호를 주(월~일) 단위로 묶어 아래를 Slack으로 보고:
- 매수/매도 적중률, 예상 등락률 예측 오차(MAE)
- 관심(WATCH) 신호가 실제로 상승했는지 (2026-08-21 추가)
- 오전(09~14시, 당일 투자자 데이터 미집계 구간) 연속매수/매도 신호 발생 빈도
  — 히스토리 버그 수정(2026-08-21) 효과 관찰용, reason 컬럼 필요
- 주차별 평균 종합점수 — 수급 가중치 재분배(2026-08-21) 이후 점수 분포 변화 관찰용
- 가상매매(paper trading) 청산 결과 — target_hit/stop_hit/reversal_sell/timeout 비율,
  평균 수익률·보유일수 + 진입 시점 예상 등락률과 실제 청산 수익률의 방향적중·MAE (2026-08-24 추가).
  위 신호 적중률과는 독립적인 데이터 소스라 별도로 최소 건수 게이트를 두고, 신호 적중률 섹션
  데이터가 부족해도 이 섹션은 별도로 표시됨. 예상 등락률 정확도는 위 신호 적중률 섹션에도 있지만
  (1일/3일 스냅샷 비교) 이쪽은 실제 목표가/손절가/반대신호로 청산된 완결된 거래 결과와 비교하는
  것이라 더 정확함
GitHub Actions에서 매주 금요일 장마감 후 1회 실행 (.github/workflows/weekly_accuracy_report.yml,
evaluate_signals.py 이후).

**2026-12-01 포맷 개편 (사용자 요청: "슬랙 전송을 최대한 요약, 결과만 딱")**
이전에는 주마다 긴 문장형 라인("매수 12/28적중(평균 +0.5%) | 예측 방향적중 ... | 관심(WATCH) ..."),
사유별 세부 적중률 두 블록(누적 전체/가드 이후)을 각각 여러 줄, 가상매매 주별 줄까지 합쳐 35줄
안팎이었다. 지금은 같은 수치를 훨씬 짧은 표기(`매수 12/28 (43%) 평균 +0.5%`)로 바꾸고
` · ` 로 이어 한 섹션 1~2줄로 모았다. **계산식은 하나도 바꾸지 않았다**(적중 판정·MAE·방향적중·
평균점수·사유 분류 동일) — 표시만 압축했다. build_report()가 순수 함수라 tests/test_slack_format.py가
포맷을 검증한다.
"""
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, date, timezone
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.monitor.supabase_store import SupabaseSignalStore
from src.analysis.signal_generator import SignalType
from src.utils.logger import setup_logger
from slack_sdk import WebClient

logger = setup_logger("weekly_accuracy_report")
KST = ZoneInfo("Asia/Seoul")

BUY_TYPES = {SignalType.BUY.value, SignalType.STRONG_BUY.value}
SELL_TYPES = {SignalType.SELL.value, SignalType.STRONG_SELL.value}
WATCH_TYPE = SignalType.WATCH.value  # "관심"

MIN_ROWS_FOR_REPORT = 5  # 이보다 적으면 "데이터 수집 중" 메시지만 전송
MORNING_LAG_START, MORNING_LAG_END = 9, 14  # 당일 투자자 데이터 미집계 구간(KST)
WEEKS_TO_SHOW = 8        # 주별 추이에 표시할 최근 주 수 (Slack 메시지 길이 방어)
VT_WEEKS_TO_SHOW = 4     # 가상매매 주별 표시 최근 주 수

VT_MIN_ROWS_FOR_REPORT = 5  # 가상매매 청산 결과 최소 건수 (신호 적중률 섹션과 별도 게이트)
VT_REASON_LABEL = {
    "target_hit": "익절",
    "stop_hit": "손절",
    "reversal_sell": "반대신호",
    "timeout": "타임아웃",
}


def is_hit(signal_type: str, return_pct: float) -> bool:
    if signal_type in BUY_TYPES:
        return return_pct > 0
    if signal_type in SELL_TYPES:
        return return_pct < 0
    return False


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())  # 그 주의 월요일


def _pct(hits: int, n: int) -> str:
    return f"{hits / n * 100:.0f}%" if n else "-"


# ── 표시 헬퍼 (계산은 기존과 동일, 표기만 압축) ──────────────────────
def _hit_line(rows: list[dict]) -> str:
    """매수/매도 적중률 + 평균 수익률 + 관심 상승 건수 한 줄."""
    parts = []
    for name, types in [("매수", BUY_TYPES), ("매도", SELL_TYPES)]:
        group = [r for r in rows if r["signal_type"] in types]
        if not group:
            continue
        hits = sum(1 for r in group if is_hit(r["signal_type"], r["return_1d_pct"]))
        avg = sum(r["return_1d_pct"] for r in group) / len(group)
        parts.append(f"{name} {hits}/{len(group)} ({_pct(hits, len(group))}) 평균 {avg:+.1f}%")

    watch_rows = [r for r in rows if r["signal_type"] == WATCH_TYPE]
    if watch_rows:
        w_hits = sum(1 for r in watch_rows if r["return_1d_pct"] > 0)
        w_avg = sum(r["return_1d_pct"] for r in watch_rows) / len(watch_rows)
        parts.append(f"관심 {len(watch_rows)}건 중 상승 {w_hits} (평균 {w_avg:+.1f}%)")

    return " · ".join(parts) if parts else "데이터 없음"


def _rate_line(rows: list[dict]) -> str:
    """주별 추이용 초압축 한 줄 — '매수 45% · 매도 40%'."""
    parts = []
    for name, types in [("매수", BUY_TYPES), ("매도", SELL_TYPES)]:
        group = [r for r in rows if r["signal_type"] in types]
        if not group:
            continue
        hits = sum(1 for r in group if is_hit(r["signal_type"], r["return_1d_pct"]))
        parts.append(f"{name} {_pct(hits, len(group))}")
    return " · ".join(parts) if parts else "데이터 없음"


def _horizon_line(rows: list[dict]) -> str:
    """1일→3일 지평 적중 비교 (3일차 평가가 끝난 신호만, 그룹당 5건 이상).

    2026-09-11 추가 배경: ATR×2.5 목표가는 통상 하루 안에 안 닿는 폭이라 "신호 방향은 맞는데
    1일 평가가 너무 이르다"는 가설을 analyze_signal_metadata_correlation 쪽 진단으로 확인한 결과
    매수가 1일 29%→3일 44%로 뚜렷이 개선됨 — 1일 수치만 보면 오판할 수 있어 병기한다.
    """
    def _dir_hit(signal_type: str, ret: float) -> bool:
        return ret < 0 if signal_type in SELL_TYPES else ret > 0  # 매수/관심은 상승, 매도는 하락

    d3_rows = [r for r in rows if r.get("return_3d_pct") is not None]
    parts = []
    for name, types in [("매수", BUY_TYPES), ("매도", SELL_TYPES), ("관심", {WATCH_TYPE})]:
        group = [r for r in d3_rows if r["signal_type"] in types]
        if len(group) < 5:
            continue
        hits_1d = sum(1 for r in group if _dir_hit(r["signal_type"], r["return_1d_pct"]))
        hits_3d = sum(1 for r in group if _dir_hit(r["signal_type"], r["return_3d_pct"]))
        parts.append(f"{name} {hits_1d}→{hits_3d}/{len(group)}")
    return f"1일→3일 {(' · '.join(parts))}" if parts else ""


def _prediction_line(rows: list[dict]) -> str:
    """예상 등락률 예측 정확도 (방향적중 + MAE)."""
    pred_rows = [r for r in rows if r.get("expected_return_pct") is not None]
    if not pred_rows:
        return ""
    errors = [abs(r["return_1d_pct"] - r["expected_return_pct"]) for r in pred_rows]
    mae = sum(errors) / len(errors)
    dir_hits = sum(
        1 for r in pred_rows
        if (r["return_1d_pct"] >= 0) == (r["expected_return_pct"] >= 0)
    )
    return f"예상등락률 방향 {dir_hits}/{len(pred_rows)} ({_pct(dir_hits, len(pred_rows))}) · MAE {mae:.1f}%p"


def _score_line(rows: list[dict]) -> str:
    """타입별 평균 종합점수.

    2026-09-04 수정 유지: 매수·관심은 설계상 양수, 매도는 대부분 음수라 셋을 섞으면
    "그 주 신호 품질"이 아니라 "매수/매도/관심 비율"을 반영하게 됨 — 타입별로 분리 표기.
    """
    parts = []
    for name, types in [("매수", BUY_TYPES), ("매도", SELL_TYPES), ("관심", {WATCH_TYPE})]:
        group = [r for r in rows if r["signal_type"] in types]
        if group:
            avg_score = sum(r["score"] for r in group) / len(group)
            parts.append(f"{name} {avg_score:+.3f}")
    return f"평균점수 {' / '.join(parts)}" if parts else ""


def _morning_line(rows: list[dict]) -> str:
    """오전(당일 수급 미집계 구간) 연속매수/매도 신호 건수."""
    streak_morning = sum(
        1 for r in rows
        if "연속" in (r.get("reason") or "")
        and MORNING_LAG_START <= r["_alerted_kst"].hour < MORNING_LAG_END
    )
    return f"오전({MORNING_LAG_START}~{MORNING_LAG_END}시) 연속신호 {streak_morning}건" if streak_morning else ""


# 매도 신호 "단독조건"별 세부 적중률 (2026-08-28 추가)
# 도입 배경: 8/28 주간 리포트에서 매도 적중률 51.2%(거의 랜덤), 매도 발동 시점 평균
# 종합점수가 오히려 양수로 확인돼 signal_generator._classify_signal()의 RSI 과매수/
# 외국인 연속매도 "단독조건" 가드를 score<0 → standalone_score_max(-0.15)로 강화했음
# (config/strategy.yaml sell_conditions 참고). 기존 "오전 연속매수/매도 신호 N건" 줄은
# 빈도만 셀 뿐 그 신호들의 적중률은 안 보여줘서, 이 강화가 실제로 도움됐는지 판단할
# 근거가 없었음 — 이 함수가 그 공백을 메움. 카테고리는 배타적이지 않음(reason이
# " / "로 여러 사유를 동시에 담을 수 있어 한 신호가 여러 카테고리에 겹쳐 들어갈 수 있음).
_SELL_REASON_CATEGORIES = (
    ("종합점수기반", "종합 점수 낮음"),
    ("RSI과매수단독", "RSI 과매수"),
    ("외국인연속매도단독", "연속 매도"),
    ("당일급락오버라이드", "당일 급락"),
)
SELL_REASON_MIN_ROWS = 5  # 카테고리별 최소 표본 — 이보다 적으면 생략(노이즈 방지, 위 MIN_ROWS_FOR_REPORT와 동일 원칙)

# RSI 과매수/외국인 연속매도 단독조건 가드를 score<0 → standalone_score_max(-0.15)로 강화한 날짜
# (config/strategy.yaml sell_conditions.standalone_score_max, 2026-08-28 도입). "누적 전체"
# 매도 사유별 적중률은 이 날짜 이전(느슨한 가드) 데이터가 섞여 있어, 실측(2026-09-04 정식 검토)으로
# 이 날짜 이후만 필터링하면 외국인연속매도단독 38%→62%, 당일급락오버라이드 56%→65%로 꽤 다르게
# 나옴 — "누적 전체"만 보면 가드 강화 효과를 실제보다 나쁘게 오판하기 쉬워 필터링 버전을 병기한다.
STANDALONE_GUARD_DATE = date(2026, 8, 28)


def _sell_reason_line(rows: list[dict], since: date | None = None) -> str:
    """매도 신호를 발동 사유별로 나눠 적중률·평균수익률·평균종합점수 표기 (압축 한 줄).
    표본이 SELL_REASON_MIN_ROWS 미만인 카테고리는 노이즈 방지를 위해 생략.
    since가 주어지면 그 날짜(KST, alerted_at 기준) 이후 알림만 대상 — rows는 build_report에서
    "_alerted_kst" 키가 채워진 상태로 전달되어야 함."""
    sell_rows = [r for r in rows if r["signal_type"] in SELL_TYPES and r.get("reason")]
    if since is not None:
        sell_rows = [r for r in sell_rows if r["_alerted_kst"].date() >= since]
    parts = []
    for label, keyword in _SELL_REASON_CATEGORIES:
        group = [r for r in sell_rows if keyword in r["reason"]]
        if len(group) < SELL_REASON_MIN_ROWS:
            continue
        hits = sum(1 for r in group if r["return_1d_pct"] < 0)
        avg = sum(r["return_1d_pct"] for r in group) / len(group)
        avg_score = sum(r["score"] for r in group) / len(group)
        parts.append(
            f"{label} {_pct(hits, len(group))}({hits}/{len(group)}) {avg:+.1f}%/{avg_score:+.2f}"
        )
    return " · ".join(parts)


# 매수 신호 "AND조건 우회 경로"별 세부 적중률 (2026-09-02 추가)
# 도입 배경: 매수 적중률이 누적 39%(9/23)로 계속 저조한데(2026-09-02 확인), 매도 때(위
# _sell_reason_line)와 달리 이 저조함의 원인을 세부적으로 뜯어본 적이 없었음 —
# signal_generator._classify_signal()의 매수 AND조건 중 두 가지는 정상 게이트를 "우회"하는
# 예외 경로임(stale_data_override로 종합점수 게이트 자체를 건너뛰는 경우, 거래량 배율 미달이어도
# 당일 급등이면 거래량 게이트를 예외 처리하는 경우) — buy_reasons에 남는 문구로 우회 경로를 탄
# 매수와 정상 경로로 들어온 매수를 구분해 적중률을 비교. 매도 카테고리와 동일 원칙(중복 가능, 최소 5건)
_BUY_OVERRIDE_CATEGORIES = (
    ("당일급등", "당일 급등"),      # 종합점수 게이트를 stale_data_override로 우회
    ("급등거래량", "급등 거래량 예외"),   # 거래량 배율 게이트를 당일+5%로 우회
)
BUY_REASON_MIN_ROWS = 5


def _buy_reason_line(rows: list[dict]) -> str:
    """매수 신호를 우회 경로별/정상 경로로 나눠 적중률 표기 (압축 한 줄)."""
    buy_rows = [r for r in rows if r["signal_type"] in BUY_TYPES and r.get("reason")]
    parts = []

    def _stat(group: list[dict]) -> str:
        hits = sum(1 for r in group if r["return_1d_pct"] > 0)
        avg = sum(r["return_1d_pct"] for r in group) / len(group)
        return f"{_pct(hits, len(group))}({hits}/{len(group)}) {avg:+.1f}%"

    for label, keyword in _BUY_OVERRIDE_CATEGORIES:
        group = [r for r in buy_rows if keyword in r["reason"]]
        if len(group) < BUY_REASON_MIN_ROWS:
            continue
        parts.append(f"{label} {_stat(group)}")

    # 어느 우회 경로도 안 탄 "정상 조건 충족" 매수 — 우회 카테고리들의 여집합
    normal_group = [
        r for r in buy_rows
        if not any(keyword in r["reason"] for _, keyword in _BUY_OVERRIDE_CATEGORIES)
    ]
    if len(normal_group) >= BUY_REASON_MIN_ROWS:
        parts.append(f"정상 {_stat(normal_group)}")
    return " · ".join(parts)


# ── 가상매매 청산 결과 ───────────────────────────────────────────
def _vt_reason_counts(rows: list[dict]) -> str:
    """청산 사유별 건수 — target_hit/stop_hit/reversal_sell/timeout 비율이 그대로 ATR 배수
    (atr_stop_multiplier/atr_target_multiplier) 튜닝 근거가 됨: timeout 비율이 높으면
    목표/손절폭이 실제 변동성 대비 너무 넓게 잡혀있다는 뜻."""
    by_reason: dict[str, int] = defaultdict(int)
    for r in rows:
        by_reason[r.get("exit_reason") or "?"] += 1
    return " · ".join(
        f"{VT_REASON_LABEL.get(k, k)} {v}" for k, v in sorted(by_reason.items(), key=lambda x: -x[1])
    )


def _vt_stat_line(rows: list[dict]) -> str:
    """가상매매 청산 요약 한 줄 — 사유 건수 | 평균수익률 | 평균보유일수 (+예상등락률 정확도)."""
    avg_return = sum(r["return_pct"] for r in rows) / len(rows)
    avg_hold = sum(r["hold_days"] for r in rows) / len(rows)
    line = f"{_vt_reason_counts(rows)} · 평균 {avg_return:+.1f}% · {avg_hold:.1f}거래일"

    # 진입 시점 예상 등락률 vs 실제 청산 수익률 비교 — evaluate_signals.py의 1일/3일 스냅샷 비교보다
    # 더 정확함: 실제 목표가/손절가/반대신호로 청산된 "완결된 거래" 결과와 비교하는 것이라서 (2026-08-24 추가)
    pred_rows = [r for r in rows if r.get("expected_return_pct") is not None]
    if pred_rows:
        errors = [abs(r["return_pct"] - r["expected_return_pct"]) for r in pred_rows]
        mae = sum(errors) / len(errors)
        dir_hits = sum(
            1 for r in pred_rows
            if (r["return_pct"] >= 0) == (r["expected_return_pct"] >= 0)
        )
        line += f" · 예상 방향 {dir_hits}/{len(pred_rows)} ({_pct(dir_hits, len(pred_rows))}) MAE {mae:.1f}%p"
    return line


def _virtual_trading_lines(vt_rows: list[dict]) -> list[str]:
    """가상매매 청산 결과 섹션 — exit_at 기준 주 단위(entry_at 아님: 포지션이 여러 주에 걸쳐
    있을 수 있어 "결과가 확정된 시점" 기준이 더 명확함)."""
    if len(vt_rows) < VT_MIN_ROWS_FOR_REPORT:
        return [f"*가상매매* 청산 {len(vt_rows)}건 — 수집 중 (최소 {VT_MIN_ROWS_FOR_REPORT}건)"]

    weeks: dict[date, list[dict]] = defaultdict(list)
    for row in vt_rows:
        exit_at = datetime.fromisoformat(row["exit_at"].replace("Z", "+00:00"))
        if exit_at.tzinfo is None:
            exit_at = exit_at.replace(tzinfo=timezone.utc)
        weeks[week_start(exit_at.astimezone(KST).date())].append(row)

    lines = [f"*가상매매* 청산 {len(vt_rows)}건"]
    for wk in sorted(weeks.keys())[-VT_WEEKS_TO_SHOW:]:
        wrows = weeks[wk]
        lines.append(f"{wk.strftime('%m/%d')}주 {len(wrows)}건 — {_vt_stat_line(wrows)}")
    lines.append(f"누적 — {_vt_stat_line(vt_rows)}")
    return lines


def build_report(rows: list[dict], vt_rows: list[dict], now: datetime | None = None) -> str:
    """주간 리포트 메시지 문자열 생성 (순수 함수 — 전송은 _send)."""
    now = now or datetime.now(KST)
    lines = [f"📈 *주간 신호 정확도* — {now.strftime('%Y-%m-%d')}", ""]

    if len(rows) < MIN_ROWS_FOR_REPORT:
        lines.append(
            f"신호 {len(rows)}건 — 수집 중 (최소 {MIN_ROWS_FOR_REPORT}건 필요)"
        )
    else:
        weeks: dict[date, list[dict]] = defaultdict(list)
        for row in rows:
            alerted_at = datetime.fromisoformat(row["alerted_at"].replace("Z", "+00:00"))
            if alerted_at.tzinfo is None:
                alerted_at = alerted_at.replace(tzinfo=timezone.utc)
            row["_alerted_kst"] = alerted_at.astimezone(KST)
            weeks[week_start(row["_alerted_kst"].date())].append(row)

        wk_list = sorted(weeks)
        cur_wk = wk_list[-1]
        cur = weeks[cur_wk]

        lines.append(f"*이번 주* {cur_wk.strftime('%m/%d')}주 ({len(cur)}건)")
        lines.append(_hit_line(cur))
        cur_metrics = [
            _horizon_line(cur), _prediction_line(cur),
            _score_line(cur), _morning_line(cur),
        ]
        cur_metrics = [x for x in cur_metrics if x]
        if cur_metrics:
            lines.append(" · ".join(cur_metrics))

        # 한 주치 데이터뿐이면 이번 주 = 누적이라 같은 숫자를 두 번 찍지 않는다 (2026-12-01)
        if len(wk_list) > 1:
            parts = [
                f"{wk.strftime('%m/%d')}주 {len(weeks[wk])}건 {_rate_line(weeks[wk])}"
                for wk in wk_list[-WEEKS_TO_SHOW:]
            ]
            lines.append(f"*주별* {' / '.join(parts)}")

            lines.append("")
            lines.append(f"*누적* {len(rows)}건")
            lines.append(_hit_line(rows))
            total_metrics = [
                _horizon_line(rows), _prediction_line(rows),
                _score_line(rows), _morning_line(rows),
            ]
            total_metrics = [x for x in total_metrics if x]
            if total_metrics:
                lines.append(" · ".join(total_metrics))

        sell = _sell_reason_line(rows)
        if sell:
            lines.append(f"매도사유 {sell}")
        sell_guard = _sell_reason_line(rows, since=STANDALONE_GUARD_DATE)
        if sell_guard:
            lines.append(f"매도사유({STANDALONE_GUARD_DATE.strftime('%m/%d')} 가드 이후) {sell_guard}")
        buy = _buy_reason_line(rows)
        if buy:
            lines.append(f"매수경로 {buy}")

    lines.append("")
    lines.extend(_virtual_trading_lines(vt_rows))
    return "\n".join(lines)


def main():
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_key = os.getenv("SUPABASE_KEY")
    if not (supabase_url and supabase_key):
        logger.error("SUPABASE 환경변수 없음 - 리포트 불가")
        return

    store = SupabaseSignalStore(supabase_url, supabase_key)

    # 서비스 시작 이후 전체 데이터를 대상으로 함 (넉넉하게 180일)
    since_iso = (datetime.now(KST) - timedelta(days=180)).astimezone(timezone.utc).isoformat()
    rows = store.get_evaluated_signals(since_iso)
    vt_rows = store.get_closed_virtual_positions(since_iso)
    logger.info(f"평가 완료 신호 {len(rows)}건 / 가상매매 청산 {len(vt_rows)}건 조회")

    _send(build_report(rows, vt_rows))


def _send(msg: str):
    print(msg)
    slack_token = os.getenv("SLACK_BOT_TOKEN")
    slack_channel = os.getenv("SLACK_CHANNEL_ID")
    if slack_token and slack_channel:
        try:
            WebClient(token=slack_token).chat_postMessage(channel=slack_channel, text=msg)
        except Exception as e:
            logger.error(f"슬랙 전송 실패: {e}")
    else:
        logger.warning("SLACK_BOT_TOKEN / SLACK_CHANNEL_ID 미설정 — 슬랙 전송 스킵")


if __name__ == "__main__":
    main()
