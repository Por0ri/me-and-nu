# RAG 결과·사용량 저장 실패 및 알림 수정 — 2026-11-28

> 11/28 시점의 원인·검증 기록이다. 이후 `backend-labs` 통합과 추가 로컬 회귀는
> `BACKEND_LABS_SYNC_2026-11-30.md`를 참고한다. 이 문서의 과거 운영 증거는 유지한다.

## 범위와 기준

- 기준: 로컬 `main` = `origin/main`, `b9f26b9c3012f0ac476aea89811b86b5e432726c` (작업 중 fetch 재확인).
- 코드 수정과 격리 테스트, 서버 읽기 전용 확인, 기존 알림 프롬프트 수정만 수행한다.
- 실제 LLM 호출, 생성 재시도, 자동 생성 재개, 서버 배포, 서비스 DB 쓰기는 하지 않는다.
- 기존 작업·시도·비용·검수 이력과 공개 콘텐츠·추천 데이터는 수정하지 않는다.

## 확인된 장애와 재현

실패 작업은 `d144b798-0059-4d6a-8a6d-60c90a0cbd92`, 시도는
`91b06ed6-7d11-4547-98e8-527ce0c98ffd`이다. 작품 ID 7의 guide 작업이다.

서버 원본을 읽기 전용으로 확인한 결과:

- Agent 생성 큐는 `failed`, 원인은 `generation_error:RateLimitError`로 기록돼 있다.
- Agent의 `rag_celery_attempt`는 `running`이며 `result_json`이 없다.
- Celery 쪽은 `needs_attention / rag_attempt_verification_required`, 사용량 목록은 비어 있고 비용은 미확정이다.
- 시도 디렉터리에는 `launch.json`만 있고 결과·봉인 파일은 없다.
- 자동 생성은 `rag_usage_requires_reconciliation`로 중단됐으며 두 생성 Worker는 종료 상태다.

`_GuardedModel.model`이 모델 이름 문자열이 아니라 감싼 모델 객체를 보관했다.
API 오류가 응답 사용량보다 먼저 발생하면 `RecordedModel`이 이 객체를 사용량의
`model` 값으로 넣었다. 이후 최종 결과를 JSON으로 저장할 때 `TypeError`가 발생하고,
이 예외 경로에서는 사용량이 Celery 기록까지 전달되지 않았다.

같은 wrapper/기록 경로에 가짜 `RateLimitError`를 주입해 수정 전
`Object of type Model is not JSON serializable`을 재현했다. 실제 API는 호출하지 않았다.
따라서 서버의 API 오류 기록과 결과 저장 실패를 설명하는 코드 결함을 함께 확인했다.
당시 원본 Python traceback은 남아 있지 않으며 API의 세부 오류 코드도 보존되지 않았다.
**기존 오류가 요청 속도 제한인지 크레딧·쿼터 부족인지는 현재 기록만으로 확정할 수 없다.**

## 수정

1. 실행용 모델 객체와 기록용 모델 이름을 분리한다. 사용량 기록에 객체가 들어오더라도
   객체를 문자열로 노출하지 않고 모델 메타데이터를 비운다.
2. 실패 시 허용된 오류 종류·제한된 provider 코드·HTTP 상태만 기록한다.
   API 응답 본문, 헤더, 키, 임의 오류 메시지는 기록하지 않는다.
3. 결과 저장이나 실행 환경 정리 중 예외가 발생해도 이미 측정한 사용량을 바깥 작업
   처리기로 전달한다. 미확정 비용은 `null / cost_complete=false`로 유지한다.
4. 새 시도에서 예외가 발생하면 작업·시도에 연결된 `failure.json`에 제한된 진단을
   남긴다. 기존 시도 디렉터리나 파일은 덮어쓰지 않고 자동 재생성하지 않는다.
5. 알림 조회를 기사형과 RAG 양쪽으로 확장하고, 검수 통과 여부와 실행 중단 상태를
   별도로 검사한다. 조회 실패를 신규 콘텐츠 0건으로 표시하지 않는다.
6. 알림 이력은 기존 `announced`와 `reported_errors`를 유지한다. 작업+시도 조합으로
   중복을 막고, 같은 중단을 반복 알리지 않는다. 한국 날짜가 바뀌어 오늘 집계가
   없으면 어제 수치에 날짜를 붙이고 오늘 수치는 미확인으로 둔다.

## 무과금 검증

- RAG 회귀 테스트 72건 통과, 건너뜀 0건: bridge, native 실행, 작업 계약,
  진단, 일일 집계, 사전 검사 실패, 검수 통과 목표와 앱 연결을 확인했다.
  네트워크 차단·읽기 전용 로컬 컨테이너의 임시 DB와 가짜 응답만 사용했다.
  API 실패 후 결과 저장, 부분 사용량 보존, 미확정 비용 유지,
  실패 결과 봉인 및 재전달 시 무실행도 포함했다.
- 알림 회귀 테스트 27건 통과: 양쪽 큐, 기존 기준 이력, 중복 방지, 봉인 훼손 차단,
  중단·조회 실패 구분, 자정 이후 집계, 읽기 전용 명령을 확인했다.
- 추천 피드·추천 모델 회귀 테스트 67건 통과: 네트워크 차단 로컬 컨테이너와
  격리 SQLite fixture를 사용했다. 실제 서비스 DSN과 API 키는 전달하지 않았다.
- 실제 서버 읽기 전용 조회에서 이전 알림이 놓쳤던 RAG 검수 통과 결과 5건과
  중단 상태를 확인했다. 이전에 소개한 기사 1건은 제외됐다.
- 기존 RAG 결과 `35aa5124-5921-4fa2-b1e9-8bf3ab7c3cc2`의 원본 카드 3장을 내려받아
  기존 배포 이미지의 공식 봉인 검증과 PNG 검증을 네트워크 차단 상태에서 통과했다.
  이미지를 새로 생성하거나 다시 렌더링하지 않았다.
- 서버 Agent SQLite의 조회 전후 파일 SHA-256은 동일했다.
- 작업 DB 7개 테이블(작업 36건, 시도 36건 포함)의 전체 행 해시와
  비용·예약 상태 파일 10개의 전후 해시가 모두 동일했다.
- 기존 소개/오류 알림 이력 파일의 해시도 동일했다.
- 수정한 앱 알림 프롬프트와 기존 `PAUSED` 상태를 다시 읽어 확인했다.
- `git diff --check` 통과. backend·추천 코드, DB 스키마·마이그레이션,
  생성 활성화 설정은 변경하지 않았다.

총 166건 통과. 실제 LLM 호출 0건, 서버·서비스 DB 쓰기 0건이다.

RAG 검증 모듈은 다음과 같다. 기존 로컬 이미지
`sha256:616bf8083c2bf08b50cf36f952504350c390830c2e6572d1fea2535e237d5f41`에
현재 소스를 읽기 전용으로 마운트하고 `--network none --read-only` 및 임시 `/tmp`를
사용했다. 모듈 경로는 `worker`, `worker/tests`, `agents/ani_rag/src`,
`agents/ani_rag/tests`와 이미지의 `/opt/rag-venv/lib/python3.12/site-packages`다.

```text
python -B -m unittest test_rag_native test_rag_failure_diagnostics test_rag_task_contract test_celery_bridge test_rag_daily test_rag_preflight_failure test_rag_success_only test_rag_app -v
python -B -m unittest discover -s deploy/generation-alerts -p test_*.py -v
python -B -m pytest -q -p no:cacheprovider tests/test_recommended_feed.py tests/test_recommendation_models.py
```

마지막 추천 검증은 backend 작업 폴더와 기존 백엔드 이미지에서 실행했다.
소스·테스트·마이그레이션·모델 코드만 마운트하고 실제 `.env`는 마운트하지 않았다.

## 운영 상태와 남은 사항

기존 알림 `automation`의 프롬프트는 `deploy/generation-alerts/fetch_verified_cards.py`를
사용하도록 실제 앱에서 수정했다. 기존 30분 주기와 **PAUSED 상태를 유지**했다.
콘텐츠를 실제 소개하지 않은 이번 조회·다운로드만으로 알림 이력을 추가하지 않았다.

코드 수정은 로컬에 있으며 서버에는 배포하지 않았다. 자동 생성도 재개하지 않았다.
기존 실패 작업의 정확한 사용량은 현재 확인한 과거 기록만으로 복구할 수 없으므로
0달러로 바꾸지 않는다.
재개 전에는 이 수정본 배포, 기존 미확정 예약의 별도 이력 보존 복구,
provider의 제한·쿼터 상태 확인이 필요하다. 같은 실패 기사를 재생성하지 않는다.

## 증거 위치

- `out/daily-success-only-deploy-20261127/rag-incident-readonly-01.json`
- `out/daily-success-only-deploy-20261127/rag-history-before-20261128-03.json`
- `out/daily-success-only-deploy-20261127/rag-history-after-20261128.json`
- `out/daily-success-only-deploy-20261127/combined-alert-live-20261128-01.json`
- `out/daily-success-only-deploy-20261127/combined-alert-live-20261128-final.json`
- `out/daily-success-only-deploy-20261127/combined-alert-rag-export-20261128-01.json`
- `out/daily-success-only-deploy-20261127/rag-fix-feed-tests-20261128.log`
- `deploy/generation-alerts/README.md`

읽기 전용 이력 대조 도우미의 첫 실행은 여러 줄 PostgreSQL JSON을 줄별로 읽어 실패했다.
한 JSON 문서로 읽도록 수정한 뒤 재실행했으며, 이 도우미는 모든 실행에서 READ ONLY
트랜잭션만 사용했다. 이 진단 도구 오류는 운영 생성기의 추가 장애가 아니다.
