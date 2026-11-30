# Checking 원피스 공식 굿즈 단건 생성 기록 — 2026-11-16

최종 상태: 격리 Redis와 Celery Worker에서 기사 한 건을 1회 실행했으나, Agent가 판매·발매 시점의 근거를 확정하지 못해 **LLM 호출 전 `expiry_unresolved_held`로 보류했다.** 실제 콘텐츠 생성 성공은 아니다. 생성 카드 0장, 이번 실행의 LLM 호출 0회, 생성 비용 $0이다. 테스트 컨테이너는 모두 정지했고 결과와 작업 이력은 보존했다.

## 실행 범위

| 항목 | 설정 |
| --- | --- |
| 기준 브랜치·커밋 | Checking `a7f85c9e3210cba52831529d52d92bc6e3703824` |
| 생성 이미지 | `sha256:5f0180268c43ef728f4d34b87b6ad1cabd6db47606d7a700eef3c4ee493c436d` |
| Worker 이미지 | `sha256:eb9f19fdbbaef1a22d0b53cca48270ebc56a5e644a154a85538b2c951fcb9925` |
| 기사 | <https://one-piece.com/news/83393/index.html> |
| 내용 | TV 애니메이션 ONE PIECE의 `withCAT illustration Ver.` 굿즈, 2026-11-13 발행 |
| 입력 | `source_id=one_piece_official`, `content_type=goods`, `menu_work_id=8` |
| 격리 프로젝트 | `menu-paid-onepiece-20261116` |
| 데이터 저장 | 별도 PostgreSQL 작업 DB v6, Redis, 생성 결과 volume |
| 호출 키 | 사용자가 재사용을 승인한 기존 키. 키 값은 기록하지 않는다. |
| 비용 | **$1 목표 예산. 제공자 측 강제 차단 한도는 검증·설정하지 않았다.** |

자동 수집과 Beat는 시작하지 않았다. 작업 등록 한 건과 1회 Dispatcher 발행으로 실행했다. 서비스 DB 적재·운영자 승인·피드 공개는 하지 않았고 기존 추천 코드·설정·데이터를 변경하지 않았다. 실제 Agent 시작 이력이 생긴 작업을 새 작업으로 재등록하거나 다시 생성하지 않았다.

사용자는 작은 점검 코드·실행 절차 오류는 수정하면서 계속 진행하고 Markdown에 기록하도록 승인했다. 시스템이나 Agent 구조를 바꿔야 하는 큰 결함이 확인되면 작업을 멈추고 원인을 공유한다.

## 완료한 무과금 검증

- 설치된 `langchain-openai 1.6.7` / `openai 3.26.0`이 `gpt-6-luna`의 구조화 호출에 `/v1/responses`를 선택하는 것을 모의 HTTP로 확인했다.
- 실제 `CopyDeck` 스키마의 2장 fixture가 요청 구성과 응답 파싱을 통과했다. 실제 API 호출은 하지 않았다.
- 등록 출처·작품 ID·큐 분리·검수 blocker 관련 회귀 테스트 **30건 통과, 실패·건너뜀 0건**.
- CLI의 잘못된 작품 ID 거부, 카탈로그 일치, 한글 폰트, PNG 검증 및 오프라인 생성·검수 그래프 통과. 그래프 결과는 `offline_review_only`이며 게시 가능한 실제 생성물이 아니다.
- 기사 직접 조회는 HTTP 200, 기사 자체 작품 식별은 ID `8`과 일치했다. 본문 651자, 이미지 URL 후보 4개를 확인했다.
- 사전 점검의 실제 LLM 호출·서비스 DB 접근·큐 등록은 모두 0회였다. 기존 컨테이너 12개의 ID·시작 시각·재시작 횟수가 유지됐다.

근거: [무과금 사전 점검 결과](../out/celery-final-preflight-2026-11-16/preflight-resumed-result.json), [회귀 테스트 로그](../out/celery-final-preflight-2026-11-16/worker-boundary-tests.log), [오프라인 생성 로그](../out/celery-final-preflight-2026-11-16/generation-image-check.log).

## 작은 오류와 수정 기록

| 오류 | 원인 | 수정·확인 결과 | 실제 생성 영향 |
| --- | --- | --- | --- |
| `KeyError: 'function'` | 점검 코드가 Chat Completions의 중첩 도구 형식만 가정했다. 설치 라이브러리는 Responses API의 평면 도구 형식을 선택했다. | 점검 코드에서 API 경로별 도구·응답 fixture를 구분했다. 모의 요청 1회, 파싱 오류 없음, 2장 결과 일치를 확인했다. Agent 코드는 변경하지 않았다. | API 호출 전에 모의 전송 안에서 발생했으므로 비용 0. Agent 결함으로 판정하지 않았다. |
| `ModuleNotFoundError: menu_worker` | `/check/inspect_run.py`를 파일로 실행하면서 `/app`을 Python 모듈 검색 경로에 넣지 않았다. | 확인 스크립트에 `sys.path.insert(0, '/app')`를 추가했다. 재개 후 비어 있는 격리 DB·Redis를 확인하고 단건 작업을 실행했다. | 최초 중단 시 작업·시도·Redis 키 모두 0. Worker 미시작, 키 미제공, LLM 호출 0회 및 비용 $0. |

최초 중단 당시 격리 DB v6 초기화만 완료됐다. 테스트 DB·Redis는 정지했고, volume은 보존했다. 기존 서비스와 Agent 코드는 변경하지 않았다.

근거: [최초 생성 전 중단 기록](../out/celery-paid-onepiece-2026-11-16/run-stopped-before-generation.json), [수정한 상태 확인 스크립트](../out/celery-paid-onepiece-2026-11-16/inspect_run.py), [격리 Compose](../out/celery-paid-onepiece-2026-11-16/compose.yaml).

## 실제 단건 실행 결과 — 생성 전 보류

| 항목 | 최종 결과 |
| --- | --- |
| 작업 ID | `1b6e0832-1630-454d-9372-0316b9728725` |
| Generation attempt ID | `f544852f-161d-44a2-9209-3e5b4f574598` |
| Dispatcher 발행 | 1건, 발행 실패 0건 |
| Agent 실행 시도 | 1회 |
| 작업 실행 상태 | `execution_status=succeeded` |
| 작업 결과 | `outcome=held` |
| Agent 최종 상태 | `producer_status=expiry_unresolved_held` |
| CLI 종료 코드 | `0` |
| 생성 카드 | 0장 |
| LLM 호출·생성 비용 | 0회 / $0 |
| Redis 남은 작업·미확인 메시지 | 0건 / 0건 |
| 테스트 환경 종료 | Worker·DB·Redis 정지, 실행 중 테스트 컨테이너 0개 |
| 기존 서비스 | 기존 컨테이너 12개의 ID·시작 시각·재시작 횟수 유지 |
| 코드·서비스 데이터 | Agent·추천 코드 수정 없음, 서비스 DB 접근·적재 없음 |

`execution_status=succeeded`는 Agent의 보류 결정을 포함한 작업 처리가 정상적으로 끝났다는 뜻이다. 게시 가능한 콘텐츠가 완성되었다는 뜻은 아니며, `ready_for_staging` 결과도 없다. 작업과 결과 파일은 격리 volume 및 로컬 산출물에 보존했다.

근거: [최종 작업 이력](../out/celery-paid-onepiece-2026-11-16/final-job.json), [실행 요약](../out/celery-paid-onepiece-2026-11-16/generation-run-summary.json), [Agent 결과](../out/celery-paid-onepiece-2026-11-16/artifacts/jobs/1b6e0832-1630-454d-9372-0316b9728725/attempts/f544852f-161d-44a2-9209-3e5b4f574598/result.json).

## 보류 원인과 사용량 확인 근거

기사에는 2026-11-13 예약 시작과 **2027년 2월 중순경 발매 예정**이라는 설명이 있다. 정확한 판매 종료일은 없으며, 수집된 구조화 데이터의 `availability_status`와 `availability_evidence`도 비어 있다. 현재 Agent의 날짜 처리는 연·월·일 형태를 기대하고, 중순경 같은 대략적인 날짜를 지원하지 않는다. 예약 중이라는 본문 표현만으로 판매 상태를 확정하지 않는 규칙도 적용된다. 이 때문에 결과의 `sale_end`와 `expiry_evidence`가 `null`로 남고, 유료 사실 추출 전에 보류됐다.

LLM 0회·$0은 사용량 필드가 없다는 이유로 추정한 값이 아니다. 실제 `expiry_unresolved_held` 결과와 아래 코드 경로를 함께 확인했다.

- 작품 ID `8`로 고정된 요청이므로 작품 후보 fallback LLM을 호출하지 않았다.
- 이 경로의 링크 검토는 `review_ambiguous_links=False`다.
- One Piece 출처는 `sources/image_ocr.py`의 OCR 적용 대상이 아니므로 즉시 건너뛴다.
- `cli.py:1849-1887`의 유효 시점 판정에서 종료됐고, 이후 `cli.py:2068`의 LLM 사실 추출에 도달하지 않았다.

제공자 청구서를 조회한 것은 아니다. 이번 Agent 실행 경로에서 유료 호출 전 종료됐음을 확인한 결과다. 앞서 별도로 실행했던 짧은 `OK` 권한 확인 요청의 비용은 이번 기사 생성 비용에 포함하지 않는다. 실제 Responses API의 유료 생성 권한과 전체 콘텐츠 생성 품질은 여전히 미검증이다.

근거: [유효 시점 진단](../out/celery-paid-onepiece-2026-11-16/expiry-diagnosis.json), [실행 요약](../out/celery-paid-onepiece-2026-11-16/generation-run-summary.json).

## 다음 판단이 필요한 부분

이번 보류는 점검 스크립트의 작은 오류가 아니라 Agent의 날짜·판매 상태 해석 범위와 관련된 문제다. 임의의 발매일을 만들거나 보류 조건을 우회하지 않았으며, 다른 기사로 바꾸거나 동일 기사를 재등록하지 않았다.

다음 실행을 위해서는 공식 출처에서 현재 규칙이 지원하는 정확한 날짜 또는 확인 가능한 판매 상태 근거를 확보하거나, Agent 담당자와 함께 월·상순·중순·하순 등 날짜의 정밀도와 예약 상태를 어떻게 보존·판단할지 정해야 한다. 이를 단일한 임의 날짜로 치환하면 안 된다. 기존 기사 단건 실행 결과를 유지한 상태에서 별도의 수정·검증 범위를 결정한다.
