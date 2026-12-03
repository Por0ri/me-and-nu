# similar_test — 고른 작품 밖 작품 취향: 인기 대신 '고른 작품과 닮은 정도' (EXPERIMENTS EXP-40, 11/30 베타 피드백)
#
# 왜: 프리렌만 고른 회원 (칩 13개) 피드의 다른 작품이 나루토 · 드래곤볼 · 블랙 클로버 (칩을 많이 걸치는 액션 소년만화).
#   인기 (0.3) 를 빼도 거의 같음 → 고른 작품과 결이 맞는 작품을 재는 몫을 넣음 (사용자 결정: 인기 빼고, 칩은 같이 섞음)
# 시험지: AniList 유저 표본 2026년 정답 (anilist_test, 6,760문제, 연습 30% · 실전 70%) · 신규 유저 흉내 (좋아하는 작품 1개 + 칩)
#   작품 순위 = 서비스 글 점수의 작품 몫과 같은 계산: 작품 취향 (고른 작품 1) + W_GENRE × 장르 · 소재 유사도, 동점은 작품 번호 순
#   (인기로 동점을 풀면 인기를 다시 넣는 셈). 채점은 시리즈 Hit@10 · NDCG@10 (본 작품 · 성인 · 방영 전 빼고 같은 시리즈 하나)
#   문맥 = 서버와 같은 모델 파일 (model/data/service_context.pkl.gz). 인기 · AniList 추천은 수집 시점 (2026-10) 값이라
#   정답 뒤 정보가 조금 섞임 (인기 쪽 지금 식에 유리, 추천 쪽 새 식에 유리. EXP-21 한계와 같음)
# 후보: 지금 (칩 + 0.3 × 인기) · 칩만 · 닮은 정도 종류 4 (추천만 · 추천 + 특징 0.5 · 추천 + 특징 1 · 특징만) × 비중 W_SIMILAR
#   (0.5 · 1 · 2 · 4 · 닮은 정도만). 장면 = 칩 장르 3 + 테마 3 (EXP-33 · 35 와 같음) · 장르 7 + 테마 6 (프리렌 회원처럼 많이)
# 채택 기준 (미리 정함, 11/30 사용자에게 보여 준 것):
#   ① 닮은 정도 종류는 연습 Hit@10 (장르 3 + 테마 3, 비중 5개 평균) 이 가장 높은 것
#   ② 그 종류에서 실전 Hit@10 · NDCG 가 지금 식보다 확실히 (우연일 확률 0.05 미만) 떨어지지 않고 연습도 떨어지지 않는 비중 중 가장 큰 것
#   ③ 베타 회원 15명 피드 앞 30장에 '고른 작품의 AniList 추천 작품' 글이 지금보다 늘어야 함 (피드 확인은 따로)
#   모든 비중이 떨어지면 숫자를 그대로 보여 주고 사용자와 정함. 장르 7 + 테마 6 장면은 같은 방향인지 확인용
#
#   python -m model.eval.similar_test [--users N]      (N 은 코드 확인용, 결과 숫자는 안 봄)

import sys
import time
from types import SimpleNamespace

import numpy as np

from model.algo import anime_ranker as ar
from model.algo import service
from model.eval import anilist_test as at
from model.eval import next_anime_test as t
from model.eval.new_anime_test import paired

KINDS = {"추천만": 0.0, "추천 + 특징 0.5": 0.5, "추천 + 특징 1": 1.0, "특징만": None}   # 닮은 정도 = (추천 + w × 특징) ÷ (1 + w)
WEIGHTS = (0.5, 1.0, 2.0, 4.0, np.inf)
SCENES = {"장르 3 + 테마 3": (3, 3), "장르 7 + 테마 6": (7, 6)}
K = ar.K


def parts(case, ctx, n_genres, n_themes):
    """문제 하나 → (유저, 칩 맞춤 0~1, 장르 · 소재 유사도, 추천 몫, 특징 몫, 고른 작품 자리). 카탈로그 자리 (cw) 기준"""
    user = t.onboarding(case, ctx["anime"], 1, n_genres, ctx["anilist"], n_themes)
    user = {"history": user["history"], "t": case["t"], "genres": user["genres"], "themes": user["themes"]}
    picks = [a for a in dict.fromkeys(user["history"].anime.tolist()) if a in ctx["row"]]
    rows = [ctx["row"][a] for a in picks]
    own = {ctx["cw_pos"][ctx["row"][x]] for a in picks for x in ctx["series_items"].get(ctx["series"].get(a, a), (a,))
           if x in ctx["row"]} - {-1}
    _, w = service.chip_weights(SimpleNamespace(genres=user["genres"], themes=user["themes"]), ctx)
    fit = w.mean(axis=1) if w is not None else np.zeros(len(ctx["cw_rows"]))
    chip = fit / fit.max() if fit.max() > 0 else fit
    rec = service.similar_to_picked(ctx, rows, own, feat_w=0.0)[0]                    # 추천만
    feat = 2 * service.similar_to_picked(ctx["_norec"], rows, own, feat_w=1.0)[0]     # 특징만 (추천 없는 문맥, (0 + 특징) ÷ 2)
    gs = ar.genre_scores(user, ctx)[ctx["cw_rows"]]
    return user, chip, gs, rec, feat, np.array(sorted(own), dtype=np.int64)


def affinity(name, chip, rec, feat, kind=None, w=None, pop=None):
    if name == "지금 (칩 + 0.3 × 인기)":
        return (chip + 0.3 * pop) / 1.3
    if name == "칩만":
        return chip
    fw = KINDS[kind]
    sim = feat if fw is None else (rec + fw * feat) / (1 + fw)
    return service.other_affinity(sim, chip, w)


def hits(user, case, ctx, score):
    # 점수 순 (동점은 작품 번호 순) → pick_top 10 → 시리즈 맞힘 · NDCG (case_hits 와 같은 규칙)
    rows = ctx["cw_rows"]
    order = np.lexsort((ctx["ids"][rows], -score))
    ser = lambda a: ctx["series"].get(a, a)
    recs = [ser(a) for a in ar.pick_top(ctx["ids"][rows[order]].tolist(), user, ctx)]
    s = ser(case["target"])
    return (1.0, 1 / np.log2(recs.index(s) + 2)) if s in recs else (0.0, 0.0)


def main(limit=None):
    t0 = time.time()
    ctx = service.load_context(str(service.DATA / "service_context.pkl.gz"))
    ctx["_norec"] = {**ctx, "rec": {}}
    users = at.load_users(limit)
    entries, _ = service.load_catalog()
    catalog = np.array(sorted(e["anilist_id"] for e in entries), dtype=np.int64)
    cases, outside = at.make_cases(users, catalog)
    n_tune = int(len(cases) * at.TUNE_SHARE)
    pop = ctx["pop_norm"][ctx["cw_rows"]]
    names = ["지금 (칩 + 0.3 × 인기)", "칩만"] + [f"{k} · 비중 {w:g}" if np.isfinite(w) else f"{k} · 닮은 정도만"
                                              for k in KINDS for w in WEIGHTS]
    print(f"준비 {time.time() - t0:.0f}초 · 문제 {len(cases):,} (연습 {n_tune:,} · 목록 밖 정답 {outside:,})", flush=True)
    for scene, (ng, nt) in SCENES.items():
        out = {n: np.zeros((len(cases), 2)) for n in names}
        for c_i, case in enumerate(cases):
            user, chip, gs, rec, feat, own = parts(case, ctx, ng, nt)
            for n in names:
                kind, _, w = n.partition(" · ")
                w = np.inf if w == "닮은 정도만" else (float(w.split()[-1]) if w else None)
                aff = affinity(n, chip, rec, feat, kind if w is not None else None, w, pop)
                aff = aff.astype(np.float64).copy()
                aff[own] = 1.0
                out[n][c_i] = hits(user, case, ctx, aff + service.W_GENRE * gs)
        print(f"\n[{scene}] ({time.time() - t0:.0f}초)\n방법\t연습 Hit@10\t실전 Hit@10\t실전 NDCG@10")
        for n in names:
            h = out[n]
            print(f"{n}\t{h[:n_tune, 0].mean():.4f}\t{h[n_tune:, 0].mean():.4f}\t{h[n_tune:, 1].mean():.4f}")
        print("\n지금 식 대비 (실전 · 연습)")
        for n in names[1:]:
            print(f"{n}\n  실전 {paired(out[names[0]][n_tune:], out[n][n_tune:])}\n  연습 {paired(out[names[0]][:n_tune], out[n][:n_tune])}")
        sys.stdout.flush()


if __name__ == "__main__":
    args = sys.argv[1:]
    main(int(args[args.index("--users") + 1]) if "--users" in args else None)
