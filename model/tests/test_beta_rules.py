"""베타 추천 규칙 (11/16 · 11/17 결정, 11/30 베타 피드백): 여러 작품 글의 기준 작품 · 무게, 팬 추천 거르기, 곁들임 · 다른 작품 자리,
같은 소재 하루 하나, 고른 작품 밖 취향 (닮은 정도 + 칩), 고른 작품 글은 작품 자체 글 먼저 · 연결 글 묶음 번갈아, 이유 문구"""
import itertools
import math
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from model.algo import anime_ranker as ar, content_v1 as v1, service

# 작품 번호 101 원피스 · 102 나루토 · 103 블리치 · 105 기생수 → 시리즈 대표 자리 0 · 1 · 2 · 3. 104 는 101 과 같은 시리즈
CTX = {"rep_of": {101: 1, 102: 2, 103: 3, 104: 1, 105: 4}, "row": {1: 0, 2: 1, 3: 2, 4: 3}, "cw_pos": np.array([0, 1, 2, 3]),
       "works": {101: {"title_ko": "원피스"}, 102: {"title_ko": "나루토"}, 103: {"title_ko": "블리치"}, 105: {"title_ko": "기생수"}},
       "X": np.array([[1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 1.0]]), "vnorm": np.array([1.0, 2 ** 0.5, 1.0, 1.0])}


def post(works, anchor=0, kind=None, ty="character", theme=None, slug=None, names=None):
    return {"type": ty, "kind": kind, "works": works, "anchor": anchor, "theme": theme, "slug": slug,
            "names": names or [CTX["works"].get(w, {}).get("title_ko", "") for w in works],
            "menu_work_id": works[anchor] if anchor is not None else None,
            "published": date(2026, 11, 18), "until": date(2026, 12, 31)}


class PostKindTests(unittest.TestCase):
    def test_rag_ids_give_kind_and_theme(self):
        self.assertEqual(service.post_kind("dict-curation-like-w123"), ("like", None, None))
        self.assertEqual(service.post_kind("dict-curation-overlap-tzombie1"), ("overlap", "zombie", "zombie"))
        self.assertEqual(service.post_kind("dict-curation-overlap-tzombie3-v2"), ("overlap", "zombie", "zombie"))
        self.assertEqual(service.post_kind("dict-curation-overlap-tpostapocalyptic2"), ("overlap", "postapocalyptic", "postapocalyptic"))
        self.assertEqual(service.post_kind("dict-curation-overlap-w105"), ("overlap", "w105", None))   # 옛 형식: 글마다 한 소재
        self.assertEqual(service.post_kind("dict-character-bdaymonth-c100217"), ("bdaymonth", None, None))
        self.assertEqual(service.post_kind("checking-fixture-20261028-v1-post-office-3"), (None, None, None))
        self.assertEqual(service.post_kind(None), (None, None, None))

    def test_anchor_rule(self):
        self.assertEqual(service.anchor_of([102], ["나루토"], "아무 제목", "artist"), 0)
        self.assertEqual(service.anchor_of([101, 102], ["원피스", "나루토"], "카즈마 파티 다음엔", "like"), 0)  # 줄임말이어도 1번
        self.assertEqual(service.anchor_of([101, 102], ["원피스", "나루토"], "〈나루토〉 제작사 작품들", "studio"), 0)
        self.assertEqual(service.anchor_of([101, 102], ["원피스", "나루토"], "〈나루토〉에도 그 가수의 노래가", "artist"), 1)
        self.assertIsNone(service.anchor_of([101, 102], ["원피스", "나루토"], "츤데레 애니 5선", "overlap"))
        self.assertIsNone(service.anchor_of([101, 102], ["원", "나루토"], "원작이 궁금해", "director"))   # 한 글자 이름은 안 봄
        self.assertIsNone(service.anchor_of([], [], "작품 없는 글", None))


class FeedTests(unittest.TestCase):
    def test_unbounded_approved_post_remains_eligible_after_a_year(self):
        posts = [dict(post([101]), until=None), post([101])]
        feed = service.make_feed(posts, CTX)
        empty = np.zeros(0, dtype=np.int64)
        history = ar.History(empty, empty, empty.astype(np.int8), empty.astype(np.int8), empty.astype(np.int8))
        state = v1.UserState(history, [], [], {}, 0, 4, 2)
        state.work_aff = np.ones(4)
        today = (date(2027, 11, 27) - date(1970, 1, 1)).days
        self.assertEqual(v1.rank_feed(state, feed, today, v1.Config()).tolist(), [0])
        state.blocked[0] = True
        self.assertEqual(v1.rank_feed(state, feed, today, v1.Config()).tolist(), [])

    def test_make_feed_links_other_works_except_fan_posts(self):
        posts = [post([102, 101], anchor=0, kind="artist"), post([101, 102], anchor=0, kind="like"),
                 post([102, 103], anchor=None, kind="overlap"), {**post([103]), "works": None}]
        feed = service.make_feed(posts, CTX)
        self.assertEqual(feed["pos"].tolist(), [1, 0, -1, 2])
        self.assertEqual(feed["rel_pos"].tolist(), [[0, -1], [-1, -1], [1, 2], [-1, -1]])
        self.assertEqual(feed["rel_w"].tolist(), [[0.5, 0.0], [0.0, 0.0], [0.5, 0.5], [0.0, 0.0]])

    def test_feed_without_linked_works_has_no_extra_columns(self):
        feed = service.make_feed([{**post([101]), "works": None}], CTX)
        self.assertNotIn("rel_pos", feed)

    def test_work_part_is_the_largest_weighted_work_not_the_sum(self):
        state = SimpleNamespace(work_aff=np.array([1.0, 0.2, 0.4]), work_ev=np.zeros(3), genre_sim=None)
        rel = np.array([[0, -1], [1, 2], [-1, -1], [-1, -1]])
        feed = {"pos": np.array([1, -1, 0, -1]), "rel_pos": rel, "rel_w": np.where(rel >= 0, 0.5, 0.0)}
        parts = v1.work_parts(state, feed, np.arange(4), v1.Config())
        self.assertTrue(np.allclose(parts, [0.5, 0.2, 1.0, 0.0]))
        # 시뮬레이터 글 표 (같이 연결된 작품 없음) 는 예전처럼 기준 작품 몫만
        self.assertTrue(np.allclose(v1.work_parts(state, {"pos": np.array([1, -1, 0])}, np.arange(3), v1.Config()), [0.2, 0.0, 1.0]))


def taste_ctx(rec=None, series=None):
    # 작품 줄 0 ~ 4 = me;nu 101 · 102 · 103 · 104 · 105 (AniList 번호 1 ~ 5). 특징 = 호러 · 고어 · 힐링
    #   0 고른 작품 (호러 · 힐링) · 1 칩 (호러 · 고어) 만 맞음 · 2 힐링만 (특징이 닮음) · 3 특징 없음 (AniList 추천으로만 이어짐) · 4 칩 + 인기
    X = np.array([[1.0, 0.0, 1.0], [1.0, 1.0, 0.0], [0.0, 0.0, 1.0], [0.0, 0.0, 0.0], [1.0, 0.9, 0.0]])
    series = series or {}
    items = {}
    for a, s in series.items():
        items.setdefault(s, []).append(a)
    return {"rep_of": {101: 1, 102: 2, 103: 3, 104: 4, 105: 5}, "row": {1: 0, 2: 1, 3: 2, 4: 3, 5: 4},
            "work_of": {1: 101, 2: 102, 3: 103, 4: 104, 5: 105}, "cw_rows": np.arange(5), "cw_pos": np.arange(5),
            "works": CTX["works"], "series": series, "series_items": items, "X": X, "vnorm": np.linalg.norm(X, axis=1),
            "feature_col": {"g:Horror": 0, "t:Gore": 1, "t:Iyashikei": 2}, "pop_norm": np.array([0.1, 1.0, 0.0, 0.0, 0.9]),
            "rec": rec if rec is not None else {0: (np.array([3]), np.array([math.log1p(10)])),
                                                3: (np.array([0]), np.array([math.log1p(10)]))}}


def picked_state(anilist_ids, genres=("Horror",), themes=("Gore",)):
    n = len(anilist_ids)
    history = ar.History(np.zeros(n, dtype=np.int64), np.array(anilist_ids), np.full(n, ar.STATUS["completed"], dtype=np.int8),
                         np.zeros(n, dtype=np.int8), np.zeros(n, dtype=np.int8))
    return v1.UserState(history, list(genres), list(themes), {}, 0, 5, 1)


class TasteTests(unittest.TestCase):
    def affinity(self, ctx, state):
        def old_rank(state, ctx, cfg):
            state.work_aff = np.array([1.0, 0.9, 0.0, 0.0, 1.0], dtype=np.float32)   # 예전 v0.5: 인기작이 높음
        with patch.object(service.v1, "refresh_work_affinity", old_rank):
            service.work_affinity(state, ctx, v1.Config())

    def test_other_works_mix_how_close_they_are_to_the_picked_work_with_chip_fit(self):   # 11/30 베타 피드백
        ctx, state = taste_ctx(), picked_state([1])
        self.affinity(ctx, state)
        cos = np.array([0.0, 0.5, 2 ** -0.5, 0.0, 1 / (2 ** 0.5 * np.linalg.norm([1.0, 0.9]))])
        sim = (np.array([0.0, 0.0, 0.0, 1.0, 0.0]) + service.SIM_FEATURES * cos / cos.max()) / (1 + service.SIM_FEATURES)
        chip = np.array([0.5, 1.0, 0.0, 0.0, 0.95])                           # 호러 · 고어 무게 평균 ÷ 최댓값 (1.0)
        expected = service.other_affinity(sim, chip)
        expected[0] = 1.0                                                     # 고른 작품은 그대로 1
        self.assertTrue(np.allclose(state.work_aff, expected, atol=1e-6))
        self.assertTrue(np.allclose(state.sim, [0.0, *sim[1:]]))
        self.assertEqual(state.sim_from, [None, 101, 101, 101, 101])          # 닮은 정도를 준 고른 작품 (이유 문구)
        self.assertEqual(state.sim_rec.tolist(), [False, False, False, True, False])
        self.assertEqual(state.chip_names, ["Horror", "Gore"])
        popular = taste_ctx()
        popular["pop_norm"] = np.array([0.0, 0.0, 1.0, 0.0, 0.0])            # 인기는 더 이상 안 씀
        other = picked_state([1])
        self.affinity(popular, other)
        self.assertTrue(np.allclose(other.work_aff, state.work_aff))

    def test_each_picked_work_counts_on_its_own_scale(self):
        # A (줄 0) 는 추천이 많고 세며 B (줄 2) 는 하나뿐 → 더하면 B 의 이웃이 묻힘. 고른 작품마다 1등을 1 로 두고 가장 큰 값
        rec = {0: (np.array([3, 1]), np.array([math.log1p(100), math.log1p(10)])), 2: (np.array([4]), np.array([math.log1p(1)]))}
        ctx = taste_ctx(rec=rec)
        sim, src, hit = service.similar_to_picked(ctx, [0, 2], exclude=[0, 2], feat_w=0.0)
        self.assertTrue(np.allclose(sim, [0.0, math.log1p(10) / math.log1p(100), 0.0, 1.0, 1.0]))
        self.assertEqual(src.tolist(), [-1, 0, -1, 0, 1])
        self.assertEqual(hit.tolist(), [False, True, False, True, True])

    def test_the_picked_series_is_left_out_of_the_scale(self):
        # 고른 작품과 같은 시리즈 (줄 2 = 101 의 속편) 는 닮은 정도 0 이고 1등 기준에서도 빠짐 (빼지 않으면 속편이 늘 1등)
        ctx = taste_ctx(rec={}, series={1: 1, 3: 1})
        state = picked_state([1])
        self.affinity(ctx, state)
        self.assertEqual(float(state.sim[2]), 0.0)
        self.assertEqual(float(state.work_aff[2]), 1.0)                      # 속편은 고른 작품처럼 1
        self.assertAlmostEqual(float(state.sim[4]), service.SIM_FEATURES / (1 + service.SIM_FEATURES))   # 남은 1등 = 줄 4


class ComposeTests(unittest.TestCase):
    def setUp(self):
        self.posts = [post([101]) for _ in range(6)]                                          # 0~5 고른 작품 글
        self.posts += [post([103, 102], anchor=0, kind="like", ty="curation"),                 # 6 다른 작품 팬 추천
                       post([102, 101], anchor=0, kind="artist", ty="music"),                  # 7 곁들임: 원피스가 같이 나옴
                       post([102, 103], anchor=None, kind="overlap", ty="curation", theme="gore", slug="gore"),   # 8 고른 칩 소재
                       post([101, 103], anchor=None, kind="overlap", ty="curation", theme="gore", slug="gore"),   # 9 같은 소재
                       post([102]), post([102]), post([105])]                                  # 10 · 11 · 12 다른 작품
        self.feed = service.make_feed(self.posts, CTX)
        self.order = [6, 0, 7, 1, 8, 2, 9, 10, 3, 11, 4, 12, 5]

    def compose(self, seen=None):
        return service.compose(self.order, self.feed, self.posts, [101], {"gore"}, CTX, seen=seen)

    def test_slots_follow_the_day_rules(self):
        # 11/30: 곁들임 (7 · 8) 은 4 · 8번째 고정 자리 대신 고른 작품 글이 다 나온 뒤. 같은 대표 작품 (원피스) 글이 이어지면
        # 다른 작품 자리 글이 사이에 먼저 들어감 (백엔드 spread_works 가 곁들임을 당겨 오기 전에). 다른 작품 글이 다 떨어지면 그대로 이어짐
        out = self.compose()
        self.assertEqual([i for i, _ in out], [0, 10, 1, 12, 2, 11, 3, 4, 5, 7, 8])
        self.assertEqual([s for _, s in out], ["pinned", "discover", "pinned", "discover", "pinned", "discover", "pinned", "pinned",
                                               "pinned", "side", "side"])
        self.assertNotIn(6, [i for i, _ in out])          # 고르지 않은 작품의 팬 추천은 안 보여 줌
        self.assertNotIn(9, [i for i, _ in out])          # 같은 소재 모음은 하루 하나 (곁들임 8 이 먼저)

    def test_fan_post_of_a_picked_work_stays_on_top(self):
        self.posts[6] = post([101, 102], anchor=0, kind="like", ty="curation")
        self.feed = service.make_feed(self.posts, CTX)
        self.assertEqual(self.compose()[0], (6, "pinned"))

    def test_a_side_post_seen_before_waits_for_its_score_turn(self):
        seen = np.zeros(len(self.posts), dtype=np.int16)
        seen[7] = 1
        out = dict((i, s) for i, s in self.compose(seen))
        self.assertEqual(out[8], "side")
        self.assertEqual(out[7], "score")

    def test_a_resting_post_gives_its_slot_to_the_next_one(self):   # 11/19: 쉬는 글은 자리 대신 점수 순서로
        ready = np.ones(len(self.posts), dtype=bool)
        ready[0] = ready[7] = ready[10] = False
        out = service.compose(self.order, self.feed, self.posts, [101], {"gore"}, CTX, ready=ready)
        self.assertEqual(out[0], (1, "pinned"))
        slots = dict(out)
        self.assertEqual([slots[0], slots[7], slots[10]], ["score", "score", "score"])
        self.assertEqual(slots[8], "side")
        self.assertEqual(slots[11], "discover")

    def test_the_same_type_does_not_come_twice_in_a_row_when_another_waits(self):   # 11/24 EXP-39
        posts = [post([101], ty=t) for t in ("character", "character", "guide", "character", "music")]
        out = service.compose([0, 1, 2, 3, 4], service.make_feed(posts, CTX), posts, [101], set(), CTX)
        self.assertEqual(out, [(0, "pinned"), (2, "pinned"), (1, "pinned"), (4, "pinned"), (3, "pinned")])

    def test_same_type_rule_keeps_picked_works_taking_turns(self):
        # 101 캐릭터 · 102 캐릭터 · 101 가이드 · 102 노래 → 묶음도 작품도 다른 글 먼저 → 작품이 번갈아 나옴
        posts = [post([101]), post([102]), post([101], ty="guide"), post([102], ty="music")]
        out = service.compose([0, 1, 2, 3], service.make_feed(posts, CTX), posts, [101, 102], set(), CTX)
        self.assertEqual([i for i, _ in out], [0, 3, 2, 1])

    def test_type_rule_keeps_the_same_collections_and_side_posts(self):   # 11/24 독립 검토에서 찾은 경우
        nowork = lambda ty: {**post([101], ty=ty), "works": [], "anchor": None, "menu_work_id": None}
        # [A] 맨 위 원피스 고어 모음 3 이 유형 규칙으로 한 칸 밀려도, 다른 작품 자리의 같은 소재 6 에 뺏기지 않음
        a = [post([101], ty="news"), post([101]), post([101], ty="news"),
             post([101, 103], anchor=0, kind="overlap", ty="curation", theme="gore", slug="gore"),
             post([101]), post([102, 101], anchor=0, kind="director", ty="behind"),
             post([102, 103], anchor=0, kind="overlap", ty="curation", theme="gore", slug="gore"),
             nowork("review"), nowork("news")]
        feed = service.make_feed(a, CTX)
        out = dict(service.compose(list(range(9)), feed, a, [101], set(), CTX))
        self.assertEqual((out.get(3), 6 in out), ("link", False))                # 11/30: 원피스 모음은 연결 글 (작품 모음)
        off = service.compose(list(range(9)), feed, a, [101], set(), CTX, type_run=0)   # 끄면 점수 순 (같은 소재 고르기는 같음)
        self.assertEqual([i for i, _ in off], [0, 7, 1, 8, 2, 4, 3, 5])
        self.assertNotIn(6, [i for i, _ in off])
        # [B] 곁들임 2개 그대로 (고른 칩 소재 모음 3 이 같은 소재 4 에 뺏기지 않음)
        b = [nowork("news"), nowork("news"), nowork("news"),
             post([102, 103], anchor=None, kind="overlap", ty="curation", theme="gore", slug="gore"),
             post([102, 103], anchor=0, kind="overlap", ty="curation", theme="gore", slug="gore"),
             post([102, 101], anchor=0, kind="artist", ty="music")] + [nowork("news") for _ in range(4)]
        out = service.compose(list(range(10)), service.make_feed(b, CTX), b, [101], {"gore"}, CTX)
        self.assertEqual(sorted(i for i, s in out if s == "side"), [3, 5])
        self.assertNotIn(4, [i for i, _ in out])

    def test_type_rule_looks_at_the_work_first(self):
        # 고른 작품 101 · 102: 캐릭터 · 캐릭터 · 캐릭터 · 가이드 · 노래 → 같은 작품이 바로 이어지지 않음 (#30)
        posts = [post([101]), post([102]), post([101]), post([102], ty="guide"), post([101], ty="music")]
        out = service.compose(list(range(5)), service.make_feed(posts, CTX), posts, [101, 102], set(), CTX)
        self.assertEqual([i for i, _ in out], [0, 3, 2, 1, 4])

    def test_the_type_rule_does_not_borrow_from_another_slot(self):
        # 고른 작품 글이 모두 캐릭터면 맨 위는 캐릭터가 이어져도 그대로 (다른 작품의 노래 글을 앞으로 당기지 않음).
        # 고른 작품을 둘로 해서 대표 작품은 번갈아 (같은 대표 작품이 이어질 때만 다른 작품 글을 먼저 고르는 8번과 따로 봄)
        posts = [post([101]), post([103]), post([102], ty="music")]
        out = service.compose([2, 0, 1], service.make_feed(posts, CTX), posts, [101, 103], set(), CTX)
        self.assertEqual(out, [(0, "pinned"), (1, "pinned"), (2, "score")])

    def test_the_same_main_work_lets_another_work_in_between(self):   # 11/30 8번
        # 작품 1개만 고르면 고른 작품 글이 이어짐 → 백엔드가 뒤의 아무 다른 작품 카드를 당겨 오기 전에 다른 작품 자리 글이 먼저
        posts = [post([101]), post([101]), post([101]), post([102], ty="music"), post([105]),
                 post([102, 101], anchor=0, kind="artist", ty="music")]
        out = service.compose([0, 1, 2, 5, 3, 4], service.make_feed(posts, CTX), posts, [101], set(), CTX)
        self.assertEqual(out, [(0, "pinned"), (3, "discover"), (1, "pinned"), (4, "discover"), (2, "pinned"), (5, "side")])

    def test_300_lets_a_later_theme_collection_move_up(self):   # 11/25 하루 300개 (EXPERIMENTS 부록 A #47)
        # 연속 금지 없는 순서에서 121번째에 처음 나오는 소재 모음: 100개면 남길 글 (keep_theme) 에 못 들어 하루 순위에 없고,
        # 300개면 남아서 연속 금지가 2번째로 당김 → 300 으로 늘려 앞 100개가 바뀌는 건 이 경우뿐
        nowork = lambda ty, **kw: {**post([101], ty=ty, **kw), "works": [], "anchor": None, "menu_work_id": None}
        posts = [nowork("character") for _ in range(120)] + [nowork("curation", kind="overlap", theme="gore", slug="gore")]
        feed = service.make_feed(posts, CTX)
        short = service.compose(list(range(121)), feed, posts, [101], set(), CTX, top_n=100)
        long = service.compose(list(range(121)), feed, posts, [101], set(), CTX, top_n=300)
        self.assertNotIn(120, [i for i, _ in short])
        self.assertEqual(long[1], (120, "score"))
        self.assertEqual(len(long), 121)                              # 후보가 모자라면 짧게 끝남

    def test_at_most_two_side_posts_a_day(self):
        self.posts += [post([102, 101], anchor=0, kind="director", ty="people") for _ in range(3)]
        self.feed = service.make_feed(self.posts, CTX)
        self.order += [13, 14, 15]
        self.assertEqual(sum(s == "side" for _, s in self.compose()), 2)

    def test_work_posts_come_before_link_posts(self):   # 11/30 베타 피드백 (진격의 거인)
        # 점수로는 성우 · 제작사 · 가수 글이 먼저여도 작품 자체 글 (캐릭터 소개 · 가이드 · 팬 추천) 을 다 보여 준 다음 연결 글.
        # 연결 글은 바로 앞 연결 글과 다른 묶음 먼저, 그 안에선 점수 순 (성우 → 만든 사람 → 한국 성우 → 노래)
        posts = [post([101], kind="va", ty="people"), post([101], kind="krva", ty="people"),
                 post([101, 102], anchor=0, kind="studio", ty="curation"), post([101], kind="artist", ty="music"),
                 post([101], kind="intro"), post([101], kind="basic", ty="guide"),
                 post([101, 103], anchor=0, kind="like", ty="curation")]
        out = service.compose(list(range(7)), service.make_feed(posts, CTX), posts, [101], set(), CTX)
        self.assertEqual([s for _, s in out], ["pinned"] * 3 + ["link"] * 4)
        self.assertEqual([i for i, _ in out][:3], [4, 5, 6])
        self.assertEqual([i for i, _ in out][3:], [0, 2, 1, 3])
        self.assertEqual([service.link_group(posts[i]) for i, _ in out][3:], ["voice", "maker", "voice", "song"])

    def test_a_big_link_group_is_spread_out(self):
        # 노래 6 · 성우 2 · 만든 사람 1: 다른 묶음만 먼저 쓰면 끝에 노래가 4편 이어짐 → 같은 묶음은 최소 2편까지 연속, 고루 섞임
        posts = [post([101], kind="artist", ty="music") for _ in range(6)]
        posts += [post([101], kind="va", ty="people"), post([101], kind="va", ty="people"), post([101], kind="director", ty="people")]
        out = service.compose(list(range(9)), service.make_feed(posts, CTX), posts, [101], set(), CTX)
        groups = [service.link_group(posts[i]) for i, _ in out]
        self.assertEqual(len(out), 9)
        runs = [len(list(g)) for _, g in itertools.groupby(groups)]
        self.assertLessEqual(max(runs), 2)
        self.assertEqual(groups[-2:], ["song", "song"])                     # 남은 노래 2편은 끝에 (더 줄일 수 없음)
        self.assertNotEqual(groups[:3], ["song", "song", "song"])


class ExplainTests(unittest.TestCase):
    def setUp(self):
        w = np.zeros((4, 2), dtype=np.float32)
        w[3] = [1.0, 0.8]                                             # 기생수 = 호러 1 · 고어 0.8
        self.state = SimpleNamespace(chip_w=w, chip_names=["Horror", "Gore"])
        self.labels = {"Horror": "호러", "Gore": "고어"}

    def text(self, p, parts=(1.0, 0.5, 0.1, 0.0), slot="score"):
        return service.explain(parts, p, slot, [101], self.state, CTX, self.labels)["text"]

    def test_picked_work_posts_say_what_kind_of_post(self):
        self.assertEqual(self.text(post([101, 102], kind="like", ty="curation")), "‘원피스’ 팬들이 추천한 다음 작품이에요")
        self.assertEqual(self.text(post([104], kind="intro")), "고른 ‘원피스’의 캐릭터 이야기예요")   # 같은 시리즈 → 고른 작품 이름
        self.assertEqual(self.text(post([101], kind="origin", ty="guide")), "고른 ‘원피스’의 원작 이야기예요")
        self.assertEqual(self.text(post([101], kind="bdaymonth")), "고른 ‘원피스’ 캐릭터의 생일 글이에요")
        self.assertEqual(self.text(post([101], ty="music")), "고른 ‘원피스’의 노래 이야기예요")
        self.assertEqual(self.text(post([101], ty="news")), "고른 ‘원피스’의 새 소식이에요")

    def test_picked_work_collection_reads_as_related(self):
        self.assertEqual(self.text(post([101, 102], kind="studio", ty="curation")), "고른 ‘원피스’ 관련 모음이에요")

    def test_side_posts_name_the_picked_work_or_the_chip(self):
        self.assertEqual(self.text(post([102, 101], kind="artist", ty="music")), "‘원피스’도 나오는 글이에요")
        both = {**post([102, 103, 101], kind="director", ty="people"), "title": "〈나루토〉도 〈원피스〉도 같은 감독"}
        why = service.explain((1.0, 0.5, 0.1, 0.0), both, "side", [101, 103], self.state, CTX, self.labels)
        self.assertEqual(why["text"], "‘원피스’도 나오는 글이에요")   # 고른 작품이 둘이면 제목에 나온 쪽 (블리치보다 원피스)
        theme = post([102, 103], anchor=None, kind="overlap", ty="curation", theme="gore", slug="gore")
        self.assertEqual(self.text(theme, slot="side"), "고른 ‘고어’ 소재 모음이에요")

    def test_other_works_name_the_chips_that_matched(self):
        p = post([105], ty="music")
        self.assertEqual(self.text(p), "고른 ‘호러’ · ‘고어’ 취향에 맞는 작품이에요")
        self.assertEqual(self.text(p, parts=(0.2, 0.5, 0.1, 0.0)), "고른 ‘호러’ 작품의 노래 이야기예요")
        self.assertEqual(self.text(p, parts=(0.1, 0.0, 0.3, 0.0)), "새로 올라온 ‘호러’ 작품 글이에요")

    def test_without_chips_the_reason_falls_back(self):
        self.assertEqual(self.text(post([102])), "‘원피스’와 분위기가 닮은 작품이에요")
        self.assertEqual(self.text(post([102]), parts=(0.2, 0.5, 0.1, 0.0)), "관심 있는 캐릭터 글이에요")
        news = {**post([101], ty="news"), "works": [], "anchor": None, "menu_work_id": None}
        self.assertEqual(self.text(news), "새로 올라온 글이에요")

    def test_works_close_to_the_picked_work_name_it(self):   # 11/30: 닮은 정도 몫이 칩 몫보다 크면 칩 대신 고른 작품 이름
        state = SimpleNamespace(chip_w=self.state.chip_w, chip_names=self.state.chip_names,
                                sim=np.array([0.0, 0.9, 0.6, 0.1]), sim_from=[None, 101, 101, 101],
                                sim_rec=np.array([False, True, False, False]), chip_fit=np.array([0.0, 0.1, 0.1, 0.9]))
        text = lambda p: service.explain((1.0, 0.5, 0.1, 0.0), p, "discover", [101], state, CTX, self.labels)["text"]
        self.assertEqual(text(post([102])), "‘원피스’를 좋아한 사람들이 추천한 작품이에요")   # AniList 유저 추천으로 이어짐
        self.assertEqual(text(post([103])), "‘원피스’와 분위기가 닮은 작품이에요")           # 작품 특징만 닮음 (0.6 ≥ 0.5)
        self.assertEqual(text(post([105])), "고른 ‘호러’ · ‘고어’ 취향에 맞는 작품이에요")   # 칩 몫이 더 큼
        state.sim[2] = 0.4                                                                   # 특징만 조금 닮으면 닮았다고 안 씀
        self.assertEqual(text(post([103])), "취향에 맞는 작품이에요")

    def test_reason_keeps_the_slot(self):
        why = service.explain((1.0, 0.5, 0.1, 0.0), post([105]), "discover", [101], self.state, CTX, self.labels)
        self.assertEqual((why["slot"], why["kind"], why["work"]), ("discover", "chips", 105))


if __name__ == "__main__":
    unittest.main()
