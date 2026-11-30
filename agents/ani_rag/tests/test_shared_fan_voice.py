"""When both agent packages are present, their independently shipped voices must agree."""

from pathlib import Path
import unittest

from ani_rag.fan_voice import FAN_VOICE
from ani_rag.prompts import DETAIL_WRITER_PROMPT, GENERATION_SYSTEM_PROMPT, REVIEW_SYSTEM_PROMPT


class SharedFanVoiceTests(unittest.TestCase):
    def test_each_rag_prompt_includes_the_shared_voice_once(self):
        for prompt in (GENERATION_SYSTEM_PROMPT, DETAIL_WRITER_PROMPT, REVIEW_SYSTEM_PROMPT):
            with self.subTest(prompt=prompt[:60]):
                self.assertEqual(prompt.count(FAN_VOICE), 1)

    def test_period_and_rag_ship_identical_voice(self):
        project = Path(__file__).resolve().parents[1]
        period_agent = project.parent / "ani_me;nu"
        if not period_agent.is_dir():
            self.skipTest("Standalone ani_rag checkout")
        period_copy = period_agent / "src/ani_menu_agent/fan_voice.py"
        rag_copy = project / "src/ani_rag/fan_voice.py"
        self.assertEqual(period_copy.read_text(encoding="utf-8"), rag_copy.read_text(encoding="utf-8"))
