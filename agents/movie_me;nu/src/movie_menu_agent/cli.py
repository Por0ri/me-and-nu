"""명령줄. 판 0.1

  movie-menu init-db
  movie-menu collect --kind review --title "괴물:2006:봉준호" --random 2
  movie-menu collect --kind info --random 2
  movie-menu report [--kind review] [--last 5] [--markdown]
  movie-menu contents
"""

import logging

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from . import storage
from .collect import collect_one
from .material import source_chars
from .models import KIND_LABEL, Material
from .picking import find_by_title, pick_random

app = typer.Typer(add_completion=False, help="영화 카드뉴스 콘텐츠 에이전트")
console = Console()
logging.basicConfig(level=logging.WARNING, format="%(message)s",
                    handlers=[RichHandler(console=console, show_path=False)])

KINDS = ("review", "info")


@app.command("init-db")
def init_db() -> None:
    """영화 전용 표 네 개를 만든다. 이미 있으면 그대로 둔다."""
    storage.init_db()
    console.print("표를 만들었어요: movie_materials, movie_images, movie_contents, movie_content_cards")


@app.command()
def collect(
    kind: str = typer.Option(..., "--kind", help="review(리뷰) 또는 info(정보 전달)"),
    title: list[str] = typer.Option([], "--title", help='"제목:연도:감독". 여러 번 쓸 수 있다'),
    random_n: int = typer.Option(0, "--random", help="무작위로 뽑을 편 수"),
    seed: int | None = typer.Option(None, "--seed", help="무작위 뽑기 씨앗값. 같은 값이면 같은 후보"),
) -> None:
    """영화를 모아 저장한다. 제목으로 찾은 영화 다음에 무작위로 뽑은 영화를 모은다."""
    if kind not in KINDS:
        raise typer.BadParameter("review 또는 info만 된다", param_hint="--kind")
    storage.init_db()
    targets: list[dict] = []
    for spec in title:
        hit = find_by_title(spec)
        if hit is None:
            console.print(f"[red]못 찾았어요[/red]: {spec}")
            continue
        targets.append(hit)
    if random_n:
        skip = storage.collected_ids(kind) | {t["id"] for t in targets}
        picked = pick_random(kind, random_n, seed=seed, exclude=skip)
        if len(picked) < random_n:
            console.print(f"[yellow]후보가 모자라 {len(picked)}편만 뽑았어요[/yellow]")
        targets += picked
    for i, t in enumerate(targets, 1):
        console.print(f"[{i}/{len(targets)}] {KIND_LABEL[kind]} · {t['title']}({t['year']}) · TMDB {t['id']}")
        c = collect_one(t["id"], kind, fallback_title=t["title"])
        storage.save(c)
        mark = "[green]통과[/green]" if c.passed else f"[red]거름[/red] {c.reject_reason}"
        console.print(f"    {mark} · {c.elapsed_sec}초 · 요청 {sum(c.requests_by_host.values())}회")


def _chars_text(material: dict | None, sep: str) -> str:
    if not material:
        return "-"
    chars = source_chars(Material.model_validate(material))
    return sep.join(f"{k} {v:,}" for k, v in chars.items()) + f"{sep}합계 {sum(chars.values()):,}"


def _requests_text(counts: dict, sep: str) -> str:
    return f"{sum(counts.values())}회 ({sep.join(f'{k} {v}' for k, v in sorted(counts.items()))})"


@app.command()
def report(
    kind: str | None = typer.Option(None, "--kind", help="review 또는 info만 보기"),
    last: int | None = typer.Option(None, "--last", help="최근 몇 편만 보기"),
    markdown: bool = typer.Option(False, "--markdown", help="마크다운 표로 찍기"),
) -> None:
    """모은 결과 표: 출처별 재료 글자 수 · 거른 이유 · 포스터 · 스틸컷 수 · 걸린 시간 · 요청 수."""
    rows = storage.load_rows(kind, last)
    heads = ["영화", "유형", "결과", "출처별 재료 글자 수", "포스터", "스틸컷", "걸린 시간", "요청 수"]

    def cells(r: dict, sep: str) -> list[str]:
        year = (r["material"] or {}).get("year") or ""
        return [f"{r['title']}({year}) · TMDB {r['tmdb_id']}", KIND_LABEL[r["kind"]],
                "통과" if r["passed"] else f"거름: {r['reject_reason']}",
                _chars_text(r["material"], sep), str(r["posters"]), str(r["stills"]),
                f"{r['elapsed_sec']:.1f}초", _requests_text(r["requests_by_host"] or {}, sep)]

    if markdown:
        print("| " + " | ".join(heads) + " |")
        print("|" + "---|" * len(heads))
        for r in rows:
            print("| " + " | ".join(cells(r, "<br>")) + " |")
        return
    table = Table(*heads, show_lines=True)
    for r in rows:
        table.add_row(*cells(r, "\n"))
    console.print(table)


@app.command()
def contents() -> None:
    """저장된 콘텐츠 목록: 영화 · 유형 · 통과 · 상세 글자 수 · 카드 수 · 요청 수 · 비용 · 시간."""
    table = Table("번호", "영화", "유형", "결과", "상세", "카드", "요청", "비용", "시간", "프롬프트")
    for r in storage.load_contents():
        table.add_row(str(r["id"]), r["title"], KIND_LABEL[r["kind"]], "통과" if r["passed"] else "통과 못 함",
                      f"{r['detail_chars']:,}자", f"{r['cards']}장 ({r['png_bytes'] / 1e6:.1f}MB)",
                      f"{r['calls']}회", f"${r['llm_usd']:.4f}", f"{r['elapsed_sec']:.0f}초", r["prompt_version"])
    console.print(table)


if __name__ == "__main__":
    app()
