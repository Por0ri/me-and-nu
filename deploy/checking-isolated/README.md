# Checking 데이터 분리용 독립 스택

**상태: 미배포 · 운영 분리 미완료 (2026-11-24).** 이 구성은 별도 Checking 환경을 준비하는 후보다. 이번 세션에서 SSH 인증은 `Permission denied`, Docker daemon 접근도 거부되어 실제 서버의 컨테이너·디스크·DB·프록시를 검증하지 못했다. 기존 서비스, Caddy 경로, 예약 작업을 전환하지 않았다.

현재 Main은 이름이 `me-nu-checking`인 기존 PostgreSQL·Redis를 사용한다. 따라서 기존 프로젝트의 이름·볼륨·네트워크를 바꾸거나 제거하면 Main에 영향을 준다. 기존 저장소를 Main 운영 데이터로 유지하고, 아래 자원을 새로 만든다.

| 항목 | 새 Checking 후보 |
| --- | --- |
| Compose 프로젝트 | `me-nu-checking-isolated` |
| DB / DB 사용자 | `me_nu_checking_isolated` / `me_nu_checking_isolated` |
| PostgreSQL / Redis | 새 컨테이너와 각각의 독립 named volume |
| 네트워크 | 새 프로젝트 전용 internal data 네트워크와 API egress 네트워크 |
| API 후보 포트 | `127.0.0.1:8004` → 컨테이너 `8000` |
| 마이그레이션 목표 | `b7d4e2a9c601` 고정 |
| Checking 콘텐츠 미리보기 | `false` |
| 운영 데이터·세션 복사 | 기본 실행에 포함하지 않음 |
| Caddy / 예약 작업 변경 | 이 도구의 실행 범위에 포함하지 않음 |

새 API·migration은 기존 `me-nu-checking_data`에 연결하지 않는다. DB·Redis 비밀번호는 새로 생성하며 운영 비밀번호를 가져오지 않는다. PostgreSQL의 초기 `POSTGRES_USER`는 관리자 권한을 가지므로 이번 분리는 애플리케이션 역할의 최소 권한 설계까지 완료한다는 뜻이 아니다. 새 DB의 관리자 권한으로도 운영 저장소에 연결할 수 없도록 네트워크와 자격증명을 분리한다. 별도 애플리케이션 역할 도입은 후속 작업이다.

## 준비 도구

저장소 루트에서 다음 순서를 사용한다. `start`는 실제 새 컨테이너와 볼륨을 만드는 동작이다. 아래 명령이 존재한다는 사실은 실제 서버 검증이나 배포 완료를 뜻하지 않는다.

```bash
python deploy/checking-isolated/manage.py init --image-tag <검토한-40자리-커밋-SHA>
python deploy/checking-isolated/manage.py check
python deploy/checking-isolated/manage.py start
python deploy/checking-isolated/manage.py status
python deploy/checking-isolated/manage.py verify
```

`init`은 새 전용 환경 파일 준비, `check`는 후보 설정 검사, `start`는 독립 스택 기동, `status`는 상태 조회, `verify`는 읽기 전용 배포 확인을 위한 명령이다. 이 도구로 Main/기존 Checking 컨테이너를 재배포하거나 Caddy·추천·공지·평가 timer를 변경하지 않는다. 실제 `.env`와 비밀번호를 Git·채팅·로그에 출력하지 않는다.

기동 전에는 실제 서버에서 기존 Main·Checking·DB·Redis·추천 컨테이너의 이름, 이미지 ID, 네트워크, 볼륨, 포트와 예약 작업 목록을 읽기 전용으로 기록해야 한다. 8004 포트가 비어 있고 추가 DB·API를 띄울 CPU·메모리·디스크 여유가 있는지 확인한다. 지정한 Checking 이미지가 검토한 SHA의 이미지인지, `b7d4e2a9c601`까지의 migration 파일과 새 DB 이름을 지원하는 코드가 포함됐는지도 확인한다. `head`/`heads`로 임의 변경하거나 Main의 오래된 migration을 기존 운영 DB에 실행하지 않는다.

## 데이터 준비와 기능 확인

새 DB는 빈 상태로 시작하며 자동 seed를 실행하지 않는다. 운영 회원·OAuth 기록·동의·활동 이력·관리자 권한·세션을 복제하지 않는다. 가입·피드 테스트에는 검토한 최소 정책·Topic·작품/태그 카탈로그와 합성 또는 검토된 최소 콘텐츠를 별도 절차로 준비한다. 콘텐츠를 넣을 때는 필요한 슬라이드·출처·연결 행까지 함께 검증한다.

기존 `deploy/checking/bootstrap.py`와 `deploy/checking/recommend.sh`, `model/scripts/daily_recommend.py --preview checking`, `backend/app/core/carousel_preview.py`는 `me_nu_checking` 또는 기존 프로젝트에 고정된 guard를 사용한다. **새 DB와 호환되지 않으므로 그대로 실행하지 않는다.** 새 대상만 허용하는 별도 seed·추천 설정과 테스트가 필요하며, 오류를 피하려고 기존 guard를 해제하지 않는다. 이 후보의 Checking 미리보기는 계속 `false`다.

정보사전은 기본 비활성으로 둔다. 필요하면 새 PostgreSQL에 별도의 `menu_dict`와 읽기 전용 계정을 준비하고 운영과 다른 비밀번호를 사용한다. Main 정보사전 주소를 복사하거나 기존 운영 네트워크에 연결하지 않는다. 새 Redis에 운영 세션을 복사하지 않으므로 새 Checking에서는 다시 로그인해야 한다.

실제 운영 DB의 모든 내용을 덤프·복원하는 것은 기본 절차가 아니다. 11월 23일 기록상 `content_slide` 데이터는 약 52.7GB, 서버 여유 공간은 약 13GB였다. 최근 공지 migration 백업은 `content_slide` **데이터를 제외한 부분 백업**이므로 전체 복원용이 아니다. 현재 용량과 백업 범위·복원 가능성을 다시 확인해야 하며, 운영 스냅샷을 새 환경에 자동 복원하지 않는다.

기동 뒤 `verify`와 별도로 새 DB/Redis 연결, 고정 migration revision, 개발 인증 비활성, 독립 자원 사용을 확인한다. 기능 검증은 새 Checking 전용 계정·세션으로 로그인·온보딩·피드·상세 이미지·저장·로그아웃을 수행한다. 테스트 쓰기가 새 DB에만 반영되고 Main의 상태·데이터에 영향을 주지 않는지 확인한다.

## 공개 전환과 되돌리기

새 스택의 기능 검증이 끝나도 공개 주소는 자동으로 전환되지 않는다. 기존 Checking API와 그 이름을 사용하는 추천·공지·평가 작업은 현재 Main 운영 데이터에 대한 역할도 수행한다. 운영 작업의 소유 환경과 DB를 먼저 확정하고, 운영 경로를 유지하거나 별도 운영 설정으로 이전한 뒤 새 Checking 경로를 연결한다. 상세 목록은 [분리 검토 기록](../../docs/DB_ISOLATION_2026-11-24.md)을 따른다.

필요한 기능과 작업 대상의 일치가 확인된 뒤에만 `api.checking.me-nu.kr`의 Caddy 대상 포트를 새 API로 바꾸고 검증한다. Main 경로는 유지한다. 이후 Checking migration은 새 DB에서만 실행하고, Main migration은 Checking 검증 후 운영 호환성을 별도로 검토하여 따로 배포한다.

전환 후 문제가 생기면 **테스트 공개 경로를 먼저 비활성화**한다. 테스트 사용자를 기존 운영 DB에 연결된 API로 조용히 되돌리지 않는다. Main 컨테이너·운영 DB·Redis·볼륨은 유지하고, 테스트 DB를 운영 DB에 덮어쓰거나 복사하지 않는다. 새 테스트 자원의 정리는 정확한 프로젝트·네트워크·볼륨 소유권을 확인한 별도 작업으로 처리한다.
