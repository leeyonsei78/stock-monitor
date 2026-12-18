# Arm 0 픽 단위 원장 (`data/arm0_ledger/`) — V3 (2027-01-04~)

`stock-monitor`(결정론적 퀀트: 투자자 수급 + 기술지표)의 **종목별·시각별 신호**와
**지평별 결과(1h·1d·3d·5d·10d·20d)** 를 슬롯 단위로 보존하는 원장이다.

## 파일

| 파일 | 성격 | 행 단위 | 내용 |
| --- | --- | --- | --- |
| `signals.jsonl` | append-only | (slot_id × ticker) | 유니버스 50종목 신호: `signal`(강한 매수/매수/관심/보유/매도/강한 매도), `score`, `price`, `expected_return_pct`, `day_change_pct`, `rsi`, `volume_ratio`, `ma5/20/60`, `foreign_net`, `institution_net`, `universe_rank`, `is_top5`, `pick_action`, `slot_id`, `slot_status`, `slot_type`, `supply_source`, `experiment_phase` 등 |
| `evaluations.jsonl` | append-only | (slot_id × ticker × horizon) | `horizon`(`1h`/`1d`/`3d`/`5d`/`10d`/`20d`), `entry_price`, `target_price`, `target_date`, `target_source`(`next_slot_quote`/`official_close`), `return_pct`, `hit`, `net_hit`, `hold_defense` |
| `arm0_picks_ledger.csv` | 파생(자동 재생성) | 슬롯 × 상위 5픽 | `signal`·`pick_action`·`score`·`price` + `return_1h`…`return_20d`·`hit_*` 평탄화 뷰 — `research_log` 패널과 `slot_id` 로 1:1 조인 |

## 규칙

- 기록 대상: KST 09:00~15:00 정규장 정시 슬롯(`slot_type=regular`) + 16:00 마감 슬롯(`slot_type=close`).
  08:00 프리마켓·장외는 원장 대상이 아니다.
- `slot_id` = 실행 시각을 정시 00분으로 내림(예 `2027-01-04T09:00+09:00`).
  `slot_status` = `canonical`(정시±10분) / `ad_hoc`. 같은 슬롯에 실행이 여러 번(10분 간격 크론) 돌면
  **첫 실행이 정본**이고 이후 실행의 행은 건너뛴다(중복 방지).
- **Arm 0 Track B 5픽 규칙(사전 고정)**: 유니버스 50종목을 `score` 내림차순 정렬 → 상위 5종목(`universe_rank` 1~5, `is_top5=true`).
  신호가 `매수`/`강한 매수` → `pick_action="매수(분할)"`, 그 외(`관심`·`보유`·`매도`·`강한 매도`) → `"관망"`(현금).
  점수·원 신호를 모두 남기므로 다른 5픽 규칙은 사후 파생할 수 있다.
- **1h 평가**: 09:00~14:00 슬롯은 다음 정시 슬롯의 첫 실행 가격(`target_source=next_slot_quote`).
  15:00 슬롯은 **당일 공식 종가**(`official_close`, 종가 기준 30분)이며 16:00 NXT 시세는 쓰지 않는다.
  16:00 라운드(`slot_type=close`)는 패널에서 제외.
- **1d·3d·5d·10d·20d**: N거래일 뒤 **공식 종가**(`target_source=official_close`, 일봉). `evaluate_signals.py`(매일 18:10 KST)가 갱신.
- **적중 정의**(`stock_analyzer/research/eval_common.py` 와 동일): 방향 `hit` = 매수 등락률>0 · 관망 등락률≤0;
  `net_hit` = 매수 등락률 > +0.20%(관망은 null); `hold_defense` = 관망 등락률≤0.

## 운영

- `run_monitor_once.py` → `arm0_ledger.record_run()`: 스캔 직후 신호 행 append + 직전 슬롯 1h 평가.
- `evaluate_signals.py` → `arm0_ledger.evaluate_daily(api=...)`: 일봉 공식 종가로 다일 지평 평가.
- 원장 커밋은 워크플로의 `Arm 0 원장 커밋` 스텝이 한다(반영 안내: `.github/workflow-templates/2026-12-19-arm0-ledger/README.md`).
- 프로토콜: `stock_analyzer/research/EXPERIMENT_PROTOCOL_V3.md` §7.
