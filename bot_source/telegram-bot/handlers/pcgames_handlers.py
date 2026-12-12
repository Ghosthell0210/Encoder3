"""Manejadores de Telegram para búsqueda y descarga de juegos de PC desde Gamezfull (/pcgames)."""

from __future__ import annotations

import contextlib
import html
import logging
import secrets
import time
from typing import Any

from hydrogram import Client, filters
from hydrogram.enums import ParseMode
from hydrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from core.database import make_canonical_item_key
from core.ffmpeg_engine import CompressionOptions
from core.gamezfull import (
    GamezfullDownloadOption,
    GamezfullPost,
    GamezfullSearchResult,
    build_gamezfull_filename,
    fetch_gamezfull_post,
    is_gamezfull_url,
    search_gamezfull,
)
from core.queue_manager import CompressionJob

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
    safe_q = html.escape(query or "")
    lines = [
        "🎮 <b>Catálogo Gamezfull — Juegos PC</b>",
        f"🔎 Búsqueda: <code>{safe_q}</code>",
        "━━━━━━━━━━━━━━━━━━━━",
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
        rel = f" [{html.escape(item.release_tag)}]" if item.release_tag else ""
        sz = f" · 📦 <b>{html.escape(item.size_text)}</b>" if item.size_text else ""
        safe_url = html.escape(item.url, quote=True)
        safe_title = html.escape(item.title)
        lines.append(f'<b>{idx}.</b> <a href="{safe_url}">{safe_title}</a>{rel}{sz}')

    lines.append(f"\n📄 Página {safe_page + 1} de {total_pages} · {len(results)} resultados")
    return "\n".join(lines)


def build_pcgames_search_keyboard(
    search_id: str,
    results: list[GamezfullSearchResult],
    page: int = 0,
) -> InlineKeyboardMarkup:
    page_size = 5
    total_pages = max(1, (len(results) + page_size - 1) // page_size)
    safe_page = max(0, min(page, total_pages - 1))
    start_idx = safe_page * page_size
    page_items = results[start_idx : start_idx + page_size]

    rows: list[list[InlineKeyboardButton]] = []
    for offset, item in enumerate(page_items):
        global_idx = start_idx + offset
        short_title = item.title[:34] + ("…" if len(item.title) > 34 else "")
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
        f"🎮 <b>{html.escape(details.title)}</b>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    if details.release_tag:
        lines.append(f"🏷️ <b>Release:</b> {html.escape(details.release_tag)}")
    if details.size_text:
        lines.append(f"📦 <b>Tamaño:</b> {html.escape(details.size_text)}")
    if details.platform:
        lines.append(f"💻 <b>Plataforma:</b> {html.escape(details.platform)}")
    if details.genres:
        lines.append(f"🎯 <b>Géneros:</b> {html.escape(', '.join(details.genres[:3]))}")
    if details.languages:
        lines.append(f"🗣️ <b>Idiomas:</b> {html.escape(', '.join(details.languages[:4]))}")
    if details.requirements:
        req = details.requirements[:130] + ("…" if len(details.requirements) > 130 else "")
        lines.append(f"⚙️ <b>Requisitos:</b> {html.escape(req)}")
    if details.passwords:
        pw_str = ", ".join(f"<code>{html.escape(p)}</code>" for p in details.passwords[:2])
        lines.append(f"🔑 <b>Contraseña RAR:</b> {pw_str}")
    if details.overview:
        ov = details.overview[:190] + ("…" if len(details.overview) > 190 else "")
        lines.append(f"\n📖 <i>{html.escape(ov)}</i>")

    lines.append(f"\n📥 <b>Opciones de descarga disponibles ({len(details.downloads)}):</b>")
    out = "\n".join(lines)
    if len(out) > 1000:
        out = out[:995] + "…"
    return out


def build_pcgames_details_keyboard(
    details_id: str,
    downloads: list[GamezfullDownloadOption],
    search_id: str = "",
    fallback_size: str = "",
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for idx, opt in enumerate(downloads[:10]):
        sz = opt.size_text or fallback_size or "PC"
        rows.append([InlineKeyboardButton(f"📥 {opt.label} ({sz})", callback_data=f"pcgames:dl:{details_id}:{idx}")])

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


async def _safe_answer_cb(query: CallbackQuery, text: str = "", *, show_alert: bool = False) -> None:
    with contextlib.suppress(Exception):
        await query.answer(text, show_alert=show_alert)


async def _safe_edit_panel(
    message: Message,
    text: str,
    *,
    reply_markup: InlineKeyboardMarkup | None = None,
    prefer_text_only: bool = False,
) -> Message:
    has_photo = bool(getattr(message, "photo", None) or getattr(message, "caption", None) is not None)
    if prefer_text_only and getattr(message, "photo", None) is not None and hasattr(message, "reply_text"):
        sent = await message.reply_text(
            text,
            reply_markup=reply_markup,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        with contextlib.suppress(Exception):
            await message.delete()
        return sent
    if has_photo and hasattr(message, "edit_caption"):
        try:
            await message.edit_caption(
                caption=text[:1020],
                reply_markup=reply_markup,
                parse_mode=ParseMode.HTML,
            )
            return message
        except Exception as exc:
            if "message is not modified" in str(exc).lower():
                return message
    if hasattr(message, "edit_text"):
        try:
            await message.edit_text(
                text,
                reply_markup=reply_markup,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            return message
        except Exception as exc:
            if "message is not modified" in str(exc).lower():
                return message
    return message


def register_pcgames_handlers(
    app: Client,
    config: Any | None = None,
    db: Any | None = None,
    queue_mgr: Any | None = None,
) -> None:
    """Registra /pcgames y todos sus callbacks interactivos."""

    async def _authorized(msg_or_cb: Message | CallbackQuery) -> bool:
        user = getattr(msg_or_cb, "from_user", None)
        if not user:
            return False
        if db is not None and config is not None:
            return bool(await db.is_authorized(user.id, config.owner_id))
        return True

    async def _load_user_opts(user_id: int) -> CompressionOptions:
        if db is None:
            return CompressionOptions(send_as_document=True)
        u = await db.get_user(user_id)
        saved = await db.get_default_options(user_id)
        return CompressionOptions.from_saved_dict(
            saved,
            watermark_text=u.watermark_text if u else "",
            watermark_pos=u.watermark_pos if u else "br",
            send_as_document=True,
        )

    def _user_label(msg_or_cb: Message | CallbackQuery) -> str:
        u = getattr(msg_or_cb, "from_user", None)
        if not u:
            return "usuario"
        return f"@{u.username}" if getattr(u, "username", None) else (getattr(u, "first_name", None) or str(u.id))

    async def _open_ficha_for_url(
        anchor_msg: Message,
        user_id: int,
        url: str,
        *,
        search_id: str = "",
        edit_msg: Message | None = None,
    ) -> None:
        details = await fetch_gamezfull_post(url)
        if not details or not details.downloads:
            err_txt = "❌ No se encontraron enlaces de descarga válidos para este juego en Gamezfull."
            if edit_msg is not None:
                await _safe_edit_panel(edit_msg, err_txt)
            else:
                await anchor_msg.reply_text(err_txt, parse_mode=ParseMode.HTML)
            return

        details_id = f"pgd_{secrets.token_hex(4)}"
        pending_pcgames_details[details_id] = {
            "ts": time.time(),
            "details": details,
            "search_id": search_id,
            "user_id": user_id,
        }

        caption = format_pcgames_ficha_caption(details)
        kb = build_pcgames_details_keyboard(
            details_id,
            details.downloads,
            search_id=search_id,
            fallback_size=details.size_text,
        )

        if details.poster_url and hasattr(anchor_msg, "reply_photo"):
            try:
                await anchor_msg.reply_photo(
                    photo=details.poster_url,
                    caption=caption,
                    reply_markup=kb,
                    parse_mode=ParseMode.HTML,
                )
                if edit_msg is not None:
                    with contextlib.suppress(Exception):
                        await edit_msg.delete()
                return
            except Exception:
                pass

        if edit_msg is not None:
            await _safe_edit_panel(edit_msg, caption, reply_markup=kb)
        else:
            await anchor_msg.reply_text(caption, reply_markup=kb, parse_mode=ParseMode.HTML, disable_web_page_preview=True)

    async def _run_pcgames_search(message: Message, query: str) -> None:
        _cleanup_pcgames_caches()
        clean_q = " ".join((query or "").split()).strip()
        if is_gamezfull_url(clean_q):
            status_msg = await message.reply_text(
                "🎮 <b>Cargando ficha del juego en Gamezfull...</b>",
                parse_mode=ParseMode.HTML,
            )
            try:
                uid = message.from_user.id if message.from_user else 0
                await _open_ficha_for_url(message, uid, clean_q, edit_msg=status_msg)
            except Exception as exc:
                logger.exception("Error cargando URL Gamezfull: %s", exc)
                await _safe_edit_panel(
                    status_msg,
                    f"⚠️ Error al obtener ficha de Gamezfull: <code>{html.escape(str(exc)[:180])}</code>",
                )
            return

        if len(clean_q) < 2:
            await message.reply_text("⚠️ Escribe al menos 2 caracteres para buscar.", parse_mode=ParseMode.HTML)
            return

        status_msg = await message.reply_text(
            f"🔍 Buscando <code>{html.escape(clean_q)}</code> en Gamezfull...",
            parse_mode=ParseMode.HTML,
        )
        try:
            results = await search_gamezfull(clean_q, limit=15)
            if not results:
                await _safe_edit_panel(
                    status_msg,
                    f"❌ No se encontraron juegos de PC para <code>{html.escape(clean_q)}</code> en Gamezfull.",
                )
                return

            search_id = f"pgs_{secrets.token_hex(4)}"
            uid = message.from_user.id if message.from_user else 0
            pending_pcgames_searches[search_id] = {
                "ts": time.time(),
                "query": clean_q,
                "results": results,
                "page": 0,
                "user_id": uid,
            }

            text = _format_pcgames_search_summary(clean_q, results, page=0)
            kb = build_pcgames_search_keyboard(search_id, results, page=0)
            await _safe_edit_panel(status_msg, text, reply_markup=kb)
        except Exception as exc:
            logger.exception("Error en búsqueda PC Games: %s", exc)
            await _safe_edit_panel(
                status_msg,
                f"⚠️ Error al buscar en Gamezfull: <code>{html.escape(str(exc)[:180])}</code>",
            )

    @app.on_message(filters.command(["pcgames"]))
    async def cmd_pcgames(_client: Client, message: Message) -> None:
        if not await _authorized(message):
            return
        uid = message.from_user.id if message.from_user else 0
        args = (message.text or "").split(maxsplit=1)
        if len(args) > 1 and args[1].strip():
            awaiting_pcgames_search_users.discard(uid)
            await _run_pcgames_search(message, args[1].strip())
            return

        awaiting_pcgames_search_users.add(uid)
        await message.reply_text(
            "🎮 <b>Buscador de Juegos PC (Gamezfull)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Envía ahora el nombre del juego que deseas buscar (ej. <i>GTA V, Cyberpunk 2077, Resident Evil</i>) "
            "o pega un enlace directo de Gamezfull.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancelar", callback_data="pcgames:cancel_search")]]),
            parse_mode=ParseMode.HTML,
        )

    @app.on_message(filters.text, group=-1)
    async def handle_pcgames_text_input(_client: Client, message: Message) -> None:
        uid = message.from_user.id if message.from_user else 0
        if uid not in awaiting_pcgames_search_users:
            return
        text = (message.text or "").strip()
        if not text:
            return
        if text.startswith("/"):
            awaiting_pcgames_search_users.discard(uid)
            if text.lower().split()[0] in {"/cancel", "/cancelar"}:
                await message.reply_text("❌ Búsqueda de juegos PC cancelada.", parse_mode=ParseMode.HTML)
                with contextlib.suppress(Exception):
                    await message.stop_propagation()
            return

        if not await _authorized(message):
            awaiting_pcgames_search_users.discard(uid)
            return
        awaiting_pcgames_search_users.discard(uid)
        with contextlib.suppress(Exception):
            await message.stop_propagation()
        await _run_pcgames_search(message, text)

    @app.on_callback_query(filters.regex(r"^pcgames:"))
    async def cb_pcgames_actions(_client: Client, query: CallbackQuery) -> None:
        if not await _authorized(query):
            await _safe_answer_cb(query, "Sin autorización.", show_alert=True)
            return

        _cleanup_pcgames_caches()
        parts = (query.data or "").split(":")
        if len(parts) < 2:
            await _safe_answer_cb(query)
            return

        action = parts[1]
        uid = query.from_user.id if query.from_user else 0

        if action == "cancel_search":
            awaiting_pcgames_search_users.discard(uid)
            await _safe_edit_panel(query.message, "❌ Búsqueda cancelada.")
            await _safe_answer_cb(query)
            return

        if action == "close":
            with contextlib.suppress(Exception):
                await query.message.delete()
            await _safe_answer_cb(query)
            return

        if action == "page":
            if len(parts) < 4:
                await _safe_answer_cb(query, "Datos inválidos", show_alert=True)
                return
            search_id = parts[2]
            try:
                target_page = int(parts[3])
            except ValueError:
                await _safe_answer_cb(query, "Página inválida", show_alert=True)
                return
            s_ctx = pending_pcgames_searches.get(search_id)
            if not s_ctx:
                await _safe_answer_cb(query, "Búsqueda expirada. Usa /pcgames de nuevo.", show_alert=True)
                return
            s_ctx["page"] = target_page
            results = s_ctx["results"]
            text = _format_pcgames_search_summary(s_ctx["query"], results, page=target_page)
            kb = build_pcgames_search_keyboard(search_id, results, page=target_page)
            await _safe_edit_panel(query.message, text, reply_markup=kb)
            await _safe_answer_cb(query)
            return

        if action == "back":
            if len(parts) < 3:
                await _safe_answer_cb(query)
                return
            search_id = parts[2]
            s_ctx = pending_pcgames_searches.get(search_id)
            if not s_ctx:
                await _safe_answer_cb(query, "Resultados expirados. Usa /pcgames de nuevo.", show_alert=True)
                return
            results = s_ctx["results"]
            cur_page = int(s_ctx.get("page") or 0)
            text = _format_pcgames_search_summary(s_ctx["query"], results, page=cur_page)
            kb = build_pcgames_search_keyboard(search_id, results, page=cur_page)
            await _safe_edit_panel(query.message, text, reply_markup=kb, prefer_text_only=True)
            await _safe_answer_cb(query)
            return

        if action == "sel":
            if len(parts) < 4:
                await _safe_answer_cb(query, "Datos inválidos", show_alert=True)
                return
            search_id = parts[2]
            try:
                idx = int(parts[3])
            except ValueError:
                await _safe_answer_cb(query, "Índice inválido", show_alert=True)
                return
            s_ctx = pending_pcgames_searches.get(search_id)
            if not s_ctx or idx < 0 or idx >= len(s_ctx["results"]):
                await _safe_answer_cb(query, "Juego no encontrado o expirado. Usa /pcgames de nuevo.", show_alert=True)
                return

            item = s_ctx["results"][idx]
            await _safe_answer_cb(query, f"Cargando ficha de {item.title[:28]}...")
            await _safe_edit_panel(
                query.message,
                f"🔍 Cargando ficha de <b>{html.escape(item.title)}</b> y sus enlaces...",
            )
            try:
                await _open_ficha_for_url(
                    query.message,
                    uid,
                    item.url,
                    search_id=search_id,
                    edit_msg=query.message,
                )
            except Exception as exc:
                logger.exception("Error al obtener ficha PC Games: %s", exc)
                await _safe_edit_panel(
                    query.message,
                    f"⚠️ Error al obtener ficha de Gamezfull: <code>{html.escape(str(exc)[:180])}</code>",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Volver a resultados", callback_data=f"pcgames:back:{search_id}")]]),
                )
            return

        if action == "nodec":
            if len(parts) < 3:
                await _safe_answer_cb(query)
                return
            details_id = parts[2]
            d_ctx = pending_pcgames_details.get(details_id)
            if not d_ctx:
                await _safe_answer_cb(query, "Ficha expirada.", show_alert=True)
                return
            details = d_ctx["details"]
            caption = format_pcgames_ficha_caption(details)
            kb = build_pcgames_details_keyboard(
                details_id,
                details.downloads,
                search_id=d_ctx.get("search_id", ""),
                fallback_size=details.size_text,
            )
            await _safe_edit_panel(query.message, caption, reply_markup=kb)
            await _safe_answer_cb(query)
            return

        if action == "dl":
            if len(parts) < 4:
                await _safe_answer_cb(query, "Datos inválidos", show_alert=True)
                return
            details_id = parts[2]
            try:
                opt_idx = int(parts[3])
            except ValueError:
                await _safe_answer_cb(query, "Opción inválida", show_alert=True)
                return
            d_ctx = pending_pcgames_details.get(details_id)
            if not d_ctx or opt_idx < 0 or opt_idx >= len(d_ctx["details"].downloads):
                await _safe_answer_cb(query, "Opción de descarga expirada.", show_alert=True)
                return

            details: GamezfullPost = d_ctx["details"]
            opt = details.downloads[opt_idx]
            sz_lbl = opt.size_text or details.size_text or "PC"
            part_lbl = "Torrent" if opt.kind == "torrent" else (f"{opt.part_count} partes" if opt.part_count > 1 else "1 Link")
            kb = build_pcgames_destination_keyboard(details_id, opt_idx)
            prompt_txt = (
                f"🎮 <b>{html.escape(details.title)}</b>\n"
                f"📥 Opción: <b>{html.escape(opt.label)}</b> ({html.escape(part_lbl)} · {html.escape(sz_lbl)})\n\n"
                "¿Dónde deseas recibir o guardar este juego?"
            )
            await _safe_edit_panel(query.message, prompt_txt, reply_markup=kb)
            await _safe_answer_cb(query)
            return

        if action == "dest":
            if len(parts) < 5:
                await _safe_answer_cb(query, "Datos inválidos", show_alert=True)
                return
            details_id = parts[2]
            try:
                opt_idx = int(parts[3])
            except ValueError:
                await _safe_answer_cb(query, "Opción inválida", show_alert=True)
                return
            dest = parts[4]
            d_ctx = pending_pcgames_details.get(details_id)
            if not d_ctx or opt_idx < 0 or opt_idx >= len(d_ctx["details"].downloads):
                await _safe_answer_cb(query, "Sesión de descarga expirada.", show_alert=True)
                return

            if queue_mgr is None:
                await _safe_answer_cb(query, "La cola de descargas no está disponible.", show_alert=True)
                return

            details = d_ctx["details"]
            opt = details.downloads[opt_idx]
            save_to_server = dest == "ls"
            await _safe_answer_cb(query, "Guardando en Servidor (/ls)..." if save_to_server else "Enviando a Telegram...")

            try:
                fname = build_gamezfull_filename(
                    details.title,
                    release_tag=opt.release_tag or details.release_tag,
                    ext=".rar",
                )
                opts = await _load_user_opts(uid)
                job_id = secrets.token_hex(4)

                is_photo_card = bool(getattr(query.message, "photo", None) or getattr(query.message, "caption", None) is not None)
                dest_lbl = "💾 Servidor (/ls)" if save_to_server else "📥 Telegram"
                pw_lbl = ", ".join(f"<code>{html.escape(p)}</code>" for p in details.passwords[:2])
                summary_txt = (
                    f"⏳ <b>Encolando descarga...</b>\n\n"
                    f"🎮 <b>{html.escape(details.title)}</b>\n"
                    f"📥 Opción: <b>{html.escape(opt.label)}</b>\n"
                    f"📂 Destino: <b>{dest_lbl}</b>"
                )
                if pw_lbl:
                    summary_txt += f"\n🔑 Contraseñas RAR: {pw_lbl}"

                if is_photo_card and hasattr(query.message, "reply_text"):
                    with contextlib.suppress(Exception):
                        await query.message.edit_reply_markup(None)
                    status_target = await query.message.reply_text(
                        summary_txt,
                        parse_mode=ParseMode.HTML,
                        disable_web_page_preview=True,
                    )
                else:
                    status_target = await _safe_edit_panel(query.message, summary_txt)

                job = CompressionJob(
                    job_id=job_id,
                    user_id=uid,
                    user_label=_user_label(query),
                    chat_id=query.message.chat.id,
                    status_message=status_target,
                    filename=fname,
                    preserve_filename=True,
                    options=opts,
                    source_url=details.url,
                    action_kind="leech",
                    expect_video=False,
                    save_to_server=save_to_server,
                    dedup_key=make_canonical_item_key(f"{details.url}#{opt.option_id}"),
                    poster_url=details.poster_url or "",
                    media_meta={
                        "title": details.title,
                        "source_site": "gamezfull",
                        "category": "game",
                        "game_size": opt.size_text or details.size_text or "",
                        "game_release": opt.release_tag or details.release_tag or "",
                        "game_platform": details.platform or "PC",
                        "game_languages": ", ".join(details.languages or []),
                        "passwords": list(details.passwords or []),
                    },
                    preferred_source_url=opt.option_id,
                    preferred_source_label=opt.label,
                    preferred_provider=opt.provider,
                    strict_resolution=False,
                )
                pos = await queue_mgr.enqueue(job)
                queued_txt = (
                    f"✅ <b>Juego añadido a la cola (#{pos})</b>\n\n"
                    f"🎮 <b>{html.escape(details.title)}</b>\n"
                    f"📥 Opción: <b>{html.escape(opt.label)}</b>\n"
                    f"📂 Destino: <b>{dest_lbl}</b>\n"
                    f"🆔 Trabajo: <code>{job_id}</code>"
                )
                if pw_lbl:
                    queued_txt += f"\n🔑 Contraseñas RAR: {pw_lbl}"
                await _safe_edit_panel(status_target, queued_txt)
            except Exception as exc:
                logger.exception("Error al encolar juego de Gamezfull: %s", exc)
                await _safe_answer_cb(query, f"Error al encolar descarga: {str(exc)[:140]}", show_alert=True)
            return
