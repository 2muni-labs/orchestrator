# 0036. 러너를 배정받지 못해 취소된 체크는 실패로 보지 않고 기다림

- 상태: 결정됨
- 날짜: 2026-12-03
- 관련 문서: ADR 0020, ADR 0026, 기술 설계 4.7.2·4.12

## 맥락

`orch wait`는 결론이 `CANCELLED`인 필수 체크를 실패로 보고 `checks_failed`로 끝납니다. 메인은 로그를 읽고 고쳐 push하라는 뜻입니다.

2026-12-02 #722의 `ci`(`macos-15`)는 15분 동안 러너를 기다리다 두 번 취소됐습니다. 실행된 스텝은 0개였고, 체크의 주석은 `The job was not acquired by Runner of type hosted even after multiple attempts`와 macOS arm64 러너의 용량 부족 안내였습니다. 코드를 고칠 것이 없는데 대기가 끝났고, 세 번째 시도는 같은 커밋으로 통과했습니다.

측정(gh 2.102.0, 봇 토큰, 2026-12-02, #722): `orch wait`가 쓰는 GraphQL 호출의 `CheckRun`에 `steps(first:1){totalCount}`, `annotations(first:20){nodes{message}}`, `checkSuite{app{slug}}`를 더하면 위 값이 `0`, 두 메시지, `github-actions`로 나옵니다. 두 번째 시도가 취소된 뒤 `statusCheckRollup`에는 마지막 시도의 체크 하나만 있었습니다. 재실행을 요청한 직후에는 체크가 하나도 없는 구간이 있었습니다.

## 선택지

1. 지금처럼 실패로 끝내고 메인이 판단함.
2. 러너 미배정 취소를 구분해 계속 기다리고 사용자에게 알림.
3. 2에 더해 `orch`가 재실행을 요청함.

## 결정

2를 택합니다(2026-12-03 사용자 승인).

- 다음이 모두 맞는 체크만 러너 미배정으로 봅니다. GitHub Actions의 `CheckRun`(`checkSuite.app.slug`가 `github-actions`), 결론 `CANCELLED`, 스텝 0개, 주석 중 하나에 `was not acquired by Runner of type hosted`가 있음. 하나라도 다르거나 값을 읽을 수 없으면 지금처럼 실패입니다.
- 러너 미배정은 통과가 아닙니다. 리뷰 라벨을 붙이지 않고 계속 기다립니다. 다른 필수 체크가 실패했으면 그대로 `checks_failed`로 끝납니다.
- `ci_no_runner` 알림을 한 번의 실행에서 한 번 보냅니다. 재실행을 아무도 요청하지 않으면 대기 상한까지 조용히 기다리기 때문입니다.

3을 택하지 않은 이유: 봇 App에 `actions: write`가 필요합니다. 이 권한이 있으면 에이전트가 필수 체크의 실행을 취소하거나 워크플로를 끌 수 있습니다. 재실행은 사용자나, 사용자가 자기 계정으로 추가하는 워크플로가 맡습니다.

## 결과

- 구현은 `m-wait-runner`(`github.py`, `waiter.py`, `notify.py`)가 맡고 v0.29.0에서 설치합니다. GraphQL 호출 수는 늘지 않습니다.
- 메시지 문구는 GitHub의 것이라 바뀔 수 있습니다. 바뀌면 지금처럼 `checks_failed`로 끝나며, 잘못 통과시키지는 않습니다.
- 러너 부족이 이어지면 대기 상한(`limit`)까지 기다립니다. 상한은 그대로입니다.
