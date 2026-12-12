-- ============================================================
-- 2026-12-12 — 논문 V1/V2 구간 및 수급 출처 컬럼 추가
-- Supabase SQL Editor에서 실행하세요.
--
-- 배경: 2026-12-12 실계좌 KIS API 전환 + 장중 외국인·기관 추정가집계(TR HHPTJ04160200) 도입으로
--       신호 산출 조건이 12/14부터 바뀐다(V2). 논문에서 V1(12/01~12/12)과 V2(12/14~) 표본을
--       섞지 않기 위해 신호 1건마다 아래 두 값을 남긴다.
--   · experiment_phase : v1_confirmed_only | v2_provisional_supply  (KST 날짜 경계 2026-12-14)
--   · supply_source    : confirmed(마감 후 확정치) | provisional(장중 가집계) | stale(전일치 대체) | none
--
-- ※ 이 마이그레이션을 실행하지 않아도 앱은 정상 동작한다 —
--    src/monitor/supabase_store.py 의 선택 컬럼 재시도 로직이 없는 컬럼만 제외하고 저장한다.
-- ============================================================

ALTER TABLE stock_signal_log
  ADD COLUMN IF NOT EXISTS supply_source    TEXT,
  ADD COLUMN IF NOT EXISTS experiment_phase TEXT;

-- 구간별 조회 성능용 (선택)
CREATE INDEX IF NOT EXISTS idx_signal_log_phase
  ON stock_signal_log(experiment_phase, alerted_at DESC);
