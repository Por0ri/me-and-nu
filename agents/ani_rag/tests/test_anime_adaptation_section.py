import unittest

from ani_rag.article_subject import anime_adaptation_section


class AnimeAdaptationSectionTests(unittest.TestCase):
    def test_cross_media_article_uses_named_anime_table_only(self):
        title = "Example - Moegirlpedia"
        url = "https://zh.moegirl.org.cn/en/Example"
        body = ("# Example\n## Adaptations\n### Manga\n" + "novel " * 8000 +
                "\n### Anime Adaptation\n| **Example** |\n| Premiere Date | 2013 |\n"
                "| Total Episodes | 13 |\n#### Staff\nDirector A\n### Game\nGame Director B")
        subject, snippet = anime_adaptation_section(title, url, body)
        self.assertEqual(subject, "Example")
        self.assertIn("Director A", snippet)
        self.assertNotIn("Game Director", snippet)
        self.assertNotIn("novel", snippet)
        self.assertIsNone(anime_adaptation_section(title, url, body.replace("**Example**", "**Sequel**")))
        self.assertIsNone(anime_adaptation_section(title, "https://example.org/", body))
