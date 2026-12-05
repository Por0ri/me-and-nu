from types import SimpleNamespace
from unittest import TestCase

from ani_rag.article_credits import (
    ann_interview_answer_hint, article_credits, chunk_credit_matches, complete_named_interview_answer,
    translated_interview_answer_hint,
)
from ani_rag.content import web_claims_can_generate
from ani_rag.interview_story import interview_subject, verified_interview_answer
from ani_rag.models import RagContentType
from ani_rag.source_evidence import interview_speaker_label
from ani_rag.translated_interview import translated_interview_turn


ROOT = "https://www.animenewsnetwork.com"
PAGE = ROOT + "/feature/2019-08-28/interview-demon-slayer-producer-yuma-takahashi/.149177"
EDITION = ROOT + "/encyclopedia/anime.php?id=21101"
HEAD = "Interview: Demon Slayer producer Yuma Takahashi"
ANSWER = "**Yūma Takahashi:** We drew the scene in ink before putting it on screen."
LATER = "We also tried a different approach for the ending."
BODY = (
    f"# {HEAD}\n\nby Reporter\n\n[Demon Slayer: Kimetsu no Yaiba]({EDITION}) is a TV series. "
    f"We spoke with producer [Yūma Takahashi]({ROOT}/encyclopedia/people.php?id=88219).\n\n"
    f"**How did you start the scene?**\n\n{ANSWER}\n\n**What about the ending?**\n\n{LATER}"
)
STAFF = "Producer\n:\nAkifumi Fujio\nHikaru Kondo\nMasanori Miyake\nYuma Takahashi\n2nd Key Animation\n:\nAnother Person"


def chunk(url=EDITION, source_id="ann_encyclopedia", text=STAFF):
    return SimpleNamespace(source_id=source_id, source_url=url, text=text)


def hint(body=BODY, refs=None):
    credits = article_credits(RagContentType.PEOPLE, body, title=HEAD, url=PAGE)
    return ann_interview_answer_hint(HEAD, PAGE, body, credits, refs if refs is not None else {"R2": chunk()})


class FirsthandInterviewHintTests(TestCase):
    def test_film_making_book_uses_identified_guest_and_exact_movie_staff(self):
        title = "Koe no Katachi: Director Naoko Yamada Interview - Sakuga Blog"
        url = "https://blog.sakugabooru.com/2017/05/30/koe-no-katachi-director-naoko-yamada-interview/"
        prompt = "– **First, please tell us how you chose to direct the movie.**"
        passage = "I wanted to direct the movie after I read the manga."
        body = ("_Koe no Katachi_ / _A Silent Voice_ creator interviews explore the movie. "
                "We begin with its director Naoko Yamada.\n\n### Koe no Katachi Director Interview\n\n**Naoko Yamada**"
                "\n\n[![](https://img.example/director.jpg)](https://img.example/large.jpg)"
                f"\n\n* * *\n\n{prompt}\n\n{passage} It was a close collaboration."
                "\n\n**Source: Koe no Katachi Making Book, which is sadly no longer officially available.**"
                "\n\n* * *\n\n4 Comments\n\nI directed a different film.")
        table = "| **Director**: [Naoko Yamada](https://www.animenewsnetwork.com/encyclopedia/people.php?id=39705)<br>**Script**: Another Person |"
        ref = SimpleNamespace(title="A Silent Voice (movie) - Anime News Network",
                              source_url=ROOT + "/encyclopedia/anime.php?id=16661", source_id="ann_encyclopedia", text=table)

        def match(text=body, row=ref, origin=url):
            credits = article_credits(RagContentType.PEOPLE, text, title=title, url=origin)
            return translated_interview_answer_hint(title, origin, text, credits, {"R2": row})

        hint = match()
        self.assertEqual((hint["speaker"], hint["printed_answer"], hint["staff_credit_refs"]),
                         ("Naoko Yamada", passage, ["R2"]))
        self.assertEqual(hint["translation_credit"], {"original_publication": "Koe no Katachi Making Book"})
        self.assertEqual(interview_speaker_label(body, "Naoko Yamada", hint["attribution_excerpt"], passage,
                                                title=title, url=url), "Naoko Yamada")
        unsupported = [{"status": "insufficient", "claim": passage}]
        self.assertIsNone(complete_named_interview_answer(unsupported, hint))
        accepted = {"status": "attributed_quote", "claim": passage, "speaker": "Naoko Yamada",
                    "interview_answer": {"speaker": "Naoko Yamada", "subject": "why the director wanted the job",
                                         "detail": "a verifier's paraphrase"}}
        result = complete_named_interview_answer([accepted], hint)
        self.assertIs(result, accepted)
        self.assertIsNone(result["interview_answer"])  # Caller binds the actual printed question and answer.
        self.assertEqual(result["evidence_refs"], ["R2"])
        wrong_person = {**accepted, "interview_answer": {"speaker": "Other Person"}}
        self.assertIsNone(complete_named_interview_answer([wrong_person], hint))
        for edit in (
            body.replace("**Naoko Yamada**", "**Naoko Yamada**\n\n**Second Guest**"),
            body.replace("its director Naoko", "its artist Naoko"),
            body.replace("Source: Koe no Katachi Making Book", "Source: Another Making Book"),
            body.replace(passage, "Reporter: " + passage),
            body.replace(passage, "A reporter explained the film in great detail."),
            body.replace("### Koe no Katachi Director Interview", "### Another Director Interview"),
            body.replace("**Source:", "**Related article:"),
        ):
            with self.subTest(edit=edit):
                self.assertIsNone(match(text=edit))
        for change in ({"title": "A Silent Voice (TV) - Anime News Network"},
                       {"title": "Another Silent Voice (movie) - Anime News Network"},
                       {"source_url": "https://other.example/encyclopedia/anime.php?id=16661"},
                       {"text": table.replace("**Director**", "**Unit Director**")},
                       {"text": table.replace("Naoko Yamada", "Another Director")}):
            with self.subTest(change=change):
                self.assertIsNone(match(row=SimpleNamespace(**{**vars(ref), **change})))
        self.assertIsNone(match(origin=url.replace("sakugabooru.com/", "sakugabooru.com.example.org/")))

    def test_ann_staff_panel_uses_only_the_opening_named_director_and_exact_credit(self):
        title = "Interview: The Staff of Mob Psycho 100"
        url = ROOT + "/feature/2019-09-09/interview-the-staff-of-mob-psycho-100/.150874"
        edition = ROOT + "/encyclopedia/anime.php?id=18064"
        person = ROOT + "/encyclopedia/people.php?id=84034"
        designer = ROOT + "/encyclopedia/people.php?id=72522"
        text = "I express my feelings right away. Mob needs more time to say how he feels."
        opening = "**Yuzuru Tachikawa:** " + text
        body = (f"# {title}\n\n[Mob Psycho 100]({edition}) is a TV anime. We sat down with "
                f"director [Yuzuru Tachikawa]({person}) and character designer [Yoshimichi Kameda]({designer})."
                f"\n\n**How are you different from Mob?**\n\n{opening}"
                "\n\n**How did you draw him?**\n\n**Yoshimichi Kameda:** I drew him with a pencil.")
        staff = f"| **Director**: [Yuzuru Tachikawa]({person})<br>**Script**: [Yoshimichi Kameda]({designer}) |"
        def panel(source=body, table=staff, ref_url=edition):
            credits = article_credits(RagContentType.PEOPLE, source, title=title, url=url)
            refs = {"R7": chunk(url=ref_url, text=table)}
            return ann_interview_answer_hint(title, url, source, credits, refs)

        result = panel()
        self.assertEqual((result["speaker"], result["printed_answer"], result["staff_credit_refs"]),
                         ("Yuzuru Tachikawa", text, ["R7"]))
        self.assertEqual(interview_speaker_label(body, result["speaker"], result["attribution_excerpt"], text),
                         result["speaker"])
        claims = [{"claim": text, "status": "attributed_quote", "speaker": result["speaker"],
                   "attribution_excerpt": opening}]
        self.assertIs(complete_named_interview_answer(claims, result), claims[0])
        self.assertEqual((claims[0]["evidence_refs"], claims[1]["claim"]), (["R7"], "director Yuzuru Tachikawa"))
        for source, table, ref in (
            (body.replace("**Yuzuru Tachikawa:**", "**Tachikawa:**"), staff, edition),
            (body.replace(opening, opening + " **Kameda:** He is right."), staff, edition),
            (body.replace("with director", "with assistant director"), staff, edition),
            (body.replace("How are you different from Mob?**", "How are you different from Mob?**\n\nNarrator."), staff, edition),
            (body, staff.replace("**Director**", "**Unit Director**"), edition),
            (body, staff.replace("Yuzuru Tachikawa", "Yoshimichi Kameda"), edition),
            (body, staff.replace(person, designer), edition),
            (body, staff, edition + "0"),
        ):
            with self.subTest(source=source, table=table, ref=ref):
                self.assertIsNone(panel(source, table, ref))
        for changes in (
            {"speaker": "Tachikawa"}, {"speaker": "Yoshimichi Kameda"},
            {"claim": "I drew him with a pencil."}, {"attribution_excerpt": "**Yoshimichi Kameda:** " + text},
            {"claim": text.replace("more time", "some time")}, {"status": "insufficient"},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(complete_named_interview_answer([{**claims[0], **changes}], result))

    def test_translation_needs_named_turn_original_issue_and_staff_of_the_right_edition(self):
        title = "Violet Evergarden Interview - Director Taichi Ishidate, Magazine Vol.2 - Sakuga Blog"
        url = "https://blog.sakugabooru.com/2018/01/13/director-interview/"
        question = "**─** **What did you draw, director Ishidate?**"
        answer = "I drew the gardens before we worked on the characters."
        body = ("A translation of an interview with its director Taichi Ishidate, about the drawings.\n\n"
                "_Translated by [megax](https://example.org/megax), originally published in [Magazine Vol.2](https://example.org/issue)._"
                f"\n\n* * *\n\n{question}\n\n{answer}")
        ref = SimpleNamespace(title="Violet Evergarden", source_id="ann_encyclopedia", text="Director\n:\nTaichi Ishidate")
        from ani_rag.translated_interview import translated_interview_subject
        self.assertIsNone(translated_interview_subject(title, url, body))
        named_lead = body.replace("A translation", "Violet Evergarden gets a translation")
        self.assertEqual(translated_interview_subject(title, url, named_lead), "Violet Evergarden")
        self.assertIsNone(translated_interview_subject(title, url, named_lead.replace("Violet Evergarden", "Other Series")))
        credits = article_credits(RagContentType.PEOPLE, body, title=title, url=url)
        self.assertIsNotNone(translated_interview_answer_hint(title, url, body, credits, {"R1": ref}))
        for wrong_title, wrong_url, wrong_body in (
            (title, url.replace("sakugabooru.com", "sakugabooru.com.example.org"), body),
            (title.replace("Magazine Vol.2", "another issue"), url, body),
            (title, url, body.replace("Translated by", "Shared by")),
            (title, url, body.replace("director Taichi Ishidate,", "director Taichi Ishidate and a producer,")),
            (title, url, body.replace("director Ishidate?", "the director?")),
            (title, url, body.replace(answer, "Editor's note: " + answer)),
            (title, url, body.replace(answer, "In the editor's opinion, I did most of the work.")),
            (title, url, body.replace(answer, "She said, “I drew the gardens before the characters.”")),
            (title, url, body + "\n\nOther Person: I was the one drawing the gardens."),
            (title, url, body.replace(question, "## Comments\n\n" + question)),
        ):
            with self.subTest(title=wrong_title, url=wrong_url, body=wrong_body):
                self.assertIsNone(translated_interview_turn(wrong_title, wrong_url, wrong_body))
        for field, value in (("title", "Violet Evergarden: The Movie"), ("source_id", "web_discovery:fan"),
                             ("text", "Director\n:\nOther Person\nComposer\n:\nTaichi Ishidate")):
            with self.subTest(field=field):
                wrong = SimpleNamespace(**{**vars(ref), field: value})
                self.assertIsNone(translated_interview_answer_hint(title, url, body, credits, {"R1": wrong}))

    def test_retrieval_prefers_the_staff_table_over_a_headline_or_a_different_edition(self):
        credits = article_credits(RagContentType.PEOPLE, BODY, title=HEAD, url=PAGE)
        self.assertEqual(credits[0].ann_staff_url, EDITION)
        self.assertEqual(chunk_credit_matches(credits, STAFF, source_url=EDITION), 1)
        self.assertEqual(chunk_credit_matches(credits, STAFF, source_url=EDITION + "0"), 0)
        self.assertEqual(chunk_credit_matches(credits, HEAD, source_url=EDITION), 0)

    def test_first_named_answer_points_only_to_the_linked_edition_staff_record(self):
        result = hint(refs={"R1": chunk(url=EDITION + "0"), "R2": chunk()})
        self.assertEqual(result, {"speaker": "Yūma Takahashi", "attribution_excerpt": ANSWER, "staff_credit_refs": ["R2"],
                                  "credit_passage": "producer Yūma Takahashi", "role": "producer",
                                  "question": "How did you start the scene?"})
        passage = ANSWER.split("** ")[1]
        self.assertEqual(interview_speaker_label(BODY, result["speaker"], ANSWER, passage), result["speaker"])
        self.assertIsNone(interview_speaker_label(BODY, result["speaker"], LATER, LATER))
        self.assertFalse(web_claims_can_generate([result], RagContentType.PEOPLE))

    def test_missing_name_or_staff_or_conflicting_speaker_is_not_a_hint(self):
        for bad in (
            BODY.replace("**Yūma Takahashi:** ", ""), BODY.replace("**Yūma Takahashi:", "**Ken Tanaka:"),
            BODY.replace(LATER, "**Other Speaker:** " + LATER), BODY.replace(LATER, "Other Speaker: " + LATER),
            BODY.replace("**How did you start the scene?**", "How did you start the scene?"),
        ):
            with self.subTest(body=bad):
                self.assertIsNone(hint(body=bad))
        for wrong in (
            chunk(url=EDITION + "0"), chunk(source_id="enwiki"),
            chunk(text=STAFF.replace("Producer\n", "Director\n")),
            chunk(text=STAFF.replace("Yuma Takahashi\n", "Director\n:\nYuma Takahashi\n")),
            chunk(text="Interview: Demon Slayer producer Yuma Takahashi"), chunk(text=STAFF.replace("Yuma", "Yuki")),
        ):
            with self.subTest(ref=wrong):
                self.assertIsNone(hint(refs={"R1": wrong}))

    def test_attach_the_printed_complete_answer_and_its_verified_staff_credit(self):
        passage = ANSWER.partition(":** ")[2]
        rows = [{"status": "attributed_quote", "claim": passage, "interview_answer": None}]
        restored = complete_named_interview_answer(rows, hint())
        self.assertEqual(restored["attribution_excerpt"], ANSWER)
        self.assertEqual(restored["speaker"], "Yūma Takahashi")
        self.assertEqual(interview_speaker_label(BODY, restored["speaker"], restored["attribution_excerpt"], passage),
                         restored["speaker"])
        self.assertEqual((rows[1]["claim"], rows[1]["evidence_refs"]), ("producer Yūma Takahashi", ["R2"]))
        for invalid in ({"status": "insufficient"}, {"speaker": "Another Person"}, {"claim": LATER},
                        {"claim": passage.split(" before")[0]}):
            with self.subTest(invalid=invalid):
                attempted = [{**rows[0], **invalid}]
                self.assertIsNone(complete_named_interview_answer(attempted, hint()))
                self.assertEqual(len(attempted), 1)
        vague = {"status": "attributed_quote", "claim": "Yes."}
        self.assertIsNone(complete_named_interview_answer([vague], {
            **hint(), "attribution_excerpt": "**Yūma Takahashi:** Yes.",
        }))

    def test_credited_works_and_reported_choices_are_separate_from_an_interview_answer(self):
        for title in ("Music and staff credits", "Character profiles", "Original Soundtrack"):
            self.assertIsNone(interview_subject(title, "The staff discussed the songs in an interview."))
        self.assertEqual(interview_subject("Violet Evergarden Interview - Director Taichi Ishidate", ""), "interview")
        focus = {"speaker": "Shoichiro Taguchi", "subject": "Tanaka", "detail": "his monologue encouraged him"}
        record = {"claim": "Shoichiro Taguchi chose Tanaka because his monologue encouraged him.", "kind": "rag_core"}
        for reference in ("Producer: Shoichiro Taguchi", "Taguchi chose Tanaka.", "Azuma chose Tanaka for his monologue.",
                          "Taguchi liked Yachi because her words helped him."):
            with self.subTest(reference=reference):
                self.assertIsNone(verified_interview_answer({**focus, "reference_excerpt": reference},
                                                            record, "preference", [reference]))
        self.assertIsNone(verified_interview_answer({**focus, "reference_excerpt": "Producer: Shoichiro Taguchi"},
                                                    record, "interview", ["Producer: Shoichiro Taguchi"]))
        reference = "Taguchi's favorite is Tanaka because his words gave Taguchi courage."
        self.assertIsNone(verified_interview_answer({**focus, "reference_excerpt": reference}, record, "preference", []))
        self.assertIsNone(verified_interview_answer({**focus, "detail": "chose Tanaka", "reference_excerpt": reference},
                                                    record, "preference", [reference]))
        self.assertEqual(verified_interview_answer({**focus, "reference_excerpt": reference}, record, "preference",
                                                   [reference]), focus)
