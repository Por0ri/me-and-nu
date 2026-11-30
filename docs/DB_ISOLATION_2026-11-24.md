# Main과 Checking 데이터 분리 검토

**2026-11-24 현재: 로컬 구현 후보를 준비하는 단계이며 서버 분리는 완료되지 않았다.** SSH 인증과 Docker daemon 접근이 거부되어 최신 라이브 상태를 확인하거나 배포하지 못했다. 이 기록의 운영 상태는 아래 배포 설정과 11월 18~23일 증거에 근거한다. Caddy, 실제 DB/Redis, 예약 작업은 변경하지 않았다.

## 현재 연결과 분리 방향

`compose.main.yaml`은 Main API만 정의하고 기존 `me-nu-checking_data` 네트워크를 통해 `me_nu_checking` DB와 Redis를 사용한다. Checking API는 8002, Main API는 8003으로 나뉘지만 데이터 저장소는 공유한다. Redis 세션 prefix·쿠키가 나뉘어도 회원·콘텐츠·추천·활동 이력과 DB 스키마는 같은 저장소에 있다.

기존 DB·Redis·볼륨·네트워크를 **Main 운영 저장소로 보존**하고, 새 `me-nu-checking-isolated` 프로젝트에 독립 PostgreSQL·Redis를 추가한다. 새 DB/사용자는 `me_nu_checking_isolated`, API 후보 포트는 `127.0.0.1:8004`, migration 목표는 `b7d4e2a9c601`이다. 기존 자원에 붙은 `checking`이라는 이름만 보고 테스트 자원으로 간주하지 않는다. Main 설정이나 기존 자원의 이름을 일괄 치환하지 않는다.

새 스택은 독립 자격증명·볼륨·네트워크를 사용하며 운영 네트워크에 연결하지 않는다. Checking 미리보기는 `false`이고 운영 데이터·세션·관리자 권한 복사와 자동 seed를 기본 실행에 넣지 않는다. PostgreSQL 초기 계정은 관리자 권한을 가지므로, 네트워크 격리와 자격증명 분리와 별개로 애플리케이션 최소 권한 역할은 후속 과제다.

## 운영에 연결된 작업

| 구성 | 확인된 기존 대상 | 분리 시 보존·변경 경계 |
| --- | --- | --- |
| Main API | 기존 `me-nu-checking_data`의 `me_nu_checking` 및 Redis | 기존 연결·세션·볼륨 유지 |
| 기존 Checking API | `me-nu-checking-api-1`, loopback 8002 | 운영 작업의 의존성을 이전하기 전 제거·임의 재배포 금지 |
| 추천 생성 | `deploy/checking/recommend.sh`, `me-nu-checking-recommend` | 기존 Checking API에서 DB URL을 받아 운영 추천 표에 씀. 운영 대상 고정 후 테스트용 별도 구성 |
| 예약 공지 | `me-nu-checking-notices.service/.timer`, `publish_scheduled_notices.py` | 기존 API에 exec하여 공지·알림·감사 이력을 작성. 운영 예약 보존, 테스트 timer와 분리 |
| 추천 평가 | `me-nu-checking-evaluation.service/.timer`, `run_evaluation_pipeline.py` | 기존 DB를 읽고 관측 상태·집계 artifact를 갱신. 운영 상태 보존, 테스트 상태와 별도 관리 |
| 생성 결과 적재 후보 | `codex/daily-generation-20261123`의 `deploy/daily-generation/compose.runtime.yaml` | `pending-importer`는 `production`으로 기존 DB에 연결. 새 Checking DB로 치환하지 않음. 실제 가동 상태는 재확인 필요 |
| 정보사전 | 기존 PostgreSQL의 `menu_dict`, `menu_dict_reader` | Main 유지. 새 Checking은 기본 비활성, 필요 시 별도 사전·계정 준비 |
| 알림·탈퇴 정리 등 수동/예약 작업 | `backend/app/jobs/create_notifications.py`, `purge_withdrawn_users.py` | 실제 cron/systemd와 실행 대상을 확인. 이름만 보고 새 DB로 이전하지 않음 |

추천 wrapper는 API의 DB 설정을 동적으로 읽으므로 API만 새 DB로 바꾸면 다음 추천 재시작 때 운영 추천의 대상까지 바뀔 수 있다. 공지 wrapper는 기존 API 컨테이너를 직접 실행한다. 따라서 기존 Checking API와 예약 작업은 별도 운영 구성으로 승격·이름 정리하기 전까지 Main의 운영 역할을 가진 자원으로 취급한다. 운영 일정을 삭제하거나 테스트 대상으로 자동 변경하지 않는다.

평가 작업의 고정 checkout·lock·state·HMAC·게시 경로도 환경별로 분리해야 한다. 운영 관측 표본이나 대기 artifact를 새 테스트 평가에 이어 쓰지 않는다. DB가 분리되면 하루 챗봇 질문 상한도 환경별로 집계되므로, 두 환경에서 자동으로 합산되는 것으로 설명하지 않는다.

## 실행 전 충족할 조건

1. 접근 복구 후 라이브 컨테이너·이미지 ID·네트워크·볼륨·DB revision·포트·cron/systemd·디스크 여유를 읽기 전용으로 다시 확인한다. Main 상태와 관련 데이터의 비식별 집계 기준선을 보관한다.
2. 기존 운영 백업의 범위와 복원 검증 결과를 확인한다. 11월 23일 기록은 여유 공간 약 13GB, `content_slide` 데이터 약 52.7GB다. 최근 migration 백업은 해당 테이블의 데이터가 빠진 부분 백업이므로 전체 장애 복구나 전체 Checking 복제에 사용하지 않는다. 운영 스냅샷을 자동 복원하지 않는다.
3. 새 독립 프로젝트에서 검토된 이미지 SHA와 `b7d4e2a9c601` migration을 사용한다. 이미지·migration 파일·새 DB 이름 호환성을 확인하고, 기존 Main/Checking 프로젝트·네트워크·볼륨을 기동 대상으로 허용하지 않는다.
4. 빈 새 DB에 필요한 최소 카탈로그와 합성 또는 검토한 최소 콘텐츠를 별도로 준비한다. 운영 회원·세션·비밀번호를 가져오지 않는다. 필요한 콘텐츠 슬라이드와 연결 행을 빠뜨리지 않는다.
5. 새 자원에서 DB·Redis·migration·API 상태와 전용 계정 로그인 흐름을 검증한다. 새 Checking 쓰기가 운영 데이터에 영향을 주지 않는지 확인한다. Main과 Checking 기능이 필요한 범위에서 일치하는지 확인하고 운영 작업의 대상이 기존 DB로 유지되는지 검증한다.
6. 그 뒤에만 Checking Caddy 경로를 새 API로 전환한다. Main 경로는 유지한다. Checking migration과 Main migration은 이후에도 따로 배포하며, 운영 적용 전에 스키마·코드 호환성을 별도 확인한다.

기존 `deploy/checking/bootstrap.py`, `recommend.sh`, `model/scripts/daily_recommend.py --preview checking`, `backend/app/core/carousel_preview.py`에는 기존 DB 이름이나 프로젝트를 전제로 한 guard가 있다. 새 `me_nu_checking_isolated`에서 그대로 사용할 수 없다. 새 대상 전용 설정과 테스트를 준비하며 guard를 해제하지 않는다.

준비 명령과 세부 운영 경계는 [독립 Checking 스택 안내](../deploy/checking-isolated/README.md)를 따른다. `manage.py`의 `init/check/start/status/verify`는 이 새 스택만 다루며 프록시·예약 작업을 수정하지 않는다. `verify`는 읽기 전용 배포 확인이며 사용자 로그인·화면 전체 검증을 대신하지 않는다.

## 되돌리기 원칙

새 Checking 전환에 문제가 있으면 테스트 공개 경로를 먼저 비활성화하고 문제를 확인한다. 테스트 사용자를 기존 운영 DB에 연결된 API로 자동 되돌리지 않는다. 운영 DB·Redis·볼륨은 삭제하거나 테스트 스냅샷으로 복원하지 않는다. 테스트 DB 내용을 운영 DB로 복사하지 않는다. Main의 새 쓰기가 계속 생길 수 있으므로 과거 운영 스냅샷 복원은 이 분리의 일반적인 되돌리기 수단이 아니다.

## 근거와 한계

### 이번 작업에서 확인한 범위

- 독립 Compose, 전용 환경 템플릿, `manage.py`, 회귀 테스트와 전환 문서를 추가했다. 기존 배포 파일은 변경하지 않았다.
- `python -m unittest discover -s deploy/checking-isolated -p 'test_manage.py' -v`: 24개 테스트 통과, skip 없음. 합성 자격증명으로 실제 Docker Compose 렌더링을 검사했으며 Docker daemon은 사용하지 않았다.
- 운영 DB/Redis URL·네트워크·볼륨 재사용, 운영 자격증명 재사용, 공개 DB 포트, 잘못된 migration, 호스트 namespace, 기존 볼륨의 외부 디렉터리 연결 등을 거부하는 검사를 확인했다. 상태 출력에는 Redis 비밀번호를 포함할 수 있는 원본 `Command`를 제외한다.
- 실제 새 PostgreSQL 초기화·migration·로그인·테스트 데이터·추천·운영 영향 검증은 아직 수행하지 못했다. 서버 SSH는 `Permission denied`, 로컬 Docker daemon도 접근 거부 상태다. 새 `.env`나 실제 컨테이너를 생성하거나 DNS/Caddy를 바꾸지 않았다.
- 따라서 **구현 후보와 오프라인 검증 완료**이며 **실제 환경 분리 완료가 아니다**. 기존 Checking은 전환 전까지 계속 운영 DB에 영향을 줄 수 있다.

- `compose.main.yaml`, `compose.checking.yaml`, `deploy/main/README.md`: 공유 데이터와 분리된 API·세션 설정.
- `out/deployment-audit-2026-11-18/summary.json`: 당시 Main/Checking API와 운영 추천 컨테이너 실행 기록.
- `out/admin-notices-rollout-20261123/preflight.json`: 당시 디스크 여유와 기존 컨테이너 상태.
- `out/admin-notices-rollout-20261123/final-readonly-verification-20261123T073013Z.json`: DB revision `b7d4e2a9c601`, 공지 timer 활성화·성공 기록.
- `out/admin-notices-rollout-20261123/deploy_checking_api.py`: `content_slide` 데이터 제외 백업 범위와 전체 복원용이 아니라는 설명.
- `out/evaluation-pipeline-rollout-20261122/activation.json`: 추천 평가 timer와 관측 상태 활성화 기록.

위 자료는 특정 시점의 관찰 기록이며 현재 서버 상태를 대신하지 않는다. 로컬 후보 파일 추가와 설정 검사는 실제 배포·데이터 분리·공개 전환의 완료로 표시하지 않는다.
