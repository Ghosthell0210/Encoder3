"""Buscador, ficha técnica y extractor de enlaces de juegos PC desde Gamezfull."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
import hashlib
import html as _html
import logging
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, unquote, urljoin, urlparse

import aiohttp

from core import net_guard
from core.compucalitv import extract_archive_passwords_from_text
from core.ffmpeg_bootstrap import (
    _disk_base_dir,
    _register_local_site_packages,
    build_disk_safe_env,
    find_missing_shared_libs,
    find_playwright_chromium_executable,
    has_curl_cffi,
)
from core.host_extractors import identify_file_host
from core.web_sniffer import _validate_external_url, is_playwright_available

logger = logging.getLogger("hydrocompress.gamezfull")

GAMEZFULL_BASE = "https://www.gamezfull.com"

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_CF_CHALLENGE_MARKERS = (
    "just a moment",
    "cf-browser-verification",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
    "attention required! | cloudflare",
    "_cf_chl_opt",
)

GAMEZFULL_DEFAULT_PASSWORDS: tuple[str, ...] = (
    "www.gamezfull.com",
    "gamezfull.com",
    "gamezfull",
)

_SEARCH_CACHE: dict[str, tuple[float, list[GamezfullSearchResult]]] = {}
_POST_CACHE: dict[str, tuple[float, GamezfullPost]] = {}
_SEARCH_TTL_SEC = 180.0
_POST_TTL_SEC = 600.0
_MAX_CACHE_ENTRIES = 64


@dataclass(slots=True)
class GamezfullSearchResult:
    """Resultado de búsqueda en Gamezfull."""

    title: str
    url: str
    poster_url: str = ""
    size_text: str = ""
    release_tag: str = ""
    summary: str = ""


@dataclass(slots=True)
class GamezfullDownloadOption:
    """Grupo de enlaces de descarga (1 link, multiparte o torrent/magnet) en Gamezfull."""

    option_id: str
    provider: str
    label: str
    kind: str  # torrent | single | multipart
    urls: list[str] = field(default_factory=list)
    part_count: int = 1
    size_text: str = ""
    release_tag: str = ""


@dataclass(slots=True)
class GamezfullPost:
    """Ficha completa de un juego de PC en Gamezfull."""

    title: str
    url: str
    poster_url: str = ""
    overview: str = ""
    genres: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    size_text: str = ""
    release_tag: str = ""
    platform: str = "PC"
    requirements: str = ""
    passwords: list[str] = field(default_factory=list)
    downloads: list[GamezfullDownloadOption] = field(default_factory=list)


def clear_gamezfull_cache() -> None:
    _SEARCH_CACHE.clear()
    _POST_CACHE.clear()


def is_gamezfull_url(url: str) -> bool:
    clean = (url or "").strip()
    if not clean.startswith(("http://", "https://")):
        return False
    host = (urlparse(clean).hostname or "").lower()
    if host not in {"gamezfull.com", "www.gamezfull.com"}:
        return False
    path = (urlparse(clean).path or "").lower().rstrip("/")
    if path in {"", "/"} and "?s=" not in clean.lower():
        return False
    return True


def build_gamezfull_filename(title: str, *, release_tag: str = "", ext: str = ".rar") -> str:
    """Construye un nombre limpio y seguro para guardar un juego de Gamezfull."""
    clean_t = re.sub(r"[®™©]+", "", str(title or "Juego_PC"))
    clean_t = re.sub(r"[:/\\|]+", " ", clean_t)
    clean_t = " ".join(clean_t.split())
    rel = re.sub(r"[®™©:/\\|]+", " ", str(release_tag or "")).strip()
    rel = " ".join(rel.split())
    if rel and rel.lower() not in clean_t.lower():
        base = f"{clean_t} [{rel}]"
    else:
        base = clean_t
    safe_base = "".join(c if c.isalnum() or c in " -_.()[]" else " " for c in base)
    safe_base = re.sub(r"_+", "_", safe_base)
    safe_base = " ".join(safe_base.split()).strip(" ._")[:96] or "Juego_PC"
    clean_ext = ext if str(ext or "").startswith(".") else f".{ext or 'rar'}"
    return f"{safe_base}{clean_ext.lower()}"


def _is_cf_challenge(status: int, html_text: str) -> bool:
    if status in {403, 429, 503}:
        low = (html_text or "").lower()
        return any(mk in low for mk in _CF_CHALLENGE_MARKERS) or len(low.strip()) < 1500
    low = (html_text or "").lower()
    return any(mk in low for mk in _CF_CHALLENGE_MARKERS)


async def _fetch_gamezfull_html(url: str, *, referer: str = GAMEZFULL_BASE, timeout_sec: float = 18.0) -> str:
    safe_u = _validate_external_url(url)
    hdrs = {
        "User-Agent": _UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": referer or GAMEZFULL_BASE,
    }
    html_text = ""
    status_code = 0

    if has_curl_cffi():
        def _curl_sync() -> tuple[int, str]:
            from curl_cffi import requests as cf_req  # type: ignore

            r = cf_req.get(safe_u, headers=hdrs, impersonate="chrome124", timeout=int(timeout_sec), allow_redirects=True)
            return int(r.status_code), str(r.text or "")

        with contextlib.suppress(Exception):
            cf_code, cf_html = await asyncio.to_thread(_curl_sync)
            if cf_code == 200 and cf_html and not _is_cf_challenge(cf_code, cf_html):
                return cf_html
            if cf_html and len(cf_html) > len(html_text):
                html_text = cf_html
                status_code = cf_code

    if status_code == 200 and html_text and not _is_cf_challenge(status_code, html_text):
        return html_text

    try:
        connector = net_guard.build_aiohttp_connector(limit=8)
        timeout = aiohttp.ClientTimeout(total=timeout_sec, connect=10, sock_read=12)
        async with aiohttp.ClientSession(connector=connector, timeout=timeout, headers=hdrs) as sess:
            async with sess.get(safe_u, allow_redirects=True) as resp:
                status_code = resp.status
                raw = await resp.read()
                html_text = raw.decode("utf-8", errors="replace")
    except Exception as exc:
        logger.debug("aiohttp Gamezfull falló (%s): %s", safe_u[:80], exc)

    if status_code == 200 and html_text and not _is_cf_challenge(status_code, html_text):
        return html_text

    if is_playwright_available():
        with contextlib.suppress(Exception):
            pw_html = await _fetch_via_chromium(safe_u, timeout_sec=min(28.0, timeout_sec + 8.0))
            if pw_html and not _is_cf_challenge(200, pw_html):
                return pw_html

    if html_text and not _is_cf_challenge(status_code or 200, html_text):
        return html_text
    if status_code >= 400:
        raise RuntimeError(f"Gamezfull devolvió HTTP {status_code}.")
    raise RuntimeError("No se pudo obtener respuesta válida de Gamezfull.")


async def _fetch_via_chromium(url: str, *, timeout_sec: float = 25.0) -> str:
    base = _disk_base_dir()
    _register_local_site_packages(base)
    import os

    os.environ.update(build_disk_safe_env(base / "bin"))
    exe_path = find_playwright_chromium_executable(base)
    if exe_path and find_missing_shared_libs(exe_path):
        return ""
    from playwright.async_api import async_playwright  # type: ignore

    async with async_playwright() as p:
        launch_kw: dict[str, Any] = {
            "headless": True,
            "args": ["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"],
        }
        if exe_path:
            launch_kw["executable_path"] = exe_path
        browser = await p.chromium.launch(**launch_kw)
        try:
            ctx = await browser.new_context(user_agent=_UA, locale="es-ES")
            page = await ctx.new_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_sec * 1000))
            with contextlib.suppress(Exception):
                await page.wait_for_load_state("networkidle", timeout=6000)
            return await page.content()
        finally:
            with contextlib.suppress(Exception):
                await browser.close()


def _clean_text(raw: str) -> str:
    txt = _html.unescape(re.sub(r"<[^>]+>", " ", str(raw or "")))
    return " ".join(txt.split()).strip()


def _clean_gamezfull_title(raw: str) -> str:
    t = _clean_text(raw)
    t = re.sub(r"\s*[-–|]\s*Gamezfull.*$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"^\s*Descargar\s+", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s+(?:PC|Full)\s+Español\s+Gratis.*$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s+Gratis(?:\s+en\s+Español)?\s*$", "", t, flags=re.IGNORECASE)
    return " ".join(t.split()).strip()


def _extract_release_tag(text: str) -> str:
    m = re.search(
        r"\b(ElAmigos|GOG|RUNE|TENOKE|CODEX|SKIDROW|FLT|P2P|Repack|GoldBerg|DARKSiDERS|DODI|FitGirl|PROPHET|CPY|PLAZA)\b",
        str(text or ""),
        re.IGNORECASE,
    )
    return m.group(1) if m else ""


def _extract_size_text(text: str) -> str:
    m = re.search(r"(\d+(?:[.,]\d+)?\s*(?:GB|GiB|MB|MiB|TB))", str(text or ""), re.IGNORECASE)
    return m.group(1).upper().replace(",", ".") if m else ""


def _is_non_game_post_url(url: str) -> bool:
    low = (url or "").lower()
    if not is_gamezfull_url(url):
        return True
    parsed = urlparse(low)
    path = parsed.path.strip("/")
    if not path:
        return True
    bad_prefixes = ("category/", "tag/", "page/", "author/", "wp-", "contacto", "como-descargar", "dmca", "privacidad")
    return any(path.startswith(p) or f"/{p}" in f"/{path}" for p in bad_prefixes)


class _GamezfullSearchParser(HTMLParser):
    def __init__(self, base_url: str = GAMEZFULL_BASE) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.results: list[GamezfullSearchResult] = []
        self._in_card = False
        self._card_depth = 0
        self._card_tag = ""
        self._in_title_link = False
        self._cur_href = ""
        self._cur_title_buf: list[str] = []
        self._cur_poster = ""
        self._cur_text_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        cls = attr_map.get("class", "").lower()
        t_low = tag.lower()

        if not self._in_card and t_low in {"article", "div", "li"} and (
            t_low == "article"
            or any(tok in cls for tok in ("post-item", "post ", "item-game", "game-item", "entry", "search-item"))
        ):
            self._in_card = True
            self._card_tag = t_low
            self._card_depth = 1
            self._cur_href = ""
            self._cur_title_buf = []
            self._cur_poster = ""
            self._cur_text_buf = []
            return

        if self._in_card:
            if t_low == self._card_tag:
                self._card_depth += 1
            if t_low == "a":
                href = urljoin(self.base_url, attr_map.get("href", "").strip())
                if href and not _is_non_game_post_url(href):
                    if not self._cur_href:
                        self._cur_href = href
                    title_attr = attr_map.get("title", "").strip()
                    if title_attr and not self._cur_title_buf:
                        self._cur_title_buf.append(title_attr)
                    self._in_title_link = True
            elif t_low == "img":
                img_u = (
                    attr_map.get("data-src")
                    or attr_map.get("data-lazy-src")
                    or attr_map.get("data-original")
                    or attr_map.get("src")
                    or ""
                ).strip()
                if img_u and not img_u.startswith("data:") and not self._cur_poster:
                    self._cur_poster = urljoin(self.base_url, img_u)

    def handle_endtag(self, tag: str) -> None:
        t_low = tag.lower()
        if t_low == "a":
            self._in_title_link = False
        if self._in_card and t_low == self._card_tag:
            self._card_depth -= 1
            if self._card_depth <= 0:
                self._flush_card()
                self._in_card = False

    def handle_data(self, data: str) -> None:
        if not self._in_card:
            return
        txt = " ".join(data.split())
        if not txt:
            return
        self._cur_text_buf.append(txt)
        if self._in_title_link:
            self._cur_title_buf.append(txt)

    def _flush_card(self) -> None:
        href = self._cur_href.strip()
        if not href or _is_non_game_post_url(href):
            return
        raw_title = " ".join(self._cur_title_buf).strip()
        full_txt = " ".join(self._cur_text_buf).strip()
        title = _clean_gamezfull_title(raw_title or full_txt[:90])
        if not title:
            return
        self.results.append(
            GamezfullSearchResult(
                title=title,
                url=href,
                poster_url=self._cur_poster,
                size_text=_extract_size_text(full_txt),
                release_tag=_extract_release_tag(f"{raw_title} {full_txt}"),
                summary=full_txt[:180],
            )
        )


def parse_gamezfull_search_html(html_text: str) -> list[GamezfullSearchResult]:
    """Extrae lista limpia de resultados de búsqueda desde HTML de Gamezfull."""
    parser = _GamezfullSearchParser()
    parser.feed(html_text or "")
    parser.close()

    dedup: list[GamezfullSearchResult] = []
    seen_urls: set[str] = set()
    for item in parser.results:
        norm_u = item.url.rstrip("/").lower()
        if norm_u in seen_urls:
            continue
        seen_urls.add(norm_u)
        dedup.append(item)

    if dedup:
        return dedup[:18]

    # Respaldo regex si la plantilla usa estructura mínima de enlaces
    fallback: list[GamezfullSearchResult] = []
    for m in re.finditer(
        r'<a[^>]+href=["\'](https?://(?:www\.)?gamezfull\.com/[^"\'#?]+/?)["\'][^>]*>(.*?)</a>',
        html_text or "",
        re.IGNORECASE | re.DOTALL,
    ):
        u = m.group(1).strip()
        t = _clean_gamezfull_title(m.group(2))
        if not t or len(t) < 3 or _is_non_game_post_url(u):
            continue
        nu = u.rstrip("/").lower()
        if nu in seen_urls:
            continue
        seen_urls.add(nu)
        fallback.append(GamezfullSearchResult(title=t, url=u))
        if len(fallback) >= 18:
            break
    return fallback


async def search_gamezfull(query: str, *, limit: int = 12) -> list[GamezfullSearchResult]:
    """Busca juegos de PC en Gamezfull y devuelve resultados cacheados."""
    clean_q = " ".join((query or "").split()).strip()
    if not clean_q:
        return []
    key = clean_q.lower()
    now = time.monotonic()
    cached = _SEARCH_CACHE.get(key)
    if cached and (now - cached[0]) < _SEARCH_TTL_SEC:
        return cached[1][:limit]

    search_url = f"{GAMEZFULL_BASE}/?s={quote_plus(clean_q)}"
    html_text = await _fetch_gamezfull_html(search_url)
    items = parse_gamezfull_search_html(html_text)
    if len(_SEARCH_CACHE) >= _MAX_CACHE_ENTRIES:
        _SEARCH_CACHE.pop(next(iter(_SEARCH_CACHE)))
    _SEARCH_CACHE[key] = (now, items)
    return items[:limit]


def _normalize_provider_name(raw_host: str, context_text: str = "", url: str = "") -> str:
    h = (raw_host or "").lower().strip()
    if h == "gdrive":
        return "gdrive"
    if h:
        return h
    low = f"{context_text} {url}".lower()
    if url.lower().startswith("magnet:?") or url.lower().endswith(".torrent") or "torrent" in low:
        return "torrent"
    if "mega" in low:
        return "mega"
    if "mediafire" in low:
        return "mediafire"
    if "drive.google" in low or "google drive" in low or "gdrive" in low:
        return "gdrive"
    if "gofile" in low:
        return "gofile"
    if "buzzheavier" in low:
        return "buzzheavier"
    if "1fichier" in low:
        return "1fichier"
    if "pixeldrain" in low:
        return "pixeldrain"
    if "krakenfiles" in low:
        return "krakenfiles"
    if "rapidgator" in low:
        return "rapidgator"
    return "directo"


def _provider_display_label(provider: str) -> str:
    labels = {
        "torrent": "🧲 Torrent / Magnet",
        "mediafire": "🔥 MediaFire",
        "mega": "☁️ MEGA",
        "gdrive": "📁 Google Drive",
        "gofile": "⚡ GoFile",
        "buzzheavier": "🐝 Buzzheavier",
        "pixeldrain": "💧 Pixeldrain",
        "1fichier": "📦 1Fichier",
        "krakenfiles": "🐙 Krakenfiles",
        "rapidgator": "🐊 Rapidgator",
        "megaup": "⬆️ MegaUp",
        "transferit": "🔁 Transfer.it",
        "directo": "🌐 Enlace Directo",
    }
    return labels.get(provider, f"🌐 {provider.title()}")


def _extract_meta_field(plain_text: str, labels: tuple[str, ...]) -> str:
    for lbl in labels:
        m = re.search(
            rf"(?:^|\n)\s*{re.escape(lbl)}\s*:\s*([^\n\r]{{1,120}})",
            plain_text,
            re.IGNORECASE,
        )
        if m:
            val = " ".join(m.group(1).split()).strip(" -–|")
            if val:
                return val
    return ""


def _is_supported_game_download_url(url: str) -> bool:
    u = (url or "").strip()
    if not u:
        return False
    low = u.lower()
    if low.startswith("magnet:?xt=urn:btih:"):
        return True
    if not u.startswith(("http://", "https://")):
        return False
    if is_gamezfull_url(u):
        return False
    host = (urlparse(low).hostname or "").lower()
    skip_hosts = (
        "facebook.com", "twitter.com", "x.com", "instagram.com", "youtube.com",
        "youtu.be", "t.me", "telegram.me", "discord.gg", "discord.com",
        "steampowered.com", "store.steampowered.com", "epicgames.com",
        "fonts.googleapis.com", "gravatar.com", "wp.com", "w.org",
    )
    if any(host == sh or host.endswith("." + sh) for sh in skip_hosts):
        return False
    if low.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif", ".css", ".js", ".svg", ".ico")):
        return False
    if low.endswith(".torrent"):
        return True
    if identify_file_host(u):
        return True
    if any(
        tok in host
        for tok in (
            "drive.google.com", "docs.google.com", "pastebin.com", "controlc.com",
            "justpaste.it", "paste", "uptobox", "qiwi.gg", "vikingfile",
            "send.cm", "mixdrop", "filecrypt", "ouo.io",
        )
    ):
        return True
    return False


def _group_download_links(raw_links: list[tuple[str, str]], default_size: str = "", default_release: str = "") -> list[GamezfullDownloadOption]:
    """Agrupa enlaces por servidor y modalidad (torrent, 1 link o multiparte)."""
    torrents: list[str] = []
    by_bucket: dict[tuple[str, str], list[str]] = {}
    seen_urls: set[str] = set()

    for raw_u, ctx in raw_links:
        u = (raw_u or "").strip()
        if not u or u in seen_urls or not _is_supported_game_download_url(u):
            continue
        seen_urls.add(u)
        low_u = u.lower()
        low_ctx = (ctx or "").lower()

        if low_u.startswith("magnet:?") or low_u.endswith(".torrent"):
            torrents.append(u)
            continue

        fhost = identify_file_host(u) or ("gdrive" if "drive.google.com" in low_u else "")
        prov = _normalize_provider_name(fhost, ctx, u)
        if prov == "directo" and not low_u.endswith((".rar", ".zip", ".7z", ".iso", ".exe", ".bin")):
            # Evitar capturar links promocionales desconocidos que no son archivos ni hosts
            if not any(tok in low_ctx for tok in ("descargar", "parte", "part", "link", "mirror", "mega", "drive")):
                continue

        is_part = bool(
            re.search(r"(?:part|parte)\s*0*\d+|\.part0*\d+|\.\d{3}(?:$|\?)", f"{low_ctx} {unquote(low_u)}", re.IGNORECASE)
        )
        # Separar si el contexto menciona explicitly "1 link" vs "partes"
        if "1 link" in low_ctx or "un link" in low_ctx or "solo link" in low_ctx:
            mode = "single"
        elif is_part or "partes" in low_ctx or "por partes" in low_ctx:
            mode = "multipart"
        else:
            mode = "single"

        by_bucket.setdefault((prov, mode), []).append(u)

    options: list[GamezfullDownloadOption] = []
    if torrents:
        options.append(
            GamezfullDownloadOption(
                option_id=hashlib.sha1(torrents[0].encode("utf-8", "ignore")).hexdigest()[:8],
                provider="torrent",
                label="🧲 Torrent / Magnet",
                kind="torrent",
                urls=torrents[:3],
                part_count=1,
                size_text=default_size,
                release_tag=default_release,
            )
        )

    # Orden preferido de servidores rápidos y compatibles con el bot
    prio_order = {
        "mediafire": 1,
        "gofile": 2,
        "buzzheavier": 3,
        "mega": 4,
        "gdrive": 5,
        "pixeldrain": 6,
        "1fichier": 7,
        "krakenfiles": 8,
        "megaup": 9,
        "transferit": 10,
        "directo": 11,
        "rapidgator": 12,
    }
    sorted_keys = sorted(
        by_bucket.keys(),
        key=lambda k: (prio_order.get(k[0], 99), 0 if k[1] == "single" else 1, len(by_bucket[k])),
    )
    for prov, mode in sorted_keys:
        urls = by_bucket[(prov, mode)]
        if len(urls) > 1 and mode == "single":
            # Si hay múltiples partes en un mismo host no etiquetado como 1 link, detectar por nombres
            part_hits = sum(
                1 for u in urls if re.search(r"part0*\d+|\.\d{3}", unquote(u), re.IGNORECASE)
            )
            eff_kind = "multipart" if part_hits >= 2 else "single"
        else:
            eff_kind = "multipart" if len(urls) > 1 and mode == "multipart" else "single"

        if eff_kind == "multipart" and len(urls) > 1:
            def _part_sort_key(u_str: str) -> tuple[int, str]:
                dec = unquote(u_str)
                m_pn = re.search(r"(?:part|parte)[._\s-]*0*(\d+)|\.0*(\d{2,3})(?:$|\?)|\.r(\d{2})(?:$|\?)|\.z(\d{2})(?:$|\?)", dec, re.IGNORECASE)
                if m_pn:
                    for g in m_pn.groups():
                        if g is not None and g.isdigit():
                            return (int(g), dec)
                return (999999, dec)
            urls = sorted(urls, key=_part_sort_key)

        if eff_kind == "single" and len(urls) > 1:
            # Múltiples mirrors o ediciones separadas: ofrecer cada uno o agrupar si parecen partes
            for idx_s, single_u in enumerate(urls[:3], 1):
                suffix = f" #{idx_s}" if len(urls) > 1 else ""
                oid = hashlib.sha1(single_u.encode("utf-8", "ignore")).hexdigest()[:8]
                options.append(
                    GamezfullDownloadOption(
                        option_id=oid,
                        provider=prov,
                        label=f"{_provider_display_label(prov)} · 1 Link{suffix}",
                        kind="single",
                        urls=[single_u],
                        part_count=1,
                        size_text=default_size,
                        release_tag=default_release,
                    )
                )
        else:
            cnt = len(urls)
            oid = hashlib.sha1("|".join(urls[:3]).encode("utf-8", "ignore")).hexdigest()[:8]
            mode_lbl = f"{cnt} partes" if cnt > 1 else "1 Link"
            options.append(
                GamezfullDownloadOption(
                    option_id=oid,
                    provider=prov,
                    label=f"{_provider_display_label(prov)} · {mode_lbl}",
                    kind=eff_kind,
                    urls=urls,
                    part_count=cnt,
                    size_text=default_size,
                    release_tag=default_release,
                )
            )
    return options


def parse_gamezfull_post_html(html_text: str, url: str) -> GamezfullPost:
    """Extrae ficha detallada y enlaces agrupados de un post de Gamezfull."""
    raw = html_text or ""

    # Título
    title = ""
    for pat in (
        r"<h1[^>]*>(.*?)</h1>",
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
        r"<title[^>]*>(.*?)</title>",
    ):
        m_t = re.search(pat, raw, re.IGNORECASE | re.DOTALL)
        if m_t:
            cand = _clean_gamezfull_title(m_t.group(1))
            if cand:
                title = cand
                break
    if not title:
        title = "Juego PC"

    # Carátula
    poster_url = ""
    for pat_p in (
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<div[^>]+class=["\'][^"\']*(?:post-thumbnail|cover|caratula|poster)[^"\']*["\'][^>]*>.*?<img[^>]+(?:data-src|data-lazy-src|src)=["\']([^"\']+)["\']',
        r'<img[^>]+class=["\'][^"\']*(?:wp-post-image|attachment-)[^"\']*["\'][^>]+(?:data-src|data-lazy-src|src)=["\']([^"\']+)["\']',
    ):
        m_p = re.search(pat_p, raw, re.IGNORECASE | re.DOTALL)
        if m_p:
            cand_p = urljoin(url, _html.unescape(m_p.group(1).strip()))
            if cand_p.startswith(("http://", "https://")) and not cand_p.startswith("data:"):
                poster_url = cand_p
                break

    # Cuerpo principal de contenido para metadata y enlaces
    body_match = re.search(
        r'<div[^>]+class=["\'][^"\']*(?:entry-content|post-content|single-content|contenido)[^"\']*["\'][^>]*>(.*)',
        raw,
        re.IGNORECASE | re.DOTALL,
    )
    body_html = body_match.group(1) if body_match else raw
    # Cortar comentarios o relacionados al pie para no capturar enlaces ajenos
    body_html = re.split(
        r'<(?:div|section)[^>]+(?:id|class)=["\'][^"\']*(?:comments|related|yarpp|sidebar|footer)[^"\']*["\']',
        body_html,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]

    plain = re.sub(r"<(?:br|/?p|/?div|/?li|/?tr|/?h[1-6])[^>]*>", "\n", body_html, flags=re.IGNORECASE)
    plain = _html.unescape(re.sub(r"<[^>]+>", " ", plain))
    plain = "\n".join(" ".join(ln.split()) for ln in plain.splitlines() if ln.strip())

    size_text = _extract_size_text(_extract_meta_field(plain, ("Tamaño", "Peso", "Size")) or plain)
    release_tag = _extract_release_tag(f"{title}\n{plain[:2000]}")
    lang_raw = _extract_meta_field(plain, ("Idioma", "Idiomas", "Voces", "Textos", "Language"))
    languages = [x.strip() for x in re.split(r"[,/|]+", lang_raw) if x.strip()][:5] if lang_raw else []
    genre_raw = _extract_meta_field(plain, ("Género", "Genero", "Géneros", "Genre"))
    genres = [x.strip() for x in re.split(r"[,/|]+", genre_raw) if x.strip()][:5] if genre_raw else []
    platform = _extract_meta_field(plain, ("Plataforma", "Platform")) or "PC"

    # Sinopsis resumida
    overview = ""
    for para in plain.splitlines():
        if len(para) >= 55 and not re.match(
            r"^(?:Título|Peso|Tamaño|Idioma|Género|Plataforma|Fecha|Requisitos|SO|Procesador|Memoria|Gráficos|Contraseña|Descargar)\b",
            para,
            re.IGNORECASE,
        ):
            overview = para[:280]
            break

    # Requisitos mínimos resumidos
    req_parts: list[str] = []
    for lbl in ("SO", "OS", "Procesador", "CPU", "Memoria", "RAM", "Gráficos", "GPU", "Almacenamiento"):
        val = _extract_meta_field(plain, (lbl,))
        if val:
            req_parts.append(f"{lbl}: {val[:52]}")
        if len(req_parts) >= 4:
            break
    requirements = " · ".join(req_parts)

    # Contraseñas RAR
    passwords = extract_archive_passwords_from_text(body_html)
    for def_pw in GAMEZFULL_DEFAULT_PASSWORDS:
        if def_pw.lower() not in {p.lower() for p in passwords}:
            passwords.append(def_pw)

    # Enlaces dentro de <a href="..."> y enlaces magnet/directos sueltos
    raw_links: list[tuple[str, str]] = []
    cur_section_hint = ""
    for m_tok in re.finditer(
        r'<(h[1-6]|strong|b|a)\b([^>]*)>(.*?)</\1>',
        body_html,
        re.IGNORECASE | re.DOTALL,
    ):
        tag_n = m_tok.group(1).lower()
        attrs_s = m_tok.group(2)
        inner_t = _clean_text(m_tok.group(3))
        if tag_n in {"h1", "h2", "h3", "h4", "h5", "h6", "strong", "b"}:
            if any(
                k in inner_t.lower()
                for k in ("mega", "mediafire", "drive", "torrent", "gofile", "buzzheavier", "1fichier", "link", "parte", "elamigos", "gog")
            ):
                cur_section_hint = inner_t[:80]
            continue
        m_href = re.search(r'href=["\']([^"\']+)["\']', attrs_s, re.IGNORECASE)
        if m_href:
            href_val = _html.unescape(m_href.group(1).strip())
            ctx = f"{cur_section_hint} {inner_t}".strip()
            raw_links.append((href_val, ctx))

    # También capturar href simples o magnet fuera de etiquetas anidadas complejas
    for m_a in re.finditer(r'href=["\']((?:https?://|magnet:\?xt=)[^"\']+)["\']', body_html, re.IGNORECASE):
        raw_links.append((_html.unescape(m_a.group(1).strip()), cur_section_hint))

    options = _group_download_links(raw_links, default_size=size_text, default_release=release_tag)
    return GamezfullPost(
        title=title,
        url=url,
        poster_url=poster_url,
        overview=overview,
        genres=genres,
        languages=languages,
        size_text=size_text,
        release_tag=release_tag,
        platform=platform,
        requirements=requirements,
        passwords=passwords,
        downloads=options,
    )


async def fetch_gamezfull_post(url: str) -> GamezfullPost | None:
    """Descarga y parsea la ficha de un juego en Gamezfull."""
    clean_u = (url or "").strip()
    if not is_gamezfull_url(clean_u):
        return None
    key = clean_u.rstrip("/").lower()
    now = time.monotonic()
    cached = _POST_CACHE.get(key)
    if cached and (now - cached[0]) < _POST_TTL_SEC:
        return cached[1]

    html_text = await _fetch_gamezfull_html(clean_u)
    post = parse_gamezfull_post_html(html_text, clean_u)
    if len(_POST_CACHE) >= _MAX_CACHE_ENTRIES:
        _POST_CACHE.pop(next(iter(_POST_CACHE)))
    _POST_CACHE[key] = (now, post)
    return post
