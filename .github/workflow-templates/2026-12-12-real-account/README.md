# 2026-12-12 실계좌 전환 기록 — 워크플로 4종 (✅ 사용자 반영 완료)

> **2026-12-12, 사용자가 4개 파일의 `KIS_IS_MOCK` 을 직접 `'false'` 로 수정 완료했습니다(커밋 `1ef2045`).**
> 이 폴더는 그 변경의 이유와 최종 상태를 남긴 기록입니다. **추가로 하실 일은 없습니다.**

Pickle의 GitHub App에는 워크플로 파일(`.github/workflows/`) 쓰기 권한이 없어 자동 푸시가
거부되어(`refusing to allow a GitHub App to create or update workflow ... without workflows permission`),
코드 변경과 이 기록만 푸시하고 워크플로 한 줄은 사용자가 직접 반영했다.

## 달라진 줄

```diff
-          KIS_IS_MOCK: 'true'
+          KIS_IS_MOCK: 'false'
```

대상 4개: `stock_monitor.yml` · `archive_investor_data.yml` · `debug_api.yml` · `evaluate_signals.yml`

## 왜 'false' 여야 하나

- 장중 외국인·기관 **추정가집계**(TR `HHPTJ04160200`)는 **실전 도메인 전용**이라 모의투자 도메인에서는
  조회가 거부된다. `true` 로 두면 장중 가집계가 계속 비어 V2(12/14~) 취지가 사라진다.
- 이 저장소는 **조회 전용** 호출만 사용한다(주문 함수는 자동매매를 켤 때만 호출, 현재 미사용).
- KIS 접근토큰 캐시는 Supabase 에 `real:` / `mock:` 접두어로 분리 저장되어, 모의투자 시절 토큰이
  실전 호출에 재사용되어 401 이 나는 일을 막는다(`src/monitor/supabase_store.py`).

## 검증 결과 (2026-12-12, Actions run 48911790410 / 48912258373)

- `mode=실전(실계좌)`, `base_url=https://openapi.koreainvestment.com:9443`, 토큰 발급 성공(길이 346)
- `HHPTJ04160200` 응답 정상: output2 5행, 최신 입력구간 `14:30`, 005930 외국인 가집계 `-3,641,000` / 기관 `+22,000`
- ⚠️ 휴장일(토요일)에도 **직전 거래일 입력 5구간이 그대로 반환**됨(응답에 날짜 필드 없음 — `output2` 키는
  `bsop_hour_gb`/`frgn_fake_ntby_qty`/`orgn_fake_ntby_qty`/`sum_fake_ntby_qty` 뿐). 그래서 코드에
  ① 조회 창 평일 `09:40~15:31`, ② 지금 시각에 불가능한 입력구간이면 전일 데이터로 보고 폐기하는
  신선도 가드를 넣었다(`src/api/kis_api.py`).
