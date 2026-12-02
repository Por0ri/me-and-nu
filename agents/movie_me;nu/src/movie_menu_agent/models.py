"""데이터 모양. 판 0.1

Material은 예전 영화 정보 에이전트 V3.7의 것을 옮겼다. 시리즈 용어집 칸(series)만 뺐다.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Kind = Literal["review", "info"]
KIND_LABEL: dict[str, str] = {"review": "리뷰", "info": "정보 전달"}

Reception = Literal["호평이 많다", "평가가 갈린다", "혹평이 많다"]


class Material(BaseModel):
    tmdb_id: int | None = None
    title: str
    year: int | None = None
    director: str | None = None
    cast: list[str] = []
    genres: list[str] = []
    runtime_min: int | None = None
    rating: str | None = None
    release_date: str | None = None
    upcoming: bool = False              # 아직 개봉 안 한 영화인지
    rerelease: bool = False             # 옛날 영화가 다시 걸린 것인지 (한국 개봉 기록이 그 전에도 있다)
    late_kr: bool = False               # 해외에서 먼저 나오고 한국에는 몇 해 뒤 처음 걸렸다. 재개봉이 아니다
    first_release: str | None = None    # 처음 개봉일
    adult: bool = False
    collection_id: int | None = None    # TMDB 컬렉션 번호
    synopsis: str = ""
    director_past_works: list[str] = []   # 이 영화보다 앞에 만든 것. 제목(연도)
    director_later_works: list[str] = []  # 이 영화보다 뒤에 만든 것
    source_work: str | None = None
    context: str = ""                   # 주변 이야기. 출처 머리([씨네21 기사] · [한국어 위키] · [영어 위키])를 달아 잇는다
    context_source: str | None = None
    reception: Reception | None = None
    reception_source: str | None = None
    source_links: list[str] = []
    wikidata_id: str | None = None
    roles: dict[str, str] = {}          # 배우 한국어 이름 → 배역. 씨네21 영화 페이지 · 한국어 위키 출연 절에서
    screenplay: list[str] = []          # 각본 (Wikidata 한국어 레이블)
    music: list[str] = []               # 음악
    cinematography: list[str] = []      # 촬영
    editing: list[str] = []             # 편집
    filming_locations: list[str] = []   # 촬영지
    settings: list[str] = []            # 배경 장소
    cine21_synopsis: str = ""           # 씨네21 영화 페이지 시놉시스
    synopsis_extra: str = ""            # 한국어 위키 '줄거리' 절. 뒤 절반 문단(절정 · 결말)을 잘라냈다
    audience: str | None = None         # 관객 수 (씨네21)
    context_chars: dict[str, int] = {}  # 주변 이야기 출처별 글자 수


class MovieImage(BaseModel):
    image_kind: Literal["poster", "still"]
    file_path: str                      # TMDB 이미지 경로. 예: /abc.jpg
    language: str | None = None         # ko · en, 글자 없는 판은 None
    width: int
    height: int
    vote_average: float | None = None
    source_url: str                     # 원본 크기 주소
    local_path: str | None = None       # 내려받은 파일. 못 받았으면 None


class Collected(BaseModel):
    """영화 한 편을 모은 결과. 통과하지 못해도 남긴다."""
    kind: Kind
    tmdb_id: int | None = None
    title: str
    material: Material | None = None
    images: list[MovieImage] = []
    passed: bool
    reject_reason: str | None = None
    elapsed_sec: float
    requests_by_host: dict[str, int] = {}
    llm_usd: float = 0.0                # 모델 요청 비용(달러). 1단계는 같은 그림 확인 1회
    collected_at: datetime = Field(default_factory=datetime.now)
