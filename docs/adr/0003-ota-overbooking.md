# ADR-0003: OTA 오버부킹 재고 표현

- 상태: 결정
- 날짜: 2026-12-09

## 배경
- OTA 판매는 OTA 서버에서 끝나고, PMS는 webhook으로 결과만 통보받음
- PMS → OTA 재고 전송이 늦는 사이 OTA가 남은 방보다 더 팔 수 있음
- OTA 예약은 고객 결제가 끝난 확정 예약이라 PMS가 거절해도 사라지지 않음
- 작업 계획의 `CHECK (sold <= total)`로는 이 초과분을 재고에 표현할 수 없음

## 대안 검토
| 대안 | 장점 | 단점 |
|---|---|---|
| A: `sold <= total` 유지, 초과 예약은 재고 차감 없이 저장 | DB 제약이 초과 판매를 항상 막음 | `sold`가 실제 약속한 방 수와 다름<br>취소 시 무엇을 되돌릴지 예약마다 따로 기억해야 함 |
| B: 초과분을 별도 컬럼(`oversold`)에 기록 | `sold <= total` 유지 | 컬럼 증가<br>취소 시 `sold`와 `oversold` 중 어디서 뺄지 규칙 필요 |
| C: `sold <= total` 제거, `sold`를 실제 약속한 방 수로 | 숫자가 현실과 일치<br>취소는 항상 `sold - 1` 한 규칙 | 초과 판매를 DB 제약이 막지 않음 |
| 예약을 저장하지 않고 Redis에 별도 기록 | MySQL 재고 숫자는 그대로 | 두 저장소를 한 트랜잭션으로 묶을 수 없음<br>재시작 시 유실 가능<br>취소 webhook 처리 시 두 곳 조회 |

## 결정
- C 선택
- 재고 제약
  - `CHECK (sold >= 0)`만 유지 (이중 복구 방지)
  - 자체 앱 예약은 `WHERE sold < total` 조건부 UPDATE로 계속 차단
  - OTA 예약은 조건 없이 `sold + 1`
- 오버부킹 판정
  - OTA 예약 반영 후 같은 트랜잭션에서 판정
  - 판정 대상은 이번 반영으로 `sold`가 늘어난 날짜만
    - 숙박일 전체를 보면 다른 예약 때문에 이미 초과된 날짜까지 다시 판정함
  - 대상 날짜 중 `sold > total`이 있으면 예약 상태 `overbooked`
  - `ops_tasks.detail`에 부족한 날짜와 부족 수(`sold - total`) 기록
    - 날짜 수가 정해져 있지 않아 컬럼 대신 JSON
  - 이미 열린 오버부킹 작업이 있으면 새로 만들지 않고 `detail`도 그대로 둠
- 상태 유지
  - `overbooked` 예약은 OTA가 `confirmed`를 보내도 `overbooked` 유지
  - 날짜 변경으로 초과가 사라져도 유지 (재고는 OTA 값대로 이동)
  - `confirmed` → `overbooked`만 시스템이 바꾸고, 반대 방향은 운영자 처리
- 저장 위치
  - 예약, 재고 증가, `ops_tasks`를 MySQL 한 트랜잭션으로 커밋
- 알림
  - 커밋 후 notifier 호출 (과제에서는 로그, 운영에서는 Slack)
  - 이번 트랜잭션에서 상태가 `overbooked`로 바뀐 경우에만 호출
    - 재전송에서 중복 알림 없음
  - notifier는 OTA 조회 client처럼 서비스 함수 인자로 받음
  - 알림 실패는 로그만 남기고 응답에 영향 없음 (기록은 `ops_tasks`에 있음)
  - 예상한 업무 상황이라 에러 추적(Sentry 등) 대상 아님
- 취소
  - 예약 행은 삭제하지 않고 상태만 `cancelled`로 변경, `sold - 1`
  - 오버부킹 예약 취소는 CS가 OTA에서 시작, OTA 취소 webhook을 ADR 0002 흐름으로 반영
  - PMS 단독 취소는 OTA 예약과 결제가 남으므로 하지 않음
  - 오버부킹 예약이 취소돼도 열린 작업은 자동으로 닫지 않음 (작업 종료는 운영자)
- 화면·API의 남은 방은 `max(0, total - sold)`
  - 재고 조회 API는 `total`, `sold` 원값만 반환하고 남은 방은 계산하지 않음
  - 오버부킹 날짜는 `sold > total`이 그대로 보임

## 결과
- 가정
  - OTA 예약은 PMS가 거절할 수 없는 확정 예약
- 제약
  - 초과 판매를 막는 수단이 DB 제약에서 조건부 UPDATE로 옮겨감
    - 자체 앱 재고 차감은 조건부 UPDATE 외 경로 금지
  - 오버부킹 발생 자체를 줄이는 방법은 범위 밖
    - 재고 변경 즉시 OTA 전송
    - OTA에 실제보다 적게 열어두는 버퍼
  - `overbooked` 해소(방 배정, 업그레이드)는 운영자 처리, 시스템은 `ops_tasks` 상태로만 추적
  - 작업만 끝내고 상태가 `overbooked`로 남은 예약이 다른 초과 날짜로 바뀌면 새 작업은 생기지만 알림은 없음
    - 알림 조건이 상태 전이 기준이라서
    - 새 작업 생성 기준으로 바꾸는 것은 후속 작업
- 확인 방법 (테스트)
  - 오버부킹
    - 재고 0에서 OTA 생성 webhook → 예약 저장, `sold > total`, `overbooked`, `ops_tasks` 1건
    - 재고 0에서 자체 앱 예약 → 실패, `sold` 변화 없음
    - 여러 박 중 하루만 부족 → 부족 날짜만 `ops_tasks`에 기록
  - 취소
    - 오버부킹 예약 취소 webhook → `cancelled`, `sold - 1`, 행 유지
    - 취소 재수신 → `sold` 이중 감소 없음, `sold >= 0` 유지
  - 알림
    - 오버부킹 커밋 후 notifier 1회 호출
    - 롤백 시 notifier 호출 없음
    - notifier 실패 → 응답 200, `ops_tasks` 유지
  - 판정 대상
    - 반영 후 `sold == total` → `confirmed`
    - 체크아웃 날만 초과 → `confirmed`
    - 날짜를 늘렸는데 원래 날짜만 초과 → `confirmed` 유지
  - 상태 유지
    - `overbooked` 예약에 OTA `confirmed` 재수신 → `overbooked`, 작업 1건
    - 다른 예약 취소로 초과가 사라짐 → `overbooked` 유지
  - 동시성
    - 마지막 1실에 OTA 2건 동시 → `overbooked` 1건, 작업 1건, 알림 1회
