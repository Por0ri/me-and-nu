"""영화 한 편 모으기. 판 0.1

재료 모으기 → 거르기 → 통과하면 이미지. 포스터를 못 받으면 거른다.
걸린 시간 · 호스트별 요청 수 · 모델 비용은 이미지 받기까지 포함해서 잰다.
"""

import time

from .config import get_settings
from .material import check, fetch_material_by_id
from .models import Collected, Kind
from .sources import http
from .sources.images import collect_images
from .sources.tmdb import TmdbError


def collect_one(tmdb_id: int, kind: Kind, fallback_title: str = "") -> Collected:
    began = time.monotonic()
    material, images, passed, reason, usd = None, [], False, None, 0.0
    with http.count_requests() as counts:
        try:
            material = fetch_material_by_id(tmdb_id, kind, fallback_title)
            passed, reason = check(material, kind)
            if passed:
                images, usd = collect_images(tmdb_id, get_settings().image_dir)
                if not any(i.image_kind == "poster" and i.local_path for i in images):
                    passed, reason = False, "포스터가 없다"
        except TmdbError as e:
            passed, reason = False, f"TMDB 오류: {e}"
    return Collected(kind=kind, tmdb_id=tmdb_id,
                     title=(material.title if material else fallback_title) or str(tmdb_id),
                     material=material, images=images, passed=passed, reject_reason=reason or None,
                     elapsed_sec=round(time.monotonic() - began, 1), requests_by_host=dict(counts),
                     llm_usd=round(usd, 5))
