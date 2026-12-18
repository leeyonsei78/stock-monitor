# 2026-12-19 Arm 0 원장(V3) — 워크플로 2종 (⏳ 사용자 반영 필요)

> Pickle의 GitHub App에는 워크플로 파일(`.github/workflows/`) 쓰기 권한이 없어
> 워크플로 변경은 자동 푸시할 수 없습니다. 아래 두 파일을 GitHub 웹 편집기에서
> `stock_monitor.yml`·`evaluate_signals.yml` 에 반영해 주세요.
> (코드 변경(`arm0_ledger.py`, `run_monitor_once.py`, `evaluate_signals.py`)은 이미 main에 반영됨)

## 왜 필요한가

V3(2027-01-04~)부터 `stock-monitor`가 **Arm 0(결정론적 퀀트) 픽 단위 원장**을 저장소에 커밋해야
논문의 중심 비교 H1(LLM vs 전통 퀀트)이 성립한다. 스캔·평가 스크립트는 이미 `data/arm0_ledger/`
에 `signals.jsonl`·`evaluations.jsonl`·`arm0_picks_ledger.csv` 를 쓰도록 바뀌었지만,
GitHub Actions 러너의 작업 폴더는 실행이 끝나면 사라지므로 **커밋 스텝**이 있어야 저장소에 남는다.

## 반영할 변경 (두 파일 공통)

1. `jobs:` 앞에 권한 추가:

```yaml
permissions:
  contents: write   # data/arm0_ledger 원장 커밋용 (2026-12-19 V3)
```

2. 파일 맨 끝에 커밋 스텝 추가(실제 내용은 같은 폴더의 `stock_monitor.yml`·`evaluate_signals.yml` 참고):

```yaml
      - name: Arm 0 원장 커밋
        if: always()
        run: |
          if [ ! -d data/arm0_ledger ]; then echo "data/arm0_ledger 없음 — 커밋 생략"; exit 0; fi
          git config user.name  "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add data/arm0_ledger
          if git diff --cached --quiet; then echo "원장 변경 없음."; exit 0; fi
          git commit -m "data(arm0-ledger): Arm 0 원장 ${{ github.workflow }} $(TZ=Asia/Seoul date +'%Y-%m-%d %H:%M KST')"
          for i in 1 2 3; do
            git pull --rebase --autostash origin main && git push && break
            sleep 5
          done
```

## 반영 방법

1. GitHub 저장소 `leeyonsei78/stock-monitor` → 해당 파일 열기 → 연필(Edit) →
   같은 폴더 템플릿 파일 내용 전체를 붙여넣기 → Commit.
2. 대상 2개: `.github/workflows/stock_monitor.yml`, `.github/workflows/evaluate_signals.yml`
3. 반영 후 첫 실행(Actions → Run workflow)에서 `Arm 0 원장 커밋` 스텝이 성공하고
   `data/arm0_ledger/signals.jsonl` 이 저장소에 생기면 완료.

## 원장 파일

- `data/arm0_ledger/signals.jsonl` — 슬롯×유니버스 50종목 신호(append-only, 첫 실행이 정본)
- `data/arm0_ledger/evaluations.jsonl` — (슬롯×티커×지평 1h·1d·3d·5d·10d·20d) 결과
- `data/arm0_ledger/arm0_picks_ledger.csv` — 슬롯별 상위 5픽 + 지평 수익률(파생 뷰, 자동 재생성)
- 상세: `data/arm0_ledger/README.md`
