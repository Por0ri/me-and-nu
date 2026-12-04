# 콘텐츠 등록·수정 FE 준비 — 2026-11-26

기준 Main: `bfe64aab259373251bb9aacaf745b5ecd6f592bc`. 독립 브랜치 `codex/admin-content-save-20261126`. PR #132의 미병합 Commit은 포함하지 않는다.

## 현재 서버 구현과 저장 경계

- `backend/app/api/v1/admin/router.py`는 콘텐츠 목록·상세 GET만 제공한다. V1 Router에 등록되어 있다.
- `admin_content_input.py`의 Create/Update DTO와 `admin_content_input_service.py`의 prepare_create/prepare_update는 입력 검증·변경 제안까지만 한다. 등록·수정 HTTP Router, 저장 Repository, 저장 응답 DTO, commit/감사 트랜잭션은 없다.
- 입력 필드는 title, summary, body, sources(url/title)다. Create의 선택 필드에는 기본값이 있지만 Update는 네 필드를 모두 요구하는 전체 author-field 입력이다. **PATCH 계약이 아니다.**
- 상태·발행·판정·topic/owner·출처 provenance 등 추가 필드는 거부한다. 수정 계획은 기존 Content, 출처 metadata, 슬라이드를 변경하지 않는다.
- 콘텐츠 GET은 실세션·활성 사용자·현재 DB 관리자 grant를 검사한다. 공통 FE Client는 credentials/include와 no-store를 사용한다.
- 실재하는 `POST /api/v1/admin/contents/{contentId}/review`는 승인·반려 전용이다. 등록·수정 저장에 전용하지 않는다. 실세션, CSRF, 현재 검수 권한, actor/grant scope 헤더, requestId와 기대 상태·버전 검사를 사용한다.
- 검수 승인 정책은 Content active/confirmed, Draft published이며 반려는 hidden/failed, Draft discarded다. 출처·슬라이드 보존 및 기존 발행 시각 정책이 있다. **수동 등록의 초기 상태, 수정 가능 상태, 수정 후 재검수 정책을 정의하지 않는다.**
- 검수 API의 멱등성·동일 요청 재확인 계약은 검수 전용이다. 등록·수정 requestId 범위, 성공 증빙, 버전 충돌, 응답 유실 후 복구 계약은 아직 없다.
- 상세 GET의 updatedAt은 Content 버전이며 출처·슬라이드 전체의 CAS 토큰이 아니다.

근거: PR [#72](https://github.com/Por0ri/me-and-nu/pull/72), [#74](https://github.com/Por0ri/me-and-nu/pull/74), [#89](https://github.com/Por0ri/me-and-nu/pull/89), 현재 Router/DTO/Service와 다음 문서.
- [기존 입력 계약](ADMIN_P0_2_CONTENT_INPUT.md)
- [관리자 BE 통합](ADMIN_BE_INTEGRATION_2026-11-18.md)
- [검수 scope 안전성](ADMIN_REVIEW_SAFETY_VALIDATION_2026-11-20.md)
- [공지 API 문서의 미완료 범위](ADMIN_NOTICES_API_2026-11-23.md)
- [Main 검수 승격 정책](MAIN_ADMIN_REVIEW_PROMOTION_2026-11-24.md)

과거 문서의 '관리자 GET 미등록'은 최신 Router 코드로 대체되었지만 콘텐츠 등록·수정 저장 부재는 유지된다.

## 이번 FE 변경

- 공통 읽기 훅이 이미 조회한 Session을 선택적으로 활용할 수 있도록 read callback의 두 번째 인자로 전달한다. 기존 단일 인자 read callback 동작은 유지한다.
- 콘텐츠 편집은 보호된 GET 전후의 계정을 확인한다. 계정 전환·401·403·삭제 대상에서는 이전 입력을 제거하고, 취소된 요청의 늦은 응답은 무시한다.
- 수정 화면에서 조회한 검수 grant identity가 바뀌면 폼을 새로 만든다. 이 identity는 입력 분리에만 사용하며 등록·수정 권한을 부여하지 않는다.
- 같은 계정의 재조회/400/409/503/네트워크 오류에서는 입력을 메모리에 유지하되 확인 중인 폼을 숨기고 비활성화한다.
- 최신 상태 재확인 버튼은 GET만 호출하며 동기 잠금으로 중복 클릭을 막는다.
- 원본의 microseconds, 본문, 상태, 출처 metadata 변화는 로컬 비교로 경고한다. 기존 입력을 자동 교체하지 않고, 변경을 버리기로 명시적으로 확인한 경우 최신 원본으로 다시 시작한다. 이 비교는 BE의 동시성 제어를 대신하지 않는다.
- 기존 유효성 검사, 평문 렌더링, 미저장 이탈 guard를 재사용한다. 새로고침/이동 취소 시 입력이 유지된다. 이동을 계속하면 메모리 입력이 사라진다는 사실을 표시한다. localStorage/sessionStorage 저장은 추가하지 않는다.
- **저장 버튼은 항상 disabled이고 HTTP 저장 transport·requestId 생성·성공 화면은 추가하지 않는다.** 입력 확인은 저장 성공이 아니다. 저장 진행·성공·응답 유실 후 POST 재전송 및 저장 중 이탈 검증은 저장 계약 확정·서버 구현 전에는 구현 완료로 주장하지 않는다.

## 업무 분담 — 2026-11-26 PM 정정 반영

- PM이 과거 Google Drive 기록과 PR #67·#70·#72·#74·#75·#86을 재확인해 전달한 업무 분담을 반영한다. FE+API 담당자는 관리자 FE뿐 아니라 기능별 Backend Router·Service·Repository·DTO 및 FE API Client도 구현하고 BE에 공유해 왔다. 신규 저장 API를 모두 BE 전담으로 해석하지 않는다.
- 11/18 합의의 BE 담당 범위는 운영 권한 Provider, Migration, 공통 Router 등록, DB/감사 트랜잭션 통합이다. 해당 운영 코드와 DB 정책은 BE와 협의하여 통합한다.
- 다음 작업 승인 후 FE+API 담당 범위의 저장 서버 코드와 격리 테스트를 구현할 수 있다. 저장 계약 부재는 구현 주체를 BE로 한정한다는 뜻이 아니다. **이번 Slice에서는 새 API 구현을 시작하지 않는다.**

## 저장 활성화 선행 결정과 협업 순서

1. PM·FE+API·BE가 Draft 우선 또는 Content 직접 생성, topic/owner, 초기 상태·수정 가능 상태·수정 후 검수/발행 정책을 확정한다.
2. FE+API가 저장 경로/메서드, 요청·응답 DTO, 기능 Router·Service·Repository와 FE Client 구현 범위를 제안한다. BE와 현재 쓰기 capability, actor/grant scope, CSRF 및 운영 권한 Provider 연계를 합의한다.
3. FE+API·BE가 requestId 멱등 범위와 보존, 응답 유실 재확인, 400/401/403/409/503 상세 코드, 서버 성공 증빙과 동시 수정 토큰을 합의한다. Migration 필요 여부, DB 제약·잠금, 원자적 저장/감사 트랜잭션 및 공통 Router 등록은 BE 소유 운영 통합 범위로 조율한다.
4. PM·FE+API·BE·Agent가 출처 식별자·provenance·role·citationOrder 보존/삭제/추가 및 슬라이드 보존·재생성 정책과 책임을 정한다. 현재 입력 DTO를 출처 전체 교체 명령으로 취급하지 않는다.
5. 별도 승인 후 FE+API 범위의 서버 코드·격리 테스트를 구현하고, 합의한 운영 통합은 BE와 진행한다. 확정 계약으로 FE 저장 adapter와 진행/성공/실패/불확실 상태 및 동일 요청 재확인을 연결한다. 격리 통합·브라우저 검증과 PM 검토 후 실제 저장 버튼 활성화를 판단한다.

현재 새 콘텐츠 GET에는 등록용 grant/capability가 없으며 viewer 등 검수 scope가 없는 경우 같은 계정의 grant 교체를 특정할 수 없다. 이것도 저장 활성화 선행 계약이다.

## 재현

- `npm test`, `npm run typecheck`, loopback API 주소로 `npm run build -- --webpack`.
- `tests/admin-content-input-browser-check.cjs`: 기존 등록·수정·유효성·이탈·권한 회귀, 375/390/1728px.
- `tests/admin-content-save-browser-check.cjs`: 계정/권한 전환, 지연·취소 응답, 재조회 오류, 원본 변경, 중복 클릭, 신고 목록 및 Consumer Demo 회귀.
- 두 브라우저 검사는 합성 GET 응답만 사용한다. 실제 저장 POST/PATCH 성공·실패, 운영 API·DB·실계정, 실제 모바일/Safari 검증이 아니다.

## 이탈 회귀 수정

등록 진입 링크가 SPA Link여서 브라우저 뒤로가기가 beforeunload를 지나지 않는 경로를 브라우저 검사에서 발견했다. 수정 진입과 동일하게 등록 진입을 문서 이동 링크로 바꿔 기존 이탈 guard가 동작하도록 했다. 기존 뒤로가기 assertion은 유지한다.
