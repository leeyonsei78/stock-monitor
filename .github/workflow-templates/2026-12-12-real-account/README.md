# 2026-12-12 실계좌 전환 — 워크플로 4종 교체본

Pickle의 GitHub App에는 워크플로 파일(`.github/workflows/`) 쓰기 권한이 없어, 코드 변경은
자동으로 푸시했지만 **워크플로 4종만은 GitHub 웹에서 직접 반영**해야 합니다.

## 해야 할 일 (각 파일 1줄, 약 2분)

`Settings → Secrets`에 넣은 실계좌 키가 실제로 쓰이려면 `KIS_IS_MOCK`을 `'false'`로 바꿔야 합니다.
이 폴더의 파일은 이미 그 수정이 끝난 최종본이므로, 아래 파일을 GitHub 웹 편집기에서
**전체 내용 교체** 방식으로 붙여 넣으면 됩니다.

| 이 폴더의 파일 | GitHub에서 열 주소 |
|---|---|
| `stock_monitor.yml` | https://github.com/leeyonsei78/stock-monitor/edit/main/.github/workflows/stock_monitor.yml |
| `archive_investor_data.yml` | https://github.com/leeyonsei78/stock-monitor/edit/main/.github/workflows/archive_investor_data.yml |
| `debug_api.yml` | https://github.com/leeyonsei78/stock-monitor/edit/main/.github/workflows/debug_api.yml |
| `evaluate_signals.yml` | https://github.com/leeyonsei78/stock-monitor/edit/main/.github/workflows/evaluate_signals.yml |

각 주소를 열고 편집창 내용을 지운 뒤 이 폴더의 같은 이름 파일 내용을 그대로 붙여 넣고
`Commit changes`를 누르면 끝입니다.

## 실제로 달라진 줄 (딱 이 한 줄뿐)

```diff
-          KIS_IS_MOCK: 'true'
+          KIS_IS_MOCK: 'false'
```

(위에 2026-12-12 전환 이유 주석 2줄이 함께 추가되어 있습니다.)

## 왜 'false'여야 하나

- 장중 외국인·기관 **추정가집계**(TR `HHPTJ04160200`)는 **실전 도메인 전용**이라, 모의투자
  도메인에서는 조회가 거부됩니다. `true`로 두면 장중 가집계가 계속 비어 V2(12/14~) 취지가 사라집니다.
- 이 저장소는 **조회 전용** 호출만 사용합니다(주문 함수는 자동매매를 켤 때만 호출됨, 현재 미사용).
- 토큰은 Supabase 캐시에 `real:` 접두어로 분리 저장되므로 모의투자 시절 토큰과 섞이지 않습니다.

## 반영 후 확인

Actions → **KIS API 진단 (수동 실행)** → `Run workflow`로 돌리면, 로그의 `0) 인증 환경`에
`mode=실전(실계좌)`가, `3) 장중 가집계 HHPTJ04160200`에 응답 행/빈 응답이 표시됩니다.
장외(주말)에는 `output2 행수=0`이 정상이며, 그 경우에도 예외 없이 기존 동작으로 폴백됩니다.
