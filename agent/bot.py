"""Telegram front end for the personal AI agent (Claude Managed Agents).

Each Telegram chat gets one long-lived agent session, so the agent remembers the
conversation; /new starts a fresh one. Notes and tasks persist across sessions in
the memory store. Run setup_agent.py once before starting this.
"""

import asyncio
import json
import logging
import os
import uuid

import anthropic
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from config import SESSION_BUDGET_CENTS, load_state, save_state

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("study-agent")

TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
# Only this Telegram user may talk to the bot: it spends your API credit.
OWNER_ID = int(os.environ["TELEGRAM_OWNER_ID"])
APPROVAL_TIMEOUT_S = 300
TELEGRAM_LIMIT = 4000

client = anthropic.AsyncAnthropic()
state = load_state()
if "agent_id" not in state:
    raise SystemExit("No agent found. Run `python agent/setup_agent.py` first.")
state.setdefault("sessions", {})

chat_locks: dict[int, asyncio.Lock] = {}
pending_approvals: dict[str, asyncio.Future] = {}
sent_output_ids: set[str] = set()


def owner_only(handler):
    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if user is None or user.id != OWNER_ID:
            if update.effective_message:
                await update.effective_message.reply_text("Sorry, this is a private assistant.")
            return
        return await handler(update, context)

    return wrapped


async def send_long(update: Update, text: str) -> None:
    text = text.strip()
    while text:
        chunk, text = text[:TELEGRAM_LIMIT], text[TELEGRAM_LIMIT:]
        await update.effective_message.reply_text(chunk)


async def get_session_id(chat_id: int) -> str:
    key = str(chat_id)
    if key not in state["sessions"]:
        session = await client.beta.sessions.create(
            agent=state["agent_id"],
            environment_id=state["environment_id"],
            title=f"Telegram chat {chat_id}",
            budget={"type": "limit", "max_list_cost": {"amount": SESSION_BUDGET_CENTS, "currency": "USD"}},
            resources=[
                {
                    "type": "memory_store",
                    "memory_store_id": state["memory_store_id"],
                    "access": "read_write",
                    "instructions": "The student's long-term notes, tasks and preferences. Check it when relevant; update it when they ask you to remember something.",
                }
            ],
        )
        state["sessions"][key] = session.id
        save_state(state)
        log.info("Created session %s for chat %s", session.id, chat_id)
    return state["sessions"][key]


async def ask_approval(update: Update, event) -> str:
    """Show a paused tool call to the owner with Allow/Deny buttons; deny on timeout."""
    token = uuid.uuid4().hex[:16]
    future = asyncio.get_running_loop().create_future()
    pending_approvals[token] = future
    detail = json.dumps(event.input, ensure_ascii=False)[:1500]
    buttons = InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("Allow", callback_data=f"allow:{token}"),
            InlineKeyboardButton("Deny", callback_data=f"deny:{token}"),
        ]]
    )
    await update.effective_message.reply_text(
        f"The agent wants to run `{event.name}`:\n{detail}", reply_markup=buttons
    )
    try:
        return await asyncio.wait_for(future, APPROVAL_TIMEOUT_S)
    except asyncio.TimeoutError:
        await update.effective_message.reply_text("No answer in 5 minutes, so I denied it.")
        return "deny"
    finally:
        pending_approvals.pop(token, None)


async def keep_typing(update: Update, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await update.effective_chat.send_action(ChatAction.TYPING)
        except Exception:  # typing indicator is cosmetic
            pass
        try:
            await asyncio.wait_for(stop.wait(), 4.5)
        except asyncio.TimeoutError:
            pass


async def send_new_outputs(update: Update, session_id: str) -> None:
    """Send back any files the agent wrote to /mnt/session/outputs/."""
    for attempt in range(3):  # outputs can take a moment to be indexed after the turn ends
        found = False
        async for f in client.beta.files.list(scope_id=session_id, betas=["managed-agents-2026-04-01"]):
            if f.id in sent_output_ids or not f.downloadable:
                continue
            found = True
            sent_output_ids.add(f.id)
            resp = await client.beta.files.download(f.id)
            await update.effective_message.reply_document(await resp.read(), filename=f.filename)
        if found:
            return
        await asyncio.sleep(1.5)


async def run_turn(update: Update, content: list) -> None:
    chat_id = update.effective_chat.id
    lock = chat_locks.setdefault(chat_id, asyncio.Lock())
    async with lock:
        session_id = await get_session_id(chat_id)
        stop_typing = asyncio.Event()
        typing_task = asyncio.create_task(keep_typing(update, stop_typing))
        wrote_files = False
        try:
            # Stream first, then send, so no events are missed.
            stream = await client.beta.sessions.events.stream(session_id=session_id)
            async with stream:
                await client.beta.sessions.events.send(
                    session_id=session_id,
                    events=[{"type": "user.message", "content": content}],
                )
                async for event in stream:
                    if event.type == "agent.message":
                        text = "".join(b.text for b in event.content if b.type == "text")
                        if text.strip():
                            await send_long(update, text)
                    elif event.type in ("agent.tool_use", "agent.mcp_tool_use"):
                        if "/mnt/session/outputs" in json.dumps(getattr(event, "input", {})):
                            wrote_files = True
                        if getattr(event, "evaluated_permission", None) == "ask":
                            decision = await ask_approval(update, event)
                            await client.beta.sessions.events.send(
                                session_id=session_id,
                                events=[{"type": "user.tool_confirmation", "tool_use_id": event.id, "result": decision}],
                            )
                    elif event.type == "session.error":
                        log.error("Session error: %s", event)
                        await update.effective_message.reply_text("The agent hit an error; trying to continue.")
                    elif event.type == "session.status_idle":
                        reason = event.stop_reason.type
                        if reason == "requires_action":
                            continue  # waiting on an approval we are handling
                        if reason == "budget_reached":
                            await update.effective_message.reply_text(
                                "This conversation reached its spending cap. Send /new to start a fresh one "
                                "(your saved notes are kept)."
                            )
                        break
                    elif event.type == "session.status_terminated":
                        state["sessions"].pop(str(chat_id), None)
                        save_state(state)
                        await update.effective_message.reply_text("That session ended. Your next message starts a new one.")
                        break
        except anthropic.BadRequestError as e:
            log.warning("Bad request: %s", e)
            await update.effective_message.reply_text(
                f"The agent couldn't take that message ({e.message}). Try /new if this keeps happening."
            )
        except anthropic.APIError as e:
            log.exception("API error")
            await update.effective_message.reply_text(f"Something went wrong talking to Claude: {e}")
        finally:
            stop_typing.set()
            await typing_task
        if wrote_files:
            await send_new_outputs(update, session_id)


@owner_only
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await run_turn(update, [{"type": "text", "text": update.effective_message.text}])


@owner_only
async def on_file(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if msg.document:
        tg_file, name = await msg.document.get_file(), msg.document.file_name or "upload"
        mime = msg.document.mime_type or "application/octet-stream"
    else:  # photo: take the largest size
        tg_file, name, mime = await msg.photo[-1].get_file(), f"photo_{msg.message_id}.jpg", "image/jpeg"
    data = bytes(await tg_file.download_as_bytearray())

    chat_id = update.effective_chat.id
    session_id = await get_session_id(chat_id)
    uploaded = await client.beta.files.upload(file=(name, data, mime))
    sent_output_ids.add(uploaded.id)
    mount = f"/mnt/session/uploads/{name}"
    await client.beta.sessions.resources.add(session_id, type="file", file_id=uploaded.id, mount_path=mount)

    caption = msg.caption or "I've sent you this file. Take a look and tell me briefly what it is."
    await run_turn(update, [{"type": "text", "text": f"[File uploaded to {mount}]\n{caption}"}])


@owner_only
async def cmd_new(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    state["sessions"].pop(str(update.effective_chat.id), None)
    save_state(state)
    await update.effective_message.reply_text("Started a fresh conversation. Your saved notes and tasks are kept.")


@owner_only
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "Hi! I'm your study, research, coding and personal assistant.\n"
        "- Just message me, or send a PDF/photo of your notes with a question as the caption.\n"
        "- Ask me to remember tasks or deadlines; I keep them between chats.\n"
        "- /new starts a fresh conversation."
    )


async def on_approval_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id != OWNER_ID:
        await query.answer("Not allowed.")
        return
    decision, _, token = query.data.partition(":")
    future = pending_approvals.get(token)
    if future and not future.done():
        future.set_result(decision)
        await query.answer("Allowed" if decision == "allow" else "Denied")
        await query.edit_message_reply_markup(None)
    else:
        await query.answer("This request has expired.")


def main() -> None:
    # concurrent_updates lets the Allow/Deny button be handled while a turn is waiting on it.
    app = Application.builder().token(TELEGRAM_TOKEN).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("new", cmd_new))
    app.add_handler(CallbackQueryHandler(on_approval_button))
    app.add_handler(MessageHandler(filters.Document.ALL | filters.PHOTO, on_file))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    log.info("Bot running. Press Ctrl+C to stop.")
    app.run_polling()


if __name__ == "__main__":
    main()
