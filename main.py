import requests, difflib, os
from io import BytesIO
from PIL import Image
import imagehash
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
HELIUS_API = os.environ.get("HELIUS_API", "")
watched_tokens = {}
already_alerted = set()

def get_token_info(ca):
    try:
        url = f"https://api.dexscreener.com/latest/dex/tokens/{ca}"
        r = requests.get(url, timeout=10).json()
        pair = r['pairs'][0]
        return {"name": pair['baseToken']['name'], "ticker": pair['baseToken']['symbol'], "ca": ca, "logo": pair.get('info', {}).get('imageUrl', ''), "creator": get_creator_wallet(ca)}
    except: return None

def get_creator_wallet(ca):
    try:
        if not HELIUS_API: return "Unknown"
        url = f"https://api.helius.xyz/v0/token-metadata?api-key={HELIUS_API}"
        r = requests.post(url, json={"mintAccounts": [ca]}, timeout=10).json()
        return r[0].get('onChainMetadata', {}).get('metadata', {}).get('updateAuthority', 'Unknown')
    except: return "Unknown"

def get_logo_hash(logo_url):
    try:
        if not logo_url: return None
        r = requests.get(logo_url, timeout=5)
        img = Image.open(BytesIO(r.content)).convert('RGB')
        return str(imagehash.average_hash(img))
    except: return None

def is_copycat(original, new_name, new_ticker, new_logo, new_creator):
    reasons = []; score = 0
    name_score = difflib.SequenceMatcher(None, original['name'].lower(), new_name.lower()).ratio()
    ticker_score = difflib.SequenceMatcher(None, original['ticker'].lower(), new_ticker.lower()).ratio()
    if ticker_score >= 0.9:
        reasons.append(f"Same Ticker ({new_ticker})"); score = max(score, 90)
    if name_score >= 0.8:
        reasons.append(f"Name is {int(name_score*100)}% similar"); score = max(score, int(name_score*100))
    orig_hash = get_logo_hash(original.get('logo'))
    new_hash = get_logo_hash(new_logo)
    if orig_hash and new_hash and orig_hash == new_hash:
        reasons.append("LOGO IS 100% IDENTICAL"); score = 100
    if original.get('creator') != "Unknown" and original.get('creator') == new_creator:
        reasons.append(f"SAME CREATOR!");
