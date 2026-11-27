"""
JBR COPYCAT DETECTOR - FIXED FOR RENDER
"""
import asyncio
import base64
import difflib
import html
import logging
import os
import re
import sqlite3
import time
from io import BytesIO
from typing import Any, Optional

import httpx
import imagehash
from PIL import Image
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application, CommandHandler, MessageHandler, ContextTypes, filters,
)

# ------------------------------ CONFIG ---------------------------------------
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
HELIUS_API = os.environ.get("HELIUS_API", "")
WEBHOOK_URL = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
PORT = int(os.environ.get("PORT", "10000"))
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "copycat_secret_123")

DB_PATH = os.environ.get("DB_PATH", "copycat.db")
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("copycat")

_http: Optional[httpx.AsyncClient] = None
_already_alerted: set[str] = set()

_dex_lock = asyncio.Lock()
_last_dex_request = 0.0

# ------------------------------ HELPERS --------------------------------------
def esc(text: Any) -> str:
    return html.escape(str(text), quote=True)

async def safe_send(bot, chat_id: int, text: str, **kwargs):
    try:
        await bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML, disable_web_page_preview=True, **kwargs)
    except TelegramError as e:
        log.warning(f"Telegram send failed: {e}")

async def safe_edit(message, text: str, **kwargs):
    try:
        await message.edit_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True, **kwargs)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            log.warning(f"Edit failed: {e}")
    except TelegramError:
        pass

# ------------------------------ DATABASE -------------------------------------
def db_init():
    with sqlite3.connect(DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS watched (
                chat_id INTEGER, ca TEXT, name TEXT, ticker TEXT, logo TEXT, creator TEXT,
                PRIMARY KEY (chat_id, ca)
            )
        """)

def db_add_watch(chat_id: int, info: dict):
    with sqlite3.connect(DB_PATH) as db:
        db.execute(
            "INSERT OR REPLACE INTO watched (chat_id, ca, name, ticker, logo, creator) VALUES (?, ?, ?, ?, ?, ?)",
            (chat_id, info["ca"], info["name"], info["ticker"], info.get("logo", ""), info.get("creator", "Unknown"))
        )

def db_get_watches(chat_id: int) -> list[dict]:
    with sqlite3.connect(DB_PATH) as db:
        rows = db.execute("SELECT ca, name, ticker, logo, creator FROM watched WHERE chat_id=?", (chat_id,)).fetchall()
    return [{"ca": r[0], "name": r[1], "ticker": r[2], "logo": r[3], "creator": r[4]} for r in rows]

def db_all_watches() -> list[tuple[int, dict]]:
    with sqlite3.connect(DB_PATH) as db:
        rows = db.execute("SELECT chat_id, ca, name, ticker, logo, creator FROM watched").fetchall()
    return [(r[0], {"ca": r[1], "name": r[2], "ticker": r[3], "logo": r[4], "creator": r[5]}) for r in rows]

def db_remove_watch(chat_id: int, ca: str):
    with sqlite3.connect(DB_PATH) as db:
        db.execute("DELETE FROM watched WHERE chat_id=? AND ca=?", (chat_id, ca))

# ------------------------------ API LOGIC ------------------------------------
async def dex_request(url: str, retries: int = 3) -> dict:
    """Sends a request to DexScreener with rate limiting and retries."""
    global _last_dex_request
    async with _dex_lock:
        for attempt in range(retries):
            # Rate limit: wait at least 1.5 seconds between requests
            wait_time = 1.5 - (time.time() - _last_dex_request)
            if wait_time > 0:
                await asyncio.sleep(wait_time)
            
            try:
                res = await _http.get(url, timeout=15)
                _last_dex_request = time.time()
                
                if res.status_code == 429:
                    log.warning(f"DexScreener 429 Rate Limit. Waiting 3s... (Attempt {attempt+1}/{retries})")
                    await asyncio.sleep(3.0)
                    continue
                
                res.raise_for_status()
                return res.json()
                
            except Exception as e:
                _last_dex_request = time.time()
                log.warning(f"Dex request error (Attempt {attempt+1}/{retries}): {e}")
                if attempt < retries - 1:
                    await asyncio.sleep(2.0)
                else:
                    raise e
    return {}

async def get_creator_wallet(ca: str) -> str:
    if not HELIUS_API: return "Unknown"
    try:
        res = await _http.post(
            f"https://api.helius.xyz/v0/token-metadata?api-key={HELIUS_API}",
            json={"mintAccounts": [ca]}, timeout=10
        )
        res.raise_for_status()
        data = res.json()
        if isinstance(data, list) and data:
            return data[0].get('onChainMetadata', {}).get('metadata', {}).get('updateAuthority', 'Unknown')
    except Exception:
        pass
    return "Unknown"

async def get_token_info(ca: str) -> Optional[dict]:
    # Try 1: DexScreener tokens endpoint
    try:
        data = await dex_request(f"https://api.dexscreener.com/latest/dex/tokens/{ca}")
        pairs = data.get('pairs') or []
        if pairs:
            pair = pairs[0]
            info = pair.get('info') or {}
            creator = await get_creator_wallet(ca)
            return {"name": pair['baseToken']['name'], "ticker": pair['baseToken']['symbol'], "ca": ca, "logo": info.get('imageUrl', ''), "creator": creator}
    except Exception as e:
        log.warning(f"Dex tokens error: {e}")

    # Try 2: DexScreener search endpoint (Better for new pump.fun tokens)
    try:
        data = await dex_request(f"https://api.dexscreener.com/latest/dex/search?q={ca}")
        pairs = data.get('pairs') or []
        for pair in pairs:
            if pair.get('baseToken', {}).get('address') == ca or pair.get('quoteToken', {}).get('address') == ca:
                info = pair.get('info') or {}
                creator = await get_creator_wallet(ca)
                return {
                    "name": pair['baseToken']['name'], 
                    "ticker": pair['baseToken']['symbol'], 
                    "ca": ca, 
                    "logo": info.get('imageUrl', ''), 
                    "creator": creator
                }
    except Exception as e:
        log.warning(f"Dex search error: {e}")

    # Try 3: Jupiter (for Wrapped SOL / Established tokens)
    try:
        r = await _http.get(f"https://tokens.jup.ag/token/{ca}", timeout=10)
        data = r.json()
        if data.get('symbol'):
            creator = await get_creator_wallet(ca)
            return {"name": data.get('name', 'Unknown'), "ticker": data.get('symbol', 'Unknown'), "ca": ca, "logo": data.get('logoURI', ''), "creator": creator}
    except Exception as e:
        log.warning(f"Jupiter error: {e}")
        
    return None

async def get_logo_hash(logo_url: str) -> Optional[str]:
    if not logo_url: return None
    try:
        res = await _http.get(logo_url, timeout=8)
        res.raise_for_status()
        img = Image.open(BytesIO(res.content)).convert('RGB')
        return str(imagehash.average_hash(img))
    except Exception:
        return None

async def is_copycat(original: dict, new_name: str, new_ticker: str, new_logo: str, new_creator: str) -> tuple[bool, int, list[str]]:
    reasons = []
    score = 0
    
    name_score = difflib.SequenceMatcher(None, original['name'].lower(), new_name.lower()).ratio()
    ticker_score = difflib.SequenceMatcher(None, original['ticker'].lower(), new_ticker.lower()).ratio()
    
    if ticker_score >= 0.9:
        reasons.append(f"Same Ticker ({esc(new_ticker)})")
        score = max(score, 90)
    if name_score >= 0.8:
        reasons.append(f"Name is {int(name_score*100)}% similar")
        score = max(score, int(name_score*100))
        
    orig_hash = await get_logo_hash(original.get('logo'))
    new_hash = await get_logo_hash(new_logo)
    if orig_hash and new_hash and orig_hash == new_hash:
        reasons.append("LOGO IS 100% IDENTICAL")
        score = 100
        
    if original.get('creator') != "Unknown" and original.get('creator') == new_creator:
        reasons.append("SAME CREATOR!")
        score = 100
        
    return (True, score, reasons) if reasons else (False, 0, [])

# ------------------------------ COMMANDS -------------------------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message: return
    await update.message.reply_text(
        "🕵️ <b>JBR Copycat Detector</b>\n\n"
        "Send a token CA to start watching it.\n"
        "I will alert you if someone copies the name, ticker, logo, or creator!\n\n"
        "<i>Use /watchlist to see your tokens.</i>",
        parse_mode=ParseMode.HTML
    )

async def watchlist_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    rows = db_get_watches(chat_id)
    if not rows:
        return await update.message.reply_text("Your watchlist is empty. Send a CA to add one.")
    
    lines = ["👀 <b>YOUR WATCHLIST</b>\n"]
    for r in rows:
        lines.append(f"• <b>{esc(r['name'])}</b> (${esc(r['ticker'])})\n  <code>{esc(r['ca'])}</code>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML, disable_web_page_preview=True)

async def remove_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    args = context.args or []
    if not args:
        return await update.message.reply_text("Usage: /remove CA")
    
    ca = args[0].strip()
    db_remove_watch(chat_id, ca)
    await update.message.reply_text(f"🗑️ Removed <code>{esc(ca)}</code> from your watchlist.", parse_mode=ParseMode.HTML)

async def on_paste(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text: return
    ca = update.message.text.strip()
    chat_id = update.effective_chat.id
    
    if not re.match(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$", ca):
        return
        
    status = await update.message.reply_text("🔍 Fetching token info...")
    info = await get_token_info(ca)
    
    if not info:
        return await safe_edit(status, "❌ Token not found. DexScreener might not have it yet. Wait 5 mins and try again.")
        
    db_add_watch(chat_id, info)
    
    await safe_edit(
        status,
        f"✅ <b>Saved!</b>\n\n"
        f"Name: {esc(info['name'])}\n"
        f"Ticker: ${esc(info['ticker'])}\n"
        f"Creator: <code>{esc(info['creator'][:10])}...</code>\n\n"
        f"Now watching for Name + Logo + Creator copycats!"
    )

# ------------------------------ MONITOR --------------------------------------
async def check_new_tokens(context: ContextTypes.DEFAULT_TYPE):
    try:
        data = await dex_request("https://api.dexscreener.com/latest/dex/search?q=pump")
        new_pairs = data.get('pairs', [])[:20]
    except Exception:
        return
        
    if not new_pairs: return

    watches = db_all_watches()
    for chat_id, original in watches:
        for pair in new_pairs:
            new_ca = pair['baseToken']['address']
            if new_ca == original['ca'] or new_ca in _already_alerted: continue
            
            info = pair.get('info') or {}
            new_name = pair['baseToken']['name']
            new_ticker = pair['baseToken']['symbol']
            new_logo = info.get('imageUrl', '')
            
            name_score = difflib.SequenceMatcher(None, original['name'].lower(), new_name.lower()).ratio()
            ticker_score = difflib.SequenceMatcher(None, original['ticker'].lower(), new_ticker.lower()).ratio()
            
            if name_score < 0.8 and ticker_score < 0.9:
                continue 
                
            new_creator = await get_creator_wallet(new_ca)
            is_fake, percent, reasons = await is_copycat(original, new_name, new_ticker, new_logo, new_creator)
            
            if is_fake:
                _already_alerted.add(new_ca)
                reason_text = "\n".join([f"• {x}" for x in reasons])
                await safe_send(
                    context.bot, chat_id,
                    f"🚨 <b>COPYCAT ALERT! {percent}%</b>\n\n"
                    f"YOURS: {esc(original['name'])} (${esc(original['ticker'])})\n"
                    f"<code>{esc(original['ca'])}</code>\n\n"
                    f"NEW FAKE: {esc(new_name)} (${esc(new_ticker)})\n"
                    f"<code>{esc(new_ca)}</code>\n\n"
                    f"Reasons:\n{reason_text}"
                )

# ------------------------------ MAIN -----------------------------------------
async def post_init(app: Application):
    global _http
    _http = httpx.AsyncClient(headers=HEADERS, timeout=20.0)
    db_init()
    app.job_queue.run_repeating(check_new_tokens, interval=15, first=10)

async def post_shutdown(app: Application):
    if _http:
        await _http.aclose()

def main():
    if not TELEGRAM_TOKEN:
        raise SystemExit("Missing TELEGRAM_TOKEN")
    
    app = Application.builder().token(TELEGRAM_TOKEN).post_init(post_init).post_shutdown(post_shutdown).build()
    
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("watchlist", watchlist_cmd))
    app.add_handler(CommandHandler("remove", remove_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_paste))
    
    if WEBHOOK_URL:
        log.info("Starting Webhook...")
        app.run_webhook(
            listen="0.0.0.0", port=PORT, url_path="webhook",
            webhook_url=f"{WEBHOOK_URL}/webhook",
            secret_token=WEBHOOK_SECRET, drop_pending_updates=True
        )
    else:
        log.info("Starting Polling...")
        app.run_polling()

if __name__ == "__main__":
    main()
