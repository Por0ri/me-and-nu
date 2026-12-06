from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase

from ani_rag.article_credits import article_credits, chunk_credit_matches, complete_named_interview_answer, director_answer_hint
from ani_rag.mal_cast import uploaded_cast_edition_matches, uploaded_cast_reference, uploaded_cast_rows
from ani_rag.models import RagContentType
from ani_rag.people_subject import people_subjects
from ani_rag.retrieval import RetrievedEvidence
from ani_rag.source_evidence import attach_web_quotes, web_quote_chunk_id


PAGE = "https://www.crunchyroll.com/news/interviews/2021/1/4/director-interview"
HEAD = "INTERVIEW: JUJUTSU KAISEN Director Sunghoo Park"
TITLE = HEAD + " - Crunchyroll News"
QUESTION = "**How did you design the** [scene](https://example.org/scene) **for animation?**"
ANSWER = "We consulted the original artist about the drawings before we storyboarded the scene together."
INTRO = "We had the opportunity to interview Sunghoo Park, the director of the anime."
BODY = f"# {HEAD}\n\n{INTRO}\n\n{QUESTION}\n\n{ANSWER}\n\n## More news"
SERIES = "Jujutsu Kaisen (TV) - Anime News Network"
ANN = "https://www.animenewsnetwork.com/encyclopedia/anime.php?id=22944"
STAFF = "| **Director**: [Sung Hoo Park](https://www.animenewsnetwork.com/encyclopedia/people.php?id=89295)<br>**Script**: Other |"
UPLOAD = "https://www.scribd.com/document/12345678/uploaded-cast-table"
TABLE = r"""> Anime
\> Hunter x Hunter (2011)
\> Characters & Sta
"
Characters & Voice Actors

Freecss, Gon

MainVoice: Han, Megumi
Kurapika
MainVoice: Sawashiro, Miyuki
Related books
Other Hero
MainVoice: Someone Else"""
CAST = ("| [Megumi Han](https://www.animenewsnetwork.com/encyclopedia/people.php?id=104148) _as_ **Gon Freecss**<br>"
        "[Miyuki Sawashiro](https://www.animenewsnetwork.com/encyclopedia/people.php?id=5735) _as_ **Kurapika** |")


def ref(title=SERIES, text=STAFF, url=ANN):
    return SimpleNamespace(title=title, text=text, source_url=url, source_id="ann_encyclopedia", chunk_id="staff")


class PublisherAndUploadedCreditTests(TestCase):
    def test_unlabelled_interview_reaches_generation_with_its_verified_director(self):
        credit = ref()
        credits = article_credits(RagContentType.PEOPLE, BODY, title=TITLE, url=PAGE)
        self.assertTrue(chunk_credit_matches(credits, credit.text, title=credit.title, source_url=credit.source_url))
        hint = director_answer_hint(TITLE, PAGE, BODY, {"R2": credit})
        self.assertEqual((hint["speaker"], hint["question"], hint["printed_answer"]), ("Sunghoo Park", QUESTION, ANSWER))
        self.assertIsNone(complete_named_interview_answer([{"status": "insufficient", "claim": ANSWER}], hint))
        claims = [{"status": "attributed_quote", "claim": ANSWER, "speaker": "Sunghoo Park"}]
        self.assertIs(complete_named_interview_answer(claims, hint), claims[0])
        self.assertEqual(claims[0]["evidence_refs"], ["R2"])
        self.assertEqual(claims[1]["claim"], "Director Sunghoo Park")
        quote = {**claims[0], "kind": "attributed_quote", "single_guest": True, "speaker_context_chunk_ids": ["staff"],
                 "chunk_ids": [web_quote_chunk_id(PAGE, TITLE, BODY, ANSWER)]}
        source = {"url": PAGE, "title": TITLE, "original_text": BODY, "verified_claims": [quote],
                  "fetched_at": "2026-12-03T12:00:00+00:00"}
        retrieval = RetrievedEvidence("retrieval-1", (), (credit,), "director", RagContentType.PEOPLE, (20,), (),
                                      datetime.now(timezone.utc))
        result = attach_web_quotes(retrieval, source)
        self.assertEqual(result.chunks[-1].text, ANSWER)
        self.assertEqual(result.documents[-1].source_url, PAGE)
        for wrong in (ref(title=SERIES.replace("(TV)", "(movie)")), ref(text=STAFF.replace("Sung Hoo", "Ji Hoon"))):
            with self.assertRaisesRegex(ValueError, "edition credit"):
                attach_web_quotes(replace(retrieval, chunks=(wrong,)), source)

    def test_interview_rejects_misattributed_quotes_reprints_and_neighboring_staff(self):
        for body, page, credit in (
            (BODY.replace(INTRO, "We recapped a previous interview."), PAGE, ref()),
            (BODY.replace(INTRO, INTRO + " Its two panelists then took questions."), PAGE, ref()),
            (BODY.replace(ANSWER, "**Another Guest:** " + ANSWER), PAGE, ref()),
            (BODY.replace(ANSWER, "The writer said that storyboards were redrawn to suit the scene."), PAGE, ref()),
            (BODY, PAGE.replace("crunchyroll.com", "crunchyroll.com.example.org"), ref()),
            (BODY, PAGE, ref(text=STAFF.replace("**Director**", "**Episode Director**"))),
            (BODY, PAGE, ref(title="Jujutsu Kaisen: Execution (TV) - Anime News Network")),
        ):
            with self.subTest(body=body, url=page, credit=credit):
                self.assertIsNone(director_answer_hint(TITLE, page, body, {"R1": credit}))

    def test_uploaded_cast_rows_preserve_people_subjects_only_with_same_edition_pair(self):
        edition, rows = uploaded_cast_rows(UPLOAD, TABLE)
        claim = "Freecss, Gon MainVoice: Han, Megumi"
        self.assertEqual(edition, "Hunter x Hunter (2011)")
        self.assertEqual(set(rows), {claim, "Kurapika MainVoice: Sawashiro, Miyuki"})
        actor, character = rows[claim]
        matching = ref(title="Hunter × Hunter (TV 2011) - Anime News Network", text=CAST)
        self.assertTrue(uploaded_cast_reference(actor, character, edition, (matching,)))
        self.assertEqual(people_subjects([{"claim": claim, "kind": "rag_core",
                                           "people_credit": {"name": actor, "relation": "Voice"}}]), ((actor, claim),))
        for wrong in (
            ref(title=matching.title.replace("2011", "1999"), text=CAST),
            ref(title=matching.title, text=CAST.replace("Gon Freecss", "Kurapika")),
            ref(title=matching.title, text=CAST.replace("Gon Freecss", "Gon Freecss Junior")),
            ref(title=matching.title, text=CAST.replace("Megumi Han", "Another Megumi Han")),
            ref(title=matching.title, text=CAST.replace("_as_", " worked with ")),
            ref(title=matching.title, text=CAST, url=UPLOAD),
        ):
            self.assertFalse(uploaded_cast_reference(actor, character, edition, (wrong,)))
        for wrong_body in (TABLE.replace("2011", "TV"), TABLE.replace('"', "Different series"),
                           TABLE + "\n> Anime\n> Another Edition (2011)"):
            self.assertEqual(uploaded_cast_rows(UPLOAD, wrong_body), ("", {}))
        self.assertEqual(uploaded_cast_rows(UPLOAD.replace("scribd.com", "example.org"), TABLE), ("", {}))

    def test_uploaded_heading_breadcrumb_and_catalog_must_name_one_dated_tv_edition(self):
        head = "Hunter x Hunter 2011 Character Voices"
        body = "# " + head + "\n\n" + TABLE
        title = head + " | PDF | Anime And Manga"
        edition, _ = uploaded_cast_rows(UPLOAD, body)
        entry = {"format": "TV", "year": 2011, "titles": ("HUNTER×HUNTER (2011)",)}
        self.assertTrue(uploaded_cast_edition_matches(edition, title, body, [entry]))
        for page_title, page_body, row in (
            (title.replace("2011", "1999"), body, entry),
            (title, body + "\n# Another work", entry),
            (title.replace("Hunter", "Another"), body.replace(head, head.replace("Hunter", "Another")), entry),
            (title, body, {**entry, "format": "MOVIE"}),
            (title, body, {**entry, "year": 1999}),
            (title, body, {**entry, "titles": ("Hunter x Hunter Movie",)}),
        ):
            self.assertFalse(uploaded_cast_edition_matches(edition, page_title, page_body, [row]))
