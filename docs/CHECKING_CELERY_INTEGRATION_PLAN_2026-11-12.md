# Checking 애니 콘텐츠 생성 큐 통합 계획

2026-11-12 오전 9시 51분(KST)에 머지된 [Checking PR #61](https://github.com/Por0ri/me-and-nu/pull/61)을 기준으로 한다. **커밋된 Celery v3는 통합 후보이고, 로컬 v4 생성 Worker는 작품 지정과 검수 결과 계약을 맞춘 뒤 연결한다.** 첫 적용 단위는 등록된 기사 한 건이다.

## 브랜치와 머지 범위

| 기준 | 확인 결과 |
| --- | --- |
| `origin/Checking` · `150e436` | #61이 Agent 아래 23개 파일을 수정했다. 출처·작품 자료, 크롤러, 정보 추출, 이미지 선정, 생성·검수, 내부 파이프라인 저장·재시도가 대상이다. 루트 카탈로그, 서비스 API·DB, 추천 모델, Checking 배포 설정과 의존성 잠금 파일은 이 PR에서 변경되지 않았다. |
| 로컬 및 원격 `backend-labs` · `4dc7cb3` | 직전 Checking인 `4395fbe`를 머지한 상태다. Worker·Beat·Flower와 전용 작업 DB v3가 커밋돼 있다. `anime` Worker의 성공 결과는 `routing_verified`이고 Beat에는 heartbeat 일정만 있다. |
| 로컬 v4 작업 트리 | `anime_generate`, 전용 생성 Worker·브로커, v4 마이그레이션, 작품을 지정하는 Agent CLI와 테스트가 미커밋 상태다. |

공통 조상은 `4395fbe`다. 이후 Checking 쪽 2개 커밋과 labs 쪽 8개 커밋의 변경 경로는 각각 23개와 45개이며 교집합은 0개다. 로컬 수정까지 대조하면 양쪽이 편집한 파일은 Agent의 `cli.py` 하나다. 세 버전의 CLI를 임시 파일로 3-way 병합한 결과 텍스트 충돌은 0개였다. 서버 배포 SHA는 이번 Git 조사 범위 밖이다.

## Agent에서 재사용할 실행 경로

#61에서는 행사 날짜·장소와 굿즈 판매 상태·출시 예정일을 원문 근거에 담고, 사용 가능한 작품 이미지 수에 맞춰 카드 구성을 줄일 수 있게 했다. 생성 하위 그래프가 문안·이미지 배치·렌더링·상세 본문을 담당하고, 별도 Reviewer가 승인·수정·수집 보완을 결정한다. Celery 단건 작업에는 이 그래프를 그대로 사용한다. [원문 근거 추출](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/src/ani_menu_agent/cli.py#L1918) · [카드 수 조정](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/src/ani_menu_agent/nodes.py#L157) · [생성 하위 그래프](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/src/ani_menu_agent/agents/content_generation/graph.py#L46)

| 진입점 | 처리 및 상태 저장 | Celery 연결 |
| --- | --- | --- |
| `crawl-generate --source … --url … --content-type …` | 기사 한 건의 원문·이미지·작품 근거를 확인한다. 기본 단건 경로는 LangGraph의 입력·권리 검사, 콘텐츠 생성, 별도 Reviewer, 필요 시 수정·재검수를 거친다. 결과 JSON과 `cards/<request_id>/card_NN.png`를 내보낸다. | `anime_generate` 작업 하나가 기본 단건 명령을 한 번 실행한다. Celery용 작업 PostgreSQL이 접수·중복·시도·최종 상태를 관리하고, Agent는 시도별 SQLite와 산출물 디렉터리를 쓴다. |
| `pipeline-worker --stage crawl/generate/review` | 연속 실행 런처가 세 프로세스와 공용 Agent SQLite를 운용한다. 크롤러는 뉴스·이벤트·굿즈 후보를 준비하고, 생성·검수 Worker는 `pipeline_jobs`의 임대를 얻어 다음 단계·수정·수집 보완을 기록한다. API 할당량 오류 시 후보 준비를 1시간 미루며 목록 탐색을 계속한다. | 같은 기사에 두 실행 경로를 동시에 열면 공유되는 작업 선점이나 중복 키가 없다. Celery 단건에는 연속 런처와 `--prepare-only`를 사용하지 않는다. 후자는 내부 큐에 넣고 `generation_pending`에서 반환한다. |

연속 실행의 검수는 `minimal_review`이며 사실·저작권 검토를 `skipped_by_policy`로 기록한다. 생성·검수 단계 오류는 최대 5번 선점할 수 있다. 단건 Worker는 일반 검수 결과와 원본 파일을 확인하고, 생성이 시작된 뒤 중단되면 기존 산출물을 복구 대상으로 삼는다. Agent 내부 큐의 `completed`는 단계 처리가 끝났다는 뜻이다. Celery의 `ready_for_staging`과 서비스 공개는 각각 별도의 판단을 거친다. [단건 CLI](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/src/ani_menu_agent/cli.py#L1119) · [생성·검수 그래프](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/src/ani_menu_agent/graph.py#L24) · [내부 Worker](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/src/ani_menu_agent/pipelines/workers/runtime.py#L389) · [내부 검수 범위](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/src/ani_menu_agent/agents/reviewer/agent.py#L275)

## 단건 생성 전에 수정할 계약

1. **작품 ID와 결과의 요청 정보.** `150e436`의 CLI에는 `--expected-work-id`와 결과의 `expected_work_request`가 없다. 로컬 Worker는 실행 전 CLI 시그니처를 검사하고, 결과의 출처·URL·콘텐츠 유형·작품 ID가 원래 요청과 같은지 확인한다. 새 CLI에 로컬 작품 검증을 이식하고, 기사 근거가 모호하거나 다른 작품이면 작품 자동 등록·LLM 단계 전에 중단되는지 검사한다. 이미지 검증에서도 실제 서브명령과 결과 JSON을 확인한다. [원격 단건 인자](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/src/ani_menu_agent/cli.py#L1120) · [Worker 사전 점검](../worker/menu_worker/real_generation.py#L74) · [작품 지정 테스트](../agents/ani_me%3Bnu/tests/test_expected_work_cli.py)
2. **유형별 카드 수.** Agent는 뉴스·이벤트·굿즈에 2~10장, 다른 유형에 3~10장을 허용한다. 로컬 Worker는 승인 건에 최소 3장을 적용한다. 세 유형 모두 정상 2장에 `invalid_card_count`가 재현됐다. 현재 Worker라면 생성 후 `needs_attention`으로 남는다. 유형별 최소 장수를 맞추고, 실제 크기의 PNG로 정상 2장·부족한 카드·파일 손상을 각각 검증한다. [Agent 편집 정책](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/src/ani_menu_agent/policy.py#L84) · [Worker 카드 검사](../worker/menu_worker/real_generation.py#L182)
3. **검수 요약과 개별 이슈.** Agent는 이미지 재사용 등 중대 이슈에 `severity=blocker`를 쓴다. 로컬 Worker는 개별 이슈에서 `critical`·`error`만 차단한다. 정상 Agent는 중대 이슈를 요약에도 반영하지만, 요약은 통과이고 개별 QA에 `blocker`가 남은 모순된 결과를 Worker가 `ready_for_staging`으로 수용하는 경우가 재현됐다. 생성 직후와 파일 복구 모두 같은 검증으로 이 결과를 보류하도록 맞춘다. [Agent 검수 규칙](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/src/ani_menu_agent/review_rules.py#L178) · [검수 결정](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/src/ani_menu_agent/quality.py#L1222) · [Worker 결과 판정](../worker/menu_worker/real_generation.py#L146)

### 등록 출처 및 기존 작품의 범위

최신 CSV·JSON을 v3 입력 검증기에 넣어 네트워크 없이 대조했다. 공용 작품은 2,568개, 등록 출처는 99개다. 출처 상태·역할·수집 방식·지원 유형을 만족하고 출처 제목이 공용 작품 하나에 연결되는 곳은 8개다. 이 8곳의 `discovery_enabled`는 모두 꺼져 있다. `one_piece_official`의 등록 범위에 있는 기사 URL로 `goods`와 작품 ID `8`은 통과했고, 같은 URL에 작품 ID `1`을 넣으면 `source_work_mismatch`였다. 기사 본문이나 페이지의 현행 게시 상태까지 확인한 시험은 아니다. [입력 검증](../worker/menu_worker/anime_catalog.py#L150)

새 출처 7개는 모두 `technical_review` 상태의 발견 전용 출처이고 자동 탐색도 꺼져 있다. Agent 전용 참조 CSV에 추가된 작품 ID 23개는 공용 카탈로그와 겹치지 않는다. Celery 접수는 계속 공용 ID로 검증한다. Beat를 연결할 때는 자동 탐색이 허용된 출처에서 **원문 근거로 공용 작품 하나를 확정할 수 있는 후보** 또는 **자동 탐색 승인을 받은 작품 전용 출처**가 있어야 한다. [출처 레지스트리](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/config/sources.json#L1157) · [Agent 작품 참조](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/data/reference/agent_works.csv) · [Agent 카탈로그 로더](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/src/ani_menu_agent/work_catalog.py#L52)

## 이번 검토에서 실행한 테스트

Windows의 CPython 3.12.16과 로컬 캐시 의존성을 사용했다. 임시 Git 트리에서 외부 소켓을 차단하고 API 키 없이 동일한 Agent 회귀 테스트 62개를 실행했다.

| 코드 | 통과 | 실패 |
| --- | ---: | ---: |
| PR 전 `4395fbe` · 공통 62개 | 52 | 10 |
| PR 후 `150e436` · 공통 62개 | 51 | 11 |
| `150e436`에 로컬 CLI 이식 · 공통 62개와 작품 지정 테스트 7개 | 58 | 11 |

공통 테스트의 실패 목록은 PR 후 코드와 임시 병합본에서 같았다. 선행 실패 10개 중 9개는 검수 저장 테스트 대역이 `usage_records` 인자를 받지 못했고, 1개는 작품 ID 기대값과 현재 카탈로그가 달랐다. PR 후 추가된 1개는 Reviewer에 보내는 이미지 안내문의 이전 한국어 문구를 그대로 검사한다. 새 안내문이 여백·잘림·텍스트 배치를 같은 의미로 전달하는지 기준을 맞춰야 한다. 카드 수·출처 레지스트리·파이프라인 복구 16개는 위 공통 테스트 안에서 모두 통과했다. [Reviewer 문구 테스트](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/agents/ani_me%3Bnu/tests/test_reviewer_image_composition_prompt.py#L16)

작품 지정 7개는 모두 통과했고, 별도로 로컬 Worker의 출처·입력 계약 테스트 15개도 통과했다. 위의 2장 거부와 모순된 QA 수용은 Worker 검증 함수를 따로 호출해 재현했다. 실제 Redis·PostgreSQL을 거쳐 전달하는 시험과 Linux 생성 이미지 실행은 다음 통합 단계에 남아 있다.

## 통합 순서와 완료 기준

| 순서 | 변경 | 확인할 결과 |
| --- | --- | --- |
| 1. v3 무과금 통합 | 최신 Checking에서 별도 작업 트리를 잡아 labs의 커밋된 v3를 통합한다. 최신 출처·공용 카탈로그로 이미지를 빌드한다. | 등록 기사 1건이 전용 Worker에서 `routing_verified`. 잘못된 작품·미등록 출처 거부, 중복 메시지 실행 1회, 기존 작업 이력 조회. 서비스 DB 쓰기와 LLM 호출 0건. |
| 2. v4 수동 단건 | 로컬 v4와 작품 지정 CLI를 이식하고 위 세 계약을 수정한다. 작업 DB만 v3→v4로 올리고 생성 큐는 수동 접수로 검증한다. | 격리 PostgreSQL에서 기존 작업·시도 보존, 같은 URL의 확인·생성 각 1건. 외부 통신 차단 상태에서 모의 Agent로 정상·보류·생략·거부 검증. 생성 이후 중단·재전달에는 LLM 재호출 없이 보존 파일만 검증. |
| 3. 서비스 적재 | `ready_for_staging`인 원본만 `bundle.json`으로 변환해 기존 importer의 dry-run에 전달한다. 기존 배치의 `local_test_preview` 옵션은 서비스 경로에서 제외한다. | 같은 번들을 두 번 적재해도 콘텐츠는 1건이다. 운영자가 승인한 digest와 일치하는 번들만 일반 공개 대상이 된다. |
| 4. Beat 후보 탐색 | 먼저 발견 후보와 제외 사유를 기록한다. 기존 작품에 연결되는 후보만 같은 단건 접수 경로를 사용한다. | 같은 기사를 두 번 발견해도 생성 접수는 1건이다. 회당 건수·일일 예산과 자동 탐색 대상이 정해진 뒤 유료 정기 생성을 연다. |

Checking의 서비스 DB·세션 Redis와 Celery의 작업 DB·브로커를 분리한다. 추천은 기존 프로세스가 신규 가입을 1초마다 확인하고 한국시간 06시에 일괄 계산한다. 통합 전후 같은 시험 데이터로 피드와 추천 라운드·항목·알림 개수를 비교한다. 실제 유료 생성, 서비스 데이터 적재와 Checking 서버 배포는 이번 구조 검토에 포함하지 않았다. [서비스 적재·승인 코드](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/backend/app/seeds/carousel_contents.py#L274) · [기존 배치의 미리보기 옵션](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/backend/scripts/run_carousel_batch.py#L175) · [기존 추천 실행](https://github.com/Por0ri/me-and-nu/blob/150e436c72ac4a03a655b881a4b7fddb373a0ba6/deploy/checking/recommend.sh#L66) · [Celery 실행 안내](../worker/README.md)
