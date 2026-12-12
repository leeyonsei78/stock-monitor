"""
Supabase 기반 신호 저장소
GitHub Actions 실행 간 쿨다운 상태 공유
"""
import re
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple
from supabase import create_client, Client
from src.utils.logger import setup_logger

logger = setup_logger("supabase_store")

# PostgREST 스키마 캐시 오류(PGRST204)가 특정 컬럼명을 명시하는 형식 — 예:
# "Could not find the 'pbr' column of 'stock_signal_log' in the schema cache"
# (2026-09-11 PER/PBR 마이그레이션 직후 실제 관측된 형식, save_signal() 폴백에서 재사용)
_MISSING_COLUMN_RE = re.compile(r"Could not find the '(\w+)' column")

# SELECT 시 컬럼이 테이블에 아예 없을 때(42703, 마이그레이션 자체가 안 된 경우)의 오류 형식 — 예:
# "column stock_signal_log.search_rank does not exist" (2026-10-12 실측, get_evaluated_signals()
# 폴백에서 재사용). 위 _MISSING_COLUMN_RE(INSERT용 PGRST204)와는 메시지 형식이 달라 별도 패턴 필요
_MISSING_SELECT_COLUMN_RE = re.compile(r"column \w+\.(\w+) does not exist")


class SupabaseSignalStore:
    def __init__(self, url: str, key: str, cooldown_sec: int = 1800):
        self._client: Client = create_client(url, key)
        self._cooldown_sec = cooldown_sec

    def should_alert(self, ticker: str, signal_type: str) -> bool:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(seconds=self._cooldown_sec)
        ).isoformat()
        try:
            result = (
                self._client.table("stock_signal_log")
                .select("signal_type, alerted_at")
                .eq("ticker", ticker)
                .gte("alerted_at", cutoff)
                .order("alerted_at", desc=True)
                .limit(1)
                .execute()
            )
            if not result.data:
                return True
            # 신호 방향이 바뀌면 즉시 알림
            return result.data[0]["signal_type"] != signal_type
        except Exception as e:
            logger.error(f"Supabase 쿨다운 조회 실패 [{ticker}]: {e}")
            return True  # 오류 시 알림 허용

    # 최근 추가된 컬럼 — 마이그레이션 전이면 insert가 실패할 수 있어 save_signal()에서
    # 폴백 대상으로 취급 (2026-08-24, watch_blocked_by는 2026-08-25 추가, sp500_change_pct/
    # usdkrw_change_pct/short_interest_ratio/has_disclosure는 2026-08-28 추가,
    # disclosure_sentiment는 2026-09-01 추가)
    _OPTIONAL_SIGNAL_COLUMNS = (
        "vkospi", "futures_basis", "watch_blocked_by",
        "sp500_change_pct", "usdkrw_change_pct", "short_interest_ratio", "has_disclosure",
        "disclosure_sentiment", "per", "pbr", "bid_ask_ratio", "execution_strength",
        "search_rank",
        # 2026-12-12 추가 — 논문 V1/V2 구간과 수급 데이터 출처 구분용
        # (supabase_migration_2026-12-12.sql 적용 전에는 위 컬럼별 재시도 로직이 자동으로 제외한다)
        "supply_source", "experiment_phase",
    )

    def save_signal(
        self,
        ticker: str,
        signal_type: str,
        score: float,
        price: int,
        expected_return_pct: Optional[float] = None,
        reason: Optional[str] = None,
        vkospi: Optional[float] = None,
        futures_basis: Optional[float] = None,
        watch_blocked_by: Optional[list[str]] = None,
        sp500_change_pct: Optional[float] = None,
        usdkrw_change_pct: Optional[float] = None,
        short_interest_ratio: Optional[float] = None,
        has_disclosure: Optional[bool] = None,
        disclosure_sentiment: Optional[str] = None,
        per: Optional[float] = None,
        pbr: Optional[float] = None,
        bid_ask_ratio: Optional[float] = None,
        execution_strength: Optional[float] = None,
        search_rank: Optional[int] = None,
        supply_source: Optional[str] = None,
        experiment_phase: Optional[str] = None,
    ):
        row = {
            "ticker": ticker,
            "signal_type": signal_type,
            "score": score,
            "current_price": price,
        }
        if expected_return_pct is not None:
            row["expected_return_pct"] = expected_return_pct
        if reason is not None:
            row["reason"] = reason[:500]  # 컬럼 길이 방어
        # 신호 발생 시점 VKOSPI/선물 베이시스 — 시장 레짐 참고용, 아직 점수엔 미반영 (2026-08-24 추가)
        # 데이터 쌓이면 예측 오차(evaluate_signals.py)와의 상관관계로 반영 여부 판단 예정
        if vkospi is not None:
            row["vkospi"] = vkospi
        if futures_basis is not None:
            row["futures_basis"] = futures_basis
        # WATCH일 때 어떤 매수 AND조건에 막혔는지(rsi/volume/foreign/ma20, 콤마 구분) — 나중에
        # 게이트별 성과를 통계로 분리하기 위함 (2026-08-25 추가, signal_generator._classify_signal 참고)
        if watch_blocked_by:
            row["watch_blocked_by"] = ",".join(watch_blocked_by)
        # 해외 지수·환율/공매도 비중/당일 공시 여부 — 전부 정보성 기록만, 아직 점수엔 미반영
        # (VKOSPI/선물 베이시스와 동일 원칙, 2026-08-28 추가)
        if sp500_change_pct is not None:
            row["sp500_change_pct"] = sp500_change_pct
        if usdkrw_change_pct is not None:
            row["usdkrw_change_pct"] = usdkrw_change_pct
        if short_interest_ratio is not None:
            row["short_interest_ratio"] = short_interest_ratio
        if has_disclosure is not None:
            row["has_disclosure"] = has_disclosure
        # 공시 호재/악재 분류 (2026-09-01 추가) — dart_api._classify_sentiment() 참고,
        # 키워드 매칭 기반 검증 안 된 휴리스틱. has_disclosure와 별개 컬럼(공시가 있어도
        # 분류 불가하면 "중립"이 저장되고, 공시 자체가 없으면 None으로 남음)
        if disclosure_sentiment is not None:
            row["disclosure_sentiment"] = disclosure_sentiment
        # PER/PBR (2026-09-11 추가) — 기술적 지표·수급과 다른 축(밸류에이션)의 정보성 기록,
        # 위 지표들과 동일 원칙(아직 점수엔 미반영, 데이터 쌓이면 반영 여부 판단)
        if per is not None:
            row["per"] = per
        if pbr is not None:
            row["pbr"] = pbr
        # 실시간 호가 매수/매도 잔량 비율 (2026-09-11 추가) — EOD 투자자 수급과 달리 그 순간의
        # 실시간 압력, 아직 점수엔 미반영(위 PER/PBR과 동일 원칙)
        if bid_ask_ratio is not None:
            row["bid_ask_ratio"] = bid_ask_ratio
        # 당일 체결강도(TR FHKST01010300 tday_rltv, 100 기준 매수/매도 우위) — 위 호가잔량과
        # 마찬가지로 EOD 수급과 다른 실시간 지표, 아직 점수엔 미반영(2026-09-11 추가)
        if execution_strength is not None:
            row["execution_strength"] = execution_strength
        # 네이버금융 인기검색종목 순위 (2026-09-19 추가) — 완전히 다른 축(대중 관심도)의
        # 정보성 기록, 위 지표들과 동일 원칙(아직 점수엔 미반영). 순위 밖이면 None(0등이 아님)
        if search_rank is not None:
            row["search_rank"] = search_rank
        # 수급 데이터 출처(confirmed/provisional/stale) + 실험 구간(v1_confirmed_only/v2_provisional_supply)
        # — 2026-12-12 추가. 논문에서 V1(장중 수급 없음)과 V2(장중 가집계 반영) 표본을 나누는 기준.
        if supply_source is not None:
            row["supply_source"] = supply_source
        if experiment_phase is not None:
            row["experiment_phase"] = experiment_phase

        # 위 선택 컬럼들이 아직 마이그레이션 안 됐거나(신규 컬럼) 마이그레이션 직후 PostgREST
        # 스키마 캐시가 아직 안 돌았을 수 있음(2026-09-11 PER/PBR 사례로 실측, CLAUDE.md 참고)
        # — 이걸로 신호 로깅(쿨다운의 근간) 전체가 막히면 안 되므로 실패하면 재시도함.
        # 컬럼이 12개(2026-09-14 기준)로 늘면서 예전처럼 "실패하면 전부 스트립"이면 문제
        # 컬럼 1개 때문에 나머지 11개 선택 지표 값까지 매번 같이 날아감 — PostgREST 에러가
        # 컬럼명을 특정하면(위 정규식) 그 컬럼 하나만 제거하고 재시도해 나머지는 보존,
        # 특정 못 하면(형식이 다른 에러 등) 기존처럼 선택 컬럼 전부를 제거하는 것으로 안전하게 폴백
        attempts_left = len(self._OPTIONAL_SIGNAL_COLUMNS) + 1
        while attempts_left > 0:
            attempts_left -= 1
            try:
                self._client.table("stock_signal_log").insert(row).execute()
                return
            except Exception as e:
                m = _MISSING_COLUMN_RE.search(str(e))
                col = m.group(1) if m else None
                if col and col in self._OPTIONAL_SIGNAL_COLUMNS and row.pop(col, None) is not None:
                    logger.warning(f"[{ticker}] '{col}' 컬럼 저장 실패({e}) — 그 컬럼만 제외하고 재시도")
                    continue
                stripped = [c for c in self._OPTIONAL_SIGNAL_COLUMNS if row.pop(c, None) is not None]
                if stripped:
                    logger.warning(f"[{ticker}] {stripped} 포함 저장 실패({e}) — 원인 컬럼 특정 불가, 전부 제외하고 재시도")
                    continue
                logger.error(f"Supabase 신호 저장 실패(재시도 포함) [{ticker}]: {e}")
                return

    # ── 5분 변화율 추적 ──────────────────────────────────────────
    def save_price_snapshot(self, ticker: str, price: int):
        """직전 스캔 가격 저장 (5분 변화율 계산용)"""
        try:
            self._client.table("stock_price_snapshot").upsert({
                "ticker": ticker,
                "price": price,
                "scanned_at": datetime.now(timezone.utc).isoformat(),
            }).execute()
        except Exception as e:
            logger.error(f"Supabase 가격 스냅샷 저장 실패 [{ticker}]: {e}")

    def get_last_price(self, ticker: str) -> Optional[int]:
        """직전 스캔 가격 조회 (5분 변화율 계산용)"""
        try:
            result = (
                self._client.table("stock_price_snapshot")
                .select("price, scanned_at")
                .eq("ticker", ticker)
                .execute()
            )
            if result.data:
                return int(result.data[0]["price"])
            return None
        except Exception as e:
            logger.error(f"Supabase 가격 스냅샷 조회 실패 [{ticker}]: {e}")
            return None

    # ── 신호 성과 추적 (매수/매도 적중 여부 검증용) ────────────────
    def get_signals_pending_evaluation(self, since_iso: str) -> list[dict]:
        """3일차 결과가 아직 없는 최근 신호 조회 (1일차 평가 대상도 여기 포함됨)"""
        try:
            result = (
                self._client.table("stock_signal_log")
                .select(
                    "id, ticker, signal_type, score, current_price, alerted_at, "
                    "price_after_1d, price_after_3d, expected_return_pct"
                )
                .is_("price_after_3d", "null")
                .gte("alerted_at", since_iso)
                .execute()
            )
            return result.data or []
        except Exception as e:
            logger.error(f"신호 평가 대상 조회 실패: {e}")
            return []

    _BASE_EVAL_COLUMNS = (
        "id, ticker, signal_type, score, current_price, alerted_at, "
        "return_1d_pct, return_3d_pct, expected_return_pct, reason"
    )
    # VKOSPI/코스피200선물베이시스/해외지수·환율/공매도비중/공시 — 아직 신호 점수엔 미반영,
    # analyze_signal_metadata_correlation.py(2026-09-01 추가)의 상관관계 분석용으로 추가 조회
    _METADATA_EVAL_COLUMNS = (
        "vkospi, futures_basis, sp500_change_pct, usdkrw_change_pct, "
        "short_interest_ratio, has_disclosure, disclosure_sentiment, watch_blocked_by, "
        "per, pbr, bid_ask_ratio, execution_strength, search_rank"
    )

    def get_evaluated_signals(self, since_iso: str) -> list[dict]:
        """1일차 평가가 완료된 신호 전체 조회 (주간 추이 리포트/신규 지표 상관관계 분석 공용).
        확장 컬럼(_METADATA_EVAL_COLUMNS) 포함 조회가 실패하면(마이그레이션 전 환경 등)
        기본 컬럼만으로 재시도 — save_signal()의 insert 폴백과 동일한 원칙(2026-09-01 추가).

        2026-10-12 컬럼 단위로 정밀화(save_signal()의 2026-09-17 수정과 동일한 이유) — 기존엔
        확장 컬럼 중 단 하나라도 없으면(예: search_rank 마이그레이션 누락) 전부를 한 번에
        스트립하는 전부-아니면-전무 폴백이라, 그 한 컬럼 때문에 나머지 11개 정상 메타데이터
        컬럼(vkospi/futures_basis/per/pbr/bid_ask_ratio/execution_strength/watch_blocked_by 등)
        까지 매번 조용히 다 같이 빠져서, 이 메타데이터를 쓰는 모든 상관관계 분석이 실제로는
        빈 값으로 돌고 있었음 — 실측: search_rank 컬럼이 실제로 마이그레이션 안 된 상태라
        "column stock_signal_log.search_rank does not exist"(42703) 오류가 매번 발생, 그 결과
        bid_ask_ratio/execution_strength 등 멀쩡한 컬럼들도 전부 None으로 조회됨. SELECT 오류
        형식은 INSERT(PGRST204, _MISSING_COLUMN_RE)와 달라 별도 정규식(_MISSING_SELECT_COLUMN_RE)
        사용, 원인 컬럼을 특정하면 그 컬럼 하나만 빼고 재시도(최대 메타 컬럼 수만큼 반복).

        2026-10-23 PostgREST 1000행 cap 페이지네이션 추가 — 2026-10-15 투자자 수급 아카이브
        진단 쿼리에서 발견한 것과 동일한 버그가 여기에도 있었음(단발 .execute()로 PostgREST
        기본 max-rows 1000에 묶임). `order("alerted_at")` 오름차순 + cap이라 총 평가완료
        건수가 1000을 넘으면 항상 가장 오래된 1000건만 반환되고 그 이후 신규 신호는 영구히
        누락됨 — 실측: 2026-10-16/10-23 두 주간 리포트의 누적 수치(매수 52/116·매도
        226/445·관심 179/439, 합계 정확히 1000건)가 바이트 단위로 동일해 발견. 10/19주 이후
        신호가 약 1주일째 이 경로를 쓰는 모든 분석(주간 리포트, analyze_signal_metadata_
        correlation.py)에서 조용히 빠지고 있었음 — `.range()` 페이지네이션 루프로 수정."""
        meta_cols = self._METADATA_EVAL_COLUMNS.split(", ")
        attempts_left = len(meta_cols) + 1
        while attempts_left > 0:
            attempts_left -= 1
            select_cols = f"{self._BASE_EVAL_COLUMNS}, {', '.join(meta_cols)}" if meta_cols else self._BASE_EVAL_COLUMNS
            try:
                rows: list[dict] = []
                page_size = 1000
                offset = 0
                while True:
                    page = (
                        self._client.table("stock_signal_log")
                        .select(select_cols)
                        .not_.is_("return_1d_pct", "null")
                        .gte("alerted_at", since_iso)
                        .order("alerted_at")
                        .range(offset, offset + page_size - 1)
                        .execute()
                    ).data or []
                    rows.extend(page)
                    if len(page) < page_size:
                        break
                    offset += page_size
                return rows
            except Exception as e:
                m = _MISSING_SELECT_COLUMN_RE.search(str(e))
                col = m.group(1) if m else None
                if col and col in meta_cols:
                    meta_cols.remove(col)
                    logger.warning(f"'{col}' 컬럼 조회 실패({e}) — 그 컬럼만 제외하고 재시도")
                    continue
                if meta_cols:
                    logger.warning(f"확장 컬럼 포함 조회 실패({e}) — 원인 컬럼 특정 불가, 기본 컬럼만으로 재시도")
                    meta_cols = []
                    continue
                logger.error(f"신호 평가 완료 목록 조회 실패: {e}")
                return []
        return []

    def update_signal_evaluation(self, row_id: int, fields: dict):
        try:
            self._client.table("stock_signal_log").update(fields).eq("id", row_id).execute()
        except Exception as e:
            logger.error(f"신호 평가 결과 저장 실패 [id={row_id}]: {e}")

    # ── 가상매매(paper trading) 추적 (2026-08-24 추가) ─────────────
    # 매수/관심 신호를 "지금 샀다고 가정"하고 목표가/손절가/반대신호 도달까지 추적하는
    # stock_virtual_position 테이블 CRUD. evaluate_signals.py의 1일/3일 스냅샷 평가와는
    # 별개 — 이건 리스크관리(목표/손절 설정)까지 포함한 실제 거래 결과를 검증하기 위함.
    def get_open_virtual_position(self, ticker: str) -> Optional[dict]:
        """이미 열린 가상 포지션이 있는지 확인 (중복 진입 방지)"""
        try:
            result = (
                self._client.table("stock_virtual_position")
                .select("id")
                .eq("ticker", ticker)
                .eq("status", "open")
                .limit(1)
                .execute()
            )
            return result.data[0] if result.data else None
        except Exception as e:
            logger.error(f"가상 포지션 조회 실패 [{ticker}]: {e}")
            return None  # 오류 시 중복 방지 우선 — 새로 열지 않고 다음 스캔에 재시도

    # 최근 추가된 컬럼 — 마이그레이션 전이면 insert가 실패할 수 있어 폴백 대상으로 취급
    # (2026-08-25 추가. expected_return_pct는 2026-08-24에 폴백 없이 추가했다가 마이그레이션
    # 전 신규 진입이 전부 조용히 막혔던 전례가 있어 이번엔 처음부터 방어함 — expected_return_pct
    # 자체는 이미 마이그레이션 완료된 운영 컬럼이라 이 폴백 대상에서 제외)
    _OPTIONAL_VIRTUAL_POSITION_COLUMNS = ("is_stale_entry", "watch_blocked_by")

    def open_virtual_position(
        self,
        ticker: str,
        name: str,
        signal_type: str,
        entry_price: int,
        qty: int,
        target_price: int,
        stop_price: int,
        target_pct: float,
        stop_pct: float,
        expected_return_pct: Optional[float] = None,
        is_stale_entry: Optional[bool] = None,
        watch_blocked_by: Optional[list[str]] = None,
    ) -> Optional[int]:
        row = {
            "ticker": ticker,
            "name": name,
            "signal_type": signal_type,
            "entry_price": entry_price,
            "qty": qty,
            "target_price": target_price,
            "stop_price": stop_price,
            "target_pct": target_pct,
            "stop_pct": stop_pct,
        }
        # 진입 시점의 예상 등락률(ATR×신호강도 경험적 추정치) 저장 — 청산 후 실제 수익률과
        # 비교해 "예측이 실제 거래 결과와 얼마나 맞았는지" 정확도 계산에 사용 (2026-08-24 추가)
        if expected_return_pct is not None:
            row["expected_return_pct"] = expected_return_pct
        # 진입 시점 당일 수급 미집계 여부 — 미집계 시점 진입과 정상 시점 진입의 성과를 나중에
        # 나눠서 비교하기 위함 (2026-08-25 추가)
        if is_stale_entry is not None:
            row["is_stale_entry"] = is_stale_entry
        # WATCH 신호로 진입한 경우 어떤 게이트(rsi/volume/foreign/ma20)에 막혔었는지 — 게이트별
        # 성과를 나중에 통계로 분리하기 위함 (2026-08-25 추가)
        if watch_blocked_by:
            row["watch_blocked_by"] = ",".join(watch_blocked_by)

        try:
            result = self._client.table("stock_virtual_position").insert(row).execute()
            return result.data[0]["id"] if result.data else None
        except Exception as e:
            stripped = [c for c in self._OPTIONAL_VIRTUAL_POSITION_COLUMNS if row.pop(c, None) is not None]
            if stripped:
                logger.warning(f"[{ticker}] {stripped} 포함 가상포지션 저장 실패({e}) — 제외하고 재시도 (컬럼 마이그레이션 필요할 수 있음)")
                try:
                    result = self._client.table("stock_virtual_position").insert(row).execute()
                    return result.data[0]["id"] if result.data else None
                except Exception as e2:
                    logger.error(f"가상 포지션 진입 저장 실패(재시도 포함) [{ticker}]: {e2}")
                    return None
            logger.error(f"가상 포지션 진입 저장 실패 [{ticker}]: {e}")
            return None

    def get_all_open_virtual_positions(self) -> list[dict]:
        try:
            result = (
                self._client.table("stock_virtual_position")
                .select("*")
                .eq("status", "open")
                .execute()
            )
            return result.data or []
        except Exception as e:
            logger.error(f"오픈 가상 포지션 목록 조회 실패: {e}")
            return []

    def close_virtual_position(
        self, row_id: int, exit_price: int, exit_reason: str,
        return_pct: float, hold_days: int,
    ):
        try:
            self._client.table("stock_virtual_position").update({
                "status": "closed",
                "exit_price": exit_price,
                "exit_at": datetime.now(timezone.utc).isoformat(),
                "exit_reason": exit_reason,
                "return_pct": return_pct,
                "hold_days": hold_days,
            }).eq("id", row_id).execute()
        except Exception as e:
            logger.error(f"가상 포지션 청산 저장 실패 [id={row_id}]: {e}")

    def get_closed_virtual_positions(self, since_iso: str) -> list[dict]:
        """청산 완료된 가상 포지션 조회 (주간 리포트용).
        is_stale_entry/watch_blocked_by는 마이그레이션 전이면 select 자체가 실패할 수 있어(insert와
        달리 select는 컬럼 존재 여부와 무관하게 부분 실패가 안 됨) 먼저 포함해서 시도하고, 실패하면
        둘 다 빼고 재시도 — 마이그레이션 전에도 기존 리포트가 깨지지 않도록 함 (2026-08-25)

        2026-10-23 PostgREST 1000행 cap 페이지네이션 추가 — get_evaluated_signals()에서 실제로
        터진 것과 동일한 버그가 여기도 단발 .execute()라 잠재돼 있었음. 가상매매 청산 건수는
        아직 316건(<1000)이라 아직 발현은 안 됐지만, 계속 쌓이면 똑같이 가장 오래된 1000건에서
        멈추고 신규 청산이 조용히 누락될 것이라 선제 수정."""
        base_cols = (
            "id, ticker, name, signal_type, entry_price, entry_at, "
            "exit_price, exit_at, exit_reason, return_pct, hold_days, expected_return_pct"
        )

        def _paginated(select_cols: str) -> list[dict]:
            rows: list[dict] = []
            page_size = 1000
            offset = 0
            while True:
                page = (
                    self._client.table("stock_virtual_position")
                    .select(select_cols)
                    .eq("status", "closed")
                    .gte("exit_at", since_iso)
                    .order("exit_at")
                    .range(offset, offset + page_size - 1)
                    .execute()
                ).data or []
                rows.extend(page)
                if len(page) < page_size:
                    break
                offset += page_size
            return rows

        try:
            return _paginated(base_cols + ", is_stale_entry, watch_blocked_by")
        except Exception:
            pass
        try:
            return _paginated(base_cols)
        except Exception as e:
            logger.error(f"청산 완료 가상 포지션 조회 실패: {e}")
            return []

    # ── KIS 토큰 캐싱 (30분마다 재발급 방지) ──────────────────────
    def save_access_token(self, token: str, expires_at: datetime, env_tag: str | None = "mock"):
        """KIS 액세스 토큰 Supabase에 저장 (실행 간 재사용)

        env_tag (2026-12-12 추가): "mock"/"real" 접두어를 붙여 저장한다. 2026-12-12 실계좌 전환 전에는
        모의투자 토큰만 캐시됐고 테이블은 한 행(id=1)뿐이라, 그대로 두면 모의투자 토큰이 살아있는 동안
        실전 도메인 요청에 그 토큰이 재사용되어 401로 전 종목 조회가 실패한다.
        """
        stored = f"{env_tag}:{token}" if env_tag else token
        try:
            logger.info("KIS 토큰 Supabase 저장 시도...")
            self._client.table("stock_kis_token_cache").delete().neq("id", 0).execute()
            result = self._client.table("stock_kis_token_cache").insert({
                "id": 1,
                "access_token": stored,
                "expires_at": expires_at.isoformat(),
            }).execute()
            if result.data:
                logger.info("KIS 토큰 Supabase 저장 성공")
            else:
                logger.error(f"KIS 토큰 저장 응답 없음: {result}")
        except Exception as e:
            logger.error(f"KIS 토큰 저장 실패: {e}")

    def get_access_token(self, env_tag: str | None = None) -> Tuple[Optional[str], Optional[datetime]]:
        """KIS 액세스 토큰 조회 (유효 시 재사용)

        env_tag가 주어지면 저장된 토큰의 환경 접두어(mock:/real:)와 일치할 때만 돌려준다.
        접두어가 없는 값은 2026-12-12 이전(모의투자 전용 시절)에 저장된 것이므로
        env_tag="real" 요청에는 쓰지 않는다(없는 것으로 처리 → 새로 발급).
        """
        try:
            result = (
                self._client.table("stock_kis_token_cache")
                .select("access_token, expires_at")
                .execute()
            )
            if result.data:
                raw_token = result.data[0]["access_token"]
                expires_raw = result.data[0]["expires_at"]
                expires_at = datetime.fromisoformat(expires_raw)
                if expires_at.tzinfo is None:
                    expires_at = expires_at.replace(tzinfo=timezone.utc)
                # env 접두어 분리 (JWT에는 ':'가 없으므로 첫 ':' 기준 분리가 안전)
                stored_env, token = None, raw_token
                if isinstance(raw_token, str) and ":" in raw_token:
                    head, _, rest = raw_token.partition(":")
                    if head in ("mock", "real"):
                        stored_env, token = head, rest
                if env_tag and stored_env != env_tag:
                    logger.info(
                        f"KIS 토큰 캐시 환경 불일치(저장={stored_env or 'legacy_mock'}, 요청={env_tag}) "
                        f"→ 신규 발급"
                    )
                    return None, None
                logger.info(f"KIS 토큰 Supabase 조회 성공 (만료: {expires_at.isoformat()}, env={stored_env or 'legacy'})")
                return token, expires_at
            logger.info("KIS 토큰 Supabase 캐시 없음 → 신규 발급")
        except Exception as e:
            logger.error(f"KIS 토큰 조회 실패: {e}")
        return None, None

    # ── 투자자 수급 일일 아카이빙 (2026-08-25 추가) ────────────────
    # KIS inquire-investor(FHKST01010900)가 최근 30거래일치만 제공해 과거 수급으로
    # 백테스트가 불가능한 제약(위 backtest_technical_score.py 독스트링 참고)을 완화하기
    # 위해, archive_investor_data.py가 매일 장마감 후 당일(미집계 아닌) 수급을 이 테이블에
    # 쌓아 자체 히스토리를 만든다 — 지금 시작해야 나중에 그만큼 쓸 수 있는 데이터라 지연
    # 없이 도입. (ticker, archive_date) unique라 같은 날 재실행해도 upsert로 안전
    def upsert_investor_archive(
        self, ticker: str, name: str, archive_date: str,
        foreign: int, institution: int, individual: int, program: int,
    ) -> bool:
        try:
            self._client.table("stock_investor_daily_archive").upsert(
                {
                    "ticker": ticker,
                    "name": name,
                    "archive_date": archive_date,
                    "foreign_qty": foreign,
                    "institution_qty": institution,
                    "individual_qty": individual,
                    "program_qty": program,
                },
                on_conflict="ticker,archive_date",
            ).execute()
            return True
        except Exception as e:
            logger.error(f"투자자 아카이브 저장 실패 [{ticker}]: {e}")
            return False

    # ── 네이버금융 인기검색종목 일일 아카이빙 (2026-09-19 추가) ──────
    # 네이버금융 "인기검색종목" 페이지도 투자자 수급과 동일하게 "오늘"의 스냅샷만 제공하고
    # 과거 이력 API/아카이브가 없어(위 investor archive와 동일한 제약) 지금부터 쌓아야만
    # 나중에 적중률과의 상관관계를 검증할 수 있다. (ticker, archive_date) unique라 같은 날
    # 재실행해도 upsert로 안전
    def upsert_search_popularity_archive(
        self, ticker: str, name: str, rank: int, archive_date: str,
    ) -> bool:
        try:
            self._client.table("stock_search_popularity_daily_archive").upsert(
                {
                    "ticker": ticker,
                    "name": name,
                    "rank": rank,
                    "archive_date": archive_date,
                },
                on_conflict="ticker,archive_date",
            ).execute()
            return True
        except Exception as e:
            logger.error(f"인기검색종목 아카이브 저장 실패 [{ticker}]: {e}")
            return False
