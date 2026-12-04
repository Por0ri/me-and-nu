import unittest
from dataclasses import dataclass

from ani_rag.content import web_claims_can_generate
from ani_rag.models import RagContentType
from ani_rag.theme_evidence import bind_music_credit, preferred_theme_chunks, scoped_theme_verdict, theme_targets
from ani_rag.web_discovery import _candidate_quote_text


@dataclass
class Reference:
    chunk_id: str
    title: str
    text: str
    source_id: str = "ann_encyclopedia"


class NarrativeMusicCreditTests(unittest.TestCase):
    role = '"The Real Folk Blues" is the first ending theme for Cowboy Bebop.'
    credit = 'The song was performed by Seatbelts, featuring vocals by Mai Yamane.'
    body = ('### "The Real Folk Blues"\n\n**"The Real Folk Blues"** is the first ending theme for '
            '_Cowboy Bebop_. The song was performed by Seatbelts, featuring vocals by '
            '[Mai Yamane](https://example.org/artist "Mai Yamane").')
    text = ('Opening Theme:\n"Tank!" by Seatbelts (eps 1-25)\nEnding Theme:\n'
            '#1: "The Real Folk Blues" by Seatbelts featuring Mai Yamane\n'
            '#3: "Blue" by Seatbelts featuring Mai Yamane (ep 26)')

    def bind(self, passage, body=None, text=None, work="Cowboy Bebop"):
        reference = Reference("ref", work, self.text if text is None else text)
        return bind_music_credit(passage, self.body if body is None else body, [reference], _candidate_quote_text)

    def test_bind_printed_ending_and_singers_together(self):
        expected = self.role + " " + self.credit
        self.assertEqual(self.bind(self.credit), expected)
        self.assertEqual(self.bind(expected), expected)
        self.assertEqual(self.bind('"Tank!" is the opening song.'), '"Tank!" is the opening song.')
        for sentence in ("오프닝곡 〈Tank!〉는 시트벨츠가 연주했어.", "「Tank!」は本作のオープニングテーマ。"):
            self.assertEqual(self.bind(sentence), sentence)
        self.assertIsNone(self.bind(expected.replace("Folk Blues", "Folk Songs")))
        self.assertIsNone(self.bind(self.credit.replace("Mai Yamane", "Other Singer"),
                                    body=self.body.replace("Mai Yamane", "Other Singer")))

    def test_credit_on_another_song_edition_or_role_is_insufficient(self):
        for bad in (self.text.replace('Folk Blues" by Seatbelts', 'Folk Blues" by A Cover Band'),
                    self.text.replace('Folk Blues" by Seatbelts featuring Mai Yamane', 'Folk Blues" by Seatbelts'),
                    self.text.replace("#1:", "#2:"), self.text.replace("Ending Theme:", "Insert Song:")):
            with self.subTest(text=bad):
                self.assertIsNone(self.bind(self.credit, text=bad))
        self.assertIsNone(self.bind(self.credit, work="Cowboy Bebop: The Movie"))
        self.assertIsNone(self.bind(self.credit, body=self.body.replace("**\"The Real Folk Blues", 'Contrary to the rumor **"The Real Folk Blues')))

    def test_do_not_join_across_paragraphs_or_competing_subjects(self):
        for body in (self.role + "\n\n" + self.credit,
                     self.role + "\n### Other songs\n" + self.credit,
                     self.role + ' "Blue" is another song. ' + self.credit,
                     self.body + "\n\n" + self.body):
            with self.subTest(body=body):
                self.assertIsNone(self.bind(self.credit, body=body))
        self.assertIsNone(self.bind("It was recorded twice."))
        self.assertIsNone(self.bind("이 곡은 두 번 녹음했어."))

    def test_generation_reassesses_already_queued_orphan_music_claim(self):
        claims = [{"kind": "rag_core", "claim": '"Tank!" is the opening song.'},
                  {"kind": "rag_context", "claim": self.credit}]
        self.assertFalse(web_claims_can_generate(claims, RagContentType.MUSIC))
        self.assertTrue(web_claims_can_generate(claims, RagContentType.GUIDE))
        claims[1]["claim"] = self.role + " " + self.credit
        self.assertTrue(web_claims_can_generate(claims, RagContentType.MUSIC))

    def test_official_prose_must_credit_same_song_in_adjacent_sentences(self):
        anchor = "Moon Parade is the opening theme of Starlit Parade."
        singer = "The theme is performed by Glass Bird."
        pair = anchor + " " + singer
        article = "Starlit Parade is a TV anime. " + pair
        self.assertEqual(self.bind(singer, body=article, text=article, work="Theme announcement"), pair)
        self.assertEqual(self.bind(pair, body=article, text=article, work="Theme announcement"), pair)
        for unrelated in (pair.replace("Moon Parade", "Other Track"), pair.replace("opening", "ending"),
                          pair.replace("Starlit Parade.", "Starlit Parade: The Movie."),
                          pair.replace("Glass Bird", "Another Singer"), anchor + "\n\n" + singer,
                          anchor + " Another track is also included. " + singer, pair + " " + pair):
            with self.subTest(reference=unrelated):
                self.assertIsNone(self.bind(singer, body=article, text=unrelated, work="Theme announcement"))
        self.assertIsNone(self.bind(singer, body=article, text=singer, work="Theme announcement"))


class EditionThemeTests(unittest.TestCase):
    def setUp(self):
        self.first = r'### [Tokyo Ghoul Opening \| "Unravel" by TK from Ling Toshite Sigure]'
        self.second = r"### [Tokyo Ghoul √A Opening 2 \| Munou by österreich]"
        self.targets = theme_targets(self.first + "\n" + self.second, [
            {"titles": ["Tokyo Ghoul", "東京喰種"]}, {"titles": ["Tokyo Ghoul √A", "東京喰種√A"]},
        ])
        self.refs = {
            "R1": Reference("first", "Tokyo Ghoul (TV) - Anime News Network",
                            '**Opening Theme:**\n\n#1: "Unravel" by tk of Ling Tosite Sigure'),
            "R2": Reference("second", "Tokyo Ghoul √A", 'Opening Theme:\n"Munō" by österreich\n'
                            'Insert song:\n"unravel" by TK from Ling Tosite Sigure (ep 12)'),
        }

    def test_title_role_and_spelling_are_used_without_transferring_a_sequel_credit(self):
        chunks = [(0.8, self.refs["R2"]), (0.4, self.refs["R1"])]
        self.assertEqual(preferred_theme_chunks(self.targets, chunks, 0.3), {"first"})
        self.assertEqual(preferred_theme_chunks(self.targets, chunks, 0.5), set())
        for verdict in ("supported", "contradicted"):
            self.assertEqual(scoped_theme_verdict(self.first, verdict, ["R2"], self.targets, self.refs),
                             ("insufficient", []))
            self.assertEqual(scoped_theme_verdict(self.first, verdict, ["R1"], self.targets, self.refs),
                             (verdict, ["R1"]))
        self.assertEqual(scoped_theme_verdict(self.first, "contradicted", ["R1", "R2"], self.targets, self.refs),
                         ("contradicted", ["R1", "R2"]))
        self.assertEqual(scoped_theme_verdict('"Unravel" by TK from Ling Toshite Sigure', "supported",
                                              ["R2"], self.targets, self.refs), ("insufficient", []))

    def test_unknown_or_unscoped_contradictions_still_hold(self):
        self.refs["R3"] = Reference("editorial", "Tokyo Ghoul √A", "The opening of the first series was different.")
        self.refs["R4"] = Reference("news", "Tokyo Ghoul √A", "Opening Theme: A comparison.", source_id="editor")
        for refs in (["R3"], ["R4"], ["R2", "R3"], ["bad"]):
            self.assertEqual(scoped_theme_verdict(self.first, "contradicted", refs, self.targets, self.refs),
                             ("contradicted", refs))
        self.assertEqual(scoped_theme_verdict("One studio made both seasons.", "contradicted", ["R2"],
                                              self.targets, self.refs), ("contradicted", ["R2"]))
        self.assertEqual(scoped_theme_verdict(self.first.replace("Sigure", "another singer"), "contradicted", ["R2"],
                                              self.targets, self.refs), ("contradicted", ["R2"]))

    def test_shared_remake_name_cannot_identify_an_edition(self):
        entries = [{"titles": ["Series", "Series 1999"]}, {"titles": ["Series", "Series 2011"]}]
        self.assertEqual(theme_targets("Series Opening | Song", entries), ())
        claim = "Series 2011 Opening | Song"
        targets = theme_targets(claim, entries)
        refs = {"R": Reference("both", "Series (TV)", "Opening Theme: Song")}
        self.assertFalse(preferred_theme_chunks(targets, [(0.7, refs["R"])], 0.2))
        self.assertEqual(scoped_theme_verdict(claim, "supported", ["R"], targets, refs), ("insufficient", []))
