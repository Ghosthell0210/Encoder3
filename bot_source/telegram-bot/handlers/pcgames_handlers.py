"""Manejadores de Telegram para búsqueda y descarga de juegos de PC desde Gamezfull (/pcgames)."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from hydrogram import Client, filters
from hydrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from core.gamezfull import (
    GamezfullDownloadOption,
    GamezfullPost,
    GamezfullSearchResult,
    build_gamezfull_filename,
    fetch_gamezfull_post,
    is_gamezfull_url,
    search_gamezfull,
)
from core.host_extractors import identify_file_host

logger = logging.getLogger("hydrocompress.pcgames_handlers")

pending_pcgames_searches: dict[str, dict[str, Any]] = {}
pending_pcgames_details: dict[str, dict[str, Any]] = {}
awaiting_pcgames_search_users: set[int] = set()
_PCGAMES_CACHE_TTL = 900.0


def _cleanup_pcgames_caches() -> None:
    now = time.time()
    for k, d in list(pending_pcgames_searches.items()):
        if now - d.get("ts", 0) > _PCGAMES_CACHE_TTL:
            pending_pcgames_searches.pop(k, None)
    for k, d in list(pending_pcgames_details.items()):
        if now - d.get("ts", 0) > _PCGAMES_CACHE_TTL:
            pending_pcgames_details.pop(k, None)


def _format_pcgames_search_summary(query: str, results: list[GamezfullSearchResult], page: int = 0) -> str:
    lines = [
        "🎮 <b>Catálogo Gamezfull — Juegos PC</b>",
        f"🔎 Búsqueda: <code>{query}</code>",
        f"━━━━━━━━━━━━━━━━━━━━",
    ]
    if not results:
        lines.append("<i>No se encontraron juegos para esta búsqueda. Prueba con otro término.</i>")
        return "\n".join(lines)

    page_size = 5
    total_pages = max(1, (len(results) + page_size - 1) // page_size)
    safe_page = max(0, min(page, total_pages - 1))
    start_idx = safe_page * page_size
    page_items = results[start_idx : start_idx + page_size]

    for idx, item in enumerate(page_items, start=start_idx + 1):
        rel = f" [{item.release_tag}]" if item.release_tag else ""
        sz = f" · 📦 <b>{item.size_text}</b>" if item.size_text else ""
        lines.append(f"<b>{idx}.</b> <a href=\"{item.url}\">{item.title}</a>{rel}{sz}")

    lines.append(f"\n📄 Página {safe_page + 1} de {total_pages}")
    return "\n".join(lines)


def build_pcgames_search_keyboard(search_id: str, results: list[GamezfullSearchResult], page: int = 0) -> InlineKeyboardMarkup:
    page_size = 5
    total_pages = max(1, (len(results) + page_size - 1) // page_size)
    safe_page = max(0, min(page, total_pages - 1))
    start_idx = safe_page * page_size
    page_items = results[start_idx : start_idx + page_size]

    rows: list[list[InlineKeyboardButton]] = []
    for offset, item in enumerate(page_items):
        global_idx = start_idx + offset
        short_title = item.title[:32] + ("…" if len(item.title) > 32 else "")
        rows.append([InlineKeyboardButton(f"🕹️ {global_idx + 1}. {short_title}", callback_data=f"pcgames:sel:{search_id}:{global_idx}")])

    nav_row: list[InlineKeyboardButton] = []
    if safe_page > 0:
        nav_row.append(InlineKeyboardButton("⬅️ Anterior", callback_data=f"pcgames:page:{search_id}:{safe_page - 1}"))
    if safe_page < total_pages - 1:
        nav_row.append(InlineKeyboardButton("Siguiente ➡️", callback_data=f"pcgames:page:{search_id}:{safe_page + 1}"))
    if nav_row:
        rows.append(nav_row)

    rows.append([InlineKeyboardButton("❌ Cerrar", callback_data=f"pcgames:close:{search_id}")])
    return InlineKeyboardMarkup(rows)


def format_pcgames_ficha_caption(details: GamezfullPost) -> str:
    lines = [
        f"🎮 <b>{details.title}</b>",
        f"━━━━━━━━━━━━━━━━━━━━",
    ]
    if details.release_tag:
        lines.append(-f"🏷️ <b>Release:</b> {details.release_tag}")
    if details.size_text:
        lines.append(f"📦 <b>Tamaño:</b> {details.size_text}")
    if details.platform:
        lines.append(f"💻 <b>Plataforma:</b> {details.platform}")
    if details.genres:
        lines.append(f"🏷️ <b>Géneros:</b> {', '.join(details.genres[:3])}")
    if details.languages:
        lines.append(f"🗣️ <b>Idiomas:</b> {', '.join(details.languages[:4])}")
    if details.requirements:
        lines.append(f"⚙️ <b>Requisitos:</b> {details.requirements[:140]}…")
    if details.passwords:
        pw_str = ", ".join(f"<code>{p}</code>" for p in details.passwords[:3])
        lines.append(f"🔑 <b>Contraseña RAR:</b> {pw_str}")
    if details.overview:
        lines.append(f"\n📖 <i>{details.overview[:220]}</i>")

    lines.append(f"\n📥 <b>Opciones de descarga disponibles ({len(details.downloads)}):</b>")
    return "\n".join(lines)


def build_pcgames_details_keyboard(details_id: str, downloads: list[GamezfullDownloadOption], search_id: str = "") -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for idx, opt in enumerate(downloads[:10]):
        rows.append([InlineKeyboardButton(f"📥 {opt.label} ({opt.size_text or details.size_text or 'PC'})", callback_data=f"pcgames:dl:{details_id}:{idx}")])

    nav: list[InlineKeyboardButton] = []
    if search_id and search_id in pending_pcgames_searches:
        nav.append(InlineKeyboardButton("⬅️ Volver a resultados", callback_data=f"pcgames:back:{search_id}"))
    nav.append(InlineKeyboardButton("❌ Cerrar", callback_data=f"pcgames:close:{details_id}"))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(rows)


def build_pcgames_destination_keyboard(details_id: str, opt_idx: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📥 Enviar a Telegram", callback_data=f"pcgames:dest:{details_id}:{opt_idx}:tg"),
            InlineKeyboardButton("💾 Servidor (/ls)", callback_data=f"pcgames:dest:{details_id}:{opt_idx}:ls"),
        ],
        [InlineKeyboardButton("⬅️ Volver a opciones", callback_data=f"pcgames:nodec:{details_id}")],
    ])


def register_pcgames_handlers(app: Client) -> None:
    @app.on_message(filters.command(["pcgames"]) & filters.private)
    async def cmd_pcgames(_client: Client, message: Message) -> None:
        args = message.text.split(maxsplit=1)
        if len(args) > 1:
            query = args[1].strip()
            await _run_pcgames_search(message, query)
            return

        awaiting_pcgames_search_users.add(message.from_user.id)
        await message.reply_text(
            "🎮 <b>Buscador de Juegos PC (Gamezfull)</b>\n\n"
            "Envía el nombre del juego que deseas buscar (ej. <i>GTA V, Cyberpunk 2077, Resident Evil</i>).",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancelar", callback_data="pcgames:cancel_search")]]),
        )

    @app.on_message(filters.text & filters.private & ~filters.command(["start", "help", "ls", "apk", "compucali", "media", "queue"]))
    async def handle_pcgames_text_input(_client: Client, message: Message) -> None:
        uid = message.from_user.id
        if uid in awaiting_pcgames_search_users:
            awaiting_pcgames_search_users.discard(uid)
            text = (message.text or "").strip()
            if not text or text.startswith("/"):
                return
            await _run_pcgames_search(message, text)

    async def _run_pcgames_search(message: Message, query: str) -> None:
        _cleanup_pcgames_caches()
        status_msg = await message.reply_text(f"🔍 Buscando <code>{query}</code> en Gamezfull...")
        try:
            results = await search_gamezfull(query, limit=12)
            if not results:
                await status_msg.edit_text(f"❌ No se encontraron juegos de PC para <code>{query}</code> en Gamezfull.")
                return

            search_id = f"pgs_{int(time.time() * 1000) & 0xffffff}"
            pending_pcgames_searches[search_id] = {
                "ts": time.time(),
                "query": query,
                "results": results,
                "user_id": message.from_user.id,
            }

            text = _format_pcgames_search_summary(query, results, page=0)
            kb = build_pcgames_search_keyboard(search_id, results, page=0)
            await status_msg.edit_text(text, reply_markup=kb)
        except Exception as exc:
            logger.exception("Error en búsqueda PC Games: %s", exc)
            await status_msg.edit_text(f"⚠️ Error al buscar en Gamezfull: {exc}")

    @app.on_callback_query(filters.regex(r"^pcgames:"))
    async def cb_pcgames_actions(_client: Client, query: CallbackQuery) -> None:
        _cleanup_pcgames_caches()
        parts = (query.data or "").split(":")
        if len(parts) < 2:
            await query.answer()
            return

        action = parts[1]

        if action == "cancel_search":
            awaiting_pcgames_search_users.discard(query.from_user.id)
            with contextlib.suppress(Exception):
                await query.message.edit_text("❌ Búsqueda cancelada.")
            await query.answer()
            return

        if action == "close":
            with contextlib.suppress(Exception):
                await query.message.delete()
            await query.answer()
            return

        if action == "page":
            if len(parts) < 4:
                await query.answer("Datos inválidos", show_alert=True)
                return
            search_id = parts[2]
            target_page = int(parts[3])
            s_ctx = pending_pcgames_searches.get(search_id)
            if not s_ctx:
                await query.answer("Búsqueda expirada. Usa /pcgames de nuevo.", show_alert=True)
                return
            results = s_ctx["results"]
            text = _format_pcgames_search_summary(s_ctx["query"], results, page=target_page)
            kb = build_pcgames_search_keyboard(search_id, results, page=target_page)
            with contextlib.suppress(Exception):
                await query.message.edit_text(text, reply_markup=kb)
            await query.answer()
            return

        if action == "back":
            if len(parts) < 3:
                await query.answer()
                return
            search_id = parts[2]
            s_ctx = pending_pcgames_searches.get(search_id)
            if not s_ctx:
                await query.answer("Resultados expirados. Usa /pcgames de nuevo.", show_alert=True)
                return
            results = s_ctx["results"]
            text = _format_pcgames_search_summary(s_ctx["query"], results, page=0)
            kb = build_pcgames_search_keyboard(search_id, results, page=0)
            with contextlib.suppress(Exception):
                await query.message.edit_text(text, reply_markup=kb)
            await query.answer()
            return

        if action == "sel":
            if len(parts) < 4:
                with contextlib.suppress(Exception):
                    await query.answer("Datos inválidos", show_alert=True)
                return
            search_id = parts[2]
            idx = int(parts[3])
            s_ctx = pending_pcgames_searches.get(search_id)
            if not s_ctx or idx >= len(s_ctx["results"]):
                with contextlib.suppress(Exception):
                    await query.answer("Juego no encontrado o expirado. Usa /pcgames de nuevo.", show_alert=True)
                return

            item = s_ctx["results"][idx]
            with contextlib.suppress(Exception):
                await query.answer(f"Obteniendo ficha de {item.title[:24]}...")
            try:
                details = await fetch_gamezfull_post(item.url)
                if not details or not details.downloads:
                    with contextlib.suppress(Exception):
                        await query.message.reply_text("❌ No se encontraron enlaces de descarga válidos para este juego en Gamezfull.")
                    return

                details_id = f"pgd_{int(time.time() * 1000) & 0xffffff}"
                pending_pcgames_details[details_id] = {
                    "ts": time.time(),
                    "details": details,
                    "search_id": search_id,
                    "user_id": query.from_user.id,
                }

                caption = format_pcgames_ficha_caption(details)
                kb = build_pcgames_details_keyboard(details_id, details.downloads, search_id=search_id)

                if details.poster_url:
                    try:
                        await query.message.reply_photo(photo=details.poster_url, caption=caption, reply_markup=kb)
                        with contextlib.suppress(Exception):
                            await query.message.delete()
                        return
                    except Exception:
                        pass
                await query.message.edit_text(caption, reply_markup=kb)
            except Exception as exc:
                logger.exception("Error al obtener ficha PC Games: %s", exc)
                with contextlib.suppress(Exception):
                    await query.message.reply_text(f"⚠️ Error al obtener ficha de Gamezfull: {exc}")
            return

        if action == "nodec":
            if len(parts) < 3:
                await query.answer()
                return
            details_id = parts[2]
            d_ctx = pending_pcgames_details.get(details_id)
            if not d_ctx:
                await query.answer("Ficha expirada.", show_alert=True)
                return
            details = d_ctx["details"]
            caption = format_pcgames_ficha_caption(details)
            kb = build_pcgames_details_keyboard(details_id, details.downloads, search_id=d_ctx.get("search_id", ""))
            with contextlib.suppress(Exception):
                await query.message.edit_text(caption, reply_markup=kb)
            await query.answer()
            return

        if action == "dl":
            if len(parts) < 4:
                await query.answer("Datos inválidos", show_alert=True)
                return
            details_id = parts[2]
            opt_idx = int(parts[3])
            d_ctx = pending_pcgames_details.get(details_id)
            if not d_ctx or opt_idx >= len(d_ctx["details"].downloads):
                await query.answer("Opción de descarga expirada.", show_alert=True)
                return

            opt = d_ctx["details"].downloads[opt_idx]
            kb = build_pcgames_destination_keyboard(details_id, opt_idx)
            with contextlib.suppress(Exception):
                await query.message.edit_text(
                    f"🎮 <b>{d_ctx['details'].title}</b>\n"
                    f"📥 Opción seleccionada: <b>{opt.label}</b> ({opt.part_count} partes / {opt.size_text or d_ctx['details'].size_text})\n\n"
                    f"¿Dónde deseas recibir o guardar este juego?",
                    reply_markup=kb,
                )
            await query.answer()
            return

        if action == "dest":
            if len(parts) < 5:
                await query.answer("Datos inválidos", show_alert=True)
                return
            details_id = parts[2]
            opt_idx = int(parts[3])
            dest = parts[4]
            d_ctx = pending_pcgames_details.get(details_id)
            if not d_ctx or opt_idx >= len(d_ctx["details"].downloads):
                await query.answer("Sesión de descarga expirada.", show_alert=True)
                return

            details = d_ctx["details"]
            opt = details.downloads[opt_idx]
            save_to_server = (dest == "ls")
            await query.answer(f"{'Guardando en Servidor (/ls)' if save_to_server else 'Enviando a Telegram'}...")

            # Encolar o procesar descarga del juego
            fname = build_gamezfull_filename(details.title, release_tag=opt.release_tag or details.release_tag)
            from core.queue_manager import enqueue_download_job
            job_meta = {
                "source_site": "gamezfull",
                "game_title": details.title,
                "provider": opt.provider,
                "kind": opt.kind,
                "passwords": details.passwords,
                "file_name": fname,
                "save_to_server": save_to_server,
            }

            try:
                if opt.kind == "torrent" or any(u.lower().startswith("magnet:?") for u in opt.urls):
                    for u in opt.urls:
                        await enqueue_download_job(query.message, u, **job_meta)
                        break
                else:
                    for u in opt.urls:
                        await enqueue_download_job(query.message, u, **job_meta)
                        if opt.kind == "single":
                            break # Solo un enlace si es 1 link
                with contextlib.suppress(Exception):
                    await query.message.edit_text(
                        f"✅ <b>Juego añadido a la cola de descargas</b>\n\n"
                        f"🎮 <b>{details.title}</b>\n"
                        f"📥 Opción: <b>{opt.label}</b>\n"
                        f"📂 Destino: {'Servidor (/ls)' if save_to_server else 'Telegram'}\n"
                        f"🔑 Contraseñas RAR: {', '.join(details.passwords[:2])}"
                    )
            except Exception as exc:
                logger.exception("Error al encolar juego de Gamezfull: %s", exc)
                await query.answer(f"Error al encolar descarga: {exc}", show_alert=True)
            return
