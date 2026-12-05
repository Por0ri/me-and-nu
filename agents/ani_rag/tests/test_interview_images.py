from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image

from ani_rag.agents.content_generation.layout_director import ImageCopyMismatchError, direct_card_layouts
from ani_rag.content import CardDraft, ImageAsset
from ani_rag.firecrawl_adapter import FirecrawlMCPAdapter
from ani_rag.interview_images import interview_image_query, interview_image_role
from ani_rag.model_services import EvidenceBoundGenerationService
from ani_rag.models import CollectionMethod, EvidenceDocument, EvidenceType, RagContentType, WorkLinkStatus
from ani_rag.retrieval import RetrievedEvidence, chunk_document
from ani_rag.web_images import WebSearchImageReader, _is_collage_or_product_result


class InterviewImageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.name = "Taichi Ishidate"
        self.quote = "Rather than desired, I’d say I was already posing myself to be its director."
        self.source = {"title": "Violet Evergarden Director Interview", "url": "https://example.org/interview",
                       "verified_claims": [
                           {"kind": "attributed_quote", "speaker": self.name, "attribution_excerpt": self.quote,
                            "claim": self.quote, "interview_answer": {"speaker": self.name, "detail": self.quote}},
                           {"kind": "rag_context", "claim": f"director {self.name}",
                            "people_credit": {"name": self.name, "relation": "director"}},
                       ]}
        self.illustration = ImageAsset("art", "https://example.org/violet.jpg", "firecrawl_web_images", "candidate",
                                       (30,), None, None, "", image_role="web_search_candidate",
                                       alt_text=f"Violet Evergarden Director {self.name} Interview")

    def test_search_uses_one_verified_interviewee_and_their_own_credit(self):
        self.assertEqual(interview_image_query(self.source), "Taichi Ishidate director portrait photo")
        quote, credit = self.source["verified_claims"]
        other = {**credit, "people_credit": {"name": "Someone Else", "relation": "director"}}
        self.assertEqual(interview_image_query({"verified_claims": [quote, other]}),
                         "Taichi Ishidate portrait photo")
        second = {**quote, "speaker": "Someone Else", "interview_answer": {"speaker": "Someone Else"}}
        self.assertEqual(interview_image_query({"verified_claims": [quote, second, credit]}), "")
        self.assertEqual(interview_image_query({"title": self.source["title"]}), "")

    async def test_verified_person_photo_and_character_art_send_distinct_firecrawl_requests(self):
        adapter = FirecrawlMCPAdapter()
        adapter.list_tools = AsyncMock(return_value=("firecrawl_search",))
        local = AsyncMock()
        local.candidates_for.return_value = ()
        doc = SimpleNamespace(title="A Silent Voice (movie) - Anime News Network")
        with TemporaryDirectory() as directory, patch.object(adapter, "_client") as connect:
            client = connect.return_value
            client.call_tool.return_value = {"structuredContent": {"data": {"images": []}}}
            reader = WebSearchImageReader(local, adapter, asset_dir=Path(directory))
            await reader.search_for_generation(
                [doc], query="Naoko Yamada director portrait photo", content_type=RagContentType.PEOPLE,
                menu_work_ids=(13,), person_portrait=True,
            )
            _, portrait = client.call_tool.call_args.args
            self.assertEqual(portrait["query"], "Naoko Yamada director portrait photo")
            self.assertIn("photograph of the named real person", portrait["objective"])
            self.assertNotIn("Find distinct, clean anime art", portrait["objective"])
            await reader.search_for_generation(
                [doc], query="Shoko character portrait", content_type=RagContentType.CHARACTER, menu_work_ids=(13,),
            )
            _, character = client.call_tool.call_args.args
            self.assertEqual(character["query"], "Shoko character portrait " + doc.title)
            self.assertIn("Find distinct, clean anime art", character["objective"])
            self.assertEqual(portrait["sources"], character["sources"])
            self.assertEqual(client.call_tool.call_count, 2)

    def test_page_title_does_not_identify_the_picture(self):
        self.assertEqual(interview_image_role(self.illustration, self.name, (30,)), "verify_work_visual")
        named_photo = replace(self.illustration, alt_text="Portrait of Taichi Ishidate")
        self.assertEqual(interview_image_role(named_photo, self.name, (30,)), "portrait_candidate")
        self.assertEqual(interview_image_role(named_photo, self.name, (3,)), "unrelated")
        self.assertEqual(interview_image_role(replace(named_photo, image_role="character:main"), self.name, (30,)),
                         "work_art")

    def test_product_hit_is_filtered_but_genuine_interview_and_trailer_remain_eligible(self):
        self.assertTrue(_is_collage_or_product_result("Violet Evergarden", "", "https://www.ebay.com/itm/1234"))
        self.assertTrue(_is_collage_or_product_result("Violet Evergarden WALL POSTER  PRINT", "", "https://shop.example/violet"))
        self.assertFalse(_is_collage_or_product_result(self.illustration.alt_text, "", self.source["url"]))
        self.assertFalse(_is_collage_or_product_result("Violet Evergarden (Trailer)", "", "https://www.netflix.com/title/12"))

    async def test_writer_sees_image_roles_before_writing_the_interview(self):
        now = datetime.now(timezone.utc)
        doc = EvidenceDocument("d", RagContentType.PEOPLE, self.source["title"], self.source["url"],
                               "web", now, EvidenceType.REFERENCE_FACT, CollectionMethod.MANUAL_IMPORT, "en",
                               body=self.quote, menu_work_ids=(30,), work_link_status=WorkLinkStatus.MATCHED)
        chunk, = chunk_document(doc)
        for claim in self.source["verified_claims"]:
            claim["chunk_ids"] = [chunk.chunk_id]
        retrieval = RetrievedEvidence("r", (doc,), (chunk,), self.quote, RagContentType.PEOPLE, (30,), (), now)
        photo = replace(self.illustration, asset_id="photo", source_url="https://example.org/photo.jpg",
                        alt_text="Portrait of Taichi Ishidate")
        self.source["verified_claims"][0]["translation_credit"] = {
            "original_publication": "Issue 2", "translator": "M. Han"}
        claim = {"text": self.quote, "evidence_refs": ["C1"], "attribution": self.name}
        deck = {"title": "감독의 답변", "summary": "요약", "keywords": ["감독"], "editorial_angle": "질문",
                "cover_mode": "regular", "ending_mode": "ending", "cards": [
                    {"image_asset_id": img.asset_id, "headline": "이시다테 감독", "body": "답변", "claims": [claim]}
                    for img in (self.illustration, photo)]}
        model = AsyncMock()
        model.generate_json.side_effect = [deck, {"body": "감독 인터뷰", "claims": [claim]}]
        with patch("ani_rag.model_services.direct_card_layouts", side_effect=lambda _, cards, *a, **kw: cards):
            draft = await EvidenceBoundGenerationService(model).generate(
                retrieval, image_candidates=(self.illustration, photo), primary_web_source=self.source,
            )
        deck_call, detail_call = model.generate_json.await_args_list
        materials = deck_call.kwargs["user_payload"]["materials"]
        self.assertEqual([a["interview_image_use"] for a in materials["image_candidates"]],
                         ["verify_work_visual", "portrait_candidate"])
        self.assertIn("verified creative", materials["primary_web_source"]["interview_visual_policy"])
        for inputs in (materials, detail_call.kwargs["user_payload"]):
            answer, credit = inputs["retrieved_chunks"][0]["verified_uses"]
            self.assertEqual(answer, {"kind": "attributed_quote", "supported_fact": self.quote,
                                      "required_claim_attribution": self.name})
            self.assertEqual(credit["people_credit"]["relation"], "director")
        self.assertIn("Issue 2 · 번역 M. Han", draft.source_footer)
        self.assertEqual(draft.detail_claims[0].attribution, self.name)

    async def test_work_illustration_can_support_a_directing_decision_but_not_a_director_portrait(self):
        card = CardDraft("one", "cover", "이 감독은 누구?", "사진 속 이시다테 타이치를 만나봐.", (), "art")
        model = AsyncMock()
        model.generate_json_with_images.return_value = {"cards": [{
            "card_id": "one", "copy_position": "bottom", "image_matches_copy": False, "image_quality_acceptable": True,
            "image_match_reason": "Illustration shows Violet, not a director portrait",
            "image_search_subject": self.name,
        }]}
        with TemporaryDirectory() as folder:
            file = Path(folder) / "art.png"
            Image.new("RGB", (480, 700)).save(file)
            asset = replace(self.illustration, local_path=str(file))
            with self.assertRaises(ImageCopyMismatchError):
                await direct_card_layouts(model, [card], {"art": asset}, interview_speaker=self.name, work_ids=(30,))
            story = replace(card, headline="바이올렛의 연출은 어떻게 시작됐을까?",
                            body="이시다테 감독은 연출을 맡기 전부터 이미 감독처럼 준비하고 있었다고 했어.")
            model.generate_json_with_images.return_value["cards"][0].update(
                image_matches_copy=True, image_match_reason="Recognizable artwork of the work being discussed",
            )
            directed, = await direct_card_layouts(model, [story], {"art": asset}, interview_speaker=self.name, work_ids=(30,))
            self.assertEqual((directed.body, directed.image_asset_id), (story.body, story.image_asset_id))
        request = model.generate_json_with_images.await_args.kwargs["user_payload"]
        self.assertEqual(request["pages"][0]["interview_image_use"], "verify_work_visual")
        self.assertEqual(request["interview_speaker"], self.name)
