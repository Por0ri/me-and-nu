# 팀원용 안내: fork부터 로컬 실행·카카오 로그인까지

오픈 베타 서버 운영은 종료되었습니다. 팀원은 이 저장소를 fork해 기존 화면과 카카오 로그인 흐름을 자신의 PC에서 실행하고, 보존된 콘텐츠와 운영 기록을 포트폴리오에 활용할 수 있습니다.

이 안내가 반영된 **최신 `main`**, **Windows PowerShell** 기준입니다. PostgreSQL·Redis는 Docker에서, API·프론트는 PC에서 실행합니다. 별도 AWS 인스턴스나 도메인은 필요 없으며, 최초 설치와 카카오 로그인에는 인터넷 연결이 필요합니다.

## 1. 준비하기

| 준비 도구 | 확인할 내용 |
| --- | --- |
| Git·GitHub 계정 | 자신의 계정으로 fork하고 clone |
| Docker Desktop | 실행 상태, Linux 컨테이너, Compose v2 이상 |
| Python | **3.13** 필수, 검증 버전 **3.13.7** |
| Node.js·npm | 검증 버전 **Node.js 25.1.0 / npm 11.6.2** |
| Kakao Developers 계정 | 개인 앱 또는 사용 허가를 받은 팀 앱 |

위 버전은 현재 코드의 재현을 확인한 조합입니다. macOS·Linux의 전체 설치 과정은 별도로 검증하지 않았습니다. 설치 후 새 PowerShell을 열어 확인합니다.

```powershell
git --version
python --version
node --version
npm.cmd --version
docker compose version
```

`python --version`이 3.13인지 먼저 확인합니다. 여러 Python 버전이 설치되어 있다면, `py -3.13 --version`이 3.13으로 확인되는 환경에서는 아래 명령의 `python`을 `py -3.13`으로 바꿔 사용할 수 있습니다. Docker Desktop은 이후 DB를 사용하는 동안 켜 둡니다.

## 2. 저장소 fork·clone

1. [원본 저장소](https://github.com/Por0ri/me-and-nu)에서 **Fork → 본인 계정 → Create fork**를 선택합니다. `main`만 복사해도 됩니다.
2. 본인 fork의 **Code → HTTPS** 주소를 확인합니다. 아래 `YOUR_GITHUB_ID`를 본인 아이디로 바꿉니다. 저장소 이름을 변경했다면 이름도 맞춥니다.
3. 프로젝트를 둘 상위 폴더에서 다음 블록을 실행합니다.

```powershell
$teamGuidePreviousLfsSkip = $env:GIT_LFS_SKIP_SMUDGE
try {
    $env:GIT_LFS_SKIP_SMUDGE = "1"
    git clone --branch main --single-branch https://github.com/YOUR_GITHUB_ID/me-and-nu.git
} finally {
    $env:GIT_LFS_SKIP_SMUDGE = $teamGuidePreviousLfsSkip
}
```

clone이 성공하면 저장소로 이동합니다. **이후 명령은 모두 이 저장소 루트에서 실행합니다.**

```powershell
cd me-and-nu
git branch --show-current
```

브랜치는 `main`이어야 합니다. clone 블록의 설정은 기본 실행에 필요 없는 **RAG 분할 아카이브 약 4GB의 Git LFS 다운로드**를 건너뜁니다. 실행에 필요한 카탈로그와 아래의 보존 콘텐츠·이미지는 일반 Git 파일이므로 그대로 내려옵니다. 이 절차에서는 `git lfs pull`을 실행할 필요가 없습니다.

이미 fork가 있다면 GitHub의 본인 fork에서 **main → Sync fork → Update branch**로 먼저 갱신합니다. 이미 로컬에 clone한 경우에는 수정 내용을 보존한 뒤 `main`에서 `git pull --ff-only`로 갱신할 수 있습니다. 이때도 대용량 자료가 필요 없다면 위 `try` 블록의 `git clone ...` 줄 대신 `git pull --ff-only`를 사용합니다. 충돌이나 분기 이력이 있으면 강제로 덮어쓰지 말고 본인 변경 사항을 먼저 정리합니다. [GitHub fork 안내](https://docs.github.com/en/pull-requests/how-tos/work-with-forks/fork-a-repo), [fork 동기화 안내](https://docs.github.com/en/pull-requests/how-tos/work-with-forks/syncing-a-fork).

## 3. 실행 환경·새 DB 준비

예전 비밀번호 로그인 방식의 로컬 설정을 사용하던 사람은 아래 `setup`보다 먼저 `python scripts/local/manage.py configure-oauth`를 실행합니다. 기존 설정 파일을 지우지 않고 인증 방식과 복귀 주소를 전환하며, 카카오 키는 4단계에서 확인합니다. 새 clone에서는 이 전환 명령이 필요 없습니다.

각 명령이 성공한 것을 확인하고 다음 명령을 실행합니다.

```powershell
python scripts/local/manage.py setup --install
python scripts/local/manage.py check
python scripts/local/manage.py up
python scripts/local/manage.py init-db
```

| 명령 | 하는 일 |
| --- | --- |
| `setup --install` | PC별 설정·비밀번호 생성, Python 가상환경과 의존성 설치, 프론트 `npm ci` |
| `check` | 도구 버전과 설정 점검. 이 단계에서 카카오 키가 아직 없어도 됨 |
| `up` | 로컬 PostgreSQL·Redis 시작 |
| `init-db` | 전용 DB 스키마와 작품·태그·로컬 테스트 약관 준비 |

별도로 가상환경을 활성화하거나 `npm install`을 실행할 필요는 없습니다. `local/.env.example`을 직접 복사하지 않아도 됩니다. 기존 설정 파일은 자동으로 덮어쓰지 않습니다.

새 DB는 **`me_nu_team_test`**입니다. 기존 `me_nu` DB를 초기화 대상으로 바꾸지 않습니다. 기본 데이터에는 작품 2,633개·태그 35개 등이 포함되며, 회원·관리자 계정은 생성하지 않습니다. 콘텐츠는 5단계에서 별도로 가져옵니다.

| 구성 | 기본 주소 |
| --- | --- |
| PostgreSQL | `127.0.0.1:55433` |
| Redis | `127.0.0.1:56379` |
| API | `http://localhost:8000` |
| 프론트 | `http://localhost:3000` |

자동 생성되는 파일은 `local/.env`, `backend/.env`, `frontend/.env.local`입니다. 처음 실행할 때는 다음 단계에서 **`backend/.env`만 편집**하면 됩니다.

## 4. 카카오 로그인 설정

### Kakao Developers에서 설정

팀 앱의 설정 권한이 없다면 관리자에게 아래 로그인 활성화·localhost 콜백 등록·키 확인을 요청하고, 전달받은 두 값만 `backend/.env`에 입력합니다. 사용 허가와 앱 설정을 수정할 권한은 별개입니다. [카카오 앱 멤버 권한](https://developers.kakao.com/docs/ko/app-setting/app#member).

1. [Kakao Developers](https://developers.kakao.com)에 로그인해 개인 앱을 생성하거나, 관리자가 사용을 허가한 팀 앱을 선택합니다.
2. **[카카오 로그인] → [사용 설정] → [상태]를 ON**으로 설정합니다.
3. **[앱] → [플랫폼 키] → [REST API 키]**에서 사용할 키를 선택하고, 해당 키의 **카카오 로그인 리다이렉트 URI**에 다음 주소를 등록·저장합니다.

   ```text
   http://localhost:8000/api/v1/auth/login/kakao/callback
   ```

4. 같은 REST API 키의 **Client Secret**을 확인합니다. 이 로컬 실행 도구는 REST API 키와 Client Secret을 모두 요구합니다. 콘솔의 Client Secret 기능도 활성화한 상태로 사용합니다.

현재 콘솔 경로와 설정 의미는 [카카오 로그인 설정 문서](https://developers.kakao.com/docs/ko/kakaologin/prerequisite), [앱·플랫폼 키 문서](https://developers.kakao.com/docs/ko/app-setting/app)를 기준으로 합니다. 콜백은 API의 `8000` 포트이며, 프론트의 `3000/pivot/home` 주소를 등록하는 단계가 아닙니다.

이 구현은 카카오 사용자 ID로 회원을 구분하며, 이메일을 필수로 요청하지 않습니다. 동의항목은 앱의 실제 사용 목적에 맞게 설정하고 이메일 권한 때문에 가입을 막지 않도록 합니다. 카카오의 별도 **테스트 앱**을 사용하는 경우에는 로그인할 계정을 그 테스트 앱의 멤버로 등록해야 합니다. [테스트 앱 제한 사항](https://developers.kakao.com/docs/ko/app-setting/app#test-app).

### 로컬 설정 파일에 입력

`backend/.env`를 편집기로 열고, **이미 있는 두 항목의 값**을 바꿉니다. 아래 예시 문자열은 각자 발급받은 실제 값으로 교체합니다.

```dotenv
KAKAO_CLIENT_ID=YOUR_KAKAO_REST_API_KEY
KAKAO_CLIENT_SECRET=YOUR_KAKAO_CLIENT_SECRET
```

`KAKAO_CLIENT_ID`에는 **REST API 키**를 넣습니다. JavaScript 키·어드민 키를 넣지 않습니다. 두 값은 같은 앱의 같은 REST API 키 설정에 속해야 합니다.

기본 설정은 이미 카카오 활성화와 localhost 주소를 포함합니다. 다음 값은 확인만 하면 됩니다.

```dotenv
KAKAO_OAUTH_ENABLED=true
NAVER_OAUTH_ENABLED=false
OAUTH_PUBLIC_API_ORIGIN=http://localhost:8000
OAUTH_FRONTEND_ORIGIN=http://localhost:3000
FRONTEND_ORIGINS=http://localhost:3000
ENABLE_DEV_API=false
ENABLE_DEV_AUTH_BYPASS=false
DEBATE_ENABLED=true
```

같은 키를 두 번 추가하거나 값 뒤에 주석을 붙이지 않습니다. API·프론트의 브라우저 주소는 모두 **`localhost`**로 통일합니다. 키는 `backend/.env`에만 보관하고, README·공개 채팅·커밋·프론트의 `NEXT_PUBLIC_` 변수에 넣지 않습니다. 실제 `.env` 파일은 Git에서 제외됩니다.

## 5. 보존 콘텐츠 가져오기

저장소에는 당시 승인된 **콘텐츠 3개와 PNG 이미지 8장**이 포함되어 있습니다. 원본 본문·이미지·만료일을 유지하면서 피드에서 볼 수 있도록, `backend/.env`에 다음 항목을 한 번만 추가합니다. 이미 있다면 값을 교체합니다.

```dotenv
LOCAL_CONTENT_AS_OF=2026-11-17T00:00:00Z
```

이는 **2026년 11월 17일 오전 9시(KST)**를 콘텐츠 조회 기준으로 사용합니다. 로그인·세션 시간은 현재 시각을 유지합니다.

먼저 가져올 내용을 읽기 전용으로 확인합니다.

```powershell
& .\backend\.venv\Scripts\python.exe scripts/local/import_archive.py --expected-database me_nu_team_test
```

대상이 전용 DB이고 보존 팩 검사에 문제가 없으면 추가합니다.

```powershell
& .\backend\.venv\Scripts\python.exe scripts/local/import_archive.py --expected-database me_nu_team_test --apply
```

첫 가져오기에는 콘텐츠 3개가 추가되고, 같은 팩을 다시 실행하면 기존 항목은 중복 생성하지 않습니다. 이 팩은 운영 DB 전체나 회원 이력을 복원하는 자료가 아닙니다. 기존 개인 PC의 DB와 백업도 fork에는 포함되지 않습니다. 출처와 보존 범위는 [콘텐츠 팩 안내](../local/content-archive/main-beta-2026-11-16/README.md)에 있습니다.

### 선택: 토론방 더미 3종 추가

토론 화면도 시연하려면 `init-db`를 마친 뒤 저장소 루트에서 실행합니다. 보존 콘텐츠 가져오기와 별개이며 카카오 키·과거 콘텐츠 조회 시각 설정 없이도 데이터를 준비할 수 있습니다.

먼저 추가 계획을 읽기 전용으로 확인합니다.

```powershell
python scripts/local/manage.py seed-debate-demo
```

계획을 확인한 뒤 적용합니다.

```powershell
python scripts/local/manage.py seed-debate-demo --apply
```

| 표시 위치 | `[로컬 더미]` 주제 | 최초 상태 |
| --- | --- | --- |
| 실시간 토론방 | 나루토, 노력과 재능 중 더 중요한 것은? | 바로 입장 가능한 방, 생성 시점부터 48시간 |
| 주제 투표 | 나루토의 매력은 성장 과정일까, 최종 결전일까? | `0/10표`, 생성 시점부터 7일간 투표 |
| 지난 토론방 | 나루토, 전략과 힘 중 더 중요한 것은? | 1시간 전에 끝난 예시, 전략 60%·힘 40% |

처음에는 `created: 3`, 다시 실행하면 `created: 0`, `unchanged: 3`이 표시됩니다. 일부만 있으면 없는 항목만 추가합니다. 모든 주제와 설명에 더미임을 표시하며, 지난 토론방의 6표·4표는 결과 화면을 위한 예시 집계입니다. 가짜 회원·투표 이력·채팅은 만들지 않으므로 작성자는 `알 수 없음`으로 표시됩니다. 일반 회원의 주제 개설 기준은 기존대로 10표입니다.

재실행해도 기존 토론의 상태·종료 시각·실제 투표·참여·채팅을 바꾸지 않습니다. 실시간 방은 48시간 뒤 종료되고 지난 토론방은 종료 후 9일이 지나면 목록에서 사라집니다. 만료된 방을 다시 열거나 시간을 연장하지 않습니다. 같은 제목의 데이터가 다르게 수정되었거나 중복되어 있으면 덮어쓰지 않고 중단합니다.

6단계에서 로그인한 뒤 **TALK**의 세 탭을 확인합니다. 이미 화면이 열려 있었다면 새로고침하면 됩니다. 더미 화면을 포트폴리오에 사용할 때는 **“로컬 더미 데이터로 기능 시연”**이라고 표시합니다.

## 6. API·프론트 실행과 로그인

**터미널 1 — 저장소 루트에서 API 실행**

```powershell
python scripts/local/manage.py api
```

**터미널 2 — 같은 저장소 루트에서 프론트 실행**

```powershell
python scripts/local/manage.py frontend
```

두 터미널을 켜 둔 채 브라우저에서 **[http://localhost:3000/pivot/login](http://localhost:3000/pivot/login)**을 엽니다.

1. 기존 화면의 **카카오 로그인** 버튼을 누릅니다.
2. 카카오 화면에서 본인 계정으로 인증합니다.
3. 처음 가입한 계정은 서비스 동의·온보딩을 완료합니다.
4. 홈으로 이동해 보존 콘텐츠의 카드·상세·이미지를 확인합니다.
5. **TALK** 메뉴에서 토론방의 실시간·주제 투표·지난 토론방과 내 활동 화면을 확인합니다.

새 DB에 데모 로그인 계정은 없습니다. 네이버 버튼은 기존 디자인에 남아 있지만 이 안내의 기본 설정에서는 네이버 로그인을 활성화하지 않습니다. 로그인에 사용하는 카카오 계정 정보는 카카오 인증 화면에서 입력합니다.

새 설정에서는 기존 토론 API도 활성화합니다. 이전 설정의 `DEBATE_ENABLED=false`는 자동 변경하지 않으므로 토론을 사용하려면 `backend/.env`에서 `true`로 바꾸고 API를 재시작합니다. 항목이 없던 기존 파일에는 한 번 추가합니다. 선택 단계의 더미를 넣지 않았다면 새 DB의 빈 토론 목록은 정상입니다. 일반 주제 개설에는 기존 규칙대로 **서로 다른 회원 10표**가 필요합니다. 토론은 현재 시각을 사용하고, 콘텐츠 조회 시점 설정의 영향을 받지 않습니다.

API 상태는 [DB 연결 확인](http://localhost:8000/health/db), [API 문서](http://localhost:8000/docs)에서 확인할 수 있습니다. 연결 확인과 별도로 실제 로그인·온보딩·콘텐츠 조회까지 확인하면 실행 점검이 끝납니다. 환경 파일을 변경했다면 해당 API 또는 프론트를 종료하고 다시 실행합니다.

## 7. 종료·다음 실행

API·프론트 터미널에서 각각 **Ctrl+C**를 누른 뒤, 저장소 루트에서 DB·Redis를 중지합니다.

```powershell
python scripts/local/manage.py stop
```

이 명령은 로컬 DB 데이터를 남깁니다. 다음에는 Docker Desktop을 켜고 아래 명령을 실행한 뒤, 6단계처럼 두 터미널에서 API·프론트를 다시 시작하면 됩니다.

```powershell
python scripts/local/manage.py up
```

다시 설치하거나 매번 DB 초기화·콘텐츠 가져오기를 할 필요는 없습니다. 상태 확인은 `python scripts/local/manage.py status`를 사용합니다.

## 8. 막혔을 때

| 증상 | 확인·해결 |
| --- | --- |
| `Run this helper with Python 3.13` | `python --version` 확인. 3.14 등 다른 버전으로 실행하지 않기 |
| Docker 연결 오류 | Docker Desktop 실행·Linux 컨테이너·로컬 Docker context 확인 |
| LFS 다운로드 용량·쿼터 오류 | 기본 실행에는 RAG 아카이브가 필요 없음. 2단계의 다운로드 생략 설정 사용. 이미 생성된 폴더와 개인 수정은 먼저 보존 |
| 기존 `.env` 설정 불일치·중복 키 | 오류에 나온 항목을 점검. 파일 전체를 삭제하지 말고 키 중복과 다른 프로젝트의 환경변수 확인 |
| DB가 비어 있지 않거나 revision이 다름 | 기존 DB를 보존하고 전용 `me_nu_team_test` 대상인지 확인. 삭제·강제 마이그레이션으로 해결하지 않기 |
| 포트 사용 중 | `3000`, `8000`, `55433`, `56379`의 다른 실행 확인. 포트 변경 시 관련 환경 파일과 카카오 콜백도 함께 변경 |
| API가 카카오 키 누락으로 종료 | `backend/.env`의 두 값 확인. 빈 값·예시 문자열을 실제 키로 교체 |
| 카카오 `KOE004` | 앱의 카카오 로그인 사용 설정 ON 확인 |
| 카카오 `KOE006` | 등록한 Redirect URI의 `http`, `localhost`, `8000`, 콜백 경로가 완전히 같은지 확인 |
| 카카오 `KOE010` | 해당 REST API 키의 Client Secret 활성화 여부와 입력 값 확인 |
| 로그인 후 세션이 유지되지 않음 | API·프론트 실행 상태와 `localhost` 통일 확인. 로그인 페이지에서 새로 시작 |
| 홈 피드가 비어 있음 | 5단계 가져오기 성공 여부·`LOCAL_CONTENT_AS_OF` 값 확인 후 API 재시작 |
| 토론방 안에 `Not Found` 표시 | 실행 도우미를 포함해 코드를 갱신하고 `backend/.env`의 `DEBATE_ENABLED=true` 확인 후 API 재시작. 기존 DB 초기화는 필요 없음 |
| 토론 더미 추가가 충돌로 중단 | 같은 제목의 기존 더미·연결 작품이 변경되었거나 중복인지 확인. 스크립트가 기존 데이터를 자동 삭제하거나 덮어쓰지 않음 |

카카오 오류 코드는 [사용 설정·Redirect URI 안내](https://developers.kakao.com/docs/ko/kakaologin/prerequisite)와 [Client Secret 안내](https://developers.kakao.com/docs/ko/kakaologin/utilize)를 참고합니다. 오류를 공유할 때는 키·비밀번호·쿠키·OAuth 콜백의 `code`와 `state`를 가리고 오류 문구만 전달합니다.

## 9. 포트폴리오에 사용할 때

- [운영 기록·비식별 화면](portfolio/README.md): Main에서 확인한 오픈 베타 운영 자료입니다.
- [개인 기여 작성 양식](portfolio/CONTRIBUTION_TEMPLATE.md): 본인이 담당한 범위와 PR·커밋 근거를 정리합니다.
- 로컬 화면을 새로 촬영했다면 **“오픈 베타 종료 후 로컬 재현”**으로 표시합니다. 현재 공개 서비스가 운영 중이거나 운영 DB 전체를 복원했다고 설명하지 않습니다.
- 토론 더미의 주제·표 수·결과는 **기능 시연용 예시**입니다. 운영 당시 이용자 활동이나 성과 자료로 사용하지 않습니다.
- 기본 실행에는 추천 모델·RAG 정보 사전·콘텐츠 생성 Worker·Celery Beat·Flower가 포함되지 않습니다. 관련 소스와 자료는 저장소에 남아 있으며, 별도 구성·모델·키가 필요한 실행까지 이 안내가 보장하지는 않습니다.
- DB 백업·운영 로그는 Git에서 제외되는 루트 `out/`, `backup/`, `backups/`에 보관합니다. 개인 설정·회원 데이터는 공유하지 않습니다. 이미지·외부 자료의 출처와 기존 이용 조건도 유지합니다.

더 자세한 설정·보존 정책·기존 검증 결과는 [혼합형 로컬 실행 안내](../local/README.md)를 참고하세요. 이 문서는 2026-12-13 기준 main의 실행 도구와 공식 OAuth 문서를 대조해 작성했으며, 새 팀원 PC의 설치·인증 성공은 각 환경에서 확인해야 합니다.
