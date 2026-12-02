# 영화 카드뉴스 콘텐츠 에이전트 (movie-menu-agent)

영화 한 편의 재료를 모아 카드뉴스(3~10장)와 상세 콘텐츠를 만드는 에이전트예요. 유형은 정보 전달과 리뷰 두 가지예요.
애니 에이전트(`agents/ani_me;nu`)의 수집 → 생성 → 검수 구조를 영화에 옮기고 있어요. 애니 폴더는 고치지 않아요.

지금은 1단계(재료 모으기)까지 있어요.

## 1단계가 하는 일

1. 영화를 고른다: 제목·연도·감독으로 찾거나, 유형에 맞는 영화를 무작위로 뽑는다.
2. 재료를 모은다: TMDB → Wikidata → 씨네21 영화 페이지 → 한국어 위키 → 씨네21 기사 → (한국어 재료가 1,500자보다 적으면) 영어 위키.
3. 거른다: 성인물, 제외 갈래(다큐멘터리·가족·애니메이션·TV 영화), 한국 극장 개봉일 범위 밖, 줄거리와 주변 이야기가 둘 다 없음, 감독과 갈래가 둘 다 없음.
4. 통과하면 TMDB 포스터 한 장과 스틸컷(가로 1280px 이상, 최대 10장)을 `data/images/<TMDB 번호>/`에 원본으로 받는다. 포스터가 없으면 거른다.
   같은 그림은 한 번만 쓴다. 크기만 다른 그림은 코드가 거르고, 배치만 바꾼 홍보 그림과 포스터에서 글자만 뺀 그림은 gpt-6-luna가 작은 그림을 보고 거른다(요청 1회).
5. PostgreSQL 영화 전용 데이터베이스(`menu_movie_agent`)에 저장한다.

| 유형 | 한국 극장 개봉일 범위 | 무작위 뽑기 |
|---|---|---|
| 리뷰 | 1990-01-01 ~ 오늘 | 투표 50개 이상 |
| 정보 전달 | 2026-01-01 ~ 2026-12-31 (개봉 예정작, 재개봉작 포함) | 인기순 |

외부 사이트에는 같은 곳에 한 번에 요청 하나만, 1초 간격으로 보내요. 씨네21은 robots.txt 규칙을 지켜요.

## 준비

```bash
cd "agents/movie_me;nu"
uv venv --python 3.12
uv pip install -e .
```

PostgreSQL이 꺼져 있으면 켜고, 처음 한 번만 데이터베이스를 만들어요. 클라우드 작업 공간은 다시 켜질 때마다 PostgreSQL이 꺼지니 그때마다 첫 줄을 다시 실행해요.

```bash
pg_ctlcluster 16 main start
su postgres -c "createuser -s $(whoami)"
createdb menu_movie_agent
```

설정은 환경 변수나 이 폴더의 `.env`에 적어요. `.env`는 저장소에 올라가지 않아요.

| 이름 | 뜻 | 기본값 |
|---|---|---|
| `MOVIE_MENU_TMDB_TOKEN` | TMDB 읽기용 토큰(API 읽기 액세스 토큰). 요청 머리글에 담아 보내요 | 비어 있음 |
| `MOVIE_MENU_DATABASE_URL` | PostgreSQL 주소 | `postgresql:///menu_movie_agent` |
| `MOVIE_MENU_IMAGE_DIR` | 이미지 폴더 | `data/images` |
| `OPENAI_API_KEY` | OpenAI 키. 1단계는 같은 그림 확인에 쓰고, 2단계는 생성에 써요. 비어 있으면 같은 그림 확인을 건너뛰어요 | 비어 있음 |

클라우드 작업 공간에서는 TMDB · OpenAI 키를 환경 설정의 네트워크 비밀값으로 저장해 두면 중계 장치가 요청에 붙여 줘요. TMDB 토큰은 비워 둬도 되고, OpenAI 키는 `OPENAI_API_KEY=proxy-injected`처럼 아무 값이나 넣어 두면 돼요(중계 장치가 진짜 키로 바꿔요).

## 실행

```bash
.venv/bin/movie-menu init-db
.venv/bin/movie-menu collect --kind review --title "괴물:2006:봉준호" --random 2
.venv/bin/movie-menu collect --kind info --random 2
.venv/bin/movie-menu report --last 5
.venv/bin/movie-menu contents
```

- `--title`은 `제목:연도:감독` 꼴이에요. 연도와 감독은 비워도 돼요. 여러 번 쓸 수 있어요.
- 무작위 뽑기는 이미 모은 영화를 빼고 뽑아요.
- `report`는 영화마다 출처별 재료 글자 수, 거른 이유, 포스터·스틸컷 수, 걸린 시간, 요청 수를 보여 줘요. `--markdown`을 붙이면 마크다운 표로 찍어요.
- `contents`는 저장된 콘텐츠 목록을 보여 줘요. 생성(2단계) 코드는 아직 저장소에 없고, 지금 들어 있는 콘텐츠는 시험 코드로 만든 것을 옮긴 거예요.

## 표

| 표 | 키 | 담는 것 |
|---|---|---|
| `movie_materials` | TMDB 번호 + 유형 | 재료(JSONB), 통과 여부, 거른 이유, 걸린 시간, 호스트별 요청 수 |
| `movie_images` | TMDB 번호 + 이미지 경로 | 포스터·스틸컷 정보와 내려받은 파일 위치 |
| `movie_contents` | 번호 | 만든 콘텐츠 한 편: 상세 콘텐츠, 문단 계획, 검수 기록, 요청 수, 비용, 시간, 프롬프트 판 |
| `movie_content_cards` | 콘텐츠 번호 + 쪽 | 카드 한 장: 제목, 본문, 깔린 이미지 경로, 그린 카드 PNG |

## 예전 코드

재료 모으기·거르기·뽑기는 `chore/movie-agent` 브랜치 `agent/movie/movie_info_agent.py`(V3.7)의 3067~4045줄을 옮겼어요. 시리즈 용어집은 뺐어요.
