from __future__ import annotations

import asyncio
import base64
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

BOT_ROOT = Path(__file__).resolve().parents[1]
if str(BOT_ROOT) not in sys.path:
    sys.path.insert(0, str(BOT_ROOT))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_regression import _ensure_external_stubs  # noqa: E402

_ensure_external_stubs()

import importlib  # noqa: E402
import types  # noqa: E402

if "aiosqlite" not in sys.modules:
    try:
        importlib.import_module("aiosqlite")
    except ImportError:
        asql = types.ModuleType("aiosqlite")
        asql.Connection = object
        asql.Row = object
        sys.modules["aiosqlite"] = asql

_herr = sys.modules.get("hydrogram.errors")
if _herr is not None:
    for _exc_name in (
        "PasswordHashInvalid",
        "PhoneCodeExpired",
        "PhoneCodeInvalid",
        "PhoneNumberInvalid",
        "SessionPasswordNeeded",
    ):
        if not hasattr(_herr, _exc_name):
            setattr(_herr, _exc_name, type(_exc_name, (Exception,), {}))

from core import gnula, series_extractor, unified_search, uploader  # noqa: E402
from core.live_monitor import LiveChannelMonitor, is_series_watch_url  # noqa: E402
from core.ui_helpers import build_unified_search_keyboard  # noqa: E402
from sites.gnula import GnulaHandler  # noqa: E402
from sites.registry import clear_site_handlers, get_site_handler, register_site_handler  # noqa: E402


SAMPLE_GNULA_SEARCH_HTML = """
<main>
  <article class="TPostMv">
    <a href="https://wnv5.gnula.cc/ver-serie/seal-team/" title="SEAL Team">
      <img data-src="https://wnv5.gnula.cc/wp-content/uploads/seal-team.jpg" alt="SEAL Team">
      <span class="Year">2017</span>
      <span class="Vote">8.4</span>
      <span class="Type">Serie</span>
    </a>
    <h2 class="Title">SEAL Team</h2>
    <div class="Description">Unidad de operaciones especiales de élite.</div>
  </article>
  <article class="TPostMv">
    <a href="https://wnv5.gnula.cc/ver-pelicula/matrix-1999/" title="Matrix">
      <img src="https://wnv5.gnula.cc/wp-content/uploads/matrix.jpg" alt="Matrix">
      <span class="Year">1999</span>
      <span class="Vote">8.7</span>
      <span class="Type">Película</span>
    </a>
    <h2 class="Title">Matrix</h2>
    <div class="Description">Un programador descubre la verdad sobre su realidad.</div>
  </article>
</main>
"""

SAMPLE_GNULA_EPISODE_HTML = """
<html><head>
<title>SEAL Team 7x1 — Gnula</title>
<meta property="og:image" content="https://wnv5.gnula.cc/wp-content/uploads/seal-7x1.jpg">
<meta property="og:description" content="Arranca la séptima temporada de SEAL Team.">
</head><body>
<h1>SEAL Team 7x1</h1>
<a href="https://wnv5.gnula.cc/ver-serie/seal-team/">Ver todos los episodios de SEAL Team</a>
<ul class="TPlayerNv">
  <li data-tplayernv="Opt1" data-lang="Subtitulado"><span>Subtitulado</span></li>
  <li data-tplayernv="Opt2" data-lang="Castellano"><span>Castellano</span></li>
  <li data-tplayernv="Opt3" data-lang="Latino"><span>Latino</span></li>
</ul>
<div id="Opt1" class="TPlayerTb">
  <iframe data-src="https://voe.sx/e/sub111"></iframe>
</div>
<div id="Opt2" class="TPlayerTb">
  <iframe data-src="https://streamwish.to/e/cast222"></iframe>
</div>
<div id="Opt3" class="TPlayerTb">
  <iframe data-src="https://filemoon.sx/e/lat333"></iframe>
</div>
<table>
  <tbody>
    <tr>
      <td>Pixeldrain</td>
      <td>Latino</td>
      <td>1080p</td>
      <td><a href="https://pixeldrain.com/u/seal7x1lat">Descargar</a></td>
    </tr>
    <tr>
      <td>Gofile</td>
      <td>Castellano</td>
      <td>720p</td>
      <td><a href="https://gofile.io/d/seal7x1cast">Descargar</a></td>
    </tr>
    <tr>
      <td>MediaFire</td>
      <td>Subtitulado</td>
      <td>720p</td>
      <td><a href="https://www.mediafire.com/file/seal7x1sub/ep.mp4/file">Descargar</a></td>
    </tr>
    <tr>
      <td>1Fichier</td>
      <td>Latino</td>
      <td>1080p</td>
      <td><a href="https://1fichier.com/?ignored999">Descargar</a></td>
    </tr>
  </tbody>
</table>
</body></html>
"""

SAMPLE_GNULA_SERIES_HTML = """
<html><head>
<title>Ver SEAL Team Online — Gnula</title>
<meta property="og:image" content="https://wnv5.gnula.cc/wp-content/uploads/seal-team.jpg">
<meta property="og:description" content="Las misiones más peligrosas del equipo Bravo.">
</head><body>
<h1>SEAL Team</h1>
<div class="genres"><a href="/genero/accion/">Acción</a><a href="/genero/drama/">Drama</a></div>
<section data-season="1">
  <h3>Temporada 1</h3>
  <ul>
    <li><a href="https://wnv5.gnula.cc/ver-episode/seal-team-1x1/">SEAL Team 1x1</a></li>
    <li><a href="https://wnv5.gnula.cc/ver-episode/seal-team-1x2/">SEAL Team 1x2</a></li>
  </ul>
</section>
<section data-season="7">
  <h3>Temporada 7</h3>
  <ul>
    <li><a href="https://wnv5.gnula.cc/ver-episode/seal-team-7x1/">SEAL Team 7x1</a></li>
    <li><a href="https://wnv5.gnula.cc/ver-episode/seal-team-7x2/">SEAL Team 7x2</a></li>
  </ul>
</section>
</body></html>
"""

_MOVIE_B64_IFRAME = base64.b64encode(b"https://cdn.example.net/stream/matrix-1080p.mp4").decode("ascii")

SAMPLE_GNULA_MOVIE_HTML = f"""
<html><head>
<title>Ver Matrix (1999) — Gnula</title>
<meta property="og:image" content="https://wnv5.gnula.cc/wp-content/uploads/matrix.jpg">
</head><body>
<h1>Matrix (1999)</h1>
<div class="description">Un clásico de ciencia ficción.</div>
<div data-lang="Latino">
  <iframe data-src="https://mega.nz/embed/matlat1#key123"></iframe>
</div>
<script>
  var playerData = {{"latino": [{{"url": "https://voe.sx/e/matlat", "server": "Voe", "quality": "1080p"}}], "sub": [{{"url": "https://streamtape.com/e/matsub", "server": "Streamtape", "quality": "720p"}}]}};
  var directSrc = atob("{_MOVIE_B64_IFRAME}");
</script>
</body></html>
"""


class GnulaTests(unittest.TestCase):
    def setUp(self) -> None:
        gnula.clear_gnula_cache()

    def test_url_detection_and_episode_parsing(self) -> None:
        ep_url = "https://wnv5.gnula.cc/ver-episode/seal-team-7x1/"
        self.assertTrue(gnula.is_gnula_url(ep_url))
        self.assertTrue(gnula.is_gnula_url("https://gnula.cc/ver-pelicula/matrix/"))
        self.assertFalse(gnula.is_gnula_url("https://animeflv.at/anime/naruto/"))

        kind, slug, season, episode, parent = gnula.parse_gnula_episode_parts(ep_url)
        self.assertEqual(kind, "episode")
        self.assertEqual(slug, "seal-team-7x1")
        self.assertEqual(season, 7)
        self.assertEqual(episode, 1)
        self.assertEqual(parent, "https://wnv5.gnula.cc/ver-serie/seal-team/")

        k2, s2 = gnula.parse_gnula_url("https://wnv5.gnula.cc/ver-serie/seal-team/")
        self.assertEqual((k2, s2), ("serie", "seal-team"))

        k3, s3 = gnula.parse_gnula_url("https://wnv5.gnula.cc/ver-pelicula/matrix-1999/")
        self.assertEqual((k3, s3), ("pelicula", "matrix-1999"))

    def test_search_html_and_cached_async_search(self) -> None:
        results = gnula.parse_gnula_search_html(SAMPLE_GNULA_SEARCH_HTML)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].title, "SEAL Team")
        self.assertEqual(results[0].post_type, "tvshows")
        self.assertEqual(results[0].year, "2017")
        self.assertEqual(results[1].title, "Matrix")
        self.assertEqual(results[1].post_type, "movies")

        async def _run() -> list[gnula.GnulaSearchResult]:
            with patch.object(gnula, "_fetch_gnula_html", new=AsyncMock(return_value=SAMPLE_GNULA_SEARCH_HTML)) as mock_get:
                res1 = await gnula.search_gnula("seal team", limit=10)
                res2 = await gnula.search_gnula("seal team", limit=10)
                self.assertEqual(mock_get.await_count, 1)
                self.assertEqual(len(res1), len(res2))
                return res1

        async_res = asyncio.run(_run())
        self.assertEqual(async_res[0].url, "https://wnv5.gnula.cc/ver-serie/seal-team/")

    def test_episode_audio_priority_latino_castellano_subtitulado(self) -> None:
        ep_url = "https://wnv5.gnula.cc/ver-episode/seal-team-7x1/"
        post = gnula.parse_gnula_post_html(SAMPLE_GNULA_EPISODE_HTML, ep_url)
        self.assertEqual(post.post_type, "episode")
        self.assertEqual(post.parent_series_url, "https://wnv5.gnula.cc/ver-serie/seal-team/")
        # Orden estricto de idiomas: Latino -> Castellano -> Subtitulado
        self.assertEqual(
            post.audio_options,
            [("lat", "Latino"), ("cast", "Castellano"), ("sub", "Subtitulado")],
        )
        # 1Fichier debe filtrarse de descargas
        self.assertFalse(any("1fichier" in dl.url for dl in post.downloads))

        # Ranking por defecto prioriza Latino primero
        embeds_def, hosts_def, _ = gnula.rank_gnula_sources(post)
        self.assertTrue(hosts_def[0].startswith("https://pixeldrain.com/"))
        self.assertTrue(embeds_def[0].startswith("https://filemoon.sx/"))

        cands_def = gnula.plan_gnula_download_candidates(post)
        self.assertEqual(cands_def[0], ("host", "https://pixeldrain.com/u/seal7x1lat"))

        # Selector explícito por idioma: Subtitulado primero
        cands_sub = gnula.plan_gnula_download_candidates(post, audio_lang="sub")
        self.assertEqual(cands_sub[0][0], "host")
        self.assertIn("seal7x1sub", cands_sub[0][1])
        embeds_sub, _, _ = gnula.rank_gnula_sources(post, audio_lang="sub")
        self.assertEqual(embeds_sub[0], "https://voe.sx/e/sub111")

        # Selector explícito por idioma: Castellano primero
        cands_cast = gnula.plan_gnula_download_candidates(post, audio_lang="cast")
        self.assertEqual(cands_cast[0][1], "https://gofile.io/d/seal7x1cast")

    def test_series_catalog_multi_season(self) -> None:
        series_url = "https://wnv5.gnula.cc/ver-serie/seal-team/"
        post = gnula.parse_gnula_post_html(SAMPLE_GNULA_SERIES_HTML, series_url)
        self.assertEqual(post.post_type, "serie")
        self.assertEqual(post.title, "SEAL Team")
        self.assertEqual(post.genres, ["Acción", "Drama"])
        self.assertEqual(len(post.episodes), 4)

        catalog = gnula.build_gnula_series_catalog(post)
        self.assertIsNotNone(catalog)
        assert catalog is not None
        self.assertEqual([s.season_number for s in catalog.seasons], [1, 7])
        self.assertEqual(catalog.seasons[0].label, "Temporada 1")
        self.assertEqual([e.episode for e in catalog.seasons[1].episodes], [1, 2])
        self.assertEqual(
            catalog.seasons[1].episodes[0].url,
            "https://wnv5.gnula.cc/ver-episode/seal-team-7x1/",
        )

    def test_movie_inline_js_and_uploader_probe(self) -> None:
        movie_url = "https://wnv5.gnula.cc/ver-pelicula/matrix-1999/"
        post = gnula.parse_gnula_post_html(SAMPLE_GNULA_MOVIE_HTML, movie_url)
        self.assertEqual(post.post_type, "pelicula")
        self.assertTrue(any("voe.sx/e/matlat" in p.url for p in post.player_sources))
        self.assertTrue(any("matrix-1080p.mp4" in p.url and p.is_direct for p in post.player_sources))
        self.assertTrue(any("mega.nz/file/matlat1" in d.url for d in post.downloads))

        async def _probe() -> uploader.UrlMediaInfo:
            with patch.object(gnula, "_fetch_gnula_html", new=AsyncMock(return_value=SAMPLE_GNULA_EPISODE_HTML)):
                return await uploader.probe_url_info(
                    "https://wnv5.gnula.cc/ver-episode/seal-team-7x1/",
                    BOT_ROOT,
                )

        info = asyncio.run(_probe())
        self.assertEqual(info.extractor_key, "gnula")
        self.assertEqual(
            [(t.lang_code, t.label) for t in info.audio_tracks],
            [("lat", "Latino"), ("cast", "Castellano"), ("sub", "Subtitulado")],
        )
        self.assertEqual(
            info.extra_meta.get("parent_series_url"),
            "https://wnv5.gnula.cc/ver-serie/seal-team/",
        )

    def test_gnula_site_handler_and_unified_search(self) -> None:
        clear_site_handlers()
        handler = GnulaHandler()
        register_site_handler(handler)
        try:
            self.assertIs(get_site_handler("https://wnv5.gnula.cc/ver-episode/seal-team-7x1/"), handler)

            async def _run_unified() -> tuple[list[unified_search.UnifiedSearchItem], list[object]]:
                with (
                    patch.object(gnula, "_fetch_gnula_html", new=AsyncMock(return_value=SAMPLE_GNULA_SEARCH_HTML)),
                    patch.object(unified_search, "search_compucalitv", new=AsyncMock(return_value=[])),
                    patch.object(unified_search, "search_animeyt", new=AsyncMock(return_value=[])),
                    patch.object(unified_search, "search_animeflv", new=AsyncMock(return_value=[])),
                    patch.object(unified_search, "search_donghuas", new=AsyncMock(return_value=[])),
                ):
                    only_gnula = await unified_search.search_unified("seal", source="gnula")
                    all_sites = await unified_search.search_unified("seal", source="all")
                with patch.object(gnula, "_fetch_gnula_html", new=AsyncMock(return_value=SAMPLE_GNULA_EPISODE_HTML)):
                    opts = await handler.get_options("https://wnv5.gnula.cc/ver-episode/seal-team-7x1/")
                return only_gnula + all_sites, opts

            items, opts = asyncio.run(_run_unified())
            self.assertGreaterEqual(len(items), 4)
            self.assertEqual(items[0].source_site, "gnula")
            self.assertEqual(items[0].site_badge, "🎭")
            self.assertTrue(len(opts) >= 3)

            kb = build_unified_search_keyboard("sid1", items[:2], active_source="all")
            callbacks = [btn.callback_data for row in kb.inline_keyboard for btn in row]
            self.assertIn("uni:flt:sid1:gnula", callbacks)
        finally:
            clear_site_handlers()

    def test_live_monitor_and_series_extractor_gnula(self) -> None:
        ep_url = "https://wnv5.gnula.cc/ver-episode/seal-team-7x1/"
        series_url = "https://wnv5.gnula.cc/ver-serie/seal-team/"
        movie_url = "https://wnv5.gnula.cc/ver-pelicula/matrix-1999/"

        self.assertTrue(is_series_watch_url(series_url))
        self.assertTrue(is_series_watch_url(ep_url))

        async def _fake_fetch(url: str, **_kwargs: object) -> str:
            if "ver-serie" in url:
                return SAMPLE_GNULA_SERIES_HTML
            if "ver-episode" in url:
                return SAMPLE_GNULA_EPISODE_HTML
            return SAMPLE_GNULA_MOVIE_HTML

        async def _run_series() -> tuple[object, object, object]:
            with patch.object(gnula, "_fetch_gnula_html", new=AsyncMock(side_effect=_fake_fetch)):
                cat_from_ep = await series_extractor.extract_series_catalog(ep_url)
                cat_movie = await series_extractor.extract_series_catalog(movie_url)
                mon = LiveChannelMonitor(SimpleNamespace(), SimpleNamespace(bin_dir=None), SimpleNamespace(), SimpleNamespace())
                watch_cat, poster, overview = await mon._fetch_series_catalog_for_watch(ep_url)
                return cat_from_ep, cat_movie, (watch_cat, poster, overview)

        cat_from_ep, cat_movie, (watch_cat, poster, overview) = asyncio.run(_run_series())
        self.assertIsNotNone(cat_from_ep)
        self.assertEqual([s.season_number for s in cat_from_ep.seasons], [1, 7])
        self.assertIsNone(cat_movie)
        self.assertIsNotNone(watch_cat)
        self.assertIn("seal-team.jpg", poster)
        self.assertIn("Bravo", overview)


if __name__ == "__main__":
    unittest.main()
