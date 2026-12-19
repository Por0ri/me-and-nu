# 혼합형 로컬 실행 — 기존 화면과 Kakao OAuth

처음 실행하는 팀원은 [fork부터 카카오 로그인까지의 단계별 안내](../docs/TEAM_LOCAL_GUIDE.md)를 먼저 참고하세요. 아래 문서는 설정과 데이터 보존 정책·검증 범위를 자세히 설명합니다.

PostgreSQL·Redis는 Docker에서, FastAPI·Next.js는 PC에서 실행합니다. 기존 서비스의 화면, 테이블 설계, Alembic 이력과 Kakao OAuth 흐름을 사용합니다. 팀원은 fork에서 실행 환경을 준비하고, Owner에게 사용을 허가받은 공용 카카오 앱의 키를 각자의 로컬 설정에 입력해 로그인합니다. 카카오 콘솔은 Owner가 관리하며 팀원의 디벨로퍼스 가입·개인 앱 생성·Editor 권한은 필요하지 않습니다.

이 가이드는 로컬 실행과 보존 콘텐츠 재현을 위한 것입니다. 삭제된 운영 인스턴스나 운영 DB 전체를 복구하는 절차는 아닙니다.

## 기존 자료 보존

- 기본 대상은 별도의 `me_nu_team_test` DB입니다. 원본 `me_nu` DB에는 초기화나 마이그레이션을 실행하지 않습니다.
- 구형 DB는 자동 업그레이드하지 않습니다. 원본 로컬 DB에 남은 콘텐츠 51개와 나머지 테이블은 별도로 보존합니다. 해당 DB와 개인 백업은 fork에 자동 포함되지 않습니다.
- 초기화 도구에는 DB·볼륨 삭제와 reset 명령이 없습니다. `stop`은 데이터를 남긴 채 컨테이너만 중지합니다.
- 기본 데이터는 추가 방식입니다. 기존 작품·태그 값을 바꾸거나 연결을 삭제해야 한다면 적용을 중단합니다.
- `init-db`는 계정을 생성하거나 기존 계정·비밀번호·동의·온보딩 상태를 변경하지 않습니다. 이전 로컬 구성으로 만든 계정과 `TEAM_LOCAL_PASSWORD`도 보존합니다.

개인 DB 백업·내보내기·운영 로그는 저장소 루트의 `out/`, `backup/`, `backups/` 아래에 보관합니다. 이 경로와 덤프·백업 확장자는 [공용 `.gitignore`](../.gitignore)로 제외되어 fork에도 같은 규칙이 적용됩니다. 일반 `.sql` 파일은 제외하지 않으므로 SQL 형식 백업도 위 전용 경로에 보관하세요. 검토한 공개 콘텐츠 팩과 마이그레이션 파일은 계속 저장소에 포함합니다.

예전 revision `e7a4c2d9b812` 이후 첫 마이그레이션에는 `user_account.signup_channel` 삭제가 있습니다. 원본에 바로 적용하지 말고 스키마와 데이터 보존 범위를 먼저 검토해야 합니다. 아래 도구는 빈 전용 DB 또는 정확한 서비스 revision만 허용합니다.

## 구성과 준비 도구

| 구성 | 실행 방식 | 기본 주소/포트 |
| --- | --- | --- |
| PostgreSQL + pgvector | `compose.local.yaml` | `127.0.0.1:55433` |
| Redis | `compose.local.yaml` | `127.0.0.1:56379` |
| FastAPI | `backend/.venv` | `http://localhost:8000` |
| Next.js | PC의 Node.js | `http://localhost:3000` |

Docker의 Linux 컨테이너·Compose v2, Python 3.13, Node.js/npm이 필요합니다. 검증한 설치 환경은 Windows, Python 3.13.7, Node.js 25.1.0입니다. 버전 파일과 `backend/requirements-local.txt`, `frontend/package-lock.json`을 함께 제공합니다.

서로 다른 PC에서는 모든 팀원이 같은 기본 포트를 사용해도 됩니다. DB·Redis 포트는 같은 PC의 기존 개발 환경과 충돌하지 않도록 분리했습니다. 포트를 바꿀 때는 `local/.env`와 관련 API·프론트 설정을 함께 맞추세요. 프론트와 API의 브라우저 호스트명은 모두 `localhost`로 통일합니다.

## 설정 파일

| 파일 | 역할 |
| --- | --- |
| `local/.env` | 전용 Compose 프로젝트·DB 이름·포트·로컬 비밀번호 |
| `backend/.env` | API·세션·OAuth 키·선택적 콘텐츠 기준 시각 |
| `frontend/.env.local` | 프론트의 로컬 API 주소·모드 |

`setup`은 없는 파일만 만듭니다. 기존 값이 예상 구성과 다르면 덮어쓰지 않고 중단합니다. 실제 설정 파일은 Git에서 제외되며, 키·비밀번호·DB 덤프를 저장소에 추가하지 않습니다. OAuth 키는 `backend/.env` 또는 명시한 프로세스 환경변수에서만 읽고 프론트나 Compose에 전달하지 않습니다.

새 설정의 기본값은 Redis 세션과 Kakao OAuth·토론 API 활성화, 개발용 가입·비밀번호 로그인 API 및 인증 우회 비활성화입니다. 별도 Worker·스케줄러, LLM·TMDB·정보 사전·유료 생성은 이 도구가 시작하지 않습니다.

## 시작 순서

저장소 루트에서 실행합니다.

~~~powershell
python scripts/local/manage.py setup --install
python scripts/local/manage.py check
python scripts/local/manage.py up
python scripts/local/manage.py init-db
~~~

`setup --install`은 없는 설정 파일을 만들고 Python 가상환경과 프론트 의존성을 설치합니다. 이미 설치했다면 `setup`만 실행합니다. 최초 설치에는 인터넷이 필요할 수 있습니다.

`check`까지의 설정 점검과 `up`, `init-db`는 OAuth 키 없이도 가능합니다. `up`은 DB·Redis만 시작합니다. `init-db`는 DB를 검사하고 서비스 revision `81b3b359a9c6`을 명시해 적용한 뒤 `--catalog-only`로 카탈로그와 로컬 약관을 준비합니다. 이때 OAuth와 콘텐츠 기준 시각은 실행 프로세스에서 비활성화됩니다.

이전 비밀번호 로그인용 로컬 설정을 이미 만들었다면 다음 명령으로 인증 방식과 localhost 복귀 주소를 명시적으로 전환합니다.

~~~powershell
python scripts/local/manage.py configure-oauth
python scripts/local/manage.py check
~~~

이 명령은 관리 대상 인증·주소 항목만 갱신하고 기존 provider 키, DB·Redis 주소, 로컬 비밀번호와 추가 설정을 보존합니다. DB 주소 등 관련 없는 설정이 맞지 않으면 변경 전에 중단합니다. 파일을 삭제하고 `setup`을 다시 실행할 필요는 없습니다.

## Kakao OAuth 설정과 로그인

1. **팀원:** Owner에게 비공개로 전달받은 공용 앱의 REST API 키를 `backend/.env`의 `KAKAO_CLIENT_ID`에, 같은 키의 Client Secret을 `KAKAO_CLIENT_SECRET`에 넣습니다. 다른 사람의 `.env` 전체를 복사하지 않습니다. 값이 없으면 `api` 명령은 필요한 키 이름만 안내하고 실행을 중단합니다.
2. **Owner가 한 번 준비:** 공용 앱의 카카오 로그인과 Client Secret을 활성화하고, 사용하는 REST API 키에 다음 Redirect URI를 등록합니다. 일반 팀원은 콘솔에 접속하거나 같은 주소를 다시 등록할 필요가 없습니다. API 포트를 바꿔야 한다면 로컬 설정을 맞추고 콜백 추가는 Owner에게 요청합니다.

   ~~~text
   http://localhost:8000/api/v1/auth/login/kakao/callback
   ~~~

3. API와 프론트를 각각 별도 터미널에서 실행합니다.

   ~~~powershell
   python scripts/local/manage.py api
   ~~~

   ~~~powershell
   python scripts/local/manage.py frontend
   ~~~

4. [기존 서비스 로그인 화면](http://localhost:3000/pivot/login)을 열고 **각자 본인 카카오계정**으로 로그인합니다. 새 로컬 계정은 동의·온보딩으로, 완료한 회원은 홈으로 이동합니다. 공용 카카오 앱에 이미 동의한 상태와 각자 로컬 DB의 가입 상태는 별개입니다.

백엔드 기본값은 `OAUTH_PUBLIC_API_ORIGIN=http://localhost:8000`, `OAUTH_FRONTEND_ORIGIN=http://localhost:3000`이며 프론트 주소를 CORS에도 포함합니다. API 키를 프론트의 `NEXT_PUBLIC_` 변수나 URL에 넣지 않습니다.

로컬 전용 비밀번호 입력 화면은 제공하지 않습니다. 기존 카카오·네이버 구현과 서비스 화면을 사용하며, 네이버는 선택적으로 `backend/.env`에 `NAVER_OAUTH_ENABLED=true`와 `NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET`을 설정할 때 활성화합니다. 네이버 콜백 경로는 `/api/v1/auth/login/naver/callback`입니다.

로그인에 성공하려면 공급자 앱·키·콜백 등록과 실제 사용자 인증이 모두 필요합니다. API 시작이나 인가 URL 생성만으로 실제 로그인 완료를 확인했다고 판단하지 않습니다. 과거 OAuth 구현·검증 이력은 [OAuth 설정 기록](../docs/OAUTH_T02_1_SETUP.md)에 보존되어 있습니다.

API는 한 프로세스로 실행하며 Windows의 PostgreSQL 비동기 연결에 맞는 이벤트 루프를 사용합니다. API 코드나 환경 설정을 바꾸면 `Ctrl+C`로 종료하고 다시 실행합니다. Next.js는 개발 서버의 변경 반영을 사용합니다.

## 토론방 사용

새 `setup`은 `backend/.env`에 `DEBATE_ENABLED=true`를 작성합니다. 기존 설정은 유지하므로 이전에 `false`로 준비했다면 해당 줄의 값을 `true`로 바꾸고 `check` 후 API를 재시작합니다. 값이 없는 기존 파일은 비활성화 상태를 유지하며, 켜려면 항목을 추가합니다. 명시한 프로세스 환경변수는 파일보다 우선합니다.

~~~dotenv
DEBATE_ENABLED=true
~~~

토론 화면은 기존 API로 주제 목록·투표·내 활동·채팅을 처리합니다. 기존 카카오 로그인과 온보딩을 마친 뒤 `/pivot/debate`로 접속합니다. 기능이 꺼져 있으면 토론 API가 등록되지 않아 화면에 `Not Found`가 표시됩니다. 켠 뒤 데이터가 없을 때는 기존 빈 목록 안내가 나옵니다.

`init-db`가 준비하는 서비스 revision에는 토론 테이블이 포함되어 있습니다. 기본 데이터와 콘텐츠 보존 팩에는 과거 토론·채팅 이력이 없으며, 활성화를 위해 DB를 다시 초기화할 필요는 없습니다. 원래 개설 규칙인 서로 다른 회원 10표를 유지하므로, 혼자 주제를 올린 직후에는 실시간 토론방이 열리지 않습니다.

토론은 콘텐츠 아카이브 시각과 별개로 현재 시각을 사용합니다. API는 단일 프로세스로 실행하고, 토론 자동 정리 작업은 시작하지 않습니다. 설치·DB 준비 프로세스에는 토론을 비활성화해 전달합니다.

### 선택 실행: 토론 더미 데이터

`init-db` 이후 다음 명령으로 전용 로컬 DB에 시연용 토론 3개를 준비할 수 있습니다. `setup`이나 `init-db`에서는 자동으로 넣지 않습니다.

~~~powershell
python scripts/local/manage.py seed-debate-demo
python scripts/local/manage.py seed-debate-demo --apply
~~~

첫 명령은 읽기 전용 미리보기이고, `--apply`가 있을 때만 없는 항목을 한 트랜잭션으로 추가합니다. 실행 도우미는 [더미 생성 모듈](../backend/app/seeds/debate_demo.py)을 가상환경에서 호출하며, `local/.env`와 일치하는 루프백 `*_test` DB와 정확한 서비스 revision을 확인합니다. 원본 `me_nu`·원격 DB는 거부합니다. OAuth 키, LLM 키, 콘텐츠 조회 기준 시각은 사용하지 않습니다.

- 실시간: 노력 / 재능 — 생성부터 48시간 열린 방
- 주제 투표: 성장 과정 / 최종 결전 — 생성부터 7일, 개설 투표 0표
- 지난 토론방: 전략 / 힘 — 1시간 전에 종료, 결과 예시 6표 / 4표

기존 활성 애니메이션 분야의 `나루토` 작품을 이름으로 찾고 연결하므로 작품 번호를 하드코딩하지 않습니다. 작품이 없거나 이름이 중복되면 기본 카탈로그를 확인하도록 중단합니다. 새 `debate`·`debate_work` 행만 추가하며 회원·투표권·투표·참여·진영·채팅·알림은 생성하거나 변경하지 않습니다. 제목과 설명에 `[로컬 더미]`를 표시하고, 지난 결과의 집계도 예시임을 밝힙니다. 작성자는 회원을 지정하지 않아 `알 수 없음`으로 보입니다.

보고서의 `created`는 추가 예정 또는 추가된 개수, `unchanged`는 보존한 개수입니다. 새 DB에서는 3개, 반복 실행에서는 0개가 추가됩니다. 기존 더미의 상태·시간·표·참여 기록은 유지하고, 종료 시각을 연장하거나 방을 다시 열지 않습니다. 같은 제목의 기존 항목이 다른 설명·선택지·작품을 가리키거나 중복이면 전체 적용을 중단합니다. 실제 회원이 만든 다른 주제는 대상에 포함하지 않습니다.

실시간 더미는 48시간 뒤 종료되고, 지난 결과는 종료 후 9일까지만 표시됩니다. 새 데이터 추가 후에는 토론 화면을 새로고침합니다. 이 데이터는 운영 기록 복원이 아닌 **로컬 기능 시연용**입니다.

## 준비되는 기본 데이터

- 로컬 테스트 약관 4종
- 활성 애니메이션 Topic·Subtopic
- 저장소의 작품 2,633개(활성 1,899개)
- 온보딩 장르·소재 35개와 작품 연결 11,875개

계정·관리자 권한·동의·온보딩 완료 상태는 자동으로 만들거나 부여하지 않습니다. 로컬 약관은 개발 검증 자료입니다. 이전 실행에서 만든 계정이 있어도 `init-db`는 그대로 둡니다.

## 보존 콘텐츠를 과거 기준 시각으로 보기

보존 팩 [main-beta-2026-11-16](content-archive/main-beta-2026-11-16/)은 당시 승인된 콘텐츠 3개와 이미지 8장을 출처·해시와 함께 보존합니다. 원본 DB의 모든 콘텐츠나 회원 데이터를 내보낸 팩은 아닙니다. 과거 공개 콘텐츠를 로컬에서 재현하는 자료이며 현재 운영 중이라는 증거로 표현하지 않습니다. 이미지와 출처 자료의 이용 조건도 그대로 적용되며, 이 팩이 새로운 자유 재배포 허가를 부여하지 않습니다.

아카이브는 원본 본문·PNG·피드 유효 기한을 보존합니다. 로컬에 추가되는 `published_at`은 팩의 재현 기준 시각으로 새로 부여하며, 운영 DB의 원래 발행 시각을 복구한 값이 아닙니다. 해당 기준 시각에서 과거 콘텐츠를 조회하려면 `backend/.env`에 다음 설정을 선택적으로 추가합니다.

~~~dotenv
LOCAL_CONTENT_AS_OF=2026-11-17T00:00:00Z
~~~

위 값은 2026-11-17 오전 9시 한국 시각입니다. 시간대를 포함한 ISO 8601 날짜·시각을 사용합니다. 날짜만 쓰거나 시간대를 생략할 수 없습니다. 빈 값 또는 미설정이면 현재 시각으로 조회합니다.

이 설정은 로컬 배포·루프백 PostgreSQL·전용 테스트 DB에서만 허용되며, 공개 콘텐츠의 발행 시각과 피드 유효 기간 판단에만 적용합니다. DB 연결 경로를 바꿀 수 있는 `PGHOSTADDR`, `PGSERVICE`, `PGSERVICEFILE` 환경변수가 있으면 API를 직접 실행해도 과거 시점 설정을 거부합니다. OAuth·세션·사용자·토론의 시간은 현재 시각을 유지합니다. 프론트와 Compose에는 전달하지 않습니다.

DB 준비 후 보존 팩을 먼저 읽기 전용으로 확인하고, 출력된 계획을 검토한 뒤 추가합니다. 저장소 루트의 PowerShell 기준입니다.

~~~powershell
backend/.venv/Scripts/python.exe scripts/local/import_archive.py --expected-database me_nu_team_test
backend/.venv/Scripts/python.exe scripts/local/import_archive.py --expected-database me_nu_team_test --apply
~~~

기본 실행은 dry run입니다. 가져오기와 API의 `LOCAL_CONTENT_AS_OF`는 팩의 manifest 기준 시각과 같아야 합니다. 기존 콘텐츠·원본 DB는 삭제하거나 덮어쓰지 않습니다. API 환경을 바꾼 뒤에는 API를 다시 시작합니다. 보존 팩을 추가하지 않은 새 DB의 피드가 비어 있는 것은 정상입니다.

## 확인과 종료

~~~powershell
python scripts/local/manage.py status
python scripts/local/manage.py stop
~~~

API·프론트는 각각 실행한 터미널에서 `Ctrl+C`로 종료합니다. `stop`은 이 로컬 Compose 프로젝트의 DB·Redis만 중지하고 볼륨을 유지합니다. 재시작은 `up` 뒤 API·프론트를 다시 실행합니다.

API의 `/health/db` 응답만으로 데이터 준비 완료를 판단하지 않습니다. `init-db`의 revision·추가 건수와 반복 실행 결과, 보존 팩의 dry run·해시 검증, 실제 로그인과 화면 조회를 각각 확인합니다. 새 PC에서는 이 가이드의 명령을 처음부터 검증해야 합니다.

## 검증 범위

Windows의 별도 전용 DB에서 빈 DB 마이그레이션, 기본 카탈로그 추가와 반복 실행, DB·Redis 연결, API·프론트 응답을 확인했습니다. 원본 `me_nu` DB는 이 실행 대상에서 제외했습니다. 실행 도우미 회귀 테스트는 OAuth 키 분리, 기존 설정 보존, 준비 작업의 OAuth·토론·콘텐츠 기준 시각 비활성화, API 전용 전달과 DB 대상 보호를 검사합니다.

2026-12-13 후속 검증에서는 `init-db` 재실행 결과 추가·변경 0건과 계정 미변경을 확인했습니다. 원본 DB의 테이블 30개·콘텐츠 51개도 보존 확인을 마쳤습니다. 브라우저에서 기존 서비스의 카카오 버튼으로 실제 Kakao 로그인 화면까지 이동했습니다. 이후 사용자가 직접 인증했으며, 별도의 읽기 전용 DB 점검에서 Kakao 계정 1개와 해당 계정의 온보딩 완료 저장을 확인했습니다. 사용자 인증 전 과정을 자동화해 관찰한 결과는 아닙니다.

다른 OS의 전체 설치와 fork 사용자의 공급자 인증은 각 환경에서 확인해야 합니다. 운영 DB 전체 복구, 추천 모델·정보 사전 실행과 유료 생성은 이 가이드의 검증 범위에 포함되지 않습니다.

2026-12-13 로컬 검증에서 보존 팩 3개와 PNG 8장을 전용 DB에 추가했습니다. 기존 테스트 계정으로 피드·상세·이미지 조회 함수를 읽기 전용으로 호출해 원문·만료일·승인 기록·PNG 바이트 일치를 확인했고, 반복 적재는 생성·리뷰 변경·작품 연결 추가가 모두 0건이었습니다. 기준 시각을 해제하면 당시 현재 날짜 기준으로 1개만 공개되어, 과거 콘텐츠 조회 설정의 적용도 확인했습니다. 기존 계정 2개는 보존했고 원본 DB의 30개 테이블과 콘텐츠 51개는 보관 당시 해시와 일치했습니다.

같은 날 토론 API를 활성화한 뒤 브라우저에서 실시간·주제 투표·지난 토론방·내 활동의 빈 목록과 투표권 표시를 확인했습니다. 전용 DB의 회원·콘텐츠·토론·채팅 개수는 변경 전후 같았습니다. 실행 도우미·아카이브 테스트 42개와 격리된 토론 API·실시간·세션 종료 테스트 61개가 통과했습니다. 실제 여러 계정의 채팅 시연과 자동 정리 작업은 이번 확인에 포함하지 않았습니다.

선택형 더미 명령 추가 후 실행 도우미 테스트 31개와 격리된 SQLite 더미 시드 테스트 23개가 통과했습니다. 전용 PostgreSQL의 기존 더미 3개에 미리보기·적용 명령을 실행한 결과는 모두 추가 0개·보존 3개였고, 회원·콘텐츠·토론·참여·채팅 등을 포함한 13개 테이블의 행 수와 해시가 적용 전후 일치했습니다. 새 3종 생성과 투표·참여 이후 재실행, 충돌·롤백 검증은 격리된 SQLite에서 수행했습니다.
