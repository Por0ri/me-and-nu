import unittest
from types import SimpleNamespace

from ani_rag.article_credits import article_credits, chunk_credit_matches
from ani_rag.mal_cast import cast_image_queries, cited_cast_pair, mal_cast_credit_body, verified_cast_attribution
from ani_rag.models import RagContentType
from ani_rag.people_subject import supported_credit


URL = "https://myanimelist.net/anime/52991/Sousou_no_Frieren/characters"
FERN = "| [![Fern](https://cdn.myanimelist.net/fern.webp)](/character/188176/Fern) | [**Fern**](/character/188176/Fern)<br>Main |"
FRIEREN = "| [![Frieren](https://cdn.myanimelist.net/frieren.webp)](/character/184947/Frieren) | [**Frieren**](/character/184947/Frieren)<br>Main |"
KANA = "| [Ichinose, Kana](https://myanimelist.net/people/47097/Kana_Ichinose)<br>Japanese | ![photo](portrait.png) |"
JILL = "| [Harris, Jill](/people/47900/Jill_Harris)<br>English | |"
ATSUMI = "| [Tanezaki, Atsumi](/people/17215/Atsumi_Tanezaki)<br>Japanese | |"


class MalCastTests(unittest.TestCase):
    def test_image_queries_use_only_distinct_verified_characters_and_include_the_edition(self):
        row = "Japanese voice actor: Ichinose, Kana as Fern"
        second = "Japanese voice actor: Tanezaki, Atsumi as Frieren"
        source = {"url": URL, "title": "Sousou no Frieren - Characters & Staff",
                  "original_text": row + "\n" + second,
                  "verified_claims": [{"kind": "rag_core", "claim": passage}
                                      for passage in ("Unrelated", row, row, second)]}
        self.assertEqual(cast_image_queries(source), (
            "Sousou no Frieren Fern anime character official art",
            "Sousou no Frieren Frieren anime character official art",
        ))
        self.assertEqual(cast_image_queries({**source, "url": "https://example.com/credits"}), ())

    def test_cast_rows_keep_performer_character_and_language_together(self):
        page = "\n".join(("# **Sousou no Frieren**", "## Characters & Voice Actors",
                          FERN, "| --- | --- |", KANA, JILL, KANA, "", FRIEREN, ATSUMI,
                          "## Staff", KANA))
        body = mal_cast_credit_body(URL, page)
        self.assertEqual(body.splitlines(), [
            "# **Sousou no Frieren**", "", "## Fern",
            "Japanese voice actor: Ichinose, Kana as Fern", "English voice actor: Harris, Jill as Fern",
            "", "## Frieren", "Japanese voice actor: Tanezaki, Atsumi as Frieren",
        ])
        self.assertTrue(supported_credit(body.splitlines()[3], "Ichinose, Kana", "voice actor"))

    def test_incomplete_character_cannot_inherit_previous_cast(self):
        page = "\n".join(("## Characters & Voice Actors", FERN, KANA, "| character link missing |", ATSUMI))
        self.assertNotIn("Tanezaki", mal_cast_credit_body(URL, page))

    def test_unknown_language_role_or_foreign_performer_link_is_not_a_credit(self):
        for actor in (KANA.replace("Japanese", ""), KANA.replace("Japanese", "Director"),
                      KANA.replace("myanimelist.net", "other.test")):
            with self.subTest(actor=actor):
                page = "\n".join(("## Characters & Voice Actors", FERN, actor))
                self.assertIsNone(mal_cast_credit_body(URL, page))

    def test_wrong_page_and_unrelated_sections_are_ignored(self):
        page = "\n".join(("## Staff", FERN, KANA))
        self.assertIsNone(mal_cast_credit_body(URL, page))
        for url in (URL.replace("myanimelist.net", "other.test"), URL.removesuffix("/characters")):
            with self.subTest(url=url):
                self.assertIsNone(mal_cast_credit_body(url, page.replace("## Staff", "## Characters & Voice Actors")))

    def test_search_hints_use_full_names_different_characters_and_same_edition(self):
        title = "Sousou no Frieren (Frieren: Beyond Journey's End) - Characters & Staff - MyAnimeList.net"
        body = mal_cast_credit_body(URL, "\n".join(("## Characters & Voice Actors", FERN, JILL, KANA, FRIEREN, ATSUMI)))
        credits = article_credits(RagContentType.PEOPLE, body, title=title, url=URL)
        self.assertEqual([credit.name for credit in credits], ["Kana Ichinose", "Atsumi Tanezaki", "Jill Harris"])
        ref_title = "Frieren: Beyond Journey's End (TV) - Anime News Network"
        text = "[Kana Ichinose](https://example.org/people/1) _as_ **Fern**<br>Atsumi Tanezaki\nas\nFrieren"
        self.assertEqual(chunk_credit_matches(credits, text, title=ref_title), 2)
        self.assertEqual(chunk_credit_matches(credits, text, title="Frieren: Beyond Journey's End Season 2"), 0)
        self.assertEqual(chunk_credit_matches(credits, "Kana Ichinose as Frieren", title=ref_title), 0)
        row = "Japanese voice actor: Ichinose, Kana as Fern"
        self.assertEqual(verified_cast_attribution(URL, body, row), ("Ichinose, Kana", "Japanese voice actor", "Fern"))
        self.assertIsNone(verified_cast_attribution(URL, body, row.replace("Fern", "Frieren")))

    def test_cited_passage_must_actually_connect_that_performer_to_that_role(self):
        source = SimpleNamespace(text="Voice actresses Romi Park and Rie Kugimiya reprised their roles as "
                                      "Edward and Alphonse Elric, respectively.", source_id="enwiki", title="Brotherhood")
        for name, role, expected in (
            ("Kugimiya, Rie", "Elric, Alphonse", True), ("Park, Romi", "Elric, Edward", True),
            ("Park, Romi", "Elric, Alphonse", False), ("Utsumi, Kenji", "Armstrong, Alex Louis", False),
        ):
            with self.subTest(name=name, role=role):
                self.assertEqual(cited_cast_pair(name, role, [source], frozenset({"brotherhood"})), expected)

    def test_only_a_complete_unambiguous_pair_can_omit_its_language(self):
        actor, character = "Uchida, Yuuma", "Fushiguro, Megumi"
        pair = f"{actor} as {character}"
        table = f"## {character}\nJapanese voice actor: {pair}"
        expected = (actor, "Japanese voice actor", character)
        self.assertEqual(verified_cast_attribution(URL, table, pair), expected)
        for bad in (pair.replace("Uchida, ", ""), pair.removesuffix(", Megumi"),
                    pair.replace("Yuuma", "Maaya"), pair.replace("Megumi", "Tsumiki"),
                    "English voice actor: " + pair):
            with self.subTest(passage=bad):
                self.assertIsNone(verified_cast_attribution(URL, table, bad))
        both = table + f"\nEnglish voice actor: {pair}"
        self.assertIsNone(verified_cast_attribution(URL, both, pair))
        self.assertEqual(verified_cast_attribution(URL, both, f"Japanese voice actor: {pair}"), expected)
