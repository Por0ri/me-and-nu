# me;nu 관리자 대시보드 인프라 스택 조사

조사일: 2026-11-05 · 대상: 초기 애니 서비스 관리자 대시보드 · 상태: 도입 제안

**초기 권장 구성은 기존 Next.js·FastAPI·PostgreSQL을 활용한 관리자 화면에, 주기적 집계 작업과 Grafana Cloud 관측을 추가하는 방식이다.** 운영팀이 개발자 없이 지표를 탐색해야 한다면 Metabase를 추가한다. 퍼널·리텐션 분석 수요가 커지면 PostHog Cloud를 검토한다.

예산·관리자 수·실제 트래픽이 확정되지 않았으므로 소규모 팀과 기존 인프라 재사용을 전제로 했다. 저장소와 최근 배포 기록, 제품 공식 문서를 기준으로 조사했으며 현재 실서버의 여유 자원·계약 요금·실제 배포 버전은 재확인하지 않았다. [지표 설계안](C:/Users/USER/me_nu/docs/ADMIN_DASHBOARD_DATA_METRICS_2026-11-05.md:1)의 운영 조치와 분석 요구를 함께 지원하는 구성이다.

## 현재 활용할 수 있는 기반

| 구성 | 확인된 근거와 상태 | 대시보드에서 활용할 부분 |
| --- | --- | --- |
| Next.js 16·React 19·TypeScript | 현재 프론트 의존성 | 관리자 메뉴, 필터, 차트, 상세 조회와 처리 화면 |
| Vercel | Labs·Checking 배포 기록 있음 | 기존 프론트 배포 방식 재사용 |
| FastAPI·SQLAlchemy·Alembic | 현재 백엔드 | 관리자 조회 API, 권한, 검수·숨김·재시도 처리 |
| PostgreSQL 17·pgvector | 서비스 Compose 구성 | 회원·콘텐츠·추천·이벤트와 집계 데이터 |
| Redis | 서비스 세션 저장 | 세션 유지. 분석 캐시는 별도 필요성 판단 |
| Docker Compose·Caddy | 최근 배포 기록에 HTTPS와 컨테이너 운영 확인 | API·집계 프로세스 배포와 HTTPS 연결 |
| Celery·Beat·Flower | 독립 로컬 작업 기반, 작업 PostgreSQL·Redis 구성 있음 | 집계 스케줄·워커·작업 관측에 활용 가능. 운영 배포는 별도 |

10월 17일의 4GB Lightsail 초기 계획보다 10월 27~30일 배포 기록이 최신이다. Labs 문서는 **8GB·2CPU 공유 호스트**를 기준으로 하며 여러 테스트 환경이 호스트와 Caddy를 공유한다. BI·모니터링·생성 워커를 추가할 빈 서버라고 가정하면 안 된다. 실제 생성 v4 관련 파일도 현재 작업 중이므로 운영 배포된 기능과 구분한다.

근거: [프론트 의존성](C:/Users/USER/me_nu/frontend/package.json:1), [서비스 구성](C:/Users/USER/me_nu/compose.deploy.yaml:56), [Labs 배포 기록](C:/Users/USER/me_nu/docs/BACKEND_LABS_ENVIRONMENT_2026-10-27.md:24), [공유 호스트 자원](C:/Users/USER/me_nu/deploy/labs/README.md:20), [작업 구성](C:/Users/USER/me_nu/compose.worker.yaml:1).

## 권장 스택과 역할

| 계층 | 1차 권장 선택 | 역할과 선택 이유 |
| --- | --- | --- |
| 관리자 화면 | 기존 Next.js·TypeScript | 콘텐츠 검토, 숨김, 회원 조회, 작업 재시도 등 서비스에 맞는 동작 구현 |
| 관리자 API | 기존 FastAPI에 관리자 모듈 | 집계 조회와 상태 변경, 서버 권한 검사, 변경 사유·감사 이력을 한곳에서 관리 |
| 원본 저장 | 기존 서비스 PostgreSQL + 별도 작업 PostgreSQL | 회원·콘텐츠·활동과 생성 작업의 영속 기록 유지 |
| 보고용 저장 | PostgreSQL `reporting` 스키마의 집계 테이블·뷰 | KPI 정의 통일, 대시보드 요청마다 원본 전체를 읽는 비용 감소 |
| 집계 실행 | Python + Celery Worker·Beat + 작업용 Redis | 기존 기술로 주기 집계. 집계 전용 큐와 낮은 동시성으로 생성 작업과 분리 |
| 기술 관측 | Grafana Alloy → Grafana Cloud | 서버에서 수집하고 Cloud에서 보존·차트·알림. 초기 로컬 시계열 저장 운영을 줄임 |
| 작업 점검 | 기존 Flower | Celery 워커와 개별 실행 상태 확인. 장기 업무 KPI는 작업 DB에서 산출 |
| 배포 | 기존 Vercel + VM의 Docker Compose·Caddy | 기존 배포 방식을 이어가며 새 구성 요소만 추가 |
| 백업·산출물 | 서버 밖의 비공개 객체 저장소 | DB 백업·생성 결과 보존. S3 또는 기존 객체 저장소 연계는 별도 구현 |
| 선택 BI | Metabase | 운영팀이 SQL 또는 필터로 질문을 바꿔가며 지표 탐색 |
| 선택 제품 분석 | PostHog Cloud | 온보딩 퍼널, 재방문, 행동 경로와 실험 분석 |

기존 Redis는 작은 메모리 한도와 `noeviction`을 사용하는 세션 저장소다. 초기에는 reporting 테이블만으로 시작하고, 캐시가 필요해질 때 별도 Redis 자원을 검토한다. Redis DB 번호만 다르게 써도 메모리와 장애는 분리되지 않는다. 현재 작업용 Redis의 분리는 유지한다.

관리자 권한은 기존 로그인과 별도로 서버에서 확인한다. 조회 계정·집계 계정·운영 조치의 권한을 구분하고, 일반 회원에게 관리자 권한이 자동 부여되지 않게 한다. 초기 관리자 UI는 같은 사이트의 도메인·인증 경로를 사용하면 현재 쿠키 구성과 맞추기 쉽다.

## 데이터 흐름

```mermaid
flowchart LR
    S[서비스 PostgreSQL] --> J[Python 주기 집계]
    W[작업 PostgreSQL] --> J
    U[생성 결과와 사용량] --> J
    J --> R[PostgreSQL reporting]
    R --> A[FastAPI 관리자 API]
    A --> F[Next.js 관리자 화면]
    F -->|검수와 숨김 요청| A
    A -->|권한과 상태 검사 후 조치| S
    R --> M[선택 Metabase]
    T[API와 호스트 계측 및 Flower] --> L[Grafana Alloy]
    L --> G[Grafana Cloud와 알림]
```

초기 reporting은 서비스 PostgreSQL 인스턴스 안의 전용 스키마로 시작할 수 있다. 이것은 논리적 분리이며 CPU·메모리·디스크 부하를 물리적으로 분리하지 않는다. 서비스 DB와 작업 DB는 각각 읽어서 집계 결과를 저장하고, 생성 산출물은 필요한 품질·사용량 필드만 추출한다. `job/attempt → draft/content` 연결 계약이 있어야 생성부터 발행까지 계산할 수 있다.

Metabase는 서로 다른 DB 연결 사이의 JOIN을 자체 수행하지 않는다. 두 DB를 도구에 등록하는 것만으로 생성비용과 발행 성과가 연결되지는 않는다. 이 프로젝트에서는 작은 Python 집계 작업으로 공통 보고용 테이블을 만드는 구성을 우선 제안한다. [Metabase의 데이터베이스 간 결합 설명](https://www.metabase.com/learn/metabase-basics/querying-and-dashboards/questions/cross-db-joins)

갱신 주기는 작업 잔량 30~60초, 이용·발행 추이 5~15분, 완료된 날짜의 집계는 일별 갱신을 시작점으로 제안한다. 실제 업무 요구와 쿼리 부하에 따라 조정하고 화면에 `as_of`를 표시한다. 지연 수신 이벤트를 반영하도록 최근 날짜 재집계와 실패 시 재실행을 지원한다. 이는 권장 설정이며 성능 보장값은 아니다.

작은 집계는 뷰나 Materialized View로 시작할 수 있다. PostgreSQL 17의 Materialized View는 자동 갱신되지 않으며 `REFRESH`가 결과를 다시 만든다. `CONCURRENTLY`에는 적절한 UNIQUE 인덱스와 사전 데이터 적재가 필요하고, 같은 뷰의 동시 refresh는 하나만 가능하다. 이벤트가 늘면 일별 집계 테이블의 멱등 upsert를 검토한다. [PostgreSQL 17 공식 문서](https://www.postgresql.org/docs/17/sql-refreshmaterializedview.html)

Celery Beat는 같은 스케줄을 중복 발행하지 않도록 스케줄별로 단일 실행 주체를 둔다. 집계 작업 자체에도 중복 실행 방지와 멱등성을 적용하고 마지막 성공 시각을 기록한다. [Celery 주기 작업 문서](https://docs.celeryq.dev/en/stable/userguide/periodic-tasks.html)

## 대시보드 도구 비교

| 후보 | 적합한 용도 | 추가 운영 요소 | me;nu에 대한 판단 |
| --- | --- | --- | --- |
| Next.js + FastAPI 자체 화면 | 운영 조치, 서비스 고유 상태, 권한·감사 이력, 고정 KPI | 화면·API 개발과 유지보수 | 관리자 업무의 중심으로 권장 |
| Metabase OSS | 회원·콘텐츠·생성비용 등 업무 지표 탐색 | 앱 서버와 메타데이터 DB, 백업·업데이트 | 운영팀의 자유로운 분석 수요가 있으면 우선 후보 |
| Metabase Cloud | 같은 BI 기능을 관리형으로 운영 | 구독료, 사설 데이터 연결 설계 | BI 서버를 관리할 사람이 부족하면 대안 |
| Grafana Cloud | API 오류·응답시간·큐·서버 자원·알림 | Alloy와 서비스 계측 | 기술 운영의 초기 권장안 |
| Prometheus + Grafana 자체 운영 | 내부망에서 기술 지표 보존·분석 | 시계열 저장 공간, 보존·백업·업그레이드 | 외부 전송 제약이나 자체 운영 담당자가 있을 때 대안 |
| Apache Superset | SQL 분석가 중심의 다양한 분석·시각화 | 웹 앱, 메타DB, 캐시, 기능에 따라 비동기 Worker·Beat | 분석 수요와 운영 인력이 커지면 검토 |
| PostHog Cloud | 퍼널·리텐션·행동 경로 | 이벤트 설계·전송과 사용량 관리 | 제품 분석이 본격화될 때 추가 |

Metabase에는 PostgreSQL 등에 데이터를 수정하는 Actions도 있다. 다만 검수·숨김·재생성은 기존 서비스의 상태 전이와 권한 검사를 통과해야 하므로, 이 제안에서는 FastAPI의 업무 로직으로 처리한다. [Metabase Actions](https://www.metabase.com/docs/latest/actions/introduction)

Metabase 자체 호스팅에는 서비스 데이터와 별개로 대시보드·사용자·설정을 저장하는 메타DB가 필요하다. 운영 메타DB는 PostgreSQL로 구성하고 백업한다. [메타DB 구성](https://www.metabase.com/docs/latest/installation-and-operation/configuring-application-database)

초기에는 관리자 화면에서 인증된 내부 Metabase로 이동하는 링크 방식을 제안한다. 임베딩을 선택하면 guest embed와 SSO·고급 임베딩의 기능·요금 조건을 구분해야 한다. Metabase OSS는 AGPL이며 무료 임베딩의 브랜드 표시와 상용 기능 조건도 확인해야 한다. [임베딩 안내](https://www.metabase.com/articles/is-metabase-embedding-free), [라이선스](https://www.metabase.com/license)

Superset은 Apache 2.0이며 분석 기능과 권한을 제공하지만, 현재 팀에 필요한 운영 구성의 크기를 고려해 후속 후보로 두었다. [설치 방식](https://superset.apache.org/docs/installation/installation-methods/), [라이선스](https://github.com/apache/superset/blob/master/LICENSE.txt)

PostHog 자체 호스팅은 공식 문서에서 4 vCPU·16GB RAM·30GB 초과 저장 공간을 제시하고 공식 지원을 제공하지 않는다. 현재 공유 VM을 기준으로는 Cloud가 적합한 후보다. [자체 호스팅 안내](https://posthog.com/docs/self-host)

## Grafana에 보낼 데이터

1차는 API 요청 수·오류율·p95 지연, 호스트 메모리·디스크, DB·Redis 상태, 워커 가동·큐 지연, 추천·집계 배치 마지막 성공 시각을 계측한다. Alloy는 수집기이며, API 계측·호스트 및 DB exporter 등 데이터 생산 경로는 별도 설정이 필요하다. 도구를 설치하는 것만으로 모든 지표가 생기지는 않는다.

Flower는 `/metrics`에서 Prometheus 형식의 Celery 계측을 제공하므로 재사용할 수 있다. Alloy가 이를 수집해 Grafana Cloud로 전송하면 로컬 Prometheus 서버 없이도 시작할 수 있다. [Flower 연동](https://flower.readthedocs.io/en/latest/prometheus-integration.html), [Alloy 소개](https://grafana.com/docs/grafana-cloud/send-data/alloy/introduction/)

회원별 열람·콘텐츠별 반응·작업별 상세는 PostgreSQL에 둔다. Prometheus label에는 사용자 ID·콘텐츠 ID·job ID처럼 값이 계속 늘어나는 항목을 넣지 않고 환경·서비스·라우트 템플릿·작업 종류처럼 제한된 값을 사용한다. [Prometheus label 지침](https://prometheus.io/docs/practices/naming/)

Grafana도 PostgreSQL 집계 뷰를 조회할 수 있다. 연결 계정은 필요한 보고용 데이터에 SELECT만 부여한다. Grafana Cloud에서 사설 DB를 조회하려면 PDC 등 연결 경로가 필요하며 Alloy의 메트릭 전송과는 별개다. 초기 권장안은 업무 KPI를 FastAPI가 조회하므로 Grafana Cloud에 서비스 DB를 직접 연결할 필요가 없다. [PostgreSQL 데이터 소스 설정](https://grafana.com/docs/grafana/latest/datasources/postgres/configure/)

전체 로그·분산 추적은 필요한 구간부터 추가한다. 오류를 코드 위치와 함께 추적할 필요가 있으면 Sentry도 선택지이며 Next.js·FastAPI·Celery SDK 지원이 있다. [JavaScript SDK](https://github.com/getsentry/sentry-javascript/tree/master/packages/nextjs), [Python SDK](https://github.com/getsentry/sentry-python)

## 비용 기준

아래는 2026-11-05 확인한 공식 공개 가격이며 USD 기준이다. 총 견적은 아니며 세금·환율·전송·백업·추가 사용량과 기존 계약을 별도로 반영해야 한다.

| 항목 | 공개 가격 또는 무료 범위 | 산정할 때 확인할 사항 |
| --- | --- | --- |
| Metabase OSS | 소프트웨어 무료, 사용자 무제한 | 서버·메타DB·백업·유지보수 비용 별도 |
| Metabase Starter | 월납 $100, 5명 포함, 추가 $6/명·월 | 연납은 $1,080. 호스팅과 사설 DB 연결 조건 확인 |
| Metabase Pro | 월납 $575, 10명 포함, 추가 $12/명·월 | SSO, 행·열 권한, 고급 임베딩 등 필요 시 검토 |
| Grafana Cloud Free | 10,000 active series, 메트릭 14일 보존, Grafana 월 활성 사용자 3명 | 30일·분기 기술 추세에는 보존 기간 부족 |
| Grafana Cloud Pro | 기본 $19/월 + 사용량, 메트릭 13개월 보존, Grafana 월 활성 사용자 3명 포함 | 추가 활성 사용자 $8/명부터. $19를 고정 총액으로 보지 않기 |
| PostHog Cloud Analytics | 월 100만 이벤트 무료 | 초과 이벤트와 다른 기능의 과금은 별도 |
| Vercel Pro | 기본 $20/월, 배포 가능한 좌석 1개와 사용 크레딧 $20 포함 | 추가 배포 좌석 $20/월. 앱 관리자 인원과 Vercel 배포 좌석은 다름 |
| Lightsail Linux/Unix 범용 IPv4 번들 | 4GB·2vCPU $24/월, 8GB·2vCPU $44/월 | 추가 VM의 참고 단가. 리전·전송·백업과 부하 테스트 별도 |

가격 출처: [Metabase](https://www.metabase.com/pricing), [Grafana Cloud](https://grafana.com/pricing/), [PostHog](https://posthog.com/pricing), [Vercel Pro](https://vercel.com/docs/plans/pro-plan), [AWS Lightsail](https://aws.amazon.com/lightsail/pricing/).

Grafana 활성 사용자 수는 Grafana에 접속하는 인원이며 서비스 회원이나 앱 관리자 전체 인원과 다르다. 기존 프론트 프로젝트가 유료 팀에 포함되어 있으면 관리자 화면 추가가 곧 신규 Vercel 기본료 발생을 뜻하지는 않는다. 상업 서비스는 Hobby의 개인·비상업 사용 조건도 고려한다. [Vercel Hobby 조건](https://vercel.com/docs/plans/hobby)

비용 선택은 다음 세 가지로 정리할 수 있다.

| 구성 | 추가 비용의 성격 | 적합한 상황 |
| --- | --- | --- |
| 기존 앱 + reporting + Grafana Free | 유료 도구 구독 없이 시작 가능. 개발·컴퓨팅·백업 증분은 별도 | 고정된 핵심 지표와 운영 조치가 먼저 필요 |
| 위 구성 + Metabase OSS 전용 VM | 예를 들어 4GB VM이면 $24/월부터 검토. 메타DB·백업 포함 실제 부하로 사양 결정 | 라이선스 비용을 줄이고 자체 운영 가능 |
| 기존 앱 + Metabase Starter + Grafana Pro | SaaS 기본료 합계 $119/월부터, 추가 사용자·사용량·기존 서버비 별도 | BI와 관측 서버의 유지보수를 줄이고 싶음 |

4GB 예시는 가격 비교용이며 처리 용량 보장이 아니다. Prometheus·Grafana·Metabase·생성 워커를 그 서버에 모두 올릴 수 있다는 의미도 아니다. 자체 Prometheus는 로컬 단일 노드 저장과 보존·백업을 직접 운영해야 한다. [Prometheus 저장 운영](https://prometheus.io/docs/prometheus/latest/storage/)

## 도입 순서와 확장 조건

1. **고정 KPI와 관리자 업무를 만든다.** Next.js·FastAPI에서 권한·감사 이력과 핵심 수치를 구현하고 PostgreSQL에 reporting 집계를 둔다. 이벤트 정의는 지표 설계안과 맞춘다.
2. **운영 계측을 붙인다.** Alloy와 Grafana Cloud로 API·호스트·Flower 상태를 수집하고 장애·배치 미완료를 확인한다. 세션·작업 Redis의 자원 분리를 유지한다.
3. **분석 수요에 따라 도구를 추가한다.** 운영팀이 차트를 직접 바꿔야 하면 Metabase, 퍼널·리텐션을 반복 분석하면 PostHog Cloud를 검토한다. 기존 이벤트와 중복 전송·다른 산식이 생기지 않게 정의를 공유한다.
4. **실제 병목에 따라 분리한다.** 분석으로 서비스 API 지연·DB I/O가 증가하면 집계·인덱스를 조정하고 reporting DB 또는 읽기 복제본을 검토한다. 생성이 API를 방해하면 생성 워커를 별도 호스트로 이동한다.

현재 Checking/Labs DB는 연결 수 한도가 작으므로 관리자·BI·집계 프로세스의 연결 풀 합계를 함께 관리한다. 물리적으로 분리된 reporting DB가 필요한지, 자체 BI 서버를 추가할 수 있는지는 현재 CPU·RAM·디스크·DB 연결 사용량을 측정한 뒤 정한다. [Checking 구성](C:/Users/USER/me_nu/compose.checking.yaml:67), [Labs 구성](C:/Users/USER/me_nu/compose.labs.yaml:65)

원본 이벤트 조회가 계속 병목이 되고 분석 쿼리·보존량이 PostgreSQL 집계로 감당하기 어려워지면 ClickHouse 같은 분석 저장소를 별도 비교한다. 현재는 전용 데이터웨어하우스나 Kubernetes 도입을 전제로 잡지 않는다. 신규 인프라보다 먼저 필요한 것은 관리자 API와 공통 지표 정의, 여러 데이터 원천을 연결하는 작은 집계 계층이다.
