# ADR-0001: 재고 차감 방식: 조건부 UPDATE

- 상태: 결정
- 날짜: 2026-12-09

## 배경
- 자체 앱에서 마지막 1실에 여러 요청이 동시에 들어올 수 있음
- 워커·서버가 여러 개라 애플리케이션 메모리로는 요청 간 순서를 맞출 수 없음
- 여러 박 예약은 모든 날짜가 성공하거나 모두 실패해야 함

## 대안 검토
| 대안 | 장점 | 단점 |
|---|---|---|
| A: 조건부 UPDATE (`WHERE sold < total`) | 확인과 차감이 한 문장<br>락은 대상 행만, 문장 실행 순간부터 커밋까지 | 실패 이유를 영향 행 수로만 판단 |
| B: `SELECT ... FOR UPDATE` 후 애플리케이션에서 비교, UPDATE | 남은 수를 읽어 메시지에 활용 가능 | 쿼리 2회<br>읽기와 쓰기 사이 로직이 길어지면 락 보유 시간 증가 |
| C: 낙관적 락 (version 컬럼) | 락 대기 없음 | 마지막 1실 경합에서 실패·재시도 반복<br>재시도 로직 필요 |
| D: Redis 분산 락 | DB 도달 전 직렬화 | 락 만료·장애 시 정합성 보장 불가<br>DB와 별도 저장소 |

## 결정
- A 선택
- 쿼리
  - `UPDATE inventory SET sold = sold + 1 WHERE room_type_id = ? AND stay_date = ? AND sold < total`
  - 영향 행 1: 성공, 0: 매진
- 근거
  - InnoDB UPDATE는 스냅샷이 아닌 최신 커밋 값을 읽음 (current read)
  - 검색한 인덱스 레코드에 배타 락을 걸고 커밋까지 유지
  - PK `(room_type_id, stay_date)` 조건이라 해당 1행만 잠김
  - 두 번째 요청은 첫 요청 커밋 후 최신 `sold`로 조건을 다시 평가
- 여러 박 예약
  - 한 트랜잭션에서 `stay_date` 오름차순으로 날짜별 UPDATE
  - 한 날짜라도 영향 행 0이면 전체 롤백
  - 오름차순 고정으로 날짜가 겹치는 두 예약 간 데드락 방지
- 참고
  - MySQL 8.0 Reference Manual: Locks Set by Different SQL Statements in InnoDB
  - MySQL 8.0 Reference Manual: Consistent Nonlocking Reads

## 결과
- 제약
  - 재고는 ORM 객체 수정으로 바꾸지 않음
  - 일반 SELECT 결과로 재고를 판단하지 않음
  - OTA 반영은 조건 없이 증가 (ADR 0003)
- 확인 방법 (테스트)
  - 동시성
    - 재고 1실에 동시 요청 50건 → 정확히 1건 성공, `sold = total`
    - 겹치는 여러 박 예약 동시 요청 → 데드락 없이 처리, 모든 날짜 `sold <= total`
  - 원자성
    - 3박 중 1박만 매진 → 전체 실패, 나머지 날짜 `sold` 변화 없음
  - 취소
    - 자체 앱 예약 취소 → 모든 숙박일 `sold - 1`
