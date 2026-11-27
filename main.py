import requests, difflib, os, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from PIL import Image
import imagehash
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
HELIUS_API = os.environ.get("HELIUS_API", "")
watched_tokens = {}
already_alerted = set()

# --- FAKE WEBSITE TO KEEP RENDER FREE WEB SERVICE ALIVE ---
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"JBR Copycat Bot is Live!")
    def log_message(self, *args):
        pass

def keep_alive():
    port = int(os.environ.get("PORT", 10000))
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()
# ----------------------------------------------------------

def get_token_info(ca):
    try:
        url = f"https://api.dexscreener.com/latest/dex/tokens/{ca}"
        r = requests.get(url, timeout=10).json()
        pair = r['pairs'][0]
        return {
            "name": pair['baseToken']['name'],
            "ticker": pair['baseToken']['symbol'],
            "ca": ca,
            "logo": pair.get('info', {}).get('imageUrl', ''),
            "creator": get_creator_wallet(ca)
        }
    except:
        return None

def get_creator_wallet(ca):
    try:
        if not HELIUS_API:
            return "Unknown"
        url = f"https://api.helius.xyz/v0/token-metadata?api-key={HELIUS_API}"
        r = requests.post(url, json={"mintAccounts": [ca]}, timeout=10).json()
        return r[0].get('onChainMetadata', {}).get('metadata', {}).get('updateAuthority', 'Unknown')
    except:
        return "Unknown"

def get_logo_hash(logo_url):
    try:
        if not logo_url:
            return None
        r = requests.get(logo_url, timeout=5)
        img = Image.open(BytesIO(r.content)).convert('RGB')
        return str(imagehash.average_hash(img))
    except:
        return None

def is_copycat(original, new_name, new_ticker, new_logo, new_creator):
    reasons = []
    score = 0
    name_score = difflib.SequenceMatcher(None, original['name'].lower(), new_name.lower()).ratio()
    ticker_score = difflib.SequenceMatcher(None, original['ticker'].lower(), new_ticker.lower()).ratio()
    if ticker_score >= 0.9:
        reasons.append(f"Same Ticker ({new_ticker})")
        score = max(score, 90)
    if name_score >= 0.8:
        reasons.append(f"Name is {int(name_score*100)}% similar")
        score = max(score, int(name_score*100))
    orig_hash = get_logo_hash(original.get('logo'))
    new_hash = get_logo_hash(new_logo)
    if orig_hash and new_hash and orig_hash == new_hash:
        reasons.append("LOGO IS 100% IDENTICAL")
        score = 100
    if original.get('creator') != "Unknown" and original.get('creator') == new_creator:
        reasons.append("SAME CREATOR!")
        score = 100
    if reasons:
        return (True, score, reasons)
    else:
        return (False, 0, [])

async def on_paste(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ca = update.message.text.strip()
    chat_id = update.effective_chat.id
    if len(ca) < 30:
        return
    info = get_token_info(ca)
    if not info:
        await update.message.reply_text("Token not found.")
        return
    if chat_id not in watched_tokens:
        watched_tokens[chat_id] = []
    watched_tokens[chat_id].append(info)
    await update.message.reply_text(
        f"✅ Saved!\n\nName: {info['name']}\nTicker: ${info['ticker']}\nCreator: `{info['creator'][:10]}...`\n\nNow watching for Name + Logo + Creator copycats!",
        parse_mode="Markdown"
    )

async def check_new_tokens(context: ContextTypes.DEFAULT_TYPE):
    try:
        r = requests.get("https://api.dexscreener.com/latest/dex/search?q=pump", timeout=10).json()
        new_pairs = r.get('pairs', [])[:20]
    except:
        return
    for chat_id, watched_list in watched_tokens.items():
        for original in watched_list:
            for pair in new_pairs:
                new_ca = pair['baseToken']['address']
                if new_ca == original['ca'] or new_ca in already_alerted:
                    continue
                is_fake, percent, reasons = is_copycat(
                    original,
                    pair['baseToken']['name'],
                    pair['baseToken']['symbol'],
                    pair.get('info', {}).get('imageUrl', ''),
                    get_creator_wallet(new_ca)
                )
                if is_fake:
                    already_alerted.add(new_ca)
                    reason_text = "\n".join([f"• {x}" for x in reasons])
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=f"🚨 COPYCAT ALERT! {percent}%\n\nYOURS: {original['name']} (${original['ticker']})\n`{original['ca']}`\n\nNEW FAKE: {pair['baseToken']['name']} (${pair['baseToken']['symbol']})\n`{new_ca}`\n\nReasons:\n{reason_text}",
                        parse_mode="Markdown"
                    )

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("JBR Copycat Detector is live! Paste a CA to start watching it.")

if __name__ == "__main__":
    threading.Thread(target=keep_alive, daemon=True).start()
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_paste))
    app.job_queue.run_repeating(check_new_tokens, interval=10, first=5)
    print("Bot is running...")
    app.run_polling()
