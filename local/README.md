# 혼합형 로컬 실행 — 기본 환경과 로그인

PostgreSQL·Redis는 Docker에서, FastAPI·Next.js는 PC에서 실행합니다. 기존 서비스의 테이블 설계와 Alembic 이력을 사용합니다. 새 DB 설계를 따로 만드는 작업은 아닙니다.

실행 환경·빈 전용 DB·기본 데이터와 Pivot의 로컬 계정 로그인 화면을 제공합니다. 관리자 권한과 보존 콘텐츠·카드 재적재는 후속 단계입니다.

## 기존 자료 보존

- 기존 DB·볼륨·파일을 삭제하거나 덮어쓰지 않습니다. 기본 대상은 전용 `me_nu_team_test` DB이며, 기존 `me_nu`를 대상으로 초기화하지 않습니다.
- 이미 데이터가 있는 구형 DB는 자동 업그레이드하지 않습니다. 먼저 스키마와 보존 범위를 함께 검토합니다.
- 초기화 도구에는 DB 삭제·볼륨 삭제·reset 명령이 없습니다. 종료는 데이터를 남기는 `stop`만 제공합니다.
- 초기 데이터는 추가 방식입니다. 기존 작품·태그 값을 바꾸거나 링크를 삭제해야 한다면 적용을 중단합니다. 기존 계정 비밀번호도 재설정하지 않습니다.

예전 `e7a4c2d9b812` 버전에서 최신 스키마로 가는 첫 변경에는 `user_account.signup_channel` 삭제가 있습니다. 원본에 바로 적용하지 말고 분류 값 보존 방법을 먼저 결정해야 합니다. 이후 토론 설명 길이 제한도 기존 데이터가 있는 환경에서는 검토해야 합니다. 이 가이드는 빈 전용 DB에 기존 마이그레이션을 적용하므로 원본 데이터에 해당 변경을 실행하지 않습니다.

## 구성과 준비 도구

| 구성 | 실행 방식 | 기본 주소/포트 |
| --- | --- | --- |
| PostgreSQL + pgvector | `compose.local.yaml` | `127.0.0.1:55433` |
| Redis | `compose.local.yaml` | `127.0.0.1:56379` |
| FastAPI | `backend/.venv` | `http://localhost:8000` |
| Next.js | PC의 Node.js | `http://localhost:3000` |

Docker의 Linux 컨테이너·Compose v2, Python 3.13, Node.js/npm이 필요합니다. 현재 검증 기준은 Python 3.13.7·Node.js 25.1.0이며 버전 파일을 함께 제공합니다. 백엔드의 `requirements-local.txt`는 기본 서비스 의존성 버전을 고정하고, 프론트는 `package-lock.json`을 사용합니다. 다른 OS는 가상환경 실행 파일 경로가 달라집니다.

DB·Redis 기본 포트는 기존 개발 환경과 충돌하지 않도록 분리했습니다. 포트가 사용 중이면 `local/.env`의 값을 수정하고 관련 API/프론트 설정도 맞추세요. 브라우저의 프론트/API 호스트명은 모두 `localhost`로 통일합니다.

## 설정 파일

| 파일 | 역할 |
| --- | --- |
| `local/.env` | 전용 Compose 프로젝트·DB 이름·포트·개인 로컬 비밀번호 |
| `backend/.env` | 로컬 API 연결과 세션 설정 |
| `frontend/.env.local` | 프론트의 로컬 API 주소·모드 |

`setup`은 없는 파일만 생성합니다. 기존 파일의 값이 이번 로컬 구성과 다르면 덮어쓰지 않고 수동 확인을 요청합니다. 실제 설정 파일은 Git에서 제외됩니다. 비밀번호·키·DB 덤프를 저장소에 추가하지 마세요.

기본 설정은 Redis 세션, 개발용 인증 API 활성화, 일반 인증 우회 비활성화입니다. OAuth·LLM·별도 정보 사전·토론·유료 생성은 기본 실행 대상이 아닙니다. 별도 Worker나 스케줄러도 시작하지 않습니다.

## 시작 순서

저장소 루트의 터미널에서 실행합니다.

```powershell
python scripts/local/manage.py setup --install
python scripts/local/manage.py check
python scripts/local/manage.py up
python scripts/local/manage.py init-db
```

`setup --install`은 없는 설정 파일을 준비하고 PC의 Python 가상환경과 프론트 의존성을 설치합니다. 의존성을 이미 설치했다면 `setup`만 실행합니다. 최초 설치에는 인터넷이 필요할 수 있습니다. `up`은 PostgreSQL·Redis만 시작합니다. `init-db`는 전용 DB를 검사한 뒤 명시적 서비스 revision `81b3b359a9c6`을 적용하고 기본 데이터를 추가합니다. 빈 DB 또는 정확히 해당 revision인 DB만 허용합니다.

다음 두 명령은 **각각 별도 터미널**에서 실행합니다.

```powershell
python scripts/local/manage.py api
```

```powershell
python scripts/local/manage.py frontend
```

API는 한 프로세스로 실행하며 Windows의 PostgreSQL 비동기 연결에 맞는 이벤트 루프를 사용합니다. API 코드 변경 후에는 `Ctrl+C`로 종료하고 다시 실행합니다. Next.js는 개발 서버의 변경 반영을 사용합니다.

## 화면에서 로그인하기

1. [로컬 로그인 화면](http://localhost:3000/pivot/login)을 엽니다. 포트를 바꿨다면 설정한 프론트 포트를 사용합니다.
2. 이메일 `local-demo@example.com`과 `local/.env`의 `TEAM_LOCAL_PASSWORD`를 입력합니다.
3. 처음 로그인하면 약관 동의 화면으로 이동합니다. 로컬 테스트 약관과 닉네임·취향 입력을 진행합니다. 온보딩을 이미 마친 계정은 홈으로 이동합니다.
4. 새로고침해도 서버 세션이 유지됩니다. 로그아웃은 마이페이지에서 진행합니다.

로컬 폼은 `NEXT_PUBLIC_DEPLOY_ENV=local`, `NEXT_PUBLIC_PIVOT_ENABLE_LOCAL_API=true`이며 프론트/API가 같은 루프백 호스트명과 프로토콜을 사용할 때만 표시·동작합니다. `setup`의 기본 설정이 이 조건을 충족합니다. 디자인 미리보기·로그인 없는 시연에서는 실제 로그인을 호출하지 않습니다.

기존 카카오·네이버 OAuth 구현은 유지합니다. 이 기본 로컬 실행 구성에서는 소셜 설정 없이 실행할 수 있도록 비밀번호 폼을 사용하고 OAuth는 비활성화합니다. OAuth를 다시 연결할 때는 실행 중인 백엔드와 공급자에 등록한 콜백 주소를 맞춰야 합니다. 기존 구현 안내는 [OAuth 설정 안내](../docs/OAUTH_T02_1_SETUP.md)를 참고하세요.

이 흐름은 기존 계정의 비밀번호를 검증하며, 가입이나 인증 우회를 자동 실행하지 않습니다. 비밀번호를 환경변수의 `NEXT_PUBLIC_` 항목, URL, 저장소에 넣지 마세요. 잘못된 비밀번호는 화면에 안내하고, 연결 오류 뒤에는 다시 시도하거나 로그인 상태를 다시 확인할 수 있습니다.

## 준비되는 기본 데이터

- 로컬용 약관 4종
- 활성 애니메이션 Topic·Subtopic
- 저장소의 작품 2,633개(활성 1,899개), 온보딩 장르/소재 35개와 작품 연결 11,875개
- 일반 테스트 계정 `local-demo@example.com`

계정의 최초 비밀번호는 `local/.env`의 `TEAM_LOCAL_PASSWORD`입니다. 로그에 출력하지 않으며 seed 재실행 시 기존 비밀번호를 유지합니다. 관리자 권한·동의·온보딩 완료 상태는 자동 부여하지 않습니다. 실제 로그인 이후 절차를 확인할 수 있는 계정입니다.

개인 PC에 보존한 기존 콘텐츠는 자동 복사하거나 공개하지 않습니다. 원본을 보존하고 재적재 범위를 검토한 뒤 별도 작업으로 가져옵니다. 따라서 이 단계에서 피드가 비어 있는 것은 콘텐츠 재적재 전 상태입니다.

## 확인과 종료

```powershell
python scripts/local/manage.py status
python scripts/local/manage.py stop
```

API·프론트는 각각 실행한 터미널에서 `Ctrl+C`로 종료합니다. `stop`은 이 로컬 Compose 프로젝트의 DB·Redis만 중지하고 볼륨을 유지합니다. 재시작은 `up` 뒤 API·프론트를 다시 실행하면 됩니다.

API의 `/health/db` 성공만으로 테이블 준비 완료를 판단하지 않습니다. `init-db`의 revision 검사와 seed 결과, 반복 실행 시 중복 없는 결과를 함께 확인합니다. 새 PC에서는 이 가이드의 명령을 처음부터 검증해야 하며 기존 PC의 DB가 있다는 사실만으로 설치 완료로 간주하지 않습니다.

## 검증 기록 — 2026-12-13

Windows에서 새 가상환경과 `npm ci`로 설치한 뒤 별도 Compose 프로젝트로 확인했습니다.

- 빈 DB에 명시적 서비스 revision 적용: public 테이블 61개. `init-db` 재실행 시 추가·변경·삭제 0건.
- API·DB·Redis 상태 확인, CSRF를 사용한 테스트 계정 로그인·로그아웃, 작품 검색·장르/소재 조회 성공. 계정은 온보딩 대기 상태로 유지.
- `/pivot/login` HTTP 200과 HTML 응답 확인.
- 초기 데이터·기존 카탈로그 테스트 52개, 실행 도구 테스트 15개 통과. `pip check`와 프론트 `npm run typecheck` 통과.

로그인 화면 연결 후 전용 DB의 별도 테스트 계정으로 잘못된 비밀번호 안내, Enter 로그인, 약관 화면 이동, 새로고침 세션 유지, 테스트 약관 본문, 온보딩 완료와 홈 진입, 로그아웃, 완료 계정 재로그인, 로그아웃 후 보호 화면 차단을 브라우저에서 확인했습니다. 기본 `local-demo@example.com` 계정의 온보딩 상태와 콘텐츠는 변경하지 않았습니다. 프론트 회귀 테스트는 961개 통과·1개 제외였으며 로그인 관련 22개와 테스트 약관 9개 검사도 통과했습니다.

다른 OS에서의 설치는 아직 검증하지 않았습니다. 이번 검증에는 기존 운영 DB 복구, 콘텐츠 재적재, OAuth·유료 API·추천 모델·정보 사전 실행이 포함되지 않습니다.
