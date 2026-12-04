import unittest
from types import SimpleNamespace

from ani_rag.catalog import LocalWorkCatalog
from ani_rag.theme_evidence import scoped_theme_verdict, theme_targets
from ani_rag.theme_tables import wiki_theme_table


class ThemeTableTests(unittest.TestCase):
    catalog = LocalWorkCatalog()
    fandom_title = "Music | Bleach Wiki | Fandom"
    fandom_url = "https://bleach.fandom.com/wiki/Music"
    fandom = """**Thousand-Year Blood War** news

# Music
## Bleach Anime Themes
| **Opening Themes** |
| **#** | **Title** | **Artist** | **Episodes** | **Video** |
| 1 | D-tecnoLife | UVERworld | 26-51 | trailer |
## Movie Soundtracks
| **Opening Themes** |
| **#** | **Title** | **Artist** | **Episodes** | **Video** |
| 1 | Movie song | Singer | 1-5 | trailer |
"""
    wiki_url = "https://en.wikipedia.org/wiki/List_of_Bleach_soundtracks"
    wiki_title = "List of Bleach soundtracks - Wikipedia"
    wiki = """The manga has a discography. The soundtrack for the [Bleach](https://en.wikipedia.org/wiki/Bleach_(TV_series) "Bleach (TV series)") anime adaptation is listed here.
## Singles
### TV Animation
#### Opening themes
| Year | Title | Artist | Charts | Ref. |
| --- | --- | --- | --- | --- |
| 2005 | "Asterisk"<br>- Used as opening theme for episodes 1–25 | Orange Range | 1 | 2 |
| "D-tecnoLife"<br>- Used as opening theme for episodes 26–51 | UVERworld | 4 | 6 |
### Movie
#### Opening themes
| Year | Title | Artist | Charts | Ref. |
| 2007 | "Film song"<br>- Used as opening theme for episodes 1–10 | Singer | 4 | 6 |
"""

    def parse(self, heading, url, text):
        return wiki_theme_table(heading, url, text, self.catalog)

    def test_tv_rows_keep_source_lines_and_skip_franchise_neighbours(self):
        fandom = self.parse(self.fandom_title, self.fandom_url, self.fandom)
        wiki = self.parse(self.wiki_title, self.wiki_url, self.wiki)
        expected = "Bleach Opening | D-tecnoLife by UVERworld"
        self.assertEqual(fandom.body, expected)
        self.assertEqual(wiki.body.splitlines(), ["Bleach Opening | Asterisk by Orange Range", expected])
        for table, original in ((fandom, self.fandom), (wiki, self.wiki)):
            row = table.rows[expected]
            self.assertIn(row.row_excerpt, original.splitlines()[row.line - 1])
            self.assertIn(row.row_excerpt, table.original_excerpt())
            self.assertIn("26", row.row_excerpt)
            self.assertNotIn("Movie", table.body)

    def test_other_work_keeps_songs_without_guessing_missing_performers(self):
        title = "Music | Shigatsu wa Kimi no Uso Wiki | Fandom"
        url = "https://shigatsu-wa-kimi-no-uso.fandom.com/wiki/Music"
        text = """# Music
## Openings
| # | Image | English | Japanese | Used from | Used until |
| --- | --- | --- | --- | --- | --- |
| OP1 | an image | Hikaru Nara | 光るなら | Episode 01 | Episode 11 |
## Covers
| # | Image | English | Japanese | Used from | Used until |
| OP1 | an image | Fan version | 光るなら | Episode 01 | Episode 11 |
"""
        table = self.parse(title, url, text)
        self.assertEqual(table.body, "Shigatsu wa Kimi no Uso Opening | Hikaru Nara")
        self.assertNotIn("an image", table.original_excerpt())

    def test_labels_from_wrong_hosts_sections_and_remix_rows_are_not_credits(self):
        for title, url, body in (
            (self.fandom_title, self.fandom_url.replace("bleach.", "naruto."), self.fandom),
            (self.fandom_title, self.fandom_url.replace("/Music", "/Character"), self.fandom),
            (self.fandom_title, self.fandom_url, self.fandom.replace("Bleach Anime Themes", "Naruto Anime Themes")),
            (self.fandom_title, self.fandom_url, self.fandom.replace("D-tecnoLife", "D-tecnoLife (cover)")),
            (self.wiki_title, self.wiki_url, self.wiki.replace("Bleach_(TV_series)", "Bleach_(manga)")),
            (self.wiki_title, self.wiki_url, self.wiki.replace("### TV Animation", "### Movie")),
            (self.wiki_title, self.wiki_url.replace("Bleach_", "Naruto_"), self.wiki),
            ("Tsumasaki - music by Anime Project", "https://open.spotify.com/track/123", self.fandom),
        ):
            with self.subTest(url=url, body=body[:60]):
                self.assertIsNone(self.parse(title, url, body))

    def test_table_requires_corroboration_in_the_right_role_and_edition(self):
        table = self.parse(self.fandom_title, self.fandom_url, self.fandom)
        targets = theme_targets(table.body, self.catalog.entries_for_work_id(37))
        for title, text, verdict in (
            ("Bleach", "Opening Theme:\nD-tecnoLife by UVERworld", "supported"),
            ("Bleach: Thousand-Year Blood War", "Opening Theme:\nD-tecnoLife by UVERworld", "insufficient"),
            ("Bleach", "Ending Theme:\nD-tecnoLife by UVERworld", "insufficient"),
            ("Bleach", "Opening Theme:\nD-tecnoLife by Singer\nAnother song by UVERworld", "insufficient"),
        ):
            ref = SimpleNamespace(title=title, text=text, source_id="ann_encyclopedia")
            with self.subTest(title=title, text=text):
                self.assertEqual(scoped_theme_verdict(table.body, "supported", ["R1"], targets, {"R1": ref},
                                                      table_row=True)[0], verdict)
