"""Tests unitarios para Gamezfull y su site handler."""

from __future__ import annotations

import unittest
import sys
from pathlib import Path

BOT_ROOT = Path(__file__).resolve().parent.parent
if str(BOT_ROOT) not in sys.path:
    sys.path.insert(0, str(BOT_ROOT))

from core.gamezfull import (
    GamezfullDownloadOption,
    GamezfullPost,
    GamezfullSearchResult,
    build_gamezfull_filename,
    is_gamezfull_url,
    parse_gamezfull_post_html,
    parse_gamezfull_search_html,
)
from sites.gamezfull_site import GamezfullHandler


class TestGamezfullEngine(unittest.TestCase):
    def test_is_gamezfull_url(self):
        self.assertTrue(is_gamezfull_url("https://www.gamezfull.com/resident-evil-4-remake-pc-espanol/"))
        self.assertTrue(is_gamezfull_url("https://gamezfull.com/?s=gta"))
        self.assertFalse(is_gamezfull_url("https://example.com/gamezfull"))
        self.assertFalse(is_gamezfull_url(""))

    def test_build_gamezfull_filename(self):
        fn = build_gamezfull_filename("Grand Theft Auto V", release_tag="ElAmigos", ext="rar")
        self.assertEqual(fn, "Grand Theft Auto V [ElAmigos].rar")

    def test_parse_search_html(self):
        sample_html = """
        <html><body>
        <article class="post-item">
            <a href="https://www.gamezfull.com/cyberpunk-2077-pc/">Cyberpunk 2077 PC Español</a>
            <span class="size">65.4 GB</span>
        </article>
        </body></html>
        """
        results = parse_gamezfull_search_html(sample_html)
        self.assertTrue(len(results) >= 1)
        self.assertEqual(results[0].title, "Cyberpunk 2077 PC Español")
        self.assertEqual(results[0].url, "https://www.gamezfull.com/cyberpunk-2077-pc/")

    def test_parse_post_html(self):
        sample_post = """
        <html><body>
        <h1>Resident Evil 4 Remake PC Full Español</h1>
        <div class="entry-content">
            <p>Tamaño: 58.2 GB</p>
            <p>Plataforma: PC</p>
            <p>Contraseña: www.gamezfull.com</p>
            <a href="https://mega.nz/file/xyz123">Descargar por MEGA (1 Link)</a>
            <a href="magnet:?xt=urn:btih:1234567890abcdef">Magnet Torrent</a>
        </div>
        </body></html>
        """
        post = parse_gamezfull_post_html(sample_post, "https://www.gamezfull.com/re4-remake/")
        self.assertEqual(post.title, "Resident Evil 4 Remake PC Full Español")
        self.assertEqual(post.size_text, "58.2 GB")
        self.assertIn("www.gamezfull.com", post.passwords)
        self.assertTrue(len(post.downloads) >= 1)

    def test_gamezfull_site_handler(self):
        handler = GamezfullHandler()
        self.assertEqual(handler.name, "gamezfull")
        self.assertTrue(handler.matches("https://www.gamezfull.com/game-pc/"))
        self.assertFalse(handler.matches("https://example.com/"))
