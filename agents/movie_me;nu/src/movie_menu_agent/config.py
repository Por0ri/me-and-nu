"""설정. 판 0.1

환경 변수나 agents/movie_me;nu/.env에서 읽는다. OpenAI 키를 뺀 나머지는 이름 앞에 MOVIE_MENU_가 붙는다.
유형별 개봉일 범위와 거르는 갈래도 여기에 둔다.
"""

from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from .models import Kind

PACKAGE_ROOT = Path(__file__).resolve().parents[2]          # agents/movie_me;nu


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MOVIE_MENU_", env_file=PACKAGE_ROOT / ".env",
                                      extra="ignore")

    # TMDB 읽기용 토큰. 요청 머리글 Authorization: Bearer 로 보낸다.
    # 비어 있으면 머리글 없이 보낸다. 클라우드 작업 공간은 네트워크 중계가 저장된 키를 붙여 준다.
    tmdb_token: str = ""
    database_url: str = "postgresql:///menu_movie_agent"
    image_dir: Path = PACKAGE_ROOT / "data" / "images"
    openai_api_key: str = Field(default="", validation_alias="OPENAI_API_KEY")
    vision_model: str = "gpt-6-luna"     # 같은 그림 확인에 쓰는 모델
    # 위키백과는 누가 보내는지 밝히지 않은 요청을 막는다
    user_agent: str = "menu-movie-agent/0.1 ( menu-project@example.com )"
    host_gap_sec: float = 1.0          # 같은 곳에 요청을 보내는 최소 간격(초)
    timeout_sec: float = 20.0


@lru_cache
def get_settings() -> Settings:
    return Settings()


# 한국 극장 개봉일 범위. 끝이 None이면 오늘까지다.
KIND_RANGES: dict[Kind, tuple[str, str | None]] = {
    "review": ("1990-01-01", None),
    "info": ("2026-01-01", "2026-12-31"),
}


def kind_range(kind: Kind) -> tuple[str, str]:
    start, end = KIND_RANGES[kind]
    return start, end or date.today().isoformat()


# 모델 요율. 1M 토큰당 달러. 애니 에이전트(generation.py)와 같은 표
MODEL_RATES: dict[str, dict[str, float]] = {
    "gpt-6-luna": {"input": 0.10, "cached_input": 0.01, "output": 0.50},
}

# 이 갈래가 하나라도 붙으면 거른다. 성인물은 TMDB 표시로 따로 거른다.
EXCLUDE_GENRES = {"다큐멘터리", "가족", "애니메이션", "TV 영화"}
