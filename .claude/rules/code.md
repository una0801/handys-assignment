---
paths:
  - "app/**/*.py"
---
# 코드 규칙

## 재고 정합성
- 최종 방어는 DB
  - 조건부 UPDATE
  - UNIQUE
  - CHECK `sold >= 0` (`sold <= total` 없음, ADR 0003)
- 자체 앱 차감은 `WHERE sold < total` 조건부 UPDATE만, OTA 반영은 조건 없이 증가
- 예약 행은 삭제하지 않고 상태만 변경
- Redis 락·메모리 락은 정합성 수단으로 제안하지 않음 (보조로만 언급)
- 재고는 ORM 객체 수정(`inv.sold += 1`) 금지, 조건부 UPDATE 후 영향 행 수로 판정
- 일반 SELECT 결과로 재고 판단 금지 (스냅샷 읽기), 조건부 UPDATE 또는 `FOR UPDATE` 사용
- 락 순서: `channel_events` → 예약 행 → 재고 행
- 운영자 할 일(`ops_tasks`) INSERT는 트랜잭션의 마지막 SQL (ADR 0002)
- 여러 날짜 재고 갱신은 날짜별 증감 합산 후 `stay_date` 오름차순
- OTA 조회는 예약 행 락 안, 재고 행 락 전에 호출, timeout 필수
- 숙박 구간은 `[check_in, check_out)`, 체크아웃 날은 숙박일 아님

## 트랜잭션
- sync (`def` + `Session`), async 사용 안 함 (ADR 0004)
- 트랜잭션은 서비스 함수의 `with session.begin():` 한 곳, 그 외 `commit()` 금지
- 중복 판정은 1062만, `IntegrityError` 전체를 잡지 않음
- 알림 등 외부 부수효과는 커밋 후

## 응답
- 데드락(1213), 락 대기 초과(1205), OTA 조회 실패: 5xx (재전송 유도)
- 의도한 처리(중복, 무시, 운영자 할 일 생성): 200

## 구조
- 계층: `api/` → `services/` → `repositories/`
  - `api/`: 요청 검증, 응답 코드만
  - `services/`: 트랜잭션 경계, 처리 순서
  - SQL은 `repositories/`에만
  - 외부 연동은 `clients/` (테스트에서 가짜로 교체)
- SQLAlchemy 2.0 `select()` 스타일, legacy `query()` 금지
- 구현 전 같은 로직이 있는지 grep, 있으면 공통함수로
- 같은 데이터를 여러 함수가 따로 조회·순회하지 않음
- 계층을 따라 내려가는 인자가 3개 이상이면 frozen dataclass로 묶음
- 루프 안 쿼리 금지 (N+1)
- 관계 접근 전 eager load 여부 확인

## 구현 직후 셀프 점검
- 인자 증가
- 같은 컬렉션 중복 순회
- 모듈 위치
- N+1

## 주석
- 1줄, 목적과 이유만
- 근거·수치·대안 비교는 ADR로
