# handys-assignment

숙박 재고를 자체 앱과 OTA에서 동시 판매할 때의 정합성 처리
- 문제 정의·범위: `README.md`
- 설계 결정: `docs/adr/`
- 스택: FastAPI, SQLAlchemy 2.0, MySQL 8 (docker compose), pytest

## 명령
- DB 실행: `docker compose up -d`
- 테스트: `.venv/bin/pytest tests/<대상 파일>` 대상 파일 먼저, 통과 후 전체

## 역할 분담
- 사람
  - 설계 결정, ADR 상태 `결정` 변경
  - qa 케이스 표 승인, "결정 필요" 항목 결정
  - 리뷰 지적 채택·기각 판정
  - 커밋·push
- 메인 세션: 진행과 보고
  - 선택지·근거·반례 제시
  - 단계마다 서브에이전트 호출, `git diff --stat`으로 변경 파일 확인 후 보고
  - 문서 수정 전 변경안(AS-IS/TO-BE) 제시, 승인 후 적용
  - 커밋 메시지 초안
- 서브에이전트 (`.claude/agents/`)
  - `qa`: ADR 기준 케이스 설계, 승인된 케이스를 테스트로 작성, 구현 전 실패 확인
  - `implementer`: 테스트를 통과하는 구현
  - `reviewer`: ADR·규칙 기준 검토, 읽기 전용
- 순서: qa 설계 → 사람 승인 → qa 작성 → implementer → reviewer → 사람 판정

## 범위
- README "범위" 밖 기능 추가 금지
- 코드는 사람이 한 줄씩 설명할 수 있는 양으로 유지

## 공개 범위
- 실무 회사·프로젝트를 특정할 수 있는 이름·경로를 문서·코드에 쓰지 않음

## 검토 기록
- AI 제안이 틀렸거나, 보완했거나, 기각된 경우 `AI_USAGE.md`에 행 추가 제안
- 확인 방법(테스트 이름, 실측, 문서) 포함
