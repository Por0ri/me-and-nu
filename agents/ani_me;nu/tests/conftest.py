from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from ani_menu_agent.agents.image import download
from ani_menu_agent.agents.image.agent import image_curator
from ani_menu_agent.config import get_settings
from ani_menu_agent.models import ContentPackage, ImageAsset, SourceEvidence


@pytest.fixture(autouse=True)
def isolate_agent_database(monkeypatch, tmp_path):
    """Use isolated SQLite only as a fast test adapter; never touch PostgreSQL data."""
    monkeypatch.setenv("ANI_MENU_DATABASE_URL", "")
    monkeypatch.setenv("ANI_MENU_DATABASE_PATH", str(tmp_path / "agent-test.sqlite3"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def offline_two_card_curator(monkeypatch):
    """Provide two distinct official visuals and run normal image curation offline."""
    art_root = "https://art.example"
    pngs = {}
    for name, color, center in [("first", "navy", 300), ("second", "maroon", 900)]:
        canvas = Image.new("RGB", (1400, 1100), color)
        ImageDraw.Draw(canvas).ellipse((center - 200, 200, center + 200, 600), fill="white")
        stream = BytesIO()
        canvas.save(stream, "PNG")
        pngs[f"{art_root}/{name}.png"] = stream.getvalue()

    def fetch_png(url, *_args):
        assert url in pngs, url
        return pngs[url], "image/png"

    monkeypatch.setattr(download, "_fetch_bytes", fetch_png)

    def curate(state):
        package = ContentPackage.model_validate(state["package"])
        assert len(package.menu_work_ids) == 1
        work_id = package.menu_work_ids[0]
        source = SourceEvidence(
            id=f"art-{work_id}", title="Official key visuals", publisher="Test studio",
            url=f"{art_root}/works/{work_id}", is_official=True,
            target_work_match=True, link_relationship_type="official_site",
        )
        package.images = [
            ImageAsset(
                id=f"art-{work_id}-{n}", url=url, source_url=source.url,
                official=True, provenance_source=source, menu_work_ids=[work_id],
                asset_kind="official_key_visual",
            )
            for n, url in enumerate(pngs)
        ]
        return image_curator({**state, "package": package.model_dump(mode="json")})

    return curate
