"""TMDB 포스터 · 스틸컷 고르기와 내려받기. 판 0.2

- 포스터 한 장: 한국어판 → 글자 없는 판 → 영어판 순서로 찾는다.
- 스틸컷(TMDB backdrops): 가로 1280px 이상만, 최대 10장. 글자 없는 판을 먼저 채우고, 모자라면 한국어판 · 영어판.
  같은 언어 안에서는 TMDB 투표 점수가 높은 것, 같으면 가로가 큰 것을 먼저 쓴다.
- 같은 그림은 두 번 쓰지 않는다. TMDB에는 같은 홍보 그림이 크기 · 여백 · 인물 배치만 바꿔 여러 장 올라와 있다.
  1) 코드: 그림을 16×16 밝기 무늬로 줄여 비교한다. 다른 칸이 20개 이하이면 크기만 다른 같은 그림으로 보고 뺀다.
  2) 모델: 포스터와 남은 후보를 작은 그림(가로 384px, 낮은 해상도)으로 한 번에 보여 주고, 같은 사진이나
     같은 홍보 그림을 자르거나 배치만 바꾼 것끼리 묶게 한다. 묶음마다 앞 순서 하나만 남긴다.
     포스터와 묶인 스틸컷은 모두 뺀다(포스터에서 글자만 뺀 판이 스틸컷으로 올라와 있다). 요청 1회.
     판 0.2: 포스터도 같이 보여 준다. 판 0.1은 스틸컷끼리만 비교해서 아메리칸 뷰티의 표지와 2번 카드가 같은 그림이었다.
     OpenAI 키가 없거나 요청이 실패하면 1)까지만 한다.
  모델이 몇 장을 빼도 10장을 채우도록 후보를 14장까지 받아 두고, 빠진 파일은 지운다.
- data/images/<TMDB 번호>/에 원본 크기 그대로 받는다. 카드 크기로 자르는 건 2단계에서 한다.
- 이미 받은 파일이 있으면 다시 받지 않는다. 받은 뒤 그림 파일로 열리는지 확인한다.
씨네21 기사 사진은 쓰지 않는다.
"""

import base64
import io
import logging
from pathlib import Path

from PIL import Image
from pydantic import BaseModel, Field

from ..config import MODEL_RATES, get_settings
from ..models import MovieImage
from . import http
from .tmdb import movie_images

log = logging.getLogger(__name__)

IMAGE_BASE = "https://image.tmdb.org/t/p/original"
POSTER_LANGS = ("ko", None, "en")
STILL_LANGS = (None, "ko", "en")
STILL_MIN_WIDTH = 1280
STILL_MAX = 10
STILL_CANDIDATES = 14
DHASH_SIZE = 16
DHASH_SAME = 20               # 256칸 중 다른 칸이 이 수 이하이면 같은 그림
THUMB_WIDTH = 384

SAME_PICTURE_PROMPT = """
아래 그림들은 한 영화의 포스터와 스틸컷 후보다. 번호는 그림 앞에 적힌 순서다(1부터). 1번은 포스터다.
같은 사진이거나, 같은 홍보 그림을 자르거나 늘리거나 인물 배치 · 여백만 바꾼 것끼리 묶는다.
포스터에서 글자만 빼거나 일부만 잘라 낸 스틸컷은 1번과 묶는다.
같은 인물이 나와도 다른 장면 · 다른 촬영이면 묶지 않는다. 같은 그림이 없으면 groups를 비운다.
""".strip()


class SamePictureGroups(BaseModel):
    groups: list[list[int]] = Field(default_factory=list,
                                    description="같은 그림끼리 묶은 번호. 혼자인 그림은 넣지 않는다")


def _order(rows: list[dict], langs: tuple) -> list[dict]:
    out = []
    for lang in langs:
        same = [r for r in rows if r.get("iso_639_1") == lang]
        same.sort(key=lambda r: (r.get("vote_average") or 0, r.get("width") or 0), reverse=True)
        out += same
    return out


def _image(kind: str, r: dict) -> MovieImage:
    return MovieImage(image_kind=kind, file_path=r["file_path"], language=r.get("iso_639_1"),
                      width=r.get("width") or 0, height=r.get("height") or 0,
                      vote_average=r.get("vote_average"), source_url=IMAGE_BASE + r["file_path"])


def choose(data: dict) -> tuple[MovieImage | None, list[MovieImage]]:
    """TMDB 이미지 목록에서 포스터 한 장과 스틸컷 후보(쓸 차례대로)를 고른다. 내려받지는 않는다."""
    posters = _order(data.get("posters", []), POSTER_LANGS)
    stills = _order([r for r in data.get("backdrops", []) if (r.get("width") or 0) >= STILL_MIN_WIDTH],
                    STILL_LANGS)
    return (_image("poster", posters[0]) if posters else None), [_image("still", r) for r in stills]


def _file_name(img: MovieImage) -> str:
    stem, suffix = Path(img.file_path).stem, Path(img.file_path).suffix or ".jpg"
    lang = img.language or "none"
    return f"poster_{lang}{suffix}" if img.image_kind == "poster" else f"still_{lang}_{stem}{suffix}"


def _download(img: MovieImage, path: Path) -> bool:
    if path.exists():
        return True
    r = http.get(img.source_url, timeout=60)
    if r is None:
        return False
    try:
        with Image.open(io.BytesIO(r.content)) as im:
            im.verify()
    except Exception:
        return False
    path.write_bytes(r.content)
    return True


def dhash(path: Path) -> int:
    """그림을 (DHASH_SIZE+1)×DHASH_SIZE 밝기로 줄여, 이웃한 칸끼리 어느 쪽이 밝은지를 비트로 적는다."""
    with Image.open(path) as im:
        g = im.convert("L").resize((DHASH_SIZE + 1, DHASH_SIZE), Image.LANCZOS)
    px = g.load()
    bits = 0
    for y in range(DHASH_SIZE):
        for x in range(DHASH_SIZE):
            bits = (bits << 1) | (px[x, y] > px[x + 1, y])
    return bits


def _thumb(path: Path) -> str:
    with Image.open(path) as im:
        im = im.convert("RGB")
        im = im.resize((THUMB_WIDTH, max(1, round(im.height * THUMB_WIDTH / im.width))))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode()


def same_picture_groups(paths: list[Path]) -> tuple[list[list[int]], float]:
    """모델에게 같은 그림 묶음을 묻는다. paths[0]은 포스터다. 번호는 1부터. 키가 없거나 실패하면 빈 묶음, 비용 0."""
    s = get_settings()
    if len(paths) < 2 or not s.openai_api_key:
        return [], 0.0
    try:
        from openai import OpenAI

        content: list[dict] = [{"type": "input_text", "text": SAME_PICTURE_PROMPT}]
        for k, p in enumerate(paths, 1):
            content += [{"type": "input_text", "text": f"그림 {k}"},
                        {"type": "input_image", "image_url": f"data:image/jpeg;base64,{_thumb(p)}",
                         "detail": "low"}]
        http.count("api.openai.com")
        r = OpenAI(api_key=s.openai_api_key).responses.parse(
            model=s.vision_model, reasoning={"effort": "low"},
            input=[{"role": "user", "content": content}], text_format=SamePictureGroups)
    except Exception as e:
        log.warning("[이미지] 같은 그림 확인 실패, 코드로 거른 결과만 쓴다: %s: %s", type(e).__name__, e)
        return [], 0.0
    rates = MODEL_RATES.get(s.vision_model, {"input": 0.0, "output": 0.0})
    usd = (r.usage.input_tokens * rates["input"] + r.usage.output_tokens * rates["output"]) / 1_000_000
    return r.output_parsed.groups, usd


def collect_images(tmdb_id: int, image_dir: Path) -> tuple[list[MovieImage], float]:
    """포스터 한 장과 서로 다른 스틸컷을 최대 10장 받는다. (이미지 목록, 모델 비용 달러)를 돌려준다."""
    folder = image_dir / str(tmdb_id)
    folder.mkdir(parents=True, exist_ok=True)
    poster, stills = choose(movie_images(tmdb_id))
    out: list[MovieImage] = []
    if poster:
        path = folder / _file_name(poster)
        out.append(poster.model_copy(update={"local_path": str(path) if _download(poster, path) else None}))

    # 1) 코드로 거르기: 후보를 차례로 받으며 크기만 다른 같은 그림을 뺀다
    kept: list[tuple[MovieImage, Path, int]] = []
    for img in stills:
        if len(kept) >= STILL_CANDIDATES:
            break
        path = folder / _file_name(img)
        if not _download(img, path):
            continue
        h = dhash(path)
        if any(bin(h ^ other).count("1") <= DHASH_SAME for _, _, other in kept):
            path.unlink(missing_ok=True)
            continue
        kept.append((img, path, h))

    # 2) 모델로 거르기: 포스터와 같은 그림, 배치 · 여백만 바꾼 같은 홍보 그림을 뺀다
    #    번호 1은 포스터, 2부터가 kept[0]부터다. 포스터가 없으면 스틸컷만 보여 주고 1부터가 kept[0]이다.
    poster_path = Path(out[0].local_path) if out and out[0].local_path else None
    shown = ([poster_path] if poster_path else []) + [p for _, p, _ in kept]
    shift = 2 if poster_path else 1
    groups, usd = same_picture_groups(shown)
    drop = set()
    for g in groups:
        g = sorted(set(g))
        if poster_path and 1 in g:
            drop |= {k - shift for k in g if k != 1}         # 포스터와 같은 그림은 모두 뺀다
        else:
            drop |= {k - shift for k in g[1:]}               # 앞 순서 하나만 남긴다
    drop = {i for i in drop if 0 <= i < len(kept)}
    final = [x for i, x in enumerate(kept) if i not in drop][:STILL_MAX]
    final_paths = {p for _, p, _ in final}
    for _, path, _ in kept:
        if path not in final_paths:
            path.unlink(missing_ok=True)
    out += [img.model_copy(update={"local_path": str(path)}) for img, path, _ in final]
    return out, usd
