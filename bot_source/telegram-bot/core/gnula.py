"""Cliente optimizado para Gnula (búsqueda, películas, series, episodios y descargas en *.gnula.cc)."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
import hashlib
import html as _html
import json
import logging
import re
import time
import unicodedata
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

import aiohttp

from core import net_guard
from core.ffmpeg_bootstrap import has_curl_cffi
from core.host_extractors import identify_file_host
from core.web_sniffer import _validate_external_url, sniff_web_media

if TYPE_CHECKING:
    from core.series_extractor import SeriesCatalog

logger = logging.getLogger("hydrocompress.gnula")

GNULA_DEFAULT_BASE = "https://wnv5.gnula.cc"
_GNULA_FALLBACK_BASES: tuple[str, ...] = (
    "https://wnv5.gnula.cc",
    "https://gnula.cc",
)

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_SEARCH_CACHE: dict[str, tuple[float, list[GnulaSearchResult]]] = {}
_POST_CACHE: dict[str, tuple[float, GnulaPost]] = {}
_SEARCH_TTL_SEC = 180.0
_POST_TTL_SEC = 600.0
_MAX_CACHE_ENTRIES = 64

# Prioridad estricta solicitada: Latino -> Castellano -> Subtitulado
_AUDIO_LANG_ORDER: dict[str, int] = {
    "lat": 0,
    "cast": 1,
    "sub": 2,
}

_AUDIO_LANG_LABELS: dict[str, str] = {
    "lat": "Latino",
    "cast": "Castellano",
    "sub": "Subtitulado",
}

_DIRECT_HOST_PRIO: dict[str, int] = {
    "pixeldrain": 0,
    "gofile": 1,
    "mega": 2,
    "transfer": 3,
    "mediafire": 4,
    "buzzheavier": 5,
    "gdrive": 6,
    "dropbox": 7,
    "krakenfiles": 8,
    "megaup": 9,
}

_IGNORED_EXTERNAL_HOSTS = (
    "gnula.cc",
    "linktr.ee",
    "facebook.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "tiktok.com",
    "discord.gg",
    "discord.com",
    "t.me",
    "telegram.me",
    "youtube.com",
    "youtu.be",
    "google.com",
    "googletagmanager.com",
    "googlesyndication.com",
    "doubleclick.net",
    "cloudflare.com",
    "disqus.com",
    "gravatar.com",
    "wordpress.org",
    "w3.org",
)

_CF_BLOCK_MARKERS = (
    "cf-browser-verification",
    "just a moment",
    "_cf_chl_opt",
    "challenge-platform",
    "attention required",
    "verify you are human",
)


@dataclass(slots=True)
class GnulaSearchResult:
    post_id: str
    title: str
    slug: str
    url: str
    post_type: str = ""  # movies | tvshows
    year: str = ""
    rating: str = ""
    overview: str = ""
    poster_url: str = ""


@dataclass(slots=True)
class GnulaPlayerSource:
    url: str
    quality: str = ""
    height: int = 0
    label: str = ""
    audio_lang: str = ""
    audio_label: str = ""
    is_direct: bool = False


@dataclass(slots=True)
class GnulaDownloadSource:
    url: str
    quality: str = ""
    size_bytes: int = 0
    provider: str = ""
    height: int = 0
    audio_lang: str = ""
    audio_label: str = ""


@dataclass(slots=True)
class GnulaEpisodeInfo:
    title: str
    slug: str
    episode_number: int
    url: str
    season_number: int = 1
    poster_url: str = ""


@dataclass(slots=True)
class GnulaPost:
    post_id: str
    title: str
    slug: str
    url: str
    overview: str = ""
    rating: str = ""
    original_title: str = ""
    player_sources: list[GnulaPlayerSource] = field(default_factory=list)
    downloads: list[GnulaDownloadSource] = field(default_factory=list)
    episodes: list[GnulaEpisodeInfo] = field(default_factory=list)
    post_type: str = ""  # episode | serie | pelicula
    audio_options: list[tuple[str, str]] = field(default_factory=list)
    poster_url: str = ""
    parent_series_url: str = ""
    year: str = ""
    genres: list[str] = field(default_factory=list)


def clear_gnula_cache() -> None:
    _SEARCH_CACHE.clear()
    _POST_CACHE.clear()


def is_gnula_url(url: str) -> bool:
    host = (urlparse((url or "").strip()).hostname or "").lower()
    return host == "gnula.cc" or host.endswith(".gnula.cc")


def _strip_accents(text: str) -> str:
    norm = unicodedata.normalize("NFD", text or "")
    return "".join(ch for ch in norm if unicodedata.category(ch) != "Mn")


def _origin_from_url(url: str, fallback: str = GNULA_DEFAULT_BASE) -> str:
    p = urlparse((url or "").strip())
    if p.scheme in {"http", "https"} and p.netloc:
        return f"{p.scheme}://{p.netloc}"
    return fallback.rstrip("/")


def _clean_url_attr(raw: str, base_url: str = GNULA_DEFAULT_BASE) -> str:
    clean = re.sub(r"[\r\n\t]+", "", (raw or "")).strip()
    if not clean:
        return ""
    low = clean.lower()
    if low in {"about:blank", "#"} or low.startswith(("javascript:", "data:", "mailto:", "tel:")):
        return ""
    if clean.startswith("//"):
        clean = f"https:{clean}"
    return urljoin(base_url, clean)


def _clean_gnula_title(raw: str) -> str:
    txt = " ".join(_html.unescape(raw or "").split()).strip()
    if not txt:
        return ""
    txt = re.sub(
        r"\s*[-–|·]\s*(?:Gnula(?:\.[a-z]+)?|Ver\s+Online|HD)\s*$",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip()
    txt = re.sub(r"^Ver\s+(?:Serie\s+|Pel[ií]cula\s+)?", "", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(r"\s+(?:Online\s+)?(?:Gratis|HD|Completa|Latino|Castellano|Subtitulada)\s*$", "", txt, flags=re.IGNORECASE).strip()
    return txt.strip(" -–|·")


def _stable_post_id(url: str, raw_id: object = None) -> str:
    sid = str(raw_id or "").strip()
    if sid.isdigit():
        return sid
    norm = (url or "").strip().rstrip("/").lower()
    return hashlib.md5(norm.encode("utf-8")).hexdigest()[:10]


def _parse_resolution_height(quality_lbl: str = "") -> int:
    low = (quality_lbl or "").lower()
    if "4k" in low or "2160" in low:
        return 2160
    if "1440" in low or "2k" in low:
        return 1440
    if "1080" in low or "fhd" in low or "full hd" in low:
        return 1080
    if "720" in low or "hd" in low:
        return 720
    if "480" in low or "sd" in low:
        return 480
    if "360" in low:
        return 360
    m = re.search(r"(\d{3,4})\s*p\b", low)
    if m:
        return int(m.group(1))
    return 0


def _normalize_audio_lang(raw: str) -> tuple[str, str]:
    low = _strip_accents(raw or "").lower().strip()
    if not low:
        return "", ""
    if any(tok in low for tok in ("latino", "audio lat", "esp lat", "esp-lat")) or re.search(r"\blat\b", low):
        return "lat", _AUDIO_LANG_LABELS["lat"]
    if any(tok in low for tok in ("castellano", "espana", "spanish spain")) or re.search(r"\b(?:cast|esp)\b", low):
        return "cast", _AUDIO_LANG_LABELS["cast"]
    if any(tok in low for tok in ("subtitulad", "sub esp", "vose", "sub-esp", "ingles sub", "english")) or re.search(r"\bsub\b", low):
        return "sub", _AUDIO_LANG_LABELS["sub"]
    return "", ""


def _is_direct_video_url(url: str) -> bool:
    path_low = urlparse((url or "").strip()).path.lower()
    return any(path_low.endswith(ext) for ext in (".mp4", ".mkv", ".webm", ".mov", ".m4v", ".m3u8"))


def _is_ignored_host(url: str) -> bool:
    host = (urlparse((url or "").strip()).hostname or "").lower()
    if not host:
        return True
    if is_gnula_url(url):
        return True
    return any(host == ig or host.endswith(f".{ig}") for ig in _IGNORED_EXTERNAL_HOSTS)


def _is_1fichier_url(url: str, provider: str = "") -> bool:
    if (provider or "").strip().lower() == "1fichier":
        return True
    if identify_file_host(url) == "1fichier":
        return True
    host = (urlparse((url or "").strip()).hostname or "").lower()
    return "1fichier." in host


def _decode_b64_url(raw_b64: str, base_url: str = GNULA_DEFAULT_BASE) -> str:
    cleaned = re.sub(r"\s+", "", raw_b64 or "")
    if not cleaned or len(cleaned) < 8:
        return ""
    padded = cleaned + "=" * ((4 - len(cleaned) % 4) % 4)
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            decoded = decoder(padded.encode("ascii")).decode("utf-8", errors="ignore").strip()
        except Exception:
            continue
        if decoded.startswith("<iframe"):
            m_src = re.search(r'<iframe[^>]+(?:data-src|src)=["\']([^"\']+)["\']', decoded, re.IGNORECASE)
            if m_src:
                decoded = m_src.group(1)
        cand = _clean_url_attr(decoded, base_url)
        if cand.startswith(("http://", "https://")):
            return cand
    return ""


def _extract_iframe_src(raw_code: str, base_url: str = GNULA_DEFAULT_BASE) -> str:
    txt = _html.unescape(raw_code or "").strip()
    if not txt:
        return ""
    m_src = re.search(r'<iframe[^>]+(?:data-src|data-lazy-src|src)=["\']([^"\']+)["\']', txt, re.IGNORECASE)
    if m_src:
        return _clean_url_attr(m_src.group(1), base_url)
    if txt.startswith(("http://", "https://", "//", "/")):
        return _clean_url_attr(txt, base_url)
    return _decode_b64_url(txt, base_url)


def parse_gnula_episode_parts(
    url: str,
) -> tuple[str, str, int | None, int | None, str]:
    """Devuelve (kind, slug, season_num, episode_num, parent_series_url)."""
    parsed = urlparse((url or "").strip())
    origin = _origin_from_url(url)
    segs = [s.strip() for s in parsed.path.split("/") if s.strip()]
    if not segs:
        return "", "", None, None, ""

    first = segs[0].lower()
    slug = segs[-1]
    clean_slug = re.sub(r"\.(?:html?|php)$", "", slug, flags=re.IGNORECASE)

    if first in {"ver-episode", "episode", "episodio", "ver-episodio", "capitulo"} or re.search(
        r"[-_]\d{1,2}x0*\d{1,4}$", clean_slug, re.IGNORECASE
    ):
        kind = "episode"
    elif first in {"ver-serie", "serie", "series"}:
        kind = "serie"
    elif first in {"ver-pelicula", "pelicula", "peliculas", "movie"}:
        kind = "pelicula"
    else:
        kind = ""

    season_num: int | None = None
    episode_num: int | None = None
    series_slug = clean_slug

    m_nxm = re.match(r"^(.*?)[-_]+(\d{1,2})x0*(\d{1,4})(?:[-_].*)?$", clean_slug, re.IGNORECASE)
    if m_nxm:
        series_slug = m_nxm.group(1).strip("-_")
        season_num = int(m_nxm.group(2))
        episode_num = int(m_nxm.group(3))
        kind = "episode"
    else:
        m_sxe = re.match(
            r"^(.*?)[-_]+(?:temporada[-_]*|season[-_]*|t|s)0*(\d{1,2})[-_]+(?:episodio[-_]*|episode[-_]*|ep[-_]*|e)0*(\d{1,4})$",
            clean_slug,
            re.IGNORECASE,
        )
        if m_sxe:
            series_slug = m_sxe.group(1).strip("-_")
            season_num = int(m_sxe.group(2))
            episode_num = int(m_sxe.group(3))
            kind = "episode"
        elif kind == "episode":
            m_ep = re.search(r"[-_](?:episodio|episode|ep)[-_]?0*(\d{1,4})$", clean_slug, re.IGNORECASE)
            if m_ep:
                episode_num = int(m_ep.group(1))
                series_slug = clean_slug[: m_ep.start()].strip("-_")
                season_num = 1

    parent_series_url = ""
    if kind == "episode" and series_slug:
        parent_series_url = f"{origin}/ver-serie/{series_slug}/"

    return kind, clean_slug, season_num, episode_num, parent_series_url


def parse_gnula_url(url: str) -> tuple[str, str]:
    kind, slug, _, _, _ = parse_gnula_episode_parts(url)
    return kind, slug


def is_direct_gnula_player_url(url: str, post: GnulaPost | None = None) -> bool:
    norm = (url or "").strip()
    if not norm:
        return False
    if post is not None:
        for ps in post.player_sources:
            if ps.url == norm and ps.is_direct:
                return True
    return _is_direct_video_url(norm)


def _looks_blocked_html(status: int, text: str) -> bool:
    if status in {403, 429, 503}:
        return True
    low = (text or "")[:6000].lower()
    if not low:
        return True
    return any(marker in low for marker in _CF_BLOCK_MARKERS)


async def _fetch_gnula_html(
    url: str,
    *,
    referer: str | None = None,
    timeout_sec: float = 20.0,
) -> str:
    val_url = _validate_external_url(url)
    origin = _origin_from_url(val_url)
    ref = referer or f"{origin}/"
    hdrs = {
        "User-Agent": _UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": ref,
    }
    jar_cookies = net_guard.get_cookies_for_url(val_url)

    if has_curl_cffi():
        try:
            from curl_cffi.requests import AsyncSession

            await net_guard.acquire_domain_slot(val_url)
            async with AsyncSession(impersonate="chrome", timeout=timeout_sec) as sess:
                resp = await sess.get(
                    val_url,
                    headers=hdrs,
                    cookies=jar_cookies or None,
                    allow_redirects=True,
                )
                txt = resp.text or ""
                if resp.status_code < 400 and len(txt) > 300 and not _looks_blocked_html(resp.status_code, txt):
                    net_guard.report_domain_success(val_url)
                    return txt
                if resp.status_code in {403, 429, 503}:
                    net_guard.report_domain_block(
                        val_url,
                        status_code=resp.status_code,
                        reason="Gnula Antibot",
                    )
        except Exception as exc:
            logger.debug("curl_cffi GET Gnula falló (%s): %s", val_url[:80], exc)

    try:
        await net_guard.acquire_domain_slot(val_url)
        timeout = aiohttp.ClientTimeout(total=timeout_sec)
        async with aiohttp.ClientSession(
            timeout=timeout,
            headers=hdrs,
            cookies=jar_cookies or None,
        ) as sess:
            async with sess.get(val_url, allow_redirects=True) as resp:
                txt = await resp.text(errors="replace")
                if resp.status < 400 and len(txt) > 300 and not _looks_blocked_html(resp.status, txt):
                    net_guard.report_domain_success(val_url)
                    return txt
    except Exception as exc:
        logger.debug("aiohttp GET Gnula falló (%s): %s", val_url[:80], exc)

    try:
        sniff = await sniff_web_media(val_url, timeout_sec=28.0)
        if sniff.page_html and len(sniff.page_html) > 300:
            if sniff.cookies:
                net_guard.update_cookies(val_url, sniff.cookies)
            net_guard.report_domain_success(val_url)
            return sniff.page_html
    except Exception as exc:
        logger.debug("Playwright GET Gnula falló (%s): %s", val_url[:80], exc)

    return ""


async def _post_gnula_ajax(
    ajax_url: str,
    payload: dict[str, str],
    *,
    referer: str,
    timeout_sec: float = 12.0,
) -> str:
    val_url = _validate_external_url(ajax_url)
    hdrs = {
        "User-Agent": _UA,
        "Referer": referer,
        "Origin": _origin_from_url(referer),
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    }
    jar_cookies = net_guard.get_cookies_for_url(val_url)
    if has_curl_cffi():
        try:
            from curl_cffi.requests import AsyncSession

            async with AsyncSession(impersonate="chrome", timeout=timeout_sec) as sess:
                resp = await sess.post(
                    val_url,
                    headers=hdrs,
                    data=payload,
                    cookies=jar_cookies or None,
                    allow_redirects=True,
                )
                if resp.status_code < 400 and resp.text:
                    return resp.text
        except Exception as exc:
            logger.debug("curl_cffi POST Gnula AJAX falló: %s", exc)
    try:
        timeout = aiohttp.ClientTimeout(total=timeout_sec)
        async with aiohttp.ClientSession(timeout=timeout, headers=hdrs, cookies=jar_cookies or None) as sess:
            async with sess.post(val_url, data=payload, allow_redirects=True) as resp:
                if resp.status < 400:
                    return await resp.text(errors="replace")
    except Exception as exc:
        logger.debug("aiohttp POST Gnula AJAX falló: %s", exc)
    return ""


class _GnulaSearchHTMLParser(HTMLParser):
    """Parser tolerante para resultados de búsqueda en Gnula (`/?s=...`)."""

    def __init__(self, base_url: str = GNULA_DEFAULT_BASE) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.results: list[GnulaSearchResult] = []
        self._seen_urls: set[str] = set()

        self._card_tag = ""
        self._card_depth = 0
        self._card_url = ""
        self._card_title = ""
        self._alt_title = ""
        self._poster_url = ""
        self._year = ""
        self._rating = ""
        self._overview = ""
        self._type_hint = ""

        self._in_heading = False
        self._h_parts: list[str] = []
        self._in_year = False
        self._y_parts: list[str] = []
        self._in_rating = False
        self._r_parts: list[str] = []
        self._in_desc = False
        self._d_parts: list[str] = []
        self._in_type = False
        self._t_parts: list[str] = []

        self._all_anchors: list[tuple[str, str]] = []
        self._in_any_a = False
        self._any_a_href = ""
        self._any_a_title = ""
        self._any_a_parts: list[str] = []

    def _reset_card(self) -> None:
        self._card_url = ""
        self._card_title = ""
        self._alt_title = ""
        self._poster_url = ""
        self._year = ""
        self._rating = ""
        self._overview = ""
        self._type_hint = ""
        self._in_heading = False
        self._h_parts.clear()
        self._in_year = False
        self._y_parts.clear()
        self._in_rating = False
        self._r_parts.clear()
        self._in_desc = False
        self._d_parts.clear()
        self._in_type = False
        self._t_parts.clear()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        t = tag.lower()
        cls_low = attr_map.get("class", "").lower()

        if t == "a":
            href_all = _clean_url_attr(attr_map.get("href", ""), self.base_url)
            if href_all and is_gnula_url(href_all):
                self._in_any_a = True
                self._any_a_href = href_all
                self._any_a_title = (attr_map.get("title") or attr_map.get("aria-label") or "").strip()
                self._any_a_parts.clear()

        if self._card_depth == 0:
            is_card = (
                (t == "article" and any(c in cls_low for c in ("tpost", "post", "item", "movie", "serie", "card")))
                or (t == "li" and any(c in cls_low for c in ("tpostmv", "tpost", "item")))
                or (t == "div" and any(c in cls_low for c in ("result-item", "movie-item", "post-item", "tpost")))
            )
            if is_card:
                self._card_tag = t
                self._card_depth = 1
                self._reset_card()
            return

        if t == self._card_tag:
            self._card_depth += 1

        if t == "a":
            href = _clean_url_attr(attr_map.get("href", ""), self.base_url)
            if href and is_gnula_url(href):
                kind, _, _, _, _ = parse_gnula_episode_parts(href)
                if kind in {"serie", "pelicula", "episode"} or not self._card_url:
                    self._card_url = href
            a_title = (attr_map.get("title") or "").strip()
            if a_title and not self._card_title:
                self._card_title = a_title
        elif t == "img":
            img = _clean_url_attr(
                attr_map.get("data-src") or attr_map.get("data-lazy-src") or attr_map.get("src") or "",
                self.base_url,
            )
            if img and not self._poster_url:
                self._poster_url = img
            alt = " ".join((attr_map.get("alt") or "").split()).strip()
            if alt and not self._alt_title:
                self._alt_title = alt
        elif t in {"h2", "h3", "h4"} or ("title" in cls_low and t in {"div", "span"}):
            self._in_heading = True
            self._h_parts.clear()
        elif any(k in cls_low for k in ("year", "date", "qlty", "fecha")):
            self._in_year = True
            self._y_parts.clear()
        elif any(k in cls_low for k in ("rating", "vote", "vts", "score")):
            self._in_rating = True
            self._r_parts.clear()
        elif any(k in cls_low for k in ("description", "synopsis", "contenido", "overview")):
            self._in_desc = True
            self._d_parts.clear()
        elif "tp" in cls_low.split() or "type" in cls_low or "tvshows" in cls_low or "movies" in cls_low:
            self._in_type = True
            self._t_parts.clear()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "a" and self._in_any_a:
            self._in_any_a = False
            a_txt = " ".join("".join(self._any_a_parts).split()).strip()
            self._all_anchors.append((self._any_a_href, a_txt or self._any_a_title))

        if self._card_depth <= 0:
            return

        if (t in {"h2", "h3", "h4"} or (self._in_heading and t in {"div", "span"})) and self._in_heading:
            self._in_heading = False
            txt = " ".join("".join(self._h_parts).split()).strip()
            if txt:
                self._card_title = txt
        elif self._in_year and t in {"span", "div", "p"}:
            self._in_year = False
            ym = re.search(r"\b((?:19|20)\d{2})\b", "".join(self._y_parts))
            if ym and not self._year:
                self._year = ym.group(1)
        elif self._in_rating and t in {"span", "div"}:
            self._in_rating = False
            rm = re.search(r"(\d+(?:[.,]\d+)?)", "".join(self._r_parts))
            if rm and not self._rating:
                self._rating = rm.group(1).replace(",", ".")
        elif self._in_desc and t in {"div", "p"}:
            self._in_desc = False
            txt = " ".join("".join(self._d_parts).split()).strip()
            if txt and not self._overview:
                self._overview = txt[:300]
        elif self._in_type and t in {"span", "div"}:
            self._in_type = False
            txt = _strip_accents("".join(self._t_parts)).strip().lower()
            if txt and not self._type_hint:
                self._type_hint = txt

        if t == self._card_tag:
            self._card_depth -= 1
            if self._card_depth == 0:
                self._commit_card()
                self._card_tag = ""

    def _commit_card(self) -> None:
        if not self._card_url:
            return
        norm_u = self._card_url.rstrip("/").lower()
        if norm_u in self._seen_urls:
            return
        kind, slug, _, _, _ = parse_gnula_episode_parts(self._card_url)
        if kind not in {"serie", "pelicula", "episode"}:
            return
        title = _clean_gnula_title(self._card_title or self._alt_title)
        if not title:
            return
        self._seen_urls.add(norm_u)
        if kind in {"serie", "episode"} or "serie" in self._type_hint or "tv" in self._type_hint:
            ptype = "tvshows"
        else:
            ptype = "movies"
        ym = re.search(r"\b((?:19|20)\d{2})\b", f"{self._year} {title}")
        self.results.append(
            GnulaSearchResult(
                post_id=_stable_post_id(self._card_url),
                title=title,
                slug=slug,
                url=self._card_url,
                post_type=ptype,
                year=ym.group(1) if ym else "",
                rating=self._rating,
                overview=self._overview,
                poster_url=self._poster_url,
            )
        )

    def handle_data(self, data: str) -> None:
        if self._in_any_a:
            self._any_a_parts.append(data)
        if self._card_depth <= 0:
            return
        if self._in_heading:
            self._h_parts.append(data)
        if self._in_year:
            self._y_parts.append(data)
        if self._in_rating:
            self._r_parts.append(data)
        if self._in_desc:
            self._d_parts.append(data)
        if self._in_type:
            self._t_parts.append(data)

    def finalize(self) -> list[GnulaSearchResult]:
        if self.results:
            return self.results
        # Respaldo por enlaces directos cuando la plantilla no usa artículos clásicos
        for href, raw_t in self._all_anchors:
            norm_u = href.rstrip("/").lower()
            if norm_u in self._seen_urls:
                continue
            kind, slug, _, _, _ = parse_gnula_episode_parts(href)
            if kind not in {"serie", "pelicula", "episode"}:
                continue
            title = _clean_gnula_title(raw_t) or slug.replace("-", " ").title()
            self._seen_urls.add(norm_u)
            ptype = "tvshows" if kind in {"serie", "episode"} else "movies"
            ym = re.search(r"\b((?:19|20)\d{2})\b", title)
            self.results.append(
                GnulaSearchResult(
                    post_id=_stable_post_id(href),
                    title=title,
                    slug=slug,
                    url=href,
                    post_type=ptype,
                    year=ym.group(1) if ym else "",
                )
            )
        return self.results


def parse_gnula_search_html(html_text: str, base_url: str = GNULA_DEFAULT_BASE) -> list[GnulaSearchResult]:
    parser = _GnulaSearchHTMLParser(base_url=base_url)
    parser.feed(html_text or "")
    parser.close()
    return parser.finalize()


async def search_gnula(query: str, limit: int = 12) -> list[GnulaSearchResult]:
    clean_q = " ".join((query or "").split()).strip()
    if not clean_q:
        return []
    cache_key = _strip_accents(clean_q).lower()
    cached = _SEARCH_CACHE.get(cache_key)
    if cached and (time.monotonic() - cached[0]) <= _SEARCH_TTL_SEC:
        return cached[1][:limit]

    parsed_results: list[GnulaSearchResult] = []
    for base in _GNULA_FALLBACK_BASES:
        search_url = f"{base}/?{urlencode({'s': clean_q})}"
        html_text = await _fetch_gnula_html(search_url, referer=f"{base}/")
        if html_text:
            parsed_results = parse_gnula_search_html(html_text, base_url=base)
            if parsed_results:
                break

    seen: set[str] = set()
    unique: list[GnulaSearchResult] = []
    for r in parsed_results:
        nu = r.url.rstrip("/").lower()
        if nu not in seen:
            seen.add(nu)
            unique.append(r)

    if unique:
        if len(_SEARCH_CACHE) >= _MAX_CACHE_ENTRIES:
            _SEARCH_CACHE.pop(next(iter(_SEARCH_CACHE)))
        _SEARCH_CACHE[cache_key] = (time.monotonic(), unique)
    return unique[:limit]


class _GnulaPostHTMLParser(HTMLParser):
    """Extrae metadatos, reproductores multi-idioma, enlaces de descarga, serie padre y episodios."""

    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.base_url = _origin_from_url(page_url)
        self.h1_title = ""
        self.doc_title = ""
        self.og_title = ""
        self.overview = ""
        self.poster_url = ""
        self.rating = ""
        self.year = ""
        self.genres: list[str] = []
        self.parent_series_url = ""
        self.player_sources: list[GnulaPlayerSource] = []
        self.downloads: list[GnulaDownloadSource] = []
        self.episodes: list[GnulaEpisodeInfo] = []
        self.ajax_tabs: list[tuple[str, str, str, str, str, str]] = []  # (post_id, nume, ptype, label, a_code, a_lbl)

        self._seen_players: set[str] = set()
        self._seen_downloads: set[str] = set()
        self._seen_episodes: set[str] = set()

        self._in_h1 = False
        self._h1_parts: list[str] = []
        self._in_title = False
        self._title_parts: list[str] = []
        self._in_desc = False
        self._desc_parts: list[str] = []
        self._in_rating = False
        self._rating_parts: list[str] = []
        self._in_genres = False
        self._genres_tag = ""
        self._genres_depth = 0
        self._in_genre_a = False
        self._genre_parts: list[str] = []

        self._season_ctx: int | None = None
        self._in_season_hdr = False
        self._season_hdr_parts: list[str] = []

        self._in_player_ctx = 0
        self._cur_lang: tuple[str, str] = ("", "")
        self._tab_lang_map: dict[str, tuple[str, str, str]] = {}  # tab_id -> (label, a_code, a_lbl)
        self._in_tab_el = False
        self._tab_target_id = ""
        self._tab_attr_lang: tuple[str, str] = ("", "")
        self._tab_attr_label = ""
        self._tab_ajax_meta: tuple[str, str, str] | None = None
        self._tab_parts: list[str] = []
        self._active_tb_id = ""
        self._tb_depth = 0

        self._in_tr = False
        self._td_texts: list[str] = []
        self._in_td = False
        self._cur_td_parts: list[str] = []
        self._tr_links: list[str] = []

        self._in_a = False
        self._cur_a_href = ""
        self._cur_a_title = ""
        self._cur_a_attrs: dict[str, str] = {}
        self._cur_a_parts: list[str] = []

    def _add_player(
        self,
        raw_url: str,
        *,
        label: str = "Embed",
        quality: str = "",
        audio_lang: str = "",
        audio_label: str = "",
    ) -> None:
        clean = _extract_iframe_src(raw_url, self.page_url) or _clean_url_attr(raw_url, self.page_url)
        if not clean or not clean.startswith(("http://", "https://")):
            return
        if _is_ignored_host(clean) or _is_1fichier_url(clean, label):
            return
        fhost = identify_file_host(clean)
        if fhost in {"mega", "transfer", "pixeldrain", "gofile", "mediafire", "buzzheavier", "gdrive", "krakenfiles"}:
            dl_u = re.sub(r"https?://mega\.nz/embed/", "https://mega.nz/file/", clean, flags=re.IGNORECASE)
            self._add_download(dl_u, quality=quality or "HD", provider=fhost, audio_lang=audio_lang, audio_label=audio_label)
            if "/embed/" not in clean.lower():
                return
        key = f"{audio_lang}|{clean}"
        if key in self._seen_players:
            return
        self._seen_players.add(key)
        h_val = _parse_resolution_height(f"{quality} {label} {clean}") or 720
        self.player_sources.append(
            GnulaPlayerSource(
                url=clean,
                quality=quality or f"{h_val}p",
                height=h_val,
                label=label or (fhost.title() if fhost else "Embed"),
                audio_lang=audio_lang,
                audio_label=audio_label,
                is_direct=_is_direct_video_url(clean),
            )
        )

    def _add_download(
        self,
        raw_url: str,
        *,
        quality: str = "HD",
        provider: str = "",
        audio_lang: str = "",
        audio_label: str = "",
    ) -> None:
        clean = _clean_url_attr(raw_url, self.page_url)
        if not clean or not clean.startswith(("http://", "https://")):
            return
        if _is_ignored_host(clean) or _is_1fichier_url(clean, provider):
            return
        fhost = identify_file_host(clean)
        if not fhost and not provider:
            return
        prov = fhost or provider.strip().lower()
        key = f"{audio_lang}|{clean}"
        if key in self._seen_downloads:
            return
        self._seen_downloads.add(key)
        h_val = _parse_resolution_height(f"{quality} {clean}") or 720
        self.downloads.append(
            GnulaDownloadSource(
                url=clean,
                quality=quality or f"{h_val}p",
                provider=prov,
                height=h_val,
                audio_lang=audio_lang,
                audio_label=audio_label,
            )
        )

    def _maybe_add_episode(self, href: str, anchor_txt: str = "", season_hint: int | None = None) -> None:
        kind, slug, s_num, ep_num, _ = parse_gnula_episode_parts(href)
        if kind != "episode" and ep_num is None:
            return
        norm_u = href.rstrip("/").lower()
        if norm_u == self.page_url.rstrip("/").lower() or norm_u in self._seen_episodes:
            return
        if ep_num is None:
            m_ep = re.search(r"(?:episodio|episode|cap[ií]tulo|ep\.?)\s*0*(\d{1,4})\b", anchor_txt, re.IGNORECASE)
            if not m_ep:
                return
            ep_num = int(m_ep.group(1))
        eff_season = s_num or season_hint or self._season_ctx or 1
        self._seen_episodes.add(norm_u)
        clean_title = " ".join((anchor_txt or f"Episodio {ep_num}").split()).strip()
        self.episodes.append(
            GnulaEpisodeInfo(
                title=clean_title,
                slug=slug,
                episode_number=ep_num,
                url=href,
                season_number=eff_season,
            )
        )

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        t = tag.lower()
        cls_low = attr_map.get("class", "").lower()
        el_id = attr_map.get("id", "").strip()

        if t == "h1" and not self.h1_title:
            self._in_h1 = True
            self._h1_parts.clear()
        elif t == "title" and not self.doc_title:
            self._in_title = True
            self._title_parts.clear()
        elif t == "meta":
            m_prop = (attr_map.get("property") or attr_map.get("name") or "").strip().lower()
            m_content = (attr_map.get("content") or "").strip()
            if m_content:
                if m_prop in {"og:image", "twitter:image"} and not self.poster_url:
                    iu = _clean_url_attr(m_content, self.page_url)
                    if iu.startswith(("http://", "https://")):
                        self.poster_url = iu
                elif m_prop in {"og:title", "twitter:title"} and not self.og_title:
                    self.og_title = m_content
                elif m_prop in {"og:description", "description"} and not self.overview:
                    self.overview = " ".join(_html.unescape(m_content).split()).strip()[:360]

        if any(k in cls_low for k in ("description", "synopsis", "wp-content", "sinopsis")) and t in {"div", "p"} and not self.overview:
            self._in_desc = True
            self._desc_parts.clear()
        elif any(k in cls_low for k in ("rating", "votes", "vtprmd", "score")) and t in {"span", "div"} and not self.rating:
            self._in_rating = True
            self._rating_parts.clear()
        elif "genres" in cls_low or "generos" in cls_low or "genre" in cls_low:
            if not self._in_genres:
                self._in_genres = True
                self._genres_tag = t
                self._genres_depth = 1
            elif t == self._genres_tag:
                self._genres_depth += 1
        elif self._in_genres:
            if t == self._genres_tag:
                self._genres_depth += 1
            if t == "a":
                self._in_genre_a = True
                self._genre_parts.clear()

        # Contexto de temporada explícito
        for sk in ("data-season", "data-temporada", "data-se"):
            raw_s = attr_map.get(sk, "").strip()
            if raw_s.isdigit() and 1 <= int(raw_s) <= 40:
                self._season_ctx = int(raw_s)
        if t in {"h2", "h3", "h4", "span", "div", "button", "summary"} and (
            t in {"h2", "h3", "h4"} or any(k in cls_low for k in ("season", "temporada", "title"))
        ):
            self._in_season_hdr = True
            self._season_hdr_parts.clear()

        # Contexto de audio/idioma en contenedores o tabs de reproductor
        for lk in ("data-lang", "data-audio", "data-language", "data-tab-lang"):
            raw_l = attr_map.get(lk, "").strip()
            if raw_l:
                ac, al = _normalize_audio_lang(raw_l)
                if ac in _AUDIO_LANG_ORDER:
                    self._cur_lang = (ac, al)

        if any(k in cls_low for k in ("tplayertb", "player-box", "embed-box", "video-player")) or el_id.startswith(("opt-", "option-", "player-", "tab-")):
            self._active_tb_id = el_id or self._active_tb_id
            if el_id and el_id in self._tab_lang_map:
                _, ac, al = self._tab_lang_map[el_id]
                if ac:
                    self._cur_lang = (ac, al)

        # Tabs/botones con enlaces/embeds o DooPlay AJAX
        is_tab_btn = (
            t in {"li", "button", "a", "div", "span"}
            and (
                bool(attr_map.get("data-tplayernv"))
                or bool(attr_map.get("data-embed"))
                or bool(attr_map.get("data-url"))
                or bool(attr_map.get("data-src"))
                or bool(attr_map.get("data-player"))
                or bool(attr_map.get("data-tr"))
                or (bool(attr_map.get("data-post")) and bool(attr_map.get("data-nume")))
                or "dooplay_player_option" in cls_low
            )
        )
        if is_tab_btn:
            self._in_tab_el = True
            self._tab_target_id = (
                attr_map.get("data-tplayernv")
                or attr_map.get("data-tab")
                or attr_map.get("data-target")
                or ""
            ).lstrip("#").strip()
            raw_attr_lang = " ".join(
                filter(
                    None,
                    [
                        attr_map.get("data-lang", ""),
                        attr_map.get("data-audio", ""),
                        attr_map.get("title", ""),
                        cls_low,
                    ],
                )
            )
            self._tab_attr_lang = _normalize_audio_lang(raw_attr_lang)
            self._tab_attr_label = (attr_map.get("data-server") or attr_map.get("data-label") or attr_map.get("title") or "").strip()
            self._tab_parts.clear()
            if attr_map.get("data-post") and attr_map.get("data-nume"):
                self._tab_ajax_meta = (
                    attr_map.get("data-post", "").strip(),
                    attr_map.get("data-nume", "").strip(),
                    (attr_map.get("data-type") or "tv").strip(),
                )
            else:
                self._tab_ajax_meta = None

            inline_emb = (
                attr_map.get("data-embed")
                or attr_map.get("data-url")
                or attr_map.get("data-src")
                or attr_map.get("data-player")
                or attr_map.get("data-tr")
                or ""
            ).strip()
            if inline_emb:
                ac, al = self._tab_attr_lang if self._tab_attr_lang[0] else self._cur_lang
                self._add_player(
                    inline_emb,
                    label=self._tab_attr_label or "Embed",
                    audio_lang=ac,
                    audio_label=al,
                )

        if t == "iframe":
            cand = ""
            for ak in ("data-src", "data-lazy-src", "src"):
                c = _clean_url_attr(attr_map.get(ak, ""), self.page_url)
                if c.startswith(("http://", "https://")):
                    cand = c
                    break
            if cand:
                tb_meta = self._tab_lang_map.get(self._active_tb_id)
                if tb_meta and tb_meta[1]:
                    lbl, ac, al = tb_meta
                else:
                    lbl = attr_map.get("title") or "Embed"
                    ac, al = self._cur_lang
                self._add_player(cand, label=lbl, audio_lang=ac, audio_label=al)

        elif t == "source":
            src_u = _clean_url_attr(attr_map.get("src") or attr_map.get("data-src") or "", self.page_url)
            if src_u:
                ac, al = self._cur_lang
                self._add_player(
                    src_u,
                    label="Directo",
                    quality=attr_map.get("label") or attr_map.get("res") or "",
                    audio_lang=ac,
                    audio_label=al,
                )

        elif t == "tr":
            self._in_tr = True
            self._td_texts = []
            self._tr_links = []
        elif t == "td" and self._in_tr:
            self._in_td = True
            self._cur_td_parts = []
        elif t == "a":
            href = _clean_url_attr(attr_map.get("href", ""), self.page_url)
            if self._in_tr and href.startswith(("http://", "https://")) and not is_gnula_url(href):
                self._tr_links.append(href)
            if href:
                self._in_a = True
                self._cur_a_href = href
                self._cur_a_title = (attr_map.get("title") or attr_map.get("aria-label") or "").strip()
                self._cur_a_attrs = attr_map
                self._cur_a_parts.clear()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "h1" and self._in_h1:
            self._in_h1 = False
            txt = " ".join("".join(self._h1_parts).split()).strip()
            if txt:
                self.h1_title = txt
        elif t == "title" and self._in_title:
            self._in_title = False
            txt = " ".join("".join(self._title_parts).split()).strip()
            if txt:
                self.doc_title = txt
        elif self._in_desc and t in {"div", "p"}:
            self._in_desc = False
            txt = " ".join("".join(self._desc_parts).split()).strip()
            if txt and not self.overview:
                self.overview = txt[:360]
        elif self._in_rating and t in {"span", "div"}:
            self._in_rating = False
            rm = re.search(r"(\d+(?:[.,]\d+)?)", "".join(self._rating_parts))
            if rm and not self.rating:
                self.rating = rm.group(1).replace(",", ".")
        elif self._in_genre_a and t == "a":
            self._in_genre_a = False
            g = " ".join("".join(self._genre_parts).split()).strip()
            if g and g not in self.genres:
                self.genres.append(g)
        if self._in_genres and t == self._genres_tag:
            self._genres_depth -= 1
            if self._genres_depth <= 0:
                self._in_genres = False
                self._genres_tag = ""
                self._genres_depth = 0
        if self._in_season_hdr and t in {"h2", "h3", "h4", "span", "div", "button", "summary"}:
            self._in_season_hdr = False
            htxt = " ".join("".join(self._season_hdr_parts).split()).strip()
            m_s = re.match(r"^(?:temporada|season|temp|t)\s*0*(\d{1,2})\b", htxt, re.IGNORECASE)
            if m_s:
                val = int(m_s.group(1))
                if 1 <= val <= 40:
                    self._season_ctx = val
            # Detectar también encabezados de sección de idioma ("Latino", "Castellano", "Subtitulado")
            ac, al = _normalize_audio_lang(htxt)
            if ac in _AUDIO_LANG_ORDER and len(htxt) <= 40:
                self._cur_lang = (ac, al)

        if self._in_tab_el and t in {"li", "button", "a", "div", "span"}:
            self._in_tab_el = False
            tab_txt = " ".join("".join(self._tab_parts).split()).strip()
            ac, al = self._tab_attr_lang
            if not ac and tab_txt:
                ac, al = _normalize_audio_lang(tab_txt)
            lbl = self._tab_attr_label or tab_txt or "Embed"
            if self._tab_target_id:
                self._tab_lang_map[self._tab_target_id] = (lbl, ac, al)
            if ac:
                self._cur_lang = (ac, al)
            if self._tab_ajax_meta is not None:
                pid, nume, ptype = self._tab_ajax_meta
                self.ajax_tabs.append((pid, nume, ptype, lbl, ac, al))
            self._tab_ajax_meta = None

        if self._in_td and t == "td":
            self._in_td = False
            self._td_texts.append(" ".join("".join(self._cur_td_parts).split()).strip())
        elif self._in_tr and t == "tr":
            self._in_tr = False
            row_blob = " ".join(self._td_texts)
            ac, al = _normalize_audio_lang(row_blob)
            if not ac:
                ac, al = self._cur_lang
            srv_hint = self._td_texts[0] if self._td_texts else ""
            for dl_u in self._tr_links:
                self._add_download(
                    dl_u,
                    quality=row_blob or "HD",
                    provider=srv_hint,
                    audio_lang=ac,
                    audio_label=al,
                )

        if self._in_a and t == "a":
            self._in_a = False
            a_txt = " ".join("".join(self._cur_a_parts).split()).strip()
            href = self._cur_a_href
            if is_gnula_url(href):
                kind, _, s_n, ep_n, _ = parse_gnula_episode_parts(href)
                if kind == "serie" and not self.parent_series_url:
                    self.parent_series_url = href
                elif kind == "episode" or ep_n is not None:
                    self._maybe_add_episode(href, anchor_txt=a_txt or self._cur_a_title, season_hint=s_n)
            elif href.startswith(("http://", "https://")) and not _is_ignored_host(href):
                fhost = identify_file_host(href)
                if fhost:
                    meta_blob = f"{a_txt} {self._cur_a_title} {self._cur_a_attrs.get('class', '')}"
                    ac, al = _normalize_audio_lang(meta_blob)
                    if not ac:
                        ac, al = self._cur_lang
                    self._add_download(
                        href,
                        quality=meta_blob or "HD",
                        provider=fhost,
                        audio_lang=ac,
                        audio_label=al,
                    )

    def handle_data(self, data: str) -> None:
        if self._in_h1:
            self._h1_parts.append(data)
        if self._in_title:
            self._title_parts.append(data)
        if self._in_desc:
            self._desc_parts.append(data)
        if self._in_rating:
            self._rating_parts.append(data)
        if self._in_genre_a:
            self._genre_parts.append(data)
        if self._in_season_hdr:
            self._season_hdr_parts.append(data)
        if self._in_tab_el:
            self._tab_parts.append(data)
        if self._in_td:
            self._cur_td_parts.append(data)
        if self._in_a:
            self._cur_a_parts.append(data)


def _extract_gnula_inline_sources(
    html_text: str,
    page_url: str,
) -> tuple[list[GnulaPlayerSource], list[GnulaEpisodeInfo]]:
    """Extrae embeds/players/episodios incrustados en scripts JS o JSON."""
    players: list[GnulaPlayerSource] = []
    episodes: list[GnulaEpisodeInfo] = []
    seen_p: set[str] = set()
    seen_ep: set[str] = set()

    # 1) Llamadas a atob('...') con iframes o URLs
    for m_atob in re.finditer(r"atob\(\s*[\"']([A-Za-z0-9+/=_-]{12,})[\"']\s*\)", html_text or ""):
        cand = _decode_b64_url(m_atob.group(1), page_url)
        if cand and not _is_ignored_host(cand) and cand not in seen_p:
            seen_p.add(cand)
            players.append(
                GnulaPlayerSource(
                    url=cand,
                    quality="720p",
                    height=720,
                    label=identify_file_host(cand).title() if identify_file_host(cand) else "Embed",
                    is_direct=_is_direct_video_url(cand),
                )
            )

    # 2) Asignaciones JS tipo var videos = {...}; o sources = [...]
    for var_name in ("videos", "players", "embeds", "playerData"):
        for m in re.finditer(rf"\b(?:var|let|const)?\s*{re.escape(var_name)}\s*=\s*", html_text or ""):
            start = m.end()
            while start < len(html_text) and html_text[start].isspace():
                start += 1
            if start >= len(html_text):
                continue
            try:
                parsed, _ = json.JSONDecoder().raw_decode(html_text, start)
            except ValueError:
                continue
            items_by_lang: list[tuple[str, Any]] = []
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    if isinstance(v, list):
                        for el in v:
                            items_by_lang.append((str(k), el))
                    elif isinstance(v, str):
                        items_by_lang.append((str(k), {"url": v}))
            elif isinstance(parsed, list):
                for el in parsed:
                    items_by_lang.append(("", el))

            for raw_l, item in items_by_lang:
                if isinstance(item, str):
                    item = {"url": item}
                if not isinstance(item, dict):
                    continue
                u = _extract_iframe_src(str(item.get("url") or item.get("embed") or item.get("code") or ""), page_url)
                if not u or _is_ignored_host(u) or _is_1fichier_url(u):
                    continue
                lang_raw = str(item.get("lang") or item.get("audio") or raw_l or "")
                ac, al = _normalize_audio_lang(lang_raw)
                lbl = str(item.get("server") or item.get("title") or item.get("name") or "Embed").strip()
                q_raw = str(item.get("quality") or lbl or "")
                h = _parse_resolution_height(q_raw) or 720
                pk = f"{ac}|{u}"
                if pk not in seen_p:
                    seen_p.add(pk)
                    players.append(
                        GnulaPlayerSource(
                            url=u,
                            quality=f"{h}p",
                            height=h,
                            label=lbl,
                            audio_lang=ac,
                            audio_label=al,
                            is_direct=_is_direct_video_url(u),
                        )
                    )

    # 3) URLs de episodios en atributos onclick o JSON hidratado dentro del HTML
    origin = _origin_from_url(page_url)
    for m_epu in re.finditer(
        r"""(?:https?:)?//[^"'\\\s<>]*gnula\.cc/(?:ver-episode|episode|episodio)/[a-z0-9_-]+/?|/(?:ver-episode|episode|episodio)/[a-z0-9_-]+/?""",
        html_text or "",
        re.IGNORECASE,
    ):
        ep_u = _clean_url_attr(m_epu.group(0), origin)
        if not ep_u or not is_gnula_url(ep_u):
            continue
        nu = ep_u.rstrip("/").lower()
        if nu == page_url.rstrip("/").lower() or nu in seen_ep:
            continue
        _, slug, s_n, ep_n, _ = parse_gnula_episode_parts(ep_u)
        if ep_n is None:
            continue
        seen_ep.add(nu)
        episodes.append(
            GnulaEpisodeInfo(
                title=f"T{s_n or 1:02d}E{ep_n:02d}",
                slug=slug,
                episode_number=ep_n,
                url=ep_u,
                season_number=s_n or 1,
            )
        )

    return players, episodes


def _collect_sorted_audio_options(
    players: list[GnulaPlayerSource],
    downloads: list[GnulaDownloadSource],
) -> list[tuple[str, str]]:
    found: dict[str, str] = {}
    for src in (*players, *downloads):
        code = (src.audio_lang or "").strip().lower()
        if code in _AUDIO_LANG_ORDER and code not in found:
            found[code] = src.audio_label or _AUDIO_LANG_LABELS[code]
    return sorted(found.items(), key=lambda kv: _AUDIO_LANG_ORDER.get(kv[0], 99))


def parse_gnula_post_html(html_text: str, page_url: str) -> GnulaPost:
    """Parsea HTML completo de una película, serie o episodio de Gnula."""
    parser = _GnulaPostHTMLParser(page_url)
    parser.feed(html_text or "")
    parser.close()

    kind, slug, _, _, inferred_parent = parse_gnula_episode_parts(page_url)
    slug = slug or "gnula"
    raw_title = parser.h1_title or parser.og_title or parser.doc_title or slug.replace("-", " ").title()
    title = _clean_gnula_title(raw_title) or slug.replace("-", " ").title()
    if kind == "episode":
        # Eliminar sufijo redundante tipo "7x1" al limpiar el título solo para serie, pero conservar info útil
        title = title.strip()

    inline_players, inline_episodes = _extract_gnula_inline_sources(html_text or "", page_url)

    merged_players: list[GnulaPlayerSource] = list(parser.player_sources)
    seen_p = {f"{p.audio_lang}|{p.url}" for p in merged_players}
    for ip in inline_players:
        pk = f"{ip.audio_lang}|{ip.url}"
        if pk not in seen_p:
            seen_p.add(pk)
            merged_players.append(ip)

    merged_downloads: list[GnulaDownloadSource] = list(parser.downloads)
    # Mover posibles hosts directos que vinieran como player y no estén en downloads
    seen_d = {f"{d.audio_lang}|{d.url}" for d in merged_downloads}
    for ps in merged_players:
        fh = identify_file_host(ps.url)
        if fh and fh != "1fichier":
            dl_u = re.sub(r"https?://mega\.nz/embed/", "https://mega.nz/file/", ps.url, flags=re.IGNORECASE)
            dk = f"{ps.audio_lang}|{dl_u}"
            if dk not in seen_d:
                seen_d.add(dk)
                merged_downloads.append(
                    GnulaDownloadSource(
                        url=dl_u,
                        quality=ps.quality or "HD",
                        provider=fh,
                        height=ps.height or 720,
                        audio_lang=ps.audio_lang,
                        audio_label=ps.audio_label,
                    )
                )

    merged_episodes: list[GnulaEpisodeInfo] = list(parser.episodes)
    seen_ep = {ep.url.rstrip("/").lower() for ep in merged_episodes}
    for ie in inline_episodes:
        nu = ie.url.rstrip("/").lower()
        if nu not in seen_ep:
            seen_ep.add(nu)
            merged_episodes.append(ie)
    merged_episodes.sort(key=lambda e: (e.season_number, e.episode_number, e.url))

    audio_options = _collect_sorted_audio_options(merged_players, merged_downloads)
    year_m = re.search(r"\b((?:19|20)\d{2})\b", f"{parser.year} {parser.doc_title} {title}")
    parent_url = parser.parent_series_url or (inferred_parent if kind == "episode" else "")

    return GnulaPost(
        post_id=_stable_post_id(page_url),
        title=title,
        slug=slug,
        url=page_url,
        overview=parser.overview,
        rating=parser.rating,
        player_sources=merged_players,
        downloads=merged_downloads,
        episodes=merged_episodes,
        post_type=kind or ("serie" if merged_episodes and not merged_players else "pelicula"),
        audio_options=audio_options,
        poster_url=parser.poster_url,
        parent_series_url=parent_url,
        year=year_m.group(1) if year_m else "",
        genres=list(parser.genres),
    )


async def _resolve_gnula_ajax_tabs(
    html_text: str,
    page_url: str,
    tabs: list[tuple[str, str, str, str, str, str]],
) -> list[GnulaPlayerSource]:
    """Resuelve tabs DooPlay (`admin-ajax.php?action=doo_player_ajax`) cuando no hay iframe inline."""
    if not tabs:
        return []
    origin = _origin_from_url(page_url)
    m_ajax = re.search(r"""["']([^"']*wp-admin/admin-ajax\.php)["']""", html_text or "", re.IGNORECASE)
    ajax_url = _clean_url_attr(m_ajax.group(1), origin) if m_ajax else f"{origin}/wp-admin/admin-ajax.php"
    resolved: list[GnulaPlayerSource] = []

    async def _fetch_one(pid: str, nume: str, ptype: str, lbl: str, ac: str, al: str) -> GnulaPlayerSource | None:
        resp_txt = await _post_gnula_ajax(
            ajax_url,
            {"action": "doo_player_ajax", "post": pid, "nume": nume, "type": ptype},
            referer=page_url,
        )
        if not resp_txt:
            return None
        embed_raw = ""
        try:
            data = json.loads(resp_txt)
            if isinstance(data, dict):
                embed_raw = str(data.get("embed_url") or data.get("url") or "")
        except ValueError:
            embed_raw = resp_txt
        target = _extract_iframe_src(embed_raw, page_url)
        if not target or _is_ignored_host(target) or _is_1fichier_url(target):
            return None
        return GnulaPlayerSource(
            url=target,
            quality="720p",
            height=720,
            label=lbl or "Embed",
            audio_lang=ac,
            audio_label=al,
            is_direct=_is_direct_video_url(target),
        )

    tasks = [_fetch_one(*t) for t in tabs[:10]]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    for res in results:
        if isinstance(res, GnulaPlayerSource):
            resolved.append(res)
    return resolved


async def fetch_gnula_post(url: str, *, force_refresh: bool = False) -> GnulaPost | None:
    if not is_gnula_url(url):
        return None
    cache_key = url.strip().rstrip("/").lower()
    if not force_refresh:
        cached = _POST_CACHE.get(cache_key)
        if cached and (time.monotonic() - cached[0]) <= _POST_TTL_SEC:
            return cached[1]

    val_url = _validate_external_url(url)
    origin = _origin_from_url(val_url)
    html_text = await _fetch_gnula_html(val_url, referer=f"{origin}/")
    if not html_text:
        return None

    parser_probe = _GnulaPostHTMLParser(val_url)
    parser_probe.feed(html_text)
    parser_probe.close()

    post = parse_gnula_post_html(html_text, val_url)
    if not post.player_sources and parser_probe.ajax_tabs:
        ajax_sources = await _resolve_gnula_ajax_tabs(html_text, val_url, parser_probe.ajax_tabs)
        if ajax_sources:
            post.player_sources.extend(ajax_sources)
            post.audio_options = _collect_sorted_audio_options(post.player_sources, post.downloads)

    if len(_POST_CACHE) >= _MAX_CACHE_ENTRIES:
        _POST_CACHE.pop(next(iter(_POST_CACHE)))
    _POST_CACHE[cache_key] = (time.monotonic(), post)
    return post


def build_gnula_series_catalog(post: GnulaPost) -> SeriesCatalog | None:
    """Convierte un GnulaPost con episodios en un SeriesCatalog agrupado por temporadas."""
    if not post.episodes:
        return None
    from core.series_extractor import SeasonInfo, SeriesCatalog, SeriesEpisode

    by_season: dict[int, list[SeriesEpisode]] = {}
    for ep in post.episodes:
        s_num = max(1, int(ep.season_number or 1))
        by_season.setdefault(s_num, []).append(
            SeriesEpisode(
                series_title=post.title,
                season=s_num,
                episode=ep.episode_number,
                episode_label=f"E{ep.episode_number:02d}",
                title=f"{post.title} - T{s_num:02d}E{ep.episode_number:02d}",
                url=ep.url,
            )
        )

    seasons: list[SeasonInfo] = []
    for s_num in sorted(by_season.keys()):
        eps_sorted = sorted(by_season[s_num], key=lambda e: (e.episode, e.url))
        seasons.append(
            SeasonInfo(
                season_number=s_num,
                label=f"Temporada {s_num}",
                season_url=post.url,
                episodes=eps_sorted,
            )
        )
    if not seasons:
        return None
    return SeriesCatalog(
        series_title=post.title,
        series_url=post.url,
        seasons=seasons,
        poster_url=post.poster_url,
        overview=post.overview,
        year=post.year,
        rating=post.rating,
    )


def rank_gnula_sources(
    post: GnulaPost,
    max_height: int | None = None,
    audio_lang: str | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Ordena (embed_urls, direct_host_urls, magnets) priorizando Latino > Castellano > Subtitulado."""
    preferred_lang = (audio_lang or "").strip().lower()
    if not preferred_lang and post.audio_options:
        # post.audio_options ya está ordenado lat -> cast -> sub
        preferred_lang = post.audio_options[0][0]

    def _lang_bucket(item_lang: str) -> int:
        low = (item_lang or "").strip().lower()
        if not low:
            # Fuentes sin etiqueta de idioma se ubican después del idioma explícito preferido
            return 2 if preferred_lang else 0
        if preferred_lang and low == preferred_lang:
            return 0
        return 1 + _AUDIO_LANG_ORDER.get(low, 10)

    def _dl_priority(src: GnulaDownloadSource) -> tuple[int, int, int, int]:
        lb = _lang_bucket(src.audio_lang)
        fhost = identify_file_host(src.url) or src.provider.lower()
        h_prio = _DIRECT_HOST_PRIO.get(fhost, 20)
        h = src.height or 0
        if max_height and max_height > 0:
            fit = 0 if 0 < h <= max_height else (1 if h == 0 else 2)
            return (lb, h_prio, fit, -h if fit == 0 else h)
        return (lb, h_prio, 0, -h)

    direct_hosts: list[str] = []
    seen_dl: set[str] = set()
    for dl in sorted(post.downloads, key=_dl_priority):
        if _is_1fichier_url(dl.url, dl.provider):
            continue
        fhost = identify_file_host(dl.url)
        if not fhost or fhost == "1fichier":
            continue
        if dl.url not in seen_dl:
            seen_dl.add(dl.url)
            direct_hosts.append(dl.url)

    def _embed_priority(src: GnulaPlayerSource) -> tuple[int, int, int, int]:
        lb = _lang_bucket(src.audio_lang)
        low = src.url.lower()
        lbl = (src.label or "").lower()
        if src.is_direct or _is_direct_video_url(src.url):
            host_prio = 0
        elif "mega.nz" in low or "mega" in lbl:
            host_prio = 1
        elif "transfer.it" in low or "transfer" in lbl:
            host_prio = 2
        elif "voe" in low or "filemoon" in low or "streamwish" in low or "wish" in low:
            host_prio = 3
        elif "vidhide" in low or "ok.ru" in low or "dood" in low:
            host_prio = 4
        elif "streamtape" in low:
            host_prio = 5
        else:
            host_prio = 6
        h = src.height or 720
        if max_height and max_height > 0:
            fit = 0 if 0 < h <= max_height else 2
            return (lb, fit, host_prio, -h if fit == 0 else h)
        return (lb, 0, host_prio, -h)

    embeds: list[str] = []
    seen_emb: set[str] = set()
    for ps in sorted(post.player_sources, key=_embed_priority):
        if _is_1fichier_url(ps.url, ps.label):
            continue
        if ps.url not in seen_emb:
            seen_emb.add(ps.url)
            embeds.append(ps.url)

    return embeds, direct_hosts, []


def plan_gnula_download_candidates(
    post: GnulaPost,
    max_height: int | None = None,
    audio_lang: str | None = None,
) -> list[tuple[str, str]]:
    """Genera secuencia priorizada ('host'|'embed', url) respetando prioridad Latino > Castellano > Sub."""
    embeds, direct_hosts, _ = rank_gnula_sources(
        post,
        max_height=max_height,
        audio_lang=audio_lang,
    )
    # Respetar idioma preferido: si hay embeds del idioma preferido y no hay hosts del idioma preferido,
    # aún intercalamos hosts directos saludables primero si coinciden o cuando hay empate.
    preferred_lang = (audio_lang or "").strip().lower()
    if not preferred_lang and post.audio_options:
        preferred_lang = post.audio_options[0][0]

    dl_lang_by_url = {d.url: d.audio_lang for d in post.downloads}
    ps_lang_by_url = {p.url: p.audio_lang for p in post.player_sources}

    pref_hosts = [("host", u) for u in direct_hosts if not preferred_lang or dl_lang_by_url.get(u, "") in {preferred_lang, ""}]
    pref_direct_players = [
        ("embed", u)
        for u in embeds
        if is_direct_gnula_player_url(u, post)
        and (not preferred_lang or ps_lang_by_url.get(u, "") in {preferred_lang, ""})
    ]
    pref_embeds = [
        ("embed", u)
        for u in embeds
        if not is_direct_gnula_player_url(u, post)
        and (not preferred_lang or ps_lang_by_url.get(u, "") in {preferred_lang, ""})
    ]
    fallback_hosts = [("host", u) for u in direct_hosts if ("host", u) not in pref_hosts]
    fallback_embeds = [("embed", u) for u in embeds if ("embed", u) not in pref_direct_players and ("embed", u) not in pref_embeds]

    return pref_hosts + pref_direct_players + pref_embeds + fallback_hosts + fallback_embeds
