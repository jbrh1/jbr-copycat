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
    port =
