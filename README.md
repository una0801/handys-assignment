# 숙박 재고 정합성: 자체 앱과 OTA 동시 판매

## 용어
| 용어 | 뜻 |
|---|---|
| OTA | 온라인 여행 판매 채널 (Online Travel Agency)<br>예: 에어비앤비, 부킹닷컴, 야놀자 |
| PMS | 숙소 운영 시스템 (Property Management System)<br>객실 재고와 예약의 기준 데이터를 가진 쪽, 이 프로젝트 |
| webhook | OTA에서 예약이 생성·변경·취소되면 PMS로 보내는 HTTP 알림 |
| 오버부킹 | 실제 남은 방보다 많이 팔린 상태 |
| 대사 | OTA 예약 목록과 PMS 예약을 비교해 차이를 찾고 맞추는 작업 |
| ARI | 판매 가능 여부(Availability), 요금(Rates), 재고(Inventory)<br>PMS가 OTA로 보내는 판매 정보 |

## 문제 정의
### 상황
- 같은 객실 타입 재고를 자체 앱과 여러 OTA에서 동시에 판매
- 문제가 생기는 경로
  - 자체 앱 동시 예약: 마지막 1실에 두 요청이 동시에 성공
  - OTA webhook 중복 수신: 같은 예약이 두 번 반영
  - OTA webhook 순서 뒤바뀜: 취소가 생성보다 먼저 오거나 옛 변경이 새 변경을 덮음
  - 채널 동기화 지연: 우리 재고가 0이 되기 전에 OTA가 이미 판매 (고객에게는 확정 예약이라 거절 불가)
  - webhook 누락: OTA에는 있는데 PMS에는 없는 예약

### 곤란한 사람
- 고객: 확정 예약을 받았는데 방이 없음
- 운영자: OTA 관리 화면과 PMS 예약을 손으로 대조하고, 초과 판매를 늦게 발견

### 목표
- 자체 앱 예약으로는 재고를 넘겨 팔지 않음
- 같은 OTA 예약은 한 번만 반영
- 늦게 온 webhook이 최신 상태를 되돌리지 않음
- 막을 수 없는 오버부킹(OTA 선판매)은 놓치지 않고 운영자 할 일로 남김
- OTA와 PMS의 차이를 자동으로 찾아 반영

## 가정
- 재고 단위는 객실 타입별 숙박일 (호실 배정 없음)
- 숙박 구간은 `[check_in, check_out)`, 체크아웃 날은 숙박일 아님
- OTA 예약은 PMS가 거절할 수 없는 확정 예약
- OTA는 예약 조회 API와 예약 목록 API를 제공하고, 조회 결과가 최신 상태
- OTA webhook에 순서를 판단할 version이 있다는 보장 없음

## 범위
### 구현
- 자체 앱 예약·취소 API: 여러 박 예약은 전부 성공하거나 전부 실패
- OTA webhook 수신: 생성, 변경, 취소
  - 중복 차단, 순서 뒤바뀜 처리
  - 재고가 모자라면 예약은 받고 `overbooked` 표시, 운영자 할 일 생성, 알림
- 대사: OTA 예약 목록과 PMS 예약을 비교해 불일치를 webhook과 같은 경로로 반영
- 재고 조회 API
- 동시 예약 데모 페이지 1장

### 제외와 이유
| 항목 | 이유 |
|---|---|
| 실제 OTA API 연동 | 채널마다 인증·스펙이 다름<br>`OtaClient` 인터페이스까지만 두고 테스트는 가짜 클라이언트 |
| 우리 재고를 OTA로 보내는 쪽 (ARI push) | 받는 쪽 정합성에 집중 |
| 결제, 요금, 호실 배정, 인증 | 재고 정합성과 무관 |
| 객실 타입 변경 반영 | 재고 이동 규칙이 따로 필요, 운영자 할 일로만 남김 (ADR 0002) |

### 후속 작업
- 재고 변경을 OTA로 즉시 전송 (outbox), 오버부킹 발생 자체를 줄임
- 대사 정기 실행, OTA 목록 페이지네이션
- 오버부킹 알림 기준을 상태 전이에서 작업 생성으로 변경 (ADR 0003)
- OTA 조회 결과의 객실 타입이 우리 DB에 없으면 대사 전체가 멈춤: 조회 결과 검증에 객실 타입 확인 추가

## 설계
결정 근거와 대안 비교는 [`docs/adr/`](docs/adr/README.md)에 둠

### 전체 구성
```mermaid
flowchart TB
    App[자체 앱] -->|POST /reservations| RA[자체 앱 예약<br/>조건부 UPDATE로 차감]
    Hook[OTA webhook] -->|POST /ota/channel/events| F
    Op[운영 배치] -->|POST /ota/channel/reconcile| CA[대사<br/>OTA 목록과 PMS 예약 비교]
    CA -->|불일치 1건마다 같은 흐름| F[OTA 반영 흐름<br/>예약 행 락 안에서 OTA 재조회]
    CA -.->|목록 조회| OAPI[OTA 조회 API]
    F -.->|예약 현재 상태 조회| OAPI
    RA --> DB[(MySQL<br/>inventory, reservations<br/>channel_events, ops_tasks)]
    F --> DB
    F -->|오버부킹이면 커밋 후| N[알림]
    style F fill:#ffe9a8,stroke:#d4a000
```


| 문제 | 결정 | ADR |
|---|---|---|
| 자체 앱 동시 예약 | 조건부 UPDATE `WHERE sold < total`, 날짜 오름차순 | [0001](docs/adr/0001-conditional-update.md) |
| webhook 순서 뒤바뀜, 누락된 변경 | webhook은 신호로만 받고, 예약 행 락 안에서 OTA를 재조회해 반영 | [0002](docs/adr/0002-ota-event-apply.md) |
| OTA 선판매로 재고 초과 | `sold > total` 허용, 예약 `overbooked`, 운영자 할 일과 알림 | [0003](docs/adr/0003-ota-overbooking.md) |
| webhook 중복 수신 | `UNIQUE(channel, event_id)` INSERT를 예약 반영과 같은 트랜잭션에 | [0004](docs/adr/0004-event-dedup-transaction.md) |
| webhook 누락 | OTA 목록과 비교해 불일치를 webhook과 같은 반영 경로로 | [0005](docs/adr/0005-reconciliation.md) |

### 처리 흐름

#### 자체 앱: 마지막 1실 동시 예약 (ADR 0001)
```mermaid
sequenceDiagram
    participant A as 고객 A
    participant B as 고객 B
    participant API as PMS
    participant DB as MySQL

    par 동시 요청
        A->>API: POST /reservations
        B->>API: POST /reservations
    end
    API->>DB: A: 예약 INSERT
    API->>DB: A: UPDATE inventory SET sold = sold + 1<br/>WHERE sold < total
    DB-->>API: 1행 (재고 행 락)
    API->>DB: B: 예약 INSERT
    API->>DB: B: 같은 UPDATE
    Note over DB: B는 A 커밋까지 대기
    API->>DB: A: COMMIT
    API-->>A: 201
    DB-->>API: B: 0행 (최신 sold로 다시 평가)
    API->>DB: B: ROLLBACK
    API-->>B: 409 매진
```

#### OTA 반영 흐름 (ADR 0002, 0003, 0004)
```mermaid
flowchart TD
    S[webhook 또는 대사 불일치] --> E{channel_events INSERT}
    E -->|1062 중복| R1[200 이미 처리]
    E --> L[예약 행 락<br/>없으면 pending 행 생성 후 락]
    L --> Q{락 안에서 OTA 현재 상태 조회}
    Q -->|timeout, 데드락| R2[5xx<br/>OTA 재전송으로 재시도]
    Q -->|OTA에 없음, 재고 잡은 예약| R3[재고 유지, 운영자 할 일<br/>200]
    Q -->|객실 타입 다름| R3
    Q -->|정상| U[예약을 OTA 값으로 갱신<br/>날짜별 재고 증감, stay_date 오름차순]
    U --> O{늘어난 날짜에<br/>sold > total}
    O -->|예| OB[overbooked<br/>운영자 할 일]
    O -->|아니오| C[COMMIT]
    OB --> C
    C --> N{이번에 overbooked로 바뀜}
    N -->|예| AL[알림] --> R4[200]
    N -->|아니오| R4
```

#### 예약 상태
```mermaid
stateDiagram-v2
    [*] --> confirmed: 자체 앱 예약 성공
    [*] --> pending: OTA webhook 첫 수신
    pending --> confirmed: OTA 확정, 재고 충분
    pending --> overbooked: OTA 확정, 재고 초과
    pending --> cancelled: OTA 취소 먼저 도착
    confirmed --> cancelled: 취소, sold - 1
    confirmed --> overbooked: OTA 날짜 변경으로 초과
    cancelled --> confirmed: OTA 재확정
    overbooked --> cancelled: OTA 취소, sold - 1
    note right of overbooked
        confirmed로 되돌리는 것은 운영자
        OTA가 confirmed를 보내도 유지
    end note
```

### 대안 검토 요약
| 선택 | 대신 쓰지 않은 것 | 이유 |
|---|---|---|
| 조건부 UPDATE | Redis 분산 락 | 락 만료·장애 시 정합성 보장 불가, 최종 방어는 DB |
| OTA 재조회 | webhook 본문 + version 비교 | version이 없으면 성립하지 않고, 누락된 변경분을 복구하지 못함 |
| `sold > total` 허용 | 초과분 별도 컬럼 | 취소 규칙이 둘로 나뉨, `sold`가 실제 약속한 방 수와 달라짐 |
| DB UNIQUE 중복 차단 | Redis 처리 완료 표시 | 예약 반영과 한 트랜잭션으로 묶을 수 없음 |
| sync | async | 처리량 한계는 OTA 조회 동안 잡는 DB 커넥션이라 async로 늘지 않음 |

### 구조
- `app/api/`: 요청 검증, 응답 코드
- `app/services/`: 트랜잭션 경계, 처리 순서
- `app/repositories/`: SQL
- `app/clients/`: OTA 조회, 알림 (테스트에서 가짜로 교체), 데모 모드에서는 모의 OTA

## 실행 방법
- 필요: Docker, Docker Compose
- 포트: API 8001, MySQL 3307

```bash
git clone https://github.com/una0801/handys-assignment.git
cd handys-assignment
docker compose up -d --build

# 전체 테스트 (컨테이너 안, 테스트 DB pms_test 사용)
docker compose exec app pytest

# 종료
docker compose down
```

- API 문서: `http://localhost:8001/docs`

### 데모
- `http://localhost:8001/demo`
- 자체 앱 동시 예약: 객실 수와 동시 요청 수를 넣고 실행
  - 재고 초기화 후 `POST /reservations`를 동시에 보내고 재고를 조회
  - 201 건수 == `sold` <= `total`이면 PASS
- OTA 시나리오: 객실 1실, 버튼 하나에 시나리오 하나
  - 서버 안의 모의 OTA에 예약을 넣고 실제 webhook·대사 API를 호출

  | 시나리오 | PASS 조건 |
  |---|---|
  | 중복 webhook 20건 | 반영 1, 중복 19<br>예약 1건 confirmed, sold 1 |
  | 취소 먼저 도착 | 최종 cancelled, sold 0 |
  | OTA 선판매 | overbooked, sold 2 / total 1<br>운영자 할 일 1건 |
  | webhook 누락 후 대사 | OTA에만 있는 예약 반영, sold 1 |

- 한계
  - 브라우저는 호스트당 동시 연결이 약 6개라 실제 동시 요청 수는 입력값보다 적음
  - 50건 동시 정확성은 pytest 동시성 테스트로 확인
  - 초기화는 개발 DB(`pms`)를 비움, TRUNCATE는 자동 커밋이라 초기화 중 실패하면 빈 테이블로 남음
  - `DEMO_ENABLED=1`이면 실제 OTA 경로(`/ota/...`)도 모의 OTA를 씀, 운영에서 켜면 안 됨
  - 모의 OTA는 프로세스 메모리, app 재시작 시 비워짐
- `DEMO_ENABLED=1`일 때만 열림 (compose `app` 서비스에만 설정)

## 검증
- 테스트 248건 통과 (parametrize 포함)
- 동시성 테스트는 실제 MySQL에 스레드로 동시 요청

| 대상 | 대표 테스트 |
|---|---|
| 자체 앱 동시 예약 | 재고 1실에 동시 50건 → 정확히 1건 성공<br>겹치는 여러 박 동시 예약 → 데드락 없음 |
| webhook 중복 | 같은 이벤트 동시 20건 → 이벤트 1행, 예약 1건, OTA 조회 1회 |
| webhook 순서 | 취소가 생성보다 먼저 → 최종 cancelled<br>변경 1건 누락 후 다음 webhook → OTA와 일치 |
| 오버부킹 | 재고 0에서 OTA 예약 → `overbooked`, 운영자 할 일 1건, 알림 1회<br>마지막 1실에 OTA 2건 동시 → `overbooked` 1건 |
| 대사 | OTA에만 있는 예약 → 생성·재고 차감<br>한 건 조회 실패 → 그 건만 `failed`, 나머지 반영 |
| 경계값 | 체크아웃 날 같은 날 체크인은 겹치지 않음 |

- 전체 목록은 각 ADR의 "확인 방법"

## 지표
| 지표 | 목표 | 수집 위치 |
|---|---|---|
| 자체 앱 오버부킹 건수 | 0 | `inventory.sold > total`이면서 자체 앱 예약이 있는 날짜 |
| OTA 중복 반영 건수 | 0 | 같은 `(channel, external_id)` 예약 행 (UNIQUE로 0 보장) |
| 오버부킹 감지부터 운영자 할 일 생성까지 시간 | 0 (같은 트랜잭션) | `ops_tasks.created_at` |
| 대사 불일치 건수 | 줄어드는 추세 | 대사 응답 `items`, `channel_events`의 `reconcile` 이벤트 |
| 운영자 수기 대조 시간 | 줄어드는 추세 | 운영 측정 |

## AI 활용 및 검토 과정
- 역할 분담
  - 나: 문제 정의, 설계 결정, ADR 상태 확정, 리뷰 지적 채택·기각, 커밋
  - AI: 대안·반례 제시, 테스트·구현 초안, 리뷰
- 하네스 ([`CLAUDE.md`](CLAUDE.md), `.claude/agents/`, `.claude/rules/`)
  - `qa`가 ADR 기준 케이스 설계 → 내가 승인 → `qa`가 테스트 작성, 구현 전 실패 확인
  - `implementer`가 테스트를 통과하는 구현
  - `reviewer`가 ADR·규칙 기준으로 읽기 전용 검토
  - 단계마다 결정은 사람
- 검토 기록: [`AI_USAGE.md`](AI_USAGE.md) 33건
  - 채택 4, 보완 15, 틀림 12, 기각 2

```mermaid
pie showData
    "보완" : 15
    "틀림" : 12
    "채택" : 4
    "기각" : 2
```

- 대표 사례
  - AI가 "재조회 방식도 동시 처리 race 때문에 version이 필요"하다며 version 가정 방식을 추천 → 예약 행 락 안에서 재조회하면 조회 순서와 커밋 순서가 같아져 version 없이 성립, 틀림 (ADR 0002)
  - 예약 행 잠금 방식을 AI 제안 두 가지 모두 실측·테스트로 반박 (관계없는 예약 INSERT 대기, 신규 예약 데드락) 후 존재 여부로 분기 (ADR 0002)
  - 마지막 1실 자체 앱·OTA 동시 테스트가 20회 모두 같은 순서로 실행돼 한쪽 경로를 검증하지 못함을 실측으로 확인, 순서를 강제한 테스트 2종으로 분리

## Kotlin/Spring 대응
| 이 구현 | Kotlin/Spring |
|---|---|
| 서비스 함수의 `with session.begin():` | `@Transactional` 서비스 메서드 |
| 조건부 UPDATE 후 영향 행 수 | JPA `@Modifying @Query` 반환값 |
| `SELECT ... FOR UPDATE` | `@Lock(PESSIMISTIC_WRITE)` |
| 1062만 중복 처리 | `DataIntegrityViolationException`에서 원인 코드 확인 |
| 커밋 후 알림 | `@TransactionalEventListener(phase = AFTER_COMMIT)` |
| `clients/` 가짜 교체 | 인터페이스 + 테스트용 Bean |
