# AI 활용 및 검토 기록

AI 제안을 어떻게 검증하고 고쳤는지 기록, 결정 이유는 관련 ADR에 둠

## 판정 기준
- 채택: 제안을 그대로 반영
- 보완: 방향은 맞으나 내가 근거·범위를 고침
- 틀림: 검증 결과 제안이 틀림
- 기각: 맞을 수 있으나 범위·우선순위상 반영 안 함
- 검토 중: 관련 ADR 결정 전

## 기록
| AI 제안 | 판정 | 검토 내용 | 확인 방법 | 관련 문서 |
|---|---|---|---|---|
| 작업 계획 빈 곳: B안도 같은 예약 webhook 동시 처리 시 옛 상태로 덮을 수 있음 | 채택 | 예약 행 락을 잡은 뒤 재조회하는 방식으로 해결 | 테스트: 조회 지연 중 OTA 상태 변경 | ADR 0002 |
| 작업 계획 빈 곳: OTA 오버부킹분을 `CHECK (sold <= total)` 재고에 표현할 수 없음 | 채택 | `sold`를 실제 약속한 방 수로 바꾸고 `CHECK (sold >= 0)`만 유지<br>Redis 별도 저장안은 유실·이중 저장소 문제로 기각 | ADR 0003 테스트 (재고 0에서 OTA 생성, 자체 앱 예약 실패) | ADR 0003 |
| 작업 계획 빈 곳: `channel_events` INSERT를 먼저 커밋하면 처리 실패 후 재전송이 중복으로 막힘 | 채택 | 수신 기록을 예약 반영과 같은 트랜잭션에 둠<br>Redis 중복 차단은 MySQL과 한 트랜잭션이 안 되어 보조 수단으로만 기록 | 테스트: OTA 조회 timeout 후 같은 이벤트 재전송 → 정상 반영 | ADR 0004 |
| 작업 계획 빈 곳: OTA 날짜 변경 시 옛 날짜와 새 날짜를 합친 기준으로 락 순서 필요 | 채택 | 날짜별 증감 합산 후 0이 아닌 날짜만 오름차순 갱신 | 테스트: 날짜 변경 → 상쇄 날짜는 변화 없음 | ADR 0002 |
| 일정이 밀리면 대사 리포트를 1순위로 축소 | 검토 중 | | | PLAN.md 일정 |
| B안도 동시 처리 race 때문에 version이 필요하므로 version 가정 후 A안 추천 | 틀림 | 락 안 재조회면 조회 순서와 커밋 순서가 같아 version 없이 race 방지<br>AI가 "락 안 HTTP 호출은 느리다"는 이유로 일찍 배제, 실제 잠금 범위는 예약 1행 | 테스트: 조회 지연 중 OTA 상태 변경 | ADR 0002 |
| "이전에 다룬 결제 webhook과 같은 방식"을 B안 근거로 사용 | 보완 | 결제 쪽 재조회 이유는 본문 불신<br>순서는 상태 가드로 처리<br>OTA 날짜 변경은 상태 가드로 판단 불가 | 이전 실무 코드 확인 (비공개) | ADR 0002 |
| 기록 파일 이름·구조를 레퍼런스 확인 없이 유지 | 보완 | 스타 많은 레포와 방법론 10개를 조사<br>AI 검증 기록 전용 관례는 없음을 확인<br>가장 흔한 이름인 `AI_USAGE.md`로 변경 | GitHub 레포 조사 (spec-kit, superpowers, MADR 등) | `AI_USAGE.md` |
| 프로젝트 `CLAUDE.md`에 프로젝트 설명만 두고 개발 규칙은 전역 설정에만 둠 | 보완 | 리뷰어는 전역 설정을 볼 수 없음<br>공식 가이드에 따라 공통은 `CLAUDE.md`, 경로별 규칙은 `.claude/rules/`로 분리 | Claude Code 공식 문서 (memory, best practices) | `CLAUDE.md`<br>`.claude/rules/` |
| `.claude/rules/code.md`를 DB 최종 방어 등 일반 원칙 위주로 작성 | 보완 | 공식 가이드상 짧게 쓰는 건 맞으나 이 프로젝트의 실수 지점이 빠짐<br>ORM 재고 수정 금지, 스냅샷 읽기 금지, 락 순서, 응답 코드 규칙 추가 | 사람 검토 (규칙이 일반론뿐이라는 지적) | `.claude/rules/code.md` |
| 폴더 구조(api, services, repositories)를 레퍼런스 확인 없이 제안 | 보완 | FastAPI 공식 템플릿, fastapi-best-practices, Architecture Patterns with Python 비교<br>도메인이 하나라 파일 종류별 계층 유지, DDD에서 Repository·Unit of Work만 차용 | GitHub 레포 조사 (gh api로 구조·스타 확인) | `.claude/rules/code.md` |
| ADR 작성 후 `docs/adr/README.md` 목록 미갱신 | 틀림 | 0002 제목이 파일과 다름<br>파일 링크 없음<br>제목 맞추고 링크 추가 | 사람 검토 (README 역할 질문 중 발견) | `docs/adr/README.md` |
| 테이블 정의는 준비 작업이라 테스트 없이 바로 구현 | 틀림 | 테이블 제약이 최종 방어선이라 먼저 테스트로 고정<br>qa가 제약 테스트 작성 후 구현 | `tests/test_schema.py` | ADR 0003<br>ADR 0004 |
| 예약 테이블 정의에서 객실·날짜를 NOT NULL로 제안 | 틀림 | ADR 0002 1단계는 OTA 조회 전에 `pending` 행을 만들어 락을 거는데, 그 시점엔 객실·날짜를 모름<br>`pending`일 때만 NULL 허용하는 CHECK로 변경 | reviewer 검토 (ADR 0002 처리 순서와 스키마 대조)<br>테스트: `pending` 예약은 객실·날짜 없이 저장됨 | ADR 0002 |
| 자체 앱 예약에서 재고 UPDATE 후 예약 INSERT 순서(규칙과 반대)를 "새 행은 경합 없음"이라며 타당하다고 판단 | 틀림 | INSERT도 다른 트랜잭션의 UNIQUE 인덱스 gap 락에 막힘<br>OTA 흐름(예약 행 → 재고)과 순환 대기, 자체 앱 쪽이 1213으로 실패<br>예약 INSERT를 먼저 하도록 변경 | reviewer 재현 (별도 연결 2개로 1213 확인)<br>테스트: OTA 흐름과 자체 앱 예약이 데드락 없이 처리 | ADR 0001<br>ADR 0004 |
| 예약 생성 인자 3개(객실·체크인·체크아웃)를 repository까지 낱개로 넘기고, 인자 묶음 규칙에 예외를 두자고 추천 | 틀림 | 규칙이 막으려던 상황 그대로라 예외 근거 없음<br>묶음 객체를 services에 둬서 repository가 못 쓰던 게 원인, 도메인 중립 위치(`app/domain.py`)로 이동 | 사람 검토 (예외를 두면 규칙의 의미가 없다는 지적)<br>기존 테스트 전체 통과 | 전역 규칙 "구조 최적화" |
