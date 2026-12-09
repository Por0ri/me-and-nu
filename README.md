<div align="center">

<img src="frontend/public/pivot/home/chrome/logo.svg" alt="me;nu" width="240"/>

<h3>애니 팬을 위한 AI 초개인화 콘텐츠 피드</h3>

내가 고른 작품과 취향에 맞춰, AI 가 모으고 만든 애니 소식 · 행사 · 굿즈 · 캐릭터 카드를<br/>
나에게 맞는 순서로 매일 보여 주는 모바일 웹 서비스입니다.

### [🔗 me;nu 바로가기](https://www.me-nu.kr)

<img src="docs/readme/hero.png" alt="me;nu 대표 화면" width="860"/>

| 🎯 추천 적중률 | 🧪 추천 실험 | 📚 작품 사전 | 🗂 콘텐츠 유형 | 🔌 API | 🗄 DB 표 |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **3.3배** 향상 | **41회** | **2,633편** | **10종** | **97개** | **60개** |

<sub>추천 적중률: MyAnimeList 공개 시청 기록 시험 (시리즈 Hit@10) 기준 10.08% → 33.07%</sub>

</div>

<br/>

## 🌟 프로젝트 소개

### 기획 배경

좋아하는 애니가 생기면 궁금한 것이 많아집니다. 다음 시즌은 언제 나오는지, 팝업스토어는 어디서 열리는지, 굿즈는 언제 발매되는지, 그 장면에 나온 OST 는 무엇인지. 하지만 이런 정보는 공식 SNS · 커뮤니티 · 위키 · 쇼핑몰에 흩어져 있어서 팬이 직접 찾아다니고 걸러내야 합니다.

게다가 팬마다 파고드는 갈래가 다릅니다. MyAnimeList 공개 시청 기록을 분석해 보니 **『진격의 거인』을 끝까지 본 팬끼리도 나머지 시청 목록은 평균 10.4% 만 겹쳤습니다**¹. 모두에게 같은 인기순 피드로는 각자 원하는 정보를 줄 수 없습니다.

### 해결 방법

**me;nu (미뉴)** 는 작품 · 주제 단위로 취향을 받아, AI 가 만든 콘텐츠를 회원마다 다른 순서로 보여 줍니다.

| 문제 | me;nu 의 해결 |
| :--- | :--- |
| 정보가 여러 곳에 흩어져 있음 | AI 에이전트가 공식 출처에서 소식 · 행사 · 굿즈를 모으고, 작품 정보사전 (RAG) 으로 사실을 대조해 카드뉴스로 생성 |
| AI 가 만든 글은 틀릴 수 있음 | 생성 에이전트와 검수 에이전트를 분리하고, 자동 검수를 통과한 글도 운영자가 승인해야 공개 |
| 팬마다 원하는 정보가 다름 | 온보딩 취향과 행동 로그로 피드 순서를 매일 다시 계산하는 2단계 하이브리드 추천 |
| 혼자 보기엔 아쉬움 | 근거를 들어 답하는 AI 챗봇, 'A vs B' 실시간 토론방 |

### 프로젝트 기간

- **개발**: 2026.09 ~ 2026.12
- **베타 서비스**: 2026.11.16 ~ ([me-nu.kr](https://www.me-nu.kr))

<sub>¹ MyAnimeList 공개 시청 기록 표본 48,063명 (2022-03 수집) 중 『진격의 거인』을 다 본 33,576명끼리, 나머지 다 본 작품 목록의 Jaccard 유사도 평균</sub>

<br/>

## 👥 팀 소개

<table>
  <tr>
    <td align="center" width="16%"><a href="https://github.com/Por0ri"><img src="https://github.com/Por0ri.png" width="100" height="100" alt="Por0ri"/></a></td>
    <td align="center" width="16%"><a href="https://github.com/bumsoong"><img src="https://github.com/bumsoong.png" width="100" height="100" alt="bumsoong"/></a></td>
    <td align="center" width="16%"><a href="https://github.com/kinggoddino0609"><img src="https://github.com/kinggoddino0609.png" width="100" height="100" alt="kinggoddino0609"/></a></td>
    <td align="center" width="16%"><a href="https://github.com/yunjunseong77-cell"><img src="https://github.com/yunjunseong77-cell.png" width="100" height="100" alt="yunjunseong77-cell"/></a></td>
    <td align="center" width="16%"><a href="https://github.com/jeonkooseong-hue"><img src="https://github.com/jeonkooseong-hue.png" width="100" height="100" alt="jeonkooseong-hue"/></a></td>
    <td align="center" width="16%">✏️ 사진</td>
  </tr>
  <tr>
    <td align="center"><b>✏️ 태웅</b></td>
    <td align="center"><b>선범수</b></td>
    <td align="center"><b>이서원</b></td>
    <td align="center"><b>✏️ 준성</b></td>
    <td align="center"><b>✏️ 구성</b></td>
    <td align="center"><b>✏️ 연주</b></td>
  </tr>
  <tr>
    <td align="center"><b>Backend · Infra</b></td>
    <td align="center"><b>Frontend</b></td>
    <td align="center"><b>Recommendation · Backend</b></td>
    <td align="center"><b>AI Agent</b></td>
    <td align="center"><b>AI Agent</b></td>
    <td align="center"><b>✏️ 역할</b></td>
  </tr>
  <tr>
    <td align="center"><sub>API · DB 설계<br/>카카오 · 네이버 로그인<br/>Celery 작업 큐<br/>서버 배포</sub></td>
    <td align="center"><sub>서비스 화면 개발<br/>관리자 화면 개발<br/>API 연결</sub></td>
    <td align="center"><sub>2단계 하이브리드 추천<br/>추천 실험 41회<br/>추천 배치 · 알림<br/>AI 챗봇 설계 · 토론방<br/>마이페이지 API</sub></td>
    <td align="center"><sub>기간형 생성 에이전트<br/>RAG 에이전트<br/>독립 검수<br/>챗봇 고도화</sub></td>
    <td align="center"><sub>콘텐츠 생성 에이전트<br/>초기 버전<br/>(영화 · 음악 · 애니)</sub></td>
    <td align="center"><sub>✏️ 맡은 일</sub></td>
  </tr>
  <tr>
    <td align="center"><a href="https://github.com/Por0ri">@Por0ri</a></td>
    <td align="center"><a href="https://github.com/bumsoong">@bumsoong</a></td>
    <td align="center"><a href="https://github.com/kinggoddino0609">@kinggoddino0609</a></td>
    <td align="center"><a href="https://github.com/yunjunseong77-cell">@yunjunseong77-cell</a></td>
    <td align="center"><a href="https://github.com/jeonkooseong-hue">@jeonkooseong-hue</a></td>
    <td align="center">✏️</td>
  </tr>
</table>

<br/>

## 🚀 주요 기능

### 🔐 간편 로그인 · 3단계 온보딩

> - 카카오 · 네이버 소셜 로그인, 약관 · 개인정보 수집 동의
> - **Q1 요즘 보는 애니**: 한글 제목 · 줄임말로 검색해 1~5편 선택
> - **Q2 장르 · 소재**: 장르 16개 · 소재 19개 칩 중 각 1~7개 선택, Q1 작품에 어울리는 칩은 힌트로 표시
> - **Q3 덕질 스타일**: 문장을 골라 보고 싶은 콘텐츠 유형의 순위 입력
> - 닉네임 중복 · 금지어 (운영자 사칭 등) 검사

<details>
<summary>미리보기</summary>
<br/>
<img src="docs/readme/login.png" width="200"/> <img src="docs/readme/onboarding-q1.png" width="200"/> <img src="docs/readme/onboarding-q2.png" width="200"/> <img src="docs/readme/onboarding-q3.png" width="200"/>
</details>

### 🏠 맞춤 카드 피드 · 검색

> - 회원마다 다른 순서의 카드뉴스 피드, 매일 다시 계산
> - 카드마다 추천 이유 표시
> - 소식 · 행사 · 굿즈 · 작품 가이드 · 캐릭터 · 인물 · 음악 · 큐레이션 · 리뷰 · 유머 10가지 콘텐츠 유형
> - 이미 본 카드는 일정 기간 다시 띄우지 않고, 같은 유형이 연달아 나오지 않게 정렬
> - 작품 검색: 띄어쓰기 · 기호를 무시하고 한글 제목 · 별칭 · 줄임말까지 검색

<details>
<summary>미리보기</summary>
<br/>
<img src="docs/readme/home-feed.png" width="200"/> <img src="docs/readme/search.png" width="200"/>
</details>

### 📖 콘텐츠 상세 · 반응

> - 카드뉴스를 옆으로 넘겨 보고 이어서 상세 글 읽기
> - 글 끝에 출처와 AI 활용 생성 안내 표시
> - 좋아요 · 저장 · **더 볼래요 / 그만 볼래요** 로 취향을 직접 알려 주기
> - 머문 시간 · 읽은 깊이 같은 행동 로그를 모아 다음 날 추천에 반영
> - 부적절한 콘텐츠 신고

<details>
<summary>미리보기</summary>
<br/>
<img src="docs/readme/content-detail.png" width="200"/> <img src="docs/readme/content-reaction.png" width="200"/>
</details>

### 🤖 AI 챗봇 '미뉴'

> - 홈에서는 "판타지 장르의 애니 콘텐츠 찾아줘" 처럼 **보고 싶은 콘텐츠 찾기**
> - 글 상세에서는 "이 OST 가 등장하는 장면은?" 처럼 **지금 보는 글에 대한 질문**
> - 작품 정보사전 · 서비스 글 · 내 활동 기록을 근거로 답하고, 찾은 글은 피드와 같은 카드로 표시
> - 하루 질문 한도로 비용 관리

<details>
<summary>미리보기</summary>
<br/>
<img src="docs/readme/chatbot-home.png" width="200"/> <img src="docs/readme/chatbot-detail.png" width="200"/>
</details>

### 🔥 실시간 토론방

> - 'A vs B' 형식의 토론 주제 올리기 (선택지 2~4개)
> - 7일 안에 개설 투표 10표가 모이면 토론방 오픈 (투표권은 1인 최대 3장, 1시간마다 1장 충전)
> - 열린 토론방에서 48시간 동안 실시간 채팅, 진영 선택 · 우세 비율 표시
> - 내가 투표한 주제가 열리면 알림, 끝난 토론은 결과만 '지난 토론' 에 보관

<details>
<summary>미리보기</summary>
<br/>
<img src="docs/readme/debate-list.png" width="200"/> <img src="docs/readme/debate-room.png" width="200"/>
</details>

### 🔔 알림 · 마이페이지

> - 알림함: 새 추천 · 토론 개설 · 공지 알림, 알림 설정
> - 프로필 사진 · 닉네임 수정
> - 내 활동: 좋아요 · 저장 · 최근 본 콘텐츠, 내가 올린 · 투표한 토론
> - 취향 다시 고르기 (온보딩 답 수정)
> - 1:1 문의와 답변 확인
> - 회원 탈퇴 30일 유예: 기간 안에 다시 로그인하면 복구, 지나면 자동 삭제

<details>
<summary>미리보기</summary>
<br/>
<img src="docs/readme/notifications.png" width="200"/> <img src="docs/readme/mypage.png" width="200"/>
</details>

### 🛠 관리자 페이지

> - 대시보드: 가입 · 활동 통계, 추천 성과, 확인이 필요한 일
> - 콘텐츠 검수: AI 생성 글 승인 · 반려, 직접 등록 · 수정
> - 회원 관리, 신고 · 문의 처리
> - 공지 작성 · 예약 발행
> - AI 콘텐츠 생성 현황

<details>
<summary>미리보기</summary>
<br/>
<img src="docs/readme/admin-dashboard.png" width="820"/>
<img src="docs/readme/admin-review.png" width="820"/>
</details>

<br/>

## 🛠 기술 스택

| 분류 | 기술 |
| :--- | :--- |
| **Language** | <img src="https://img.shields.io/badge/TypeScript-3178C6?style=for-the-badge&logo=typescript&logoColor=white"/> <img src="https://img.shields.io/badge/Python_3.12-3776AB?style=for-the-badge&logo=python&logoColor=white"/> |
| **Frontend** | <img src="https://img.shields.io/badge/Next.js_16-000000?style=for-the-badge&logo=nextdotjs&logoColor=white"/> <img src="https://img.shields.io/badge/React_19-20232A?style=for-the-badge&logo=react&logoColor=61DAFB"/> <img src="https://img.shields.io/badge/Tailwind_CSS_4-06B6D4?style=for-the-badge&logo=tailwindcss&logoColor=white"/> |
| **Backend** | <img src="https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white"/> <img src="https://img.shields.io/badge/SQLAlchemy_2-D71F00?style=for-the-badge&logo=sqlalchemy&logoColor=white"/> <img src="https://img.shields.io/badge/Alembic-6BA81E?style=for-the-badge"/> <img src="https://img.shields.io/badge/Pydantic-E92063?style=for-the-badge&logo=pydantic&logoColor=white"/> <img src="https://img.shields.io/badge/pytest-0A9EDC?style=for-the-badge&logo=pytest&logoColor=white"/> |
| **Database** | <img src="https://img.shields.io/badge/PostgreSQL_17-4169E1?style=for-the-badge&logo=postgresql&logoColor=white"/> <img src="https://img.shields.io/badge/pgvector-336791?style=for-the-badge&logo=postgresql&logoColor=white"/> <img src="https://img.shields.io/badge/Redis-DC382D?style=for-the-badge&logo=redis&logoColor=white"/> |
| **AI · LLM** | <img src="https://img.shields.io/badge/OpenAI_API-412991?style=for-the-badge"/> <img src="https://img.shields.io/badge/LangGraph-1C3C3C?style=for-the-badge&logo=langgraph&logoColor=white"/> <img src="https://img.shields.io/badge/LangChain-1C3C3C?style=for-the-badge&logo=langchain&logoColor=white"/> <img src="https://img.shields.io/badge/MCP-000000?style=for-the-badge&logo=modelcontextprotocol&logoColor=white"/> |
| **Recommendation · Data** | <img src="https://img.shields.io/badge/NumPy-013243?style=for-the-badge&logo=numpy&logoColor=white"/> <img src="https://img.shields.io/badge/Jupyter-F37626?style=for-the-badge&logo=jupyter&logoColor=white"/> <img src="https://img.shields.io/badge/AniList_API-02A9FF?style=for-the-badge&logo=anilist&logoColor=white"/> <img src="https://img.shields.io/badge/MyAnimeList_Data-2E51A2?style=for-the-badge&logo=myanimelist&logoColor=white"/> |
| **Task Queue** | <img src="https://img.shields.io/badge/Celery_5.6-37814A?style=for-the-badge&logo=celery&logoColor=white"/> <img src="https://img.shields.io/badge/Flower-2E7D32?style=for-the-badge"/> |
| **Infra · Deploy** | <img src="https://img.shields.io/badge/AWS_Lightsail-FF9900?style=for-the-badge"/> <img src="https://img.shields.io/badge/Ubuntu-E95420?style=for-the-badge&logo=ubuntu&logoColor=white"/> <img src="https://img.shields.io/badge/Docker_Compose-2496ED?style=for-the-badge&logo=docker&logoColor=white"/> <img src="https://img.shields.io/badge/Caddy-1F88C0?style=for-the-badge&logo=caddy&logoColor=white"/> <img src="https://img.shields.io/badge/Vercel-000000?style=for-the-badge&logo=vercel&logoColor=white"/> |
| **Auth** | <img src="https://img.shields.io/badge/Kakao_Login-FFCD00?style=for-the-badge&logo=kakao&logoColor=000000"/> <img src="https://img.shields.io/badge/Naver_Login-03C75A?style=for-the-badge&logo=naver&logoColor=white"/> |
| **Collaboration** | <img src="https://img.shields.io/badge/Git-F05032?style=for-the-badge&logo=git&logoColor=white"/> <img src="https://img.shields.io/badge/GitHub-181717?style=for-the-badge&logo=github&logoColor=white"/> <img src="https://img.shields.io/badge/Figma-F24E1E?style=for-the-badge&logo=figma&logoColor=white"/> <img src="https://img.shields.io/badge/Notion-000000?style=for-the-badge&logo=notion&logoColor=white"/> <img src="https://img.shields.io/badge/Slack-4A154B?style=for-the-badge"/> |

<br/>

## 🏗 시스템 아키텍처

<p align="center">
  <img src="docs/readme/architecture.png" alt="me;nu 시스템 아키텍처"/>
</p>

### 하루 데이터 흐름

1. **수집**: 기간형 에이전트가 등록된 공식 사이트에서 새 행사 · 굿즈 · 발매 소식을 모으고, RAG 에이전트는 정보사전에서 아직 쓰지 않은 글감을 고릅니다.
2. **생성 · 자동 검수**: Celery 워커가 카드 이미지 · 문구 · 상세 글을 만들고, 독립 검수 에이전트가 통과 · 수정 · 보완 · 탈락을 판정합니다. 하루 비용 · 시도 상한 안에서만 돕니다.
3. **운영자 승인**: 통과한 글은 '검수 대기' 상태로 서비스 DB 에 들어가고, 관리자 화면에서 승인해야 공개됩니다.
4. **추천 계산 (매일 새벽)**: 추천 배치가 온보딩 취향과 전날까지의 행동 로그로 회원별 작품 선호도를 다시 계산해 피드 순위를 저장합니다.
5. **피드 · 행동 로그**: 앱이 순위대로 카드를 보여 주고 노출 · 머문 시간 · 읽은 깊이 · 반응을 서버로 보내, 다음 날 계산에 반영합니다.
6. **알림 · 정리**: 예약 작업이 추천 알림 · 토론 마감 · 공지 예약 발행 · 탈퇴 회원 삭제를 처리합니다.

<br/>

## 🧠 핵심 기술

### 1. 🎯 2단계 하이브리드 추천

<p align="center">
  <img src="docs/readme/recommendation.png" alt="2단계 하이브리드 추천 구조"/>
</p>

| 단계 | 하는 일 |
| :--- | :--- |
| 1단계 작품 선호도 | 콘텐츠 기반 (작품 정보 코사인 유사도) · 협업 필터링 (AniList 커뮤니티 추천) · 취향 칩 매칭을 가중 합해 모든 작품에 점수 |
| 2단계 피드 랭킹 | 작품 선호도 · 콘텐츠 유형 취향 · 최신성 (시간 감쇠) 으로 글을 줄 세운 뒤 Top-K, 같은 유형 연속 금지 · 재노출 간격 제어 |
| 피드백 | 명시적 신호 (저장 · 좋아요 · 더 볼래요 / 그만 볼래요) 와 암묵적 신호 (머문 시간 · 읽은 깊이 · 노출 후 이탈) 를 매일 배치에 반영 |

**채점기부터 만들고, 실험으로 고르기**

- MyAnimeList 공개 시청 기록 48,063명 표본으로 "마지막에 다 본 작품" 을 맞히는 시험 (시리즈 Hit@10)
- 설정값은 연습 5,000명으로만 고르고, 실전 16,357명으로 채점. 고르는 기준은 결과를 보기 전에 정함
- 메인 · 보조 지표가 같이 오르고 연습 · 실전이 같은 방향일 때만 채택 → **41회 실험 중 21개 채택**

| 단계 | 추가한 것 | 시리즈 Hit@10 |
| :--- | :--- | ---: |
| β0.1 | 처음 규칙 (다음 편 + 장르 취향) | 10.08% |
| β0.2 | AniList 태그 취향 + 최근 인기 | 25.18% |
| β0.3 | 같이 본 작품 (Apriori 신뢰도) 조합 | 27.53% |
| β0.4 | 협업 필터링 EASE | 31.29% |
| β0.5 | 가중치 최적화 | **33.07%** |
| 비교 | 인기순 | 6.13% |

- **신작 콜드 스타트**: 시청 기록이 없는 신작은 적중률이 16.73% 로 반토막 → 비슷한 기존 작품의 점수 빌려 오기 · 제작진 · 성우 특징 · 시청 패턴 학습으로 **32.84%** 까지 회복 ([트러블슈팅 1](#1-신작에는-시청-기록이-없다--추천-콜드-스타트))
- **실서비스 개선 (V1.1 → V1.5)**: 취향 칩 매칭 · 추천 이유 → 지나친 글 재노출 간격 → Q3 유형 순위 반영 · 같은 유형 연속 금지 → 머문 시간으로 '봤다' 판정 → 베타 피드백 반영 (고른 작품과 비슷한 작품 위주 · 본 글 다시 안 띄우기)

자세한 실험 과정은 [추천 모델 실험 기록](model/EXPERIMENTS.md) 에 있습니다.

### 2. 🤖 AI 콘텐츠 생성 파이프라인

|  | 기간형 `ani_me;nu` | RAG형 `ani_rag` |
| :--- | :--- | :--- |
| 다루는 글 | 행사 · 팝업 · 굿즈 · 발매 소식 | 작품 가이드 · 캐릭터 · 인물 · 음악처럼 오래 쓰는 정보 |
| 자료 | 등록된 공식 출처에서 새 글 수집 | MCP 로 모은 사실 근거를 RAG 에 쌓고, 새 후보를 근거와 대조 |
| 흐름 | 수집 → 종료일 · 중복 · 작품 확인 → 생성 → 독립 검수 | 근거 대조 점수 통과 → 생성 → 주장 · 인용 근거 확인 → 독립 검수 |

- **생성과 검수 분리**: 콘텐츠를 만든 에이전트와 다른 검수 에이전트가 판단하고, 결과는 통과 · 수정 반려 (최대 3회 재생성) · 자료 보완 · 사람 확인 · 탈락으로 나눠 다음 작업자에게 넘김
- **RAG 사실 대조**: 작품 · 캐릭터 · 인물 · 음악 사실 근거를 OpenAI 임베딩 (text-embedding-3-small, 1024차원) 으로 pgvector 에 색인 → 후보 내용을 근거와 대조해 기준 점수를 넘을 때만 생성 → 생성된 주장마다 인용 근거로 뒷받침되는지 다시 확인
- **카드 이미지와 문구 분리**: 카드 이미지는 글자 없이 생성하고, 문구는 화면에서 HTML 로 얹음
- **Celery 로 매일 자동 운영**: 수집 · 생성 · 검수 워커를 나누고 전용 작업 DB 에 시도 · 비용을 기록, 하루 비용 · 시도 상한으로 지출 관리, Flower 로 모니터링, systemd 타이머로 매일 예약
- **사람이 마지막 확인**: 자동 검수를 통과한 글도 '검수 대기' 로 들어가고, 운영자가 관리자 화면에서 승인해야 공개

<details>
<summary>에이전트 전체 흐름도</summary>
<br/>
<img src="docs/agent_architecture.png" alt="me;nu 에이전트 전체 흐름" width="760"/>
</details>

### 3. 💬 근거 기반 AI 챗봇

> 질문 → **① 질문 종류 나누기** → **② 자료 찾기** (정보사전 · 서비스 글 · 내 기록) → **③ LLM 에 규칙 + 자료 + 질문 전달** → **④ 답 · 근거 저장** → 화면

- LLM 만 붙이면 성우 · 화수 · 방영일 같은 작품 사실을 틀리고, 최신작 · 서비스 글 · 회원 기록을 모름 → 직접 찾은 자료만 근거로 넘기고 LLM 이 혼자 말해도 되는 범위를 규칙으로 제한
- 답은 요청과 분리된 백그라운드 작업으로 만들고, 화면은 작업 번호로 결과를 조회 (LLM 응답을 기다리는 동안 요청을 붙잡지 않음)
- 같은 질문이 두 번 전송되면 한 번만 처리 (clientMessageId)
- 하루 질문 한도 (한 사람 · 서비스 전체) 를 회원 행 잠금으로 세서 동시에 여러 번 보내도 초과하지 않음, 답마다 토큰 사용량 기록

### 4. ⚡ 실시간 토론: WebSocket 대신 SSE

| 후보 | 판단 |
| :--- | :--- |
| WebSocket | 세션 · CSRF · 입력 검증 · 재연결 복구를 소켓용으로 다시 만들어야 함 |
| Socket.IO (Node.js) | 서버와 언어가 하나 더 생기고, 같은 서버 자원을 나눠 써야 함 |
| 외부 실시간 서비스 | 채팅 내용이 외부 업체로 나가 개인정보 처리위탁 · 국외 이전 검토 필요 |
| 짧은 주기 폴링 | 수 초 지연, 요청 폭증 |
| **SSE + 일반 POST (채택)** | 기존 세션 · CSRF · 오류 형식 · 입력 검증을 그대로 사용, 끊기면 `Last-Event-ID` 로 놓친 메시지 복구, HTTP/2 에서 스트림과 POST 가 같은 연결이라 체감 지연 차이 없음 |

- 사람이 손으로 치는 채팅 (초당 몇 개) 에는 SSE 로 충분하다고 판단
- 20초 하트비트, 회원당 스트림 수 제한, 채팅 10초에 5개 제한
- 투표 기간 · 개설 표 수 · 토론 시간 · 투표권 수는 모두 설정값으로 분리

자세한 비교는 [토론방 백엔드 설계](docs/DEBATE_BACKEND_DESIGN_2026-11-19.md) 에 있습니다.

<br/>

## ⚠️ 트러블슈팅

### 1. 신작에는 시청 기록이 없다 — 추천 콜드 스타트

- **문제**: 신작의 같이 본 기록을 지우고 시험하자 적중률이 33.06% → 16.73% 로 반토막, 처음 보는 IP 는 17.23% → 4.14% 로 4분의 1. 서비스가 주로 다루는 최신작의 실제 상황
- **원인**: 점수가 같이 본 기록 (협업 필터링) 에 크게 기대고 있어, 기록이 없는 신작에서는 그 신호가 사라짐
- **해결**: 작품 특징 (AniList 태그 · 커뮤니티 추천) 이 비슷한 기존 작품의 점수를 빌려 오기 → 제작진 · 성우 특징 추가 → 시청 패턴 학습으로 이웃 작품 찾기
- **결과**: 16.73% → 30.12% → **32.84%**. 기록이 다 있을 때 (33.10%) 와 거의 같은 수준으로 회복

### 2. 원본 데이터를 서버에 둘 수 없다 — 통계 문맥 파일

- **문제**: 추천 계산에 AniList · MyAnimeList 원본이 필요하지만, AniList 유저 표본은 이용 허락 조건상 원본을 PC 한 대에만 두고 공유 · 공개할 수 없음. 원본으로 계산을 켜면 준비 약 90초 · 최대 메모리 약 1.6GB
- **해결**: 원본이 있는 PC 에서 작품끼리의 통계 (같이 본 횟수 · 유사도 · 작품 특징 · 날짜별 인기 합계) 만 담은 파일을 만들고, 저장 전에 유저 단위 자료가 없는지 검사. 서버는 이 파일만으로 계산
- **결과**: 준비 약 90초 → 약 5초, 최대 메모리 약 1.6GB → 약 0.9GB. 시험 DB 18명의 추천 1,078개가 순서 · 점수 · 이유까지 원본 계산과 일치

### 3. 오류 한 번에 하루 생성이 통째로 멈췄다 — LLM 비용 장부

- **문제**: RAG 생성 중 OpenAI 429 (크레딧 소진) 한 번 뒤로 그날 생성이 전부 멈추고, 다음 날부터 생성 0건
- **원인**: 오류 경로에서 비용 장부에 모델 이름 대신 모델 객체가 기록돼 결과 파일 저장이 실패 → 비용을 모르는 시도가 생기자 안전장치가 그날 작업 전체를 정지. 성공 경로는 정상이라 오류가 날 때만 드러남
- **해결**: 오류 경로에서도 모델 이름을 기록하도록 수정, 실패한 시도는 작업 DB 기록 · 사용량과 맞춰 본 뒤 닫고 다음 글감으로 진행, 비용을 모르면 아는 금액 + 예비금으로 계산, 하루 비용 $2 · 시도 40회 · 유료 실패 3회 상한을 그날 계획에 고정
- **결과**: 실패한 시도 하나가 하루 전체를 멈추지 않고, 최악의 경우에도 하루 지출이 상한 안에서 마감

### 4. 아이폰 사파리에서만 생기는 화면 문제

- **문제**: ① 입력칸을 누르면 화면이 확대됨 ② 화면 끝을 넘겨 끌면 남색 틈이 보임 ③ 챗봇 시트를 끌면 뒤 화면이 같이 움직이고, 키보드가 떠 있으면 화면 전체가 튕김
- **원인**: 사파리는 16px 보다 작은 입력칸을 누르면 자동 확대, 끝을 넘겨 끌 때 드러나는 바깥을 body 바탕색 (템플릿의 옛 남색) 으로 칠함, 시트에서 시작한 끌기를 뒤 페이지 스크롤로 넘김
- **해결**: 터치 기기에서만 입력 글씨를 16px 로 (확대 자체를 막으면 갤럭시의 두 손가락 확대까지 막혀서 제외), body 바탕을 서비스 색으로, 채팅 화면만 끝 튕김 끄기, 시트에서 시작한 끌기는 대화 목록만 스크롤하고 시트가 떠 있는 동안 뒤 피드 스크롤 잠금
- **결과**: 처음 보이는 글씨 크기는 시안 그대로 두고 확대만 막음

<br/>

## 🗄 ERD

<p align="center">
  <img src="docs/readme/erd.png" alt="ERD" width="860"/>
</p>

서비스 DB 는 60개 표로, Alembic 마이그레이션으로 관리합니다. AI 생성 작업 DB (Celery) 와 정보사전 색인 DB (pgvector) 는 서비스 DB 와 따로 운영합니다.

| 영역 | 주요 표 |
| :--- | :--- |
| 회원 · 인증 | `user_account` · `auth_session` · `oauth_attempt` · `consent_history` · `user_profile_image` |
| 관심 분야 · 취향 | `tap` (관심 분야) · `tap_entity` (고른 작품) · `tap_preference_tag` (칩) · `tap_consumption_type` (콘텐츠 유형) · `onboarding_answers` |
| 작품 · 콘텐츠 | `entity` · `entity_tag` · `content` · `content_slide` · `content_source` · `content_entity_link` · `draft` |
| 반응 · 로그 | `content_reaction` · `saved_item` · `user_event` · `search_log` |
| 추천 | `recommendation_round` (하루 계산) · `recommendation_item` (회원별 순위 · 점수 · 이유) |
| AI 챗봇 | `chat_session` · `chat_message` · `chat_fact_cache` · `chat_unanswered_question` |
| 토론 | `debate` · `debate_side` · `debate_vote` · `debate_vote_ticket` · `debate_member` · `debate_message` |
| 알림 · 운영 | `notification` · `notification_setting` · `notice` · `content_report` · `inquiry` · `inquiry_answer` · `admin_account` · `admin_action_log` |
| 생성 · 검수 기록 | `agent_run` · `agent_run_step` · `agent_run_source` · `judgment_log` |

<br/>

## 🔌 주요 API

기본 경로는 `/api/v1` 이고, 전체 97개 API 는 로컬 실행 후 `/docs` (Swagger UI) 에서 볼 수 있습니다.

| 구분 | Endpoint | 설명 |
| :--- | :--- | :--- |
| 인증 | `POST /auth/login/{provider}` | 카카오 · 네이버 로그인 시작 |
| 인증 | `GET /auth/login/{provider}/callback` | 로그인 콜백 · 세션 발급 |
| 인증 | `GET /auth/session` | 현재 세션 · 온보딩 상태 조회 |
| 온보딩 | `GET /onboarding/works` | 작품 검색 (Q1) |
| 온보딩 | `POST /onboarding/preference-options` | 장르 · 소재 칩과 작품 힌트 (Q2) |
| 온보딩 | `POST /onboarding/complete` | 온보딩 완료 |
| 피드 | `GET /topics/{topicId}/feed` | 맞춤 콘텐츠 피드 |
| 검색 | `GET /topics/{topicId}/search` | 작품 이름으로 콘텐츠 검색 |
| 콘텐츠 | `GET /contents/{contentId}` | 콘텐츠 상세 |
| 콘텐츠 | `PUT /contents/{contentId}/like` · `bookmark` · `preference` | 좋아요 · 저장 · 더 볼래요 / 그만 볼래요 |
| 로그 | `POST /users/me/activity-events` | 행동 로그 (노출 · 머문 시간 · 읽은 깊이) |
| 챗봇 | `POST /chat/sessions` | 대화 시작 |
| 챗봇 | `POST /chat/sessions/{sessionId}/messages` | 질문 보내기 (답 작업 번호 반환) |
| 챗봇 | `GET /chat/jobs/{jobId}` | 답 상태 · 결과 조회 |
| 토론 | `POST /debates` | 토론 주제 올리기 |
| 토론 | `PUT /debates/{debateId}/vote` | 개설 투표 |
| 토론 | `PUT /debates/{debateId}/side` | 진영 고르기 · 바꾸기 |
| 토론 | `POST /debates/{debateId}/messages` | 채팅 보내기 |
| 토론 | `GET /debates/{debateId}/stream` | 실시간 스트림 (SSE) |
| 마이 | `GET /users/me/notifications` | 알림 목록 |
| 마이 | `PUT /me/taste` | 취향 다시 고르기 |
| 마이 | `PUT /users/me/profile-image` | 프로필 사진 올리기 · 바꾸기 |
| 마이 | `DELETE /users/me` | 회원 탈퇴 요청 (30일 유예) |
| 관리자 | `GET /admin/dashboard` | 대시보드 |
| 관리자 | `POST /admin/contents/{contentId}/review` | 콘텐츠 검수 (승인 · 반려) |
| 관리자 | `POST /admin/reports/{reportId}/actions` | 신고 처리 |
| 관리자 | `POST /admin/notices` | 공지 작성 · 예약 |

<br/>

## 📂 프로젝트 구조

```text
me-and-nu/
├── frontend/          # Next.js 서비스 화면 (app/pivot) · 관리자 화면 (app/admin)
├── backend/           # FastAPI API 서버 · SQLAlchemy 모델 · Alembic 마이그레이션 · 테스트
├── model/             # 추천 알고리즘 (algo) · 매일 추천 배치 (scripts) · 실험 기록
├── agents/
│   ├── ani_me;nu/     # 기간형 콘텐츠 생성 에이전트 (LangGraph)
│   ├── ani_rag/       # RAG형 콘텐츠 생성 에이전트 · 독립 검수
│   └── rag_local/     # 정보사전 RAG 실험 (보관용)
├── worker/            # Celery 워커 · Beat · Flower (수집 · 생성 · 검수 작업)
├── catalog/           # 작품 사전 (한글 제목 · 별칭)
├── deploy/            # 운영 · 테스트 서버 배포 도구, systemd 타이머
├── docs/              # 설계 · 운영 문서
└── compose.*.yaml     # 환경별 Docker Compose 설정
```

<br/>

## 📎 문서

- [로컬 개발 · 실행 안내](docs/LOCAL_SETUP.md)
- [에이전트 구조](docs/AGENT_ARCHITECTURE.md) · [챗봇 구조 · 정책](docs/CHATBOT_DESIGN_AND_POLICY.md) · [토론방 백엔드 설계](docs/DEBATE_BACKEND_DESIGN_2026-11-19.md)
- [추천 모델 실험 기록](model/EXPERIMENTS.md) · [배포 안내](deploy/README.md) · [Celery 작업 큐](worker/README.md)

## 📜 데이터 출처

- 작품 정보 · 태그 · 커뮤니티 추천 · 제작진 · 성우: Data from [AniList](https://anilist.co)
- 추천 오프라인 실험: MyAnimeList 공개 시청 기록 데이터
- AI 가 만든 콘텐츠에는 글마다 출처와 AI 활용 생성 안내를 표시합니다.
