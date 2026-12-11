# ADR-0002: OTA 이벤트 반영 방식: 재조회

- 상태: 결정
- 날짜: 2026-12-09

## 배경
- 같은 OTA 예약의 webhook(생성·변경·취소)이 순서가 뒤바뀌어 도착할 수 있음
- 같은 예약의 webhook 여러 건이 동시에 처리될 수 있음
- OTA가 예약별 version(변경 번호)을 준다는 보장이 없음
- 날짜 변경은 상태가 confirmed → confirmed라서 상태 전이 가드만으로는 순서를 판단할 수 없음

## 대안 검토
| 대안 | 장점 | 단점 |
|---|---|---|
| A: webhook 본문 반영 + version 비교 | 외부 호출 없음<br>구현량 적음 | version이 없으면 성립 안 함<br>누락된 변경분은 복구 안 됨 |
| B: webhook은 신호로만 받고 예약 행 락 안에서 OTA 재조회 | version 없이도 순서 보장<br>누락된 변경분이 다음 webhook 때 자동으로 맞춰짐 | 이벤트마다 외부 호출 1회<br>조회 시간 동안 예약 행 락과 DB 커넥션 보유 |

## 결정
- B 선택
- 처리 순서
  1. `(channel, external_id)` 행 존재 확인 (잠금 없는 SELECT)
  2. 행 잠금
     - 있으면 `SELECT ... FOR UPDATE`
     - 없으면 `INSERT ... ON DUPLICATE KEY UPDATE`로 `pending` 행 확보 후 `SELECT ... FOR UPDATE`
     - 이 시점엔 객실·날짜를 모르므로 `pending`일 때만 비워 둠
     - 3단계 조회 결과로 채운 뒤 커밋
  3. OTA 조회 API로 현재 상태 조회
  4. 예약 행의 객실·날짜·상태를 OTA 값으로 갱신
     - 날짜별 재고 증감을 합산 후 0이 아닌 날짜만 `stay_date` 오름차순으로 갱신
     - `overbooked` 유지 규칙은 ADR 0003
  5. 커밋
- 락을 잡은 뒤 조회하므로 조회 순서와 커밋 순서가 같아짐
- 예약 행 잠금 방식
  - 목적: 같은 예약의 webhook이 동시에 와도 순서대로 처리
  - 행 존재 여부에 따라 잠그는 방식을 나눔
  - 어느 경우든 같은 예약의 webhook은 순서대로 처리

  | 피한 방식 | 문제 |
  |---|---|
  | 행이 있을 때 `ON DUPLICATE KEY UPDATE`부터 | 조회 동안 관계없는 예약 INSERT 전부 대기 (실측) |
  | 행이 없을 때 `SELECT ... FOR UPDATE`부터 | 신규 예약 webhook 동시 수신 시 데드락 (테스트로 확인) |

  - 존재 확인 결과가 늦어 없다고 나와도 `ON DUPLICATE KEY UPDATE`가 중복을 처리
  - 남는 대기: 같은 신규 예약에 서로 다른 webhook이 동시에 오면 뒤 요청은 `ON DUPLICATE KEY UPDATE` 중복 경로를 탐
    - 앞 요청의 OTA 조회 동안 관계없는 예약 INSERT도 대기
    - 신규 예약 생성 직후 겹칠 때만 발생, 후속 작업
- 실패 처리
  - 조회 timeout, 데드락(1213): 5xx 응답, OTA 재전송에 맡김
  - OTA 조회 결과 예약 없음, PMS에 예약 없음: 롤백, `channel_events`에 기록, 200
  - OTA 조회 결과 예약 없음, PMS에 확정 예약 있음: 변경 없음, `ops_tasks`(`reconcile_mismatch`) 생성, 200
    - 일시 장애로 받은 404에 재고를 풀면 오버부킹으로 이어지므로 자동 취소 안 함
  - OTA 상태가 confirmed, cancelled 외의 값: 조회 실패로 보고 5xx
    - 그대로 반영하면 재고 차감 없이 재고를 잡은 상태가 됨
  - OTA 예약의 check_out이 check_in 이후가 아님: 상태와 관계없이 조회 실패로 보고 5xx
    - 그대로 반영하면 DB CHECK 위반
    - 취소 건은 OTA가 바로잡을 때까지 재고를 잡은 채로 둠
  - 재고를 잡은 예약의 객실 타입이 OTA와 다름: 변경 없음, `ops_tasks`(`reconcile_mismatch`) 생성, 200
    - 객실 타입 변경 반영은 범위 밖
    - 이후 취소가 오면 우리 DB의 기존 객실 기준으로 재고 복구
    - 취소된 예약이면 풀 재고가 없으므로 OTA 기준으로 반영
  - `ops_tasks` 상세에 event_id와 사유(`ota_not_found`, `room_type_changed`) 기록
- 대사 작업 중복 방지
  - 처리 중(`open`) 작업은 예약·종류당 1건, 생성 컬럼과 UNIQUE로 보장
  - 미리 확인하지 않고 `INSERT ... ON DUPLICATE KEY UPDATE` 1회

  | 피한 방식 | 문제 |
  |---|---|
  | `FOR UPDATE`로 확인 후 INSERT | 없는 행 gap 잠금으로 서로 다른 예약 간 데드락 (테스트로 확인) |
  | 잠금 없이 확인 후 INSERT | 1단계에서 읽기 시점이 고정돼 중복 생성 또는 생성 누락 (테스트로 확인) |

- channel은 소문자, 숫자, `_`만 허용, 그 외 422
- 같은 판단 기준(본문을 믿을 수 있나, 순서를 무엇으로 판단하나)으로 결제 webhook을 비교
  - 결제 webhook은 본문 검증 수단이 없어 재조회
  - 결제 상태는 앞으로만 가서 상태 가드로 순서 처리

## 결과
- 가정
  - OTA 조회 API는 항상 최신 상태를 반환
- 제약
  - `reservations`에 UNIQUE 키를 추가하면 `ON DUPLICATE KEY` 발동 조건이 바뀌므로 재검토 필요
  - 대사 작업 INSERT는 트랜잭션의 마지막 SQL
    - 중복 경로의 INSERT는 커밋 전까지 `ops_tasks`의 다른 INSERT를 모두 막음 (실측)
  - `ops_tasks` 중복은 오류 없이 무시, FK·CHECK 위반은 그대로 오류 (실측)
  - webhook이 아예 오지 않는 누락은 대사 리포트가 담당
- 확인 방법 (테스트)
  - 동시성·멱등
    - 같은 예약 생성 webhook 동시 20건 → 예약 1행, 재고 1만 차감
    - 서로 다른 예약 webhook 동시 50건 → 재전송 포함 전부 반영
  - 순서
    - 취소가 생성보다 먼저 도착 → 최종 cancelled, 재고 변화 없음
    - 날짜 변경 2건 뒤바뀜 → 최종 날짜가 OTA 현재 값
    - 조회 지연 중 OTA 상태 변경 → 최종 상태가 최신 값
    - 변경 webhook 1건 누락 후 다음 webhook 수신 → OTA와 일치
  - 상태 전이·재고
    - 생성 → 차감
    - 취소 → 복구
    - 취소 재수신 → 이중 복구 없음
    - 날짜 변경 → 상쇄 날짜는 변화 없음
    - 박수 변경 → 늘어난 날짜만 차감
  - 실패
    - 조회 timeout → 5xx, `pending` 행 없음
    - 데드락 → 5xx, 재전송 후 반영
    - OTA에 예약 없음 → PMS 예약 여부별 처리
    - 기존 예약 OTA 조회 중 관계없는 예약 → 대기 없음
    - OTA 상태가 confirmed, cancelled 외 → 5xx, 변화 없음
    - OTA 날짜가 역순이거나 같은 날 → 5xx, 변화 없음, 대사는 그 건만 failed
    - 재고를 잡은 예약의 객실 타입 변경 → 대사 작업, 재고 유지
    - 서로 다른 예약 대사 작업 동시 생성 → 데드락 없음
    - 같은 예약 읽기 시점 엇갈림 → 대사 작업 1건
    - 예약 행 잠금 대기 중 운영자가 작업 종료 → 새 대사 작업 생성
    - channel 허용 문자 밖 → 422
  - 경계값
    - 체크아웃 날 같은 날 체크인은 겹치지 않음
