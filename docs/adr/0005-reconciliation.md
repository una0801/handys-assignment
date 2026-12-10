# ADR-0005: 대사: 불일치 탐지 후 재조회 반영

- 상태: 결정
- 날짜: 2026-12-10

## 배경
- webhook이 아예 오지 않은 예약은 ADR 0002 흐름으로 복구되지 않음
- OTA와 PMS의 차이를 자동으로 찾아야 운영자가 손으로 대조하지 않음
- `ops_tasks.reservation_id`는 NOT NULL FK
  - OTA에만 있는 예약(webhook 누락)은 PMS에 예약 행이 없어 작업을 달 수 없음

## 대안 검토
| 대안 | 장점 | 단점 |
|---|---|---|
| A: 불일치 목록 응답 + `ops_tasks` 기록 | 대사 결과를 그대로 보여 줌 | OTA에만 있는 예약은 작업을 달 행이 없음<br>운영자가 손으로 고쳐야 함 |
| B: 불일치 예약마다 ADR 0002 반영 흐름 실행 | 락, 재조회, 오버부킹 판정, 알림을 그대로 재사용<br>OTA에만 있으면 반영 흐름이 예약 행 생성<br>PMS에만 있으면 반영 흐름이 `ota_not_found` 작업 생성<br>목록이 오래돼도 예약 행 락 안에서 다시 조회 | 불일치 건마다 OTA 조회 1회 |

## 결정
- B 선택
  - 대사는 차이를 찾기만 하고, 반영은 webhook과 같은 경로
  - 판단 규칙이 한 곳에만 있어 대사 전용 분기 없음
- OTA 목록
  - `OtaClient.list_reservations(channel, since)`로 조회
  - 요청 본문으로 목록을 받지 않음 (실제 운영에서 목록 출처는 OTA)
- 비교 대상
  - 양쪽 모두 `check_out > since`인 예약
  - `app` 채널과 `pending` 행 제외
- 불일치 판정 (비교 키 `external_id`)
  - 한쪽에만 있음
    - 취소 예약이 한쪽에만 있으면 불일치 아님 (재고 영향 없음, 실행마다 이벤트가 쌓임)
  - 상태 다름
    - PMS `overbooked`는 OTA `confirmed`와 같은 것으로 봄
  - 객실, 체크인, 체크아웃 중 하나라도 다름
- 반영
  - 불일치 1건당 이벤트 1건으로 `apply_ota_event` 호출
  - `event_id`는 건마다 새로 만든 uuid에 `rc:` 접두사
    - 어느 예약의 이벤트인지는 `external_id` 컬럼으로 찾음
  - 처리 순서는 `external_id` 오름차순
  - `event_type`은 `reconcile`
- 실패 처리
  - 건별로 트랜잭션 분리
  - 조회 실패, 데드락, 락 대기 초과는 해당 건만 `failed`로 표시하고 나머지 계속 진행
  - 그 밖의 DB 오류는 500, 이미 커밋된 건은 유지
  - OTA 상태가 confirmed, cancelled 외의 값이면 불일치(`changed` 또는 `ota_only`)로 잡고 반영 단계에서 `failed`
  - 목록 조회 실패는 실행 전체 실패, 503
  - 실패 건은 다음 대사 실행에서 다시 불일치로 잡힘
- API
  - `POST /ota/{channel}/reconcile?since=YYYY-MM-DD`, `since` 필수
  - 응답 `{"items": [{"external_id", "kind", "fields", "result"}]}`
    - `kind`: `ota_only`, `pms_only`, `changed`
    - `fields`: `changed`일 때 다른 항목 (`status`, `room_type_id`, `check_in`, `check_out`)
    - `result`: ADR 0002 반영 결과값 또는 `failed`
- 리포트 테이블 없음
  - 기록은 `channel_events`와 `ops_tasks`에 남음

## 결과
- 가정
  - OTA 목록 API는 `check_out > since`인 예약을 한 번에 반환
- 제약
  - 범위 밖
    - 정기 실행: API만 두고 호출 주기는 운영 설정
    - OTA 목록 페이지네이션
  - 양쪽 모두 체크아웃이 `since` 이하인 예약은 비교 대상에서 빠짐
  - `kind`는 목록 기준 판정, 결과는 재조회 기준
    - OTA가 체크아웃을 `since` 이하로 옮긴 예약은 `pms_only`로 잡히고 재조회 값으로 반영
  - 운영자 확인 대기 불일치(`room_type_changed`, `ota_not_found`)는 해소 전까지 실행마다 이벤트 1행과 OTA 조회 1회 추가, 작업은 1건 유지
    - 대사에서 걸러내면 판단 규칙이 두 곳으로 나뉘어 받아들임
  - 반영 규칙을 바꾸면 webhook과 대사가 함께 바뀜
- 확인 방법 (테스트)
  - 불일치 판정
    - 양쪽이 같으면 OTA 조회, 이벤트 없음
    - OTA에만 있음 → 예약 행 생성, 재고 차감
    - PMS에만 있는 확정 예약 → 재고 유지, `ota_not_found` 작업
    - PMS `overbooked`와 OTA `confirmed`는 불일치 아님
    - 상태와 날짜가 함께 달라도 이벤트 1건
    - 한쪽에만 있는 취소 예약은 불일치 아님
    - 운영자 확인 대기 불일치 2회 대사 → 이벤트 2행, 작업 1건
    - OTA가 체크아웃을 `since` 이하로 옮김 → `pms_only`, 재조회 날짜로 반영
  - 비교 대상
    - `check_out == since`는 양쪽 모두 제외
    - 다른 채널, `app`, `pending` 행 제외
    - OTA 목록의 같은 예약 중복은 1건
  - 이벤트와 재실행
    - 불일치마다 `reconcile` 이벤트 1행
    - 같은 불일치 두 번 실행 → `duplicate` 아님, 작업 1건
    - 목록 이후 OTA 상태 변경 → 재조회 값으로 반영
    - 반영된 불일치는 다음 실행에서 다시 잡히지 않음
  - 실패 격리
    - 한 건 조회 실패, 데드락 → 그 건만 `failed`, 나머지 반영
    - 실패 건은 다음 실행에서 반영
    - 목록 조회 실패 → 변화 없음
    - 그 밖의 DB 오류 → 예외 전파, 앞서 커밋된 건 유지
    - OTA에만 있고 상태가 알 수 없는 값 → `ota_only`, `failed`
  - 오버부킹 연동
    - 재고 0 날짜의 OTA 전용 예약 → `overbooked`, 알림 1회
  - API
    - 건별 종류와 결과, 불일치 없으면 빈 목록
    - `since` 누락·형식 오류, channel 오류 → 422
    - 목록 조회 실패 → 503
