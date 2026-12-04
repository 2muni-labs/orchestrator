# 0039. 기록 취소(orch track cancel)와 사용자 계정 PR의 머지 경로

- 상태: 결정됨
- 날짜: 2026-12-04
- 관련 문서: 요건 9장, 기술 설계 2장(스키마)·4.7.2·4.11·4.12·4.17, 실행 설계 2장·3장, `config/main.md` Merge policy·GitHub work tracking
- 관련 이슈: #752, #753

## 맥락

**기록 취소(#752).** 2026-12-04 감축에서 메인은 열린 이슈를 "하지 않음"(`not_planned`)으로 닫았습니다(목록은 런타임 `R/drafts/cut-20261204.json`). 그 이슈의 `manual` 기록은 `state.db`에서 열린 채 남습니다. `tracking_records`에는 수락 시각(`accepted_at`)만 있고 취소를 나타내는 값이 없으며(`src/orch/store.py`의 v6 테이블), 계획 파일은 수락되지 않은 `manual`·`aggregate` 기록을 열린 기록으로 셉니다(`render.entry_open`). 그래서 `R/plans/<그룹>.md`에 닫힌 이슈가 계속 나오고, 기록이 모두 닫힌 그룹(G01)의 파일도 지워지지 않습니다. 2026-12-04 기준 수락되지 않은 `manual` 기록은 67건입니다.

`orch track sync`는 이슈의 `state_reason`을 읽지만 목표값과 비교하는 데만 쓰며, GitHub의 상태를 로컬 판정으로 가져오지 않습니다(ADR 0024: GitHub는 표시일 뿐).

**사용자 계정 PR(#753).** 리뷰 예약 작업과 사용자 승인 머지 작업은 사용자 계정으로 동작합니다. GitHub는 작성자 자신의 PR 승인을 거부하므로, 사용자가 연 PR(봇에 `workflows` 권한이 없어 워크플로 변경은 모두 이것)은 깊은 리뷰가 `머지 거부`와 `needs-user`로 끝나고, 사용자가 직접 머지했습니다(#748, #751). 이 경로는 허브 `CLAUDE.md`에만 적혀 있고, `orch wait --pr`는 이런 PR에도 `verify-deep`을 붙여 쓸모없는 깊은 리뷰를 부릅니다.

PR 작성자의 종류는 GraphQL `pullRequest.author.__typename`으로 구분됩니다. gh 2.102.0 실측(2026-12-04): 사용자가 연 #751은 `User`, 봇이 연 #754는 `Bot`.

## 선택지

기록 취소:

1. GitHub에서 `not_planned`로 닫힌 이슈를 sync가 읽어 로컬 기록을 닫음.
2. 로컬 명령 `orch track cancel <기록>`으로 취소를 기록하고, sync가 그것을 GitHub에 반영.
3. 그대로 둠.

사용자 계정 PR:

1. 규칙 문서에만 적음.
2. `orch wait --pr`가 작성자를 읽어, 사용자가 연 PR에는 리뷰 라벨을 붙이지 않고 사용자 머지를 알림.

## 결정

**기록 취소는 2를 택합니다.**

- 스키마 v10에서 `ALTER TABLE tracking_records ADD COLUMN cancelled_at TEXT`를 추가합니다(추가형 변경).
- `orch track cancel <기록>`은 `manual`·`aggregate` 기록에만 처음 취소한 시각을 씁니다. 다시 실행하면 그 시각을 그대로 두고 `changed`가 거짓입니다. 수락된 기록은 취소를 거부하고, 취소된 기록은 수락을 거부합니다(64). `task` 기록은 작업 폐기(`discarded`), `harness` 기록은 PR을 머지 없이 닫는 것이 이미 취소입니다.
- 취소된 기록의 목표값은 이슈 `closed`·`not_planned`, Status `Cancelled`입니다. 계획 파일에서는 완료로 셉니다. 열린 기록이 없어진 그룹의 파일은 기존 규칙대로 지워지므로, 프로젝트를 닫았는지 따로 읽지 않습니다.
- `orch track import`는 저장된 `cancelled_at`을 보존합니다(`accepted_at`과 같은 방식). 대응표 파일로는 취소를 받지 않습니다.

1을 택하지 않은 이유: GitHub의 변경으로 로컬 판정을 바꾸지 않는다는 ADR 0024의 경계를 깨고, 누가 닫았는지 확인해야 하는 경로가 새로 생깁니다. 3은 계획 파일이 남은 작업을 가립니다.

**사용자 계정 PR은 2를 택합니다.**

- `orch wait --pr`는 PR의 `author.__typename`을 함께 읽습니다. `User`이면 4.7.2의 8번 단계에서 리뷰 라벨을 붙이지 않고 `user_merge` 알림을 한 번 보낸 뒤 머지나 닫힘을 기다립니다. 그 밖(`Bot` 등)은 지금처럼 `verify-deep`입니다. 작업 PR(`orch wait <id>`)은 언제나 봇이 열므로 바뀌지 않습니다.
- 머지 정책: 사용자가 연 PR은 사용자가 직접 머지하며 `Merge by`는 `user`입니다. 리뷰 예약 작업과 `user-approved` 경로는 쓰지 않습니다. 이 규칙은 모든 대상에 적용되므로 `config/main.md`와 요건 9장에 적고, 허브 `CLAUDE.md`는 허브에 고유한 점(워크플로 변경)만 남깁니다.

1을 택하지 않은 이유: 매번 깊은 리뷰가 헛돌고 `needs-user`가 남아, 메인이 사용자 PR인지 기억해서 설명해야 합니다.

## 결과

- 구현: `m-track-cancel`(L3, `store.py`, `tracking.py`, `tracksync.py`, `render.py`, `cli.py`), `m-wait-user-pr`(L2, `github.py`, `waiter.py`, `cli.py`). 함께 v0.30.0으로 냅니다.
- 설치 뒤 메인은 감축으로 닫은 이슈 중 `not_planned`로 닫힌 것을 하나씩 확인하고 그 기록을 `orch track cancel`로 정리합니다.
- 위험: 취소는 되돌리는 명령이 없습니다. 잘못 취소한 기록은 새 기록으로 다시 만듭니다. 사용자 계정이 아닌 `User`(외부인)가 연 PR도 리뷰 라벨을 받지 않지만, 에이전트는 외부인 PR을 다루지 않으므로(요건 10장) `orch wait --pr`를 걸 일이 없습니다.
