from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase

from ani_rag.article_credits import complete_named_interview_answer, reported_interview_answer_hint
from ani_rag.models import RagContentType
from ani_rag.retrieval import RetrievedEvidence
from ani_rag.source_evidence import attach_web_quotes, web_quote_chunk_id


LEAD = ("We sat down with three of _North Star: Finale_'s staff, director "
        "[Anna Stone](https://news.example/people/1), and scriptwriter Ben King, to discuss the story.")
WORDS = "I wanted the audience to hear how fragile the glass was,"
PARAGRAPH = f"The subject then turned to sound. “{WORDS}” Director Stone began."
BODY = LEAD + "\n\n" + PARAGRAPH
STAFF = "Director\n:\nAnna Stone\nScript\n:\nBen King"


def chunk(title="North Star: Finale", text=STAFF, edition=15):
    return SimpleNamespace(title=title, text=text, chunk_id="staff", source_id="ann_encyclopedia",
                           source_url=f"https://www.animenewsnetwork.com/encyclopedia/anime.php?id={edition}")


def hint(body=BODY, reference=None):
    return reported_interview_answer_hint(body, {"R1": reference or chunk()})


class ReportedInterviewTests(TestCase):
    def test_quote_is_separate_from_reporter_and_reverified_on_handoff(self):
        h = hint()
        self.assertEqual((h["speaker"], h["printed_answer"]), ("Anna Stone", WORDS))
        self.assertEqual(h["attribution_excerpt"], f"“{WORDS}” Director Stone began")
        raw = {"claim": WORDS, "status": "attributed_quote", "speaker": "Anna Stone", "evidence_refs": ["R1"],
               "attribution_excerpt": h["attribution_excerpt"],
               "interview_answer": {"speaker": "Anna Stone", "subject": "the audience", "detail": "the glass"}}
        assessed = [dict(raw)]
        self.assertIs(complete_named_interview_answer(assessed, h), assessed[0])
        for change in ({"speaker": "Ben King"}, {"attribution_excerpt": PARAGRAPH}, {"claim": PARAGRAPH},
                       {"interview_answer": None}, {"evidence_refs": ["R7"]}):
            self.assertIsNone(complete_named_interview_answer([{**raw, **change}], h))
        url, title = "https://news.example/interview/story", "The North Star production interview"
        retrieval = RetrievedEvidence("r", (), (chunk(),), "sound", RagContentType.PEOPLE, (17,), (),
                                      datetime.now(timezone.utc))
        claim = {**raw, "kind": "attributed_quote", "reported_speech": True, "speaker_context_chunk_ids": ["staff"],
                 "chunk_ids": [web_quote_chunk_id(url, title, BODY, WORDS)]}
        source = {"url": url, "title": title, "original_text": BODY, "fetched_at": "2026-12-03T01:00:00Z",
                  "verified_claims": [claim]}
        excerpt = attach_web_quotes(retrieval, source).chunks[-1]
        self.assertEqual(BODY[excerpt.start_offset:excerpt.end_offset], WORDS)
        with self.assertRaises(ValueError):
            attach_web_quotes(retrieval, {**source, "verified_claims": [{**claim, "speaker": "Ben King"}]})
        with self.assertRaises(ValueError):
            attach_web_quotes(retrieval, {**source, "verified_claims": [{**claim, "speaker_context_chunk_ids": ["other"]}]})

    def test_scope_and_ambiguous_attributions(self):
        for changed in (
            PARAGRAPH.replace(f"“{WORDS}”", WORDS),
            PARAGRAPH.replace("Director Stone began", "he said"),
            PARAGRAPH.replace("Director Stone began", "Scriptwriter Stone said"),
            f"Director Stone said, “{WORDS}” Scriptwriter King added.",
            f"A bystander said, “{WORDS}” Director Stone added.",
            f"Director Stone discussed the glass.\n\n“{WORDS}”",
            f"### Comments\n\n“{WORDS}” Director Stone said.",
        ):
            with self.subTest(paragraph=changed):
                self.assertIsNone(hint(LEAD + "\n\n" + changed))
        self.assertIsNone(hint(BODY.replace("Ben King", "Ben Stone")))
        self.assertIsNone(hint(reference=chunk("North Star: Season One")))
        self.assertIsNone(reported_interview_answer_hint(BODY, {"R1": chunk(), "R2": chunk(edition=19)}))
        self.assertIsNone(hint(reference=chunk(text=STAFF.replace("Director", "Episode Director"))))
        self.assertIsNone(hint(BODY.replace("director [Anna", "assistant director [Anna")))
        self.assertIsNone(hint(BODY.replace("_North Star: Finale_", "_Star_ and _North Star: Finale_")))
        self.assertIsNotNone(hint(LEAD + f'\n\nBen King explained, "{WORDS}"'))
