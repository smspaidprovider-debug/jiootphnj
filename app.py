import sys
import requests
import time
import json
import os
import uuid
import threading
import random
import re
import html
import csv
import io
import hashlib
import pyotp
import traceback
from collections import Counter 
from concurrent.futures import ThreadPoolExecutor
from bs4 import BeautifulSoup
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin
from number_upload_parser import (
    ITU_COUNTRY_DB,
    detect_country_from_number,
    lookup_country_by_key,
    is_supported_upload_filename,
    extract_numbers_from_upload,
)

try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

# ==========================================
# Configuration (Token & Owner ID)
# ==========================================
# Fill these in directly (simplest way to run on your own server), OR set
# BOT_TOKEN / BOT_OWNER_ID as environment variables — env vars win if set.
BOT_TOKEN_HARDCODED = ""  # Leave empty. Set the BOT_TOKEN environment variable instead.
BOT_OWNER_ID_HARDCODED = ""  # Leave empty. Set the BOT_OWNER_ID environment variable instead.

def _sanitize_bot_token(raw: str) -> str:
    t = re.sub(r"[\u200b-\u200f\ufeff\r\n\t]", "", str(raw or "")).strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in ("'", '"', "`"):
        t = t[1:-1].strip()
    if t.upper().startswith("BOT_TOKEN="):
        t = t.split("=", 1)[1].strip().strip("'\"`")
    if "api.telegram.org/bot" in t:
        t = t.split("api.telegram.org/bot", 1)[1].split("/", 1)[0].strip()
    if t.lower().startswith("bot") and re.match(r"^bot\d+:", t, re.I):
        t = t[3:]
    t = t.strip().rstrip("/")
    return t


def _sanitize_owner_id(raw: str) -> str:
    v = re.sub(r"[\u200b-\u200f\ufeff\r\n\t]", "", str(raw or "")).strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"', "`"):
        v = v[1:-1].strip()
    if v.upper().startswith("BOT_OWNER_ID="):
        v = v.split("=", 1)[1].strip().strip("'\"`")
    return v


TOKEN = _sanitize_bot_token(os.environ.get("BOT_TOKEN") or BOT_TOKEN_HARDCODED)
if not TOKEN or TOKEN == "PUT_YOUR_BOT_TOKEN_HERE":
    raise RuntimeError(
        "Bot token is not set. Either edit BOT_TOKEN_HARDCODED near the top of "
        "app.py, or set the BOT_TOKEN environment variable, before starting the bot."
    )
_TOKEN_FORMAT_OK = bool(re.match(r"^\d{5,}:[A-Za-z0-9_-]{20,}$", TOKEN))
if not _TOKEN_FORMAT_OK:
    _tok_prefix = TOKEN[:4] if len(TOKEN) >= 4 else TOKEN
    print(
        f"⚠️ [CONFIG WARNING] BOT_TOKEN format looks invalid! "
        f"(len={len(TOKEN)}, has_colon={':' in TOKEN}, prefix={_tok_prefix!r}). "
        f"Expected format from @BotFather: 1234567890:ABCdef... "
        f"Check Render -> Environment -> BOT_TOKEN (make sure it is NOT swapped with BOT_OWNER_ID).",
        flush=True,
    )
BASE_URL = f"https://api.telegram.org/bot{TOKEN}"

# ── Portable high-throughput profile ────────────────────────────────────────
# 10,000 is the bounded logical queue capacity, not 10,000 OS threads.
# Spawning 10,000 native threads would exhaust memory and destabilize Telegram.
LOGICAL_WORKER_CAP = 10_000
_IS_RENDER = bool(os.environ.get("RENDER") or os.environ.get("RENDER_SERVICE_ID"))
REAL_MESSAGE_WORKERS = int(os.environ.get("REAL_MESSAGE_WORKERS", 48 if _IS_RENDER else 256))
REAL_CALLBACK_WORKERS = int(os.environ.get("REAL_CALLBACK_WORKERS", 36 if _IS_RENDER else 128))
OTP_SENDER_THREADS = int(os.environ.get("OTP_SENDER_THREADS", 20 if _IS_RENDER else 50))
FILE_URL = f"https://api.telegram.org/file/bot{TOKEN}/"

_owner_id_raw = _sanitize_owner_id(os.environ.get("BOT_OWNER_ID") or BOT_OWNER_ID_HARDCODED)
if not _owner_id_raw or _owner_id_raw == "PUT_YOUR_TELEGRAM_USER_ID_HERE":
    raise RuntimeError(
        "Owner/admin ID is not set. Either edit BOT_OWNER_ID_HARDCODED near the "
        "top of app.py, or set the BOT_OWNER_ID environment variable, to your "
        "Telegram numeric user ID before starting the bot."
    )
try:
    OWNER_ID = int(_owner_id_raw)
except ValueError:
    raise RuntimeError(
        f"Owner/admin ID must be numeric, got: {_owner_id_raw!r}. Fix "
        "BOT_OWNER_ID_HARDCODED (or the BOT_OWNER_ID environment variable)."
    )
BOT_USERNAME = ""
BOT_NAME = ""
DB_PATH = os.environ.get("DB_PATH") or "data/bot.db"

# ==========================================
# Premium Emoji Database
# ==========================================
PEM = {
    "ok": '<tg-emoji emoji-id="5352694861990501856">✅</tg-emoji>',
    "no": '<tg-emoji emoji-id="5420130255174145507">❌</tg-emoji>',
    "warn": '<tg-emoji emoji-id="5336944168944047463">⚠️</tg-emoji>',
    "admin": '<tg-emoji emoji-id="5949327894567195412">📊</tg-emoji>',
    "user": '<tg-emoji emoji-id="5352861489541714456">👤</tg-emoji>',
    "file": '<tg-emoji emoji-id="5352721946054268944">📁</tg-emoji>',
    "rocket": '<tg-emoji emoji-id="5352597830089347330">🚀</tg-emoji>',
    "graph": '<tg-emoji emoji-id="5352877703043258544">📊</tg-emoji>',
    "money": '<tg-emoji emoji-id="5409048419211682843">💲</tg-emoji>',
    "gift": '<tg-emoji emoji-id="5332724926216428039">🎁</tg-emoji>',
    "msg": '<tg-emoji emoji-id="5337302974806922068">💬</tg-emoji>',
    "gear": '<tg-emoji emoji-id="5420155432272438703">⚙️</tg-emoji>',
    "link": '<tg-emoji emoji-id="5839375134061761681">🔗</tg-emoji>',
    "trash": '<tg-emoji emoji-id="5422557736330106570">🗑</tg-emoji>',
    "upload": '<tg-emoji emoji-id="5445355530111437729">📤</tg-emoji>',
    "world": '<tg-emoji emoji-id="5336972142066047577">🌐</tg-emoji>',
    "lock": '<tg-emoji emoji-id="6068830682359010545">🔐</tg-emoji>',
    "phone": '<tg-emoji emoji-id="5337132498965010628">📱</tg-emoji>',
    "num": '<tg-emoji emoji-id="5841276284155467413">🔢</tg-emoji>',
    "pin": '<tg-emoji emoji-id="5352922460897452503">📍</tg-emoji>',
    "star": '✨',
    "hi": '<tg-emoji emoji-id="5353027129250453493">👋</tg-emoji>',
    "tether": '<tg-emoji emoji-id="5359437015752401733">💵</tg-emoji>',
    "binance": '<tg-emoji emoji-id="5888561507557447441">🪙</tg-emoji>',
    "card": '<tg-emoji emoji-id="5472250091332993630">💳</tg-emoji>',
    "id": '<tg-emoji emoji-id="5841276284155467413">🆔</tg-emoji>',
    "group": '<tg-emoji emoji-id="5841494459904168607">👥</tg-emoji>',
    "owner": '<tg-emoji emoji-id="5951518619945931024">👑</tg-emoji>'
}

GLOBAL_BODY_EMOJIS = {
    "➖": "5870818207383686839", "🚫": "5334807341109908955", "😒": "5334763399299506604",
    "🖥": "5334880948259427772", "🌐": "5334590977837403844", "🌟": "5337102391244263212",
    "🕓": "5336983442125001376", "⌛": "5337172996211648018", "💬": "5337302974806922068",
    "🔐": "5337255927735163754", "🍏": "5337132498965010628", "❔": "5336850036145823599",
    "⚠️": "5336944168944047463", "🔥": "5337267511261960341", "💸": "5348469219761626211",
    "🥚": "5348390922507817684", "👨‍⚖": "5334763399299506604", "🐁": "5348494358205207761",
    "🧻": "5348486915026884464", "⚗": "5346311574221000149", "🛴": "5348075478634766440",
    "📊": "5353032893096567467", "🔢": "5352862640592949843", "👤": "5352861489541714456",
    "📁": "5352721946054268944", "🚀": "5352597830089347330", "💎": "5352838545826420397",
    "📍": "5352922460897452503", "👋": "5353027129250453493", "✅": "5352694861990501856",
    "1️⃣": "5352651766288652742", "2️⃣": "5355186458418257716", "3️⃣": "5352867219028091093",
    "4️⃣": "5352566657216714037", "5️⃣": "5353086880835474989", "6️⃣": "5354859211975071385",
    "7️⃣": "5352859127309707652", "8️⃣": "5352957533600389988", "9️⃣": "5353060913463204207",
    "🔤": "5352727417842606016", "📣": "5352980533150259581", "📤": "5445355530111437729",
    "✨": "5352552689983067014", "🔹": "5352638632278660622", "🎙": "5355102594886833928",
    "💴": "5352985330628730418", "📅": "5352585194295564660", "📴": "5352974971167611327",
    "✏️": "5395444784611480792", "📱": "5337132498965010628", "🔗": "5420517437885943844",
    "❌": "5420130255174145507", "⚙️": "5420155432272438703", "🫂": "5420145051336485498",
    "➕": "5420323438508155202", "🗑": "5422557736330106570", "🎁": "5332724926216428039",
    "➤": "5420618897898381296", "🏢": "5420156334215565595", "💳": "5190899075968441286",
    "📝": "5192739271886282680", "🛡": "5190447043545438788", "🤝": "5192805934073685937",
    "💰": "5190576863226933563", "👀": "5190645917711114179", "🕹": "5193100774988617665",
    "🟢": "5192812028632274956", "🧪": "5190781475468915802", "🎨": "5190751148704833975",
    "📂": "5257969839313526622", "🌍": "5780471598922337683", "📌": "5318986077455795572",
    "📢": "5789428375261023681", "🆔": "5352862640592949843", "📈": "5352877703043258544",
    "🔔": "5352980533150259581", "🏦": "5348469219761626211", "🧾": "5192739271886282680",
    "👨‍⚖️": "5334763399299506604", "🔍": "5463352748751753567",
    "🔑": "5197288647275071607",
    "👥": "5841494459904168607",
    # ── Leaderboard / award emojis ──────────────────────────────────────────
    # These appear in daily-leaderboard announcements and rank displays.
    # Without tg-emoji IDs they rendered as plain Unicode on all clients;
    # now they show as Telegram premium animated emoji where supported.
    "🏆": "5361409666476013371", "🥇": "5361607641706451754",
    "🥈": "5361498674855269181", "🥉": "5361554452416003460",
    "🎉": "5354024891729614858", "🎖": "5357765700278574874",
    # ── Additional verified UI emojis reused across dashboards ──────────────
    "⚡": "5346188613602263703", "💵": "5359437015752401733",
    "🪙": "5888561507557447441", "📧": "5303416490295304868",
    "📩": "5303416490295304868", "🔄": "5465368548702446780",
    "📞": "5334998226636390258", "⬅️": "5267490665117275176",
}

DEFAULT_CUSTOM_MESSAGES = {
    "start": {"text": "━━━━━━━━━━━━━━━\n👋 Hello <b>{name}</b>!\n━━━━━━━━━━━━━━━\n\n🚀 Welcome to <b>Amir OTP Bot</b>\n\n✨ Get instant OTP codes &amp; earn money with every verification!\n\n💎 <b>Fast • Reliable • Premium Service</b>\n\n━━━━━━━━━━━━━━━\n📱 Bot: @{bot_username}", "buttons": []},
    "get_number": {"text": f"{PEM['pin']} Select a service:", "buttons": []},
    "select_country": {"text": f"📌 Select a country for {{service}}:", "buttons": []}, 

    "traffic": {"text": f"{PEM['graph']} <b>Traffic Overview</b>\n\n{PEM['ok']} Available Numbers: {{avail}}\n{PEM['rocket']} Assigned Numbers: {{assigned}}", "buttons": []},
    "refer": {"text": f"➖➖➖➖➖➖➖\n« {PEM['gift']} REFER & EARN »\n➖➖➖➖➖➖➖\n{PEM['link']} YOUR LINK:\n<code>{{ref_link}}</code>\n➖➖➖➖➖➖➖\n{PEM['user']} TOTAL REFERS: <b>{{total_ref}}</b>\n➖➖➖➖➖➖➖\n{PEM['tether']} PER REFER: <b>{{ref_reward}}</b>\n➖➖➖➖➖➖➖", "buttons": []},
    "withdrawal": {"text": f"➖➖➖➖➖➖➖\n《 {PEM['card']} WITHDRAWAL 》\n➖➖➖➖➖➖➖\n{PEM['msg']} Total OTP: {{total_otp}}\n➖➖➖➖➖➖➖\n{PEM['gift']} Total Refers: {{total_ref}}\n➖➖➖➖➖➖➖\n{PEM['tether']} BALANCE: {{bal}}\n➖➖➖➖➖➖➖\n{PEM['lock']} MINIMUM: {{min_w}}\n➖➖➖➖➖➖➖\nSELECT METHOD:", "buttons": []},

    "support": {"text": f"{PEM['msg']} Contact us for any help:", "buttons": []}
}

# ==========================================
# Database Setup (SQLite)
# ==========================================
import sqlite3

os.makedirs(os.path.dirname(DB_PATH) or "data", exist_ok=True)

# ==========================================
# Local Numbers Folder (human-readable file backup, per service+country)
# e.g. numbers/egypt_whatsapp.txt — survives restarts even if the DB is reset.
# ==========================================
NUMBERS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "numbers")
os.makedirs(NUMBERS_DIR, exist_ok=True)

db_lock = threading.Lock()
number_batches_lock = threading.Lock()  # guards number_batches mutations (select + delete must be atomic)

try:
    from firebase_sync import firebase_sync as _firebase_sync
except Exception as _fb_imp_err:
    print(f"⚠️ [Firebase] Module import warning: {_fb_imp_err}", flush=True)
    _firebase_sync = None

_wal_initialized_paths = set()

def get_db_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        if DB_PATH not in _wal_initialized_paths:
            conn.execute("PRAGMA journal_mode=WAL")
            _wal_initialized_paths.add(DB_PATH)
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
    except Exception:
        pass
    return conn

def init_db():
    with db_lock:
        conn = get_db_conn()
        c = conn.cursor()
        c.execute("""CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            balance REAL DEFAULT 0.0,
            total_refers INTEGER DEFAULT 0,
            total_otps INTEGER DEFAULT 0,
            banned INTEGER DEFAULT 0,
            verified INTEGER DEFAULT 0,
            referred_by INTEGER DEFAULT NULL,
            ref_paid INTEGER DEFAULT 0,
            username TEXT DEFAULT NULL,
            first_name TEXT DEFAULT NULL
        )""")
        # Migrate existing DBs — add columns if missing
        for col, typ in [("username", "TEXT"), ("first_name", "TEXT"), ("language", "TEXT"),
                         ("joined_at", "REAL"), ("last_active", "REAL"), ("blocked", "INTEGER"),
                         ("deposit_balance", "REAL DEFAULT 0.0"),
                         ("ref_commission_earned", "REAL DEFAULT 0.0"),
                         ("ref_bonus_earned", "REAL DEFAULT 0.0"),
                         ("bkash_wallet", "TEXT DEFAULT NULL"),
                         ("polygon_wallet", "TEXT DEFAULT NULL")]:
            try: c.execute(f"ALTER TABLE users ADD COLUMN {col} {typ}")
            except: pass
        c.execute("""CREATE TABLE IF NOT EXISTS user_2fa_secrets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            label TEXT DEFAULT '2FA Key',
            secret TEXT NOT NULL,
            created_at REAL NOT NULL
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS bulk_sessions (
            bulk_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            service TEXT NOT NULL,
            country TEXT NOT NULL,
            numbers_json TEXT NOT NULL,
            otps_json TEXT DEFAULT '[]',
            rate REAL DEFAULT 0.0,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL
        )""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_bulk_user ON bulk_sessions(user_id, expires_at)")
        c.execute("""CREATE TABLE IF NOT EXISTS withdrawals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            amount REAL,
            method TEXT,
            account TEXT,
            request_id TEXT,
            status TEXT DEFAULT 'Pending',
            timestamp REAL
        )""")
        # Older databases were created before request_id was stored.  Keep
        # those databases readable so the original admin message can still be
        # matched to its durable withdrawal row after a restart.
        try:
            c.execute("ALTER TABLE withdrawals ADD COLUMN request_id TEXT")
        except Exception:
            pass
        try:
            c.execute("ALTER TABLE withdrawals ADD COLUMN fee REAL DEFAULT 0")
        except Exception:
            pass
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_withdrawals_request_id "
            "ON withdrawals(request_id)"
        )
        c.execute("""CREATE TABLE IF NOT EXISTS bot_settings_store (
            key TEXT PRIMARY KEY,
            value TEXT
        )""")
        # Persistent dedup table — survives bot restarts so old OTPs are
        # never re-forwarded hours later after a crash/redeploy.
        c.execute("""CREATE TABLE IF NOT EXISTS otp_dedup (
            uid TEXT PRIMARY KEY,
            ts  REAL NOT NULL
        )""")
        # Daily leaderboard — one row per (user, date). Survives restarts.
        # This is the source of truth for Today & Weekly leaderboards.
        c.execute("""CREATE TABLE IF NOT EXISTS daily_leaderboard (
            user_id INTEGER NOT NULL,
            date    TEXT    NOT NULL,
            count   INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, date)
        )""")
        # Persistent OTP retry queue — stores sends that exhausted normal retries
        # so they survive a bot restart and are re-attempted with longer backoff.
        c.execute("""CREATE TABLE IF NOT EXISTS otp_retry_queue (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id       INTEGER NOT NULL,
            text          TEXT    NOT NULL,
            reply_markup  TEXT,
            parse_mode    TEXT    DEFAULT 'HTML',
            retry_count   INTEGER DEFAULT 0,
            created_at    REAL    NOT NULL,
            next_retry_at REAL    NOT NULL
        )""")
        # ── Admin Tools tables (history, scheduled broadcasts, audit log) ──
        c.execute("""CREATE TABLE IF NOT EXISTS number_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL, number TEXT, service TEXT, country TEXT, ts REAL NOT NULL
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS otp_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL, number TEXT, service TEXT, country TEXT,
            reward REAL DEFAULT 0, ts REAL NOT NULL
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS scheduled_broadcasts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_chat INTEGER NOT NULL, msg_id INTEGER NOT NULL, segment TEXT NOT NULL,
            run_at REAL NOT NULL, status TEXT DEFAULT 'pending', created_by INTEGER, created_at REAL,
            started_at REAL, finished_at REAL, sent INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, total INTEGER DEFAULT 0
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS admin_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL, admin_id INTEGER, action TEXT, target TEXT, detail TEXT
        )""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_numhist_user ON number_history(user_id, ts)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_numhist_ts ON number_history(ts)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_otphist_user ON otp_history(user_id, ts)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_otphist_usernum ON otp_history(user_id, number)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_otphist_ts ON otp_history(ts)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_users_last_active ON users(last_active)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_withdrawals_user ON withdrawals(user_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_sched_status ON scheduled_broadcasts(status, run_at)")
        # Users that existed before tracking started get joined_at=0 ("unknown"), so they are not
        # miscounted as "new users" the first time they talk to the bot after the upgrade.
        if c.execute("SELECT COUNT(*) FROM users WHERE joined_at IS NOT NULL").fetchone()[0] == 0:
            c.execute("UPDATE users SET joined_at=0 WHERE joined_at IS NULL")
        conn.commit()
        conn.close()
    print("✅ SQLite Database Ready! (data/bot.db)")

if _firebase_sync is not None and _firebase_sync.enabled:
    _firebase_sync.restore_db_from_firebase(DB_PATH, db_lock=db_lock)

init_db()


bot_settings = {
    "admins": [OWNER_ID],
    "panels": [], 
    "fw_groups": [],

    "otp_link": "https://t.me/your_otp_group",
    "fw_channel_link": "",
    "withdraw_on": True,
    "auto_withdraw": False,
    "min_withdraw": 30.0,
    "otp_reward": 0.1,
    "refer_reward": 0.2,
    "ref_commission": 0.0,   # per-OTP commission paid to inviter (internal base unit, shown as BDT), admin-set
    "service_otp_prices": {},
    "cooldown": 10,
    "num_req": 3,
    "num_share": 1, 
    "support_link": "https://t.me/your_support",
    "w_methods": [],
    "w_group": "", 
    
    "fj_on": False,
    "fj_channels": [],
    "refer_on": True,
    "ref_notify_on": True,   # notify inviter when a referral receives an OTP (commission)
    "numbers_broadcast_on": True,
    "voltx_keys": [],
    "voltx_services": {},
    "voltx_search_countries": [],
    "stex_keys": [],
    "stex_services": {},
    "stex_search_countries": [],
    "ivasms_keys": [],
    "ivasms_services": {},
    "ivasms_search_countries": [],
    "mknetwork_keys": [],
    "mknetwork_services": {},
    "mknetwork_search_countries": [],
    "locked_countries": {},
    "bulk_enabled": True,
    "bulk_min": 10,
    "bulk_max": 50,
    "bulk_active_minutes": 60,
    "bulk_user_limits": {},
    "bulk_admin_contact": "",
    "maintenance_mode": False,
    "num_expiry": 0,
    "old_num_window": 0,
    "leaderboard_on": True,
    "currency": "BDT",
    "currency_rates": {"BDT": 110},
    "premium_flags": {
        "93": {"char": "🇦🇫", "iso": "AF", "name": "Afghanistan", "id": "5291937511591925566"},
        "62": {"char": "🇮🇩", "iso": "ID", "name": "Indonesia", "id": "5224405893960969756"},
        "211": {"char": "🇸🇸", "iso": "SS", "name": "South Sudan"},
        "35818": {"char": "🇦🇽", "iso": "AX", "name": "Aland Islands", "id": "5294077418917616055"},
        "355": {"char": "🇦🇱", "iso": "AL", "name": "Albania", "id": "5294202819077756005"},
        "213": {"char": "🇩🇿", "iso": "DZ", "name": "Algeria", "id": "5294048127240655242"},
        "1684": {"char": "🇦🇸", "iso": "AS", "name": "American Samoa", "id": "5291994273879709721"},
        "376": {"char": "🇦🇩", "iso": "AD", "name": "Andorra", "id": "5294215205763434181"},
        "244": {"char": "🇦🇴", "iso": "AO", "name": "Angola", "id": "5294516785482062829"},
        "1264": {"char": "🇦🇮", "iso": "AI", "name": "Anguilla", "id": "5292186323342350940"},
        "1268": {"char": "🇦🇬", "iso": "AG", "name": "Antigua & Barbuda", "id": "5294005972136647964"},
        "54": {"char": "🇦🇷", "iso": "AR", "name": "Argentina", "id": "5292208210495689627"},
        "374": {"char": "🇦🇲", "iso": "AM", "name": "Armenia", "id": "5291978717508164018"},
        "297": {"char": "🇦🇼", "iso": "AW", "name": "Aruba", "id": "5294007002928798927"},
        "61": {"char": "🇦🇺", "iso": "AU", "name": "Australia", "id": "5294444247779399477"},
        "43": {"char": "🇦🇹", "iso": "AT", "name": "Austria", "id": "5291975174160145850"},
        "994": {"char": "🇦🇿", "iso": "AZ", "name": "Azerbaijan", "id": "5294323533428579078"},
        "1242": {"char": "🇧🇸", "iso": "BS", "name": "Bahamas", "id": "5294031587321600012"},
        "973": {"char": "🇧🇭", "iso": "BH", "name": "Bahrain", "id": "5294108398516720753"},
        "880": {"char": "🇧🇩", "iso": "BD", "name": "Bangladesh", "id": "5291824687096027834"},
        "1246": {"char": "🇧🇧", "iso": "BB", "name": "Barbados", "id": "5294526187165471742"},
        "375": {"char": "🇧🇾", "iso": "BY", "name": "Belarus", "id": "5294134426018536120"},
        "32": {"char": "🇧🇪", "iso": "BE", "name": "Belgium", "id": "5291774466043435275"},
        "501": {"char": "🇧🇿", "iso": "BZ", "name": "Belize", "id": "5294171848068584842"},
        "229": {"char": "🇧🇯", "iso": "BJ", "name": "Benin", "id": "5293984969746566866"},
        "975": {"char": "🇧🇹", "iso": "BT", "name": "Bhutan", "id": "5294121983498277263"},
        "591": {"char": "🇧🇴", "iso": "BO", "name": "Bolivia", "id": "5294201479047957700"},
        "267": {"char": "🇧🇼", "iso": "BW", "name": "Botswana", "id": "5294026179957772585"},
        "55": {"char": "🇧🇷", "iso": "BR", "name": "Brazil", "id": "5291892229751723900"},
        "673": {"char": "🇧🇳", "iso": "BN", "name": "Brunei", "id": "5292098293692650297"},
        "359": {"char": "🇧🇬", "iso": "BG", "name": "Bulgaria", "id": "5294308947719640437"},
        "226": {"char": "🇧🇫", "iso": "BF", "name": "Burkina Faso", "id": "5294153164960848949"},
        "257": {"char": "🇧🇮", "iso": "BI", "name": "Burundi", "id": "5294051631933967760"},
        "855": {"char": "🇰🇭", "iso": "KH", "name": "Cambodia", "id": "5294225191562400452"},
        "237": {"char": "🇨🇲", "iso": "CM", "name": "Cameroon", "id": "5291997306126626950"},
        "238": {"char": "🇨🇻", "iso": "CV", "name": "Cape Verde", "id": "5292203503211535593"},
        "236": {"char": "🇨🇫", "iso": "CF", "name": "Central African Republic", "id": "5294210571493724819"},
        "235": {"char": "🇹🇩", "iso": "TD", "name": "Chad", "id": "5291780728105753403"},
        "56": {"char": "🇨🇱", "iso": "CL", "name": "Chile", "id": "5294231037012888049"},
        "86": {"char": "🇨🇳", "iso": "CN", "name": "China", "id": "5294068833277990704"},
        "57": {"char": "🇨🇴", "iso": "CO", "name": "Colombia", "id": "5294010206974397371"},
        "269": {"char": "🇰🇲", "iso": "KM", "name": "Comoros", "id": "5294351381996521508"},
        "242": {"char": "🇨🇬", "iso": "CG", "name": "Congo", "id": "5294035229453865597"},
        "682": {"char": "🇨🇰", "iso": "CK", "name": "Cook Islands", "id": "5292098684534675100"},
        "506": {"char": "🇨🇷", "iso": "CR", "name": "Costa Rica", "id": "5292063805105263554"},
        "225": {"char": "🇨🇮", "iso": "CI", "name": "Cote d Ivoire", "id": "5293991322003200135"},
        "385": {"char": "🇭🇷", "iso": "HR", "name": "Croatia", "id": "5291999676948569127"},
        "53": {"char": "🇨🇺", "iso": "CU", "name": "Cuba", "id": "5291963947115631526"},
        "357": {"char": "🇨🇾", "iso": "CY", "name": "Cyprus", "id": "5294062721539526918"},
        "420": {"char": "🇨🇿", "iso": "CZ", "name": "Czech Republic", "id": "5294242852467923382"},
        "45": {"char": "🇩🇰", "iso": "DK", "name": "Denmark", "id": "5294531860817268837"},
        "253": {"char": "🇩🇯", "iso": "DJ", "name": "Djibouti", "id": "5294127214768468283"},
        "1767": {"char": "🇩🇲", "iso": "DM", "name": "Dominica", "id": "5294485513825178032"},
        "1809": {"char": "🇩🇴", "iso": "DO", "name": "Dominican Republic", "id": "5294522197140857947"},
        "593": {"char": "🇪🇨", "iso": "EC", "name": "Ecuador", "id": "5292083733753517221"},
        "20": {"char": "🇪🇬", "iso": "EG", "name": "Egypt", "id": "5293992082212409502"},
        "503": {"char": "🇸🇻", "iso": "SV", "name": "El Salvador", "id": "5294337307388695687"},
        "240": {"char": "🇬🇶", "iso": "GQ", "name": "Equatorial Guinea", "id": "5292170045416297012"},
        "291": {"char": "🇪🇷", "iso": "ER", "name": "Eritrea", "id": "5291922054004625949"},
        "372": {"char": "🇪🇪", "iso": "EE", "name": "Estonia", "id": "5291951143818123103"},
        "268": {"char": "🇸🇿", "iso": "SZ", "name": "Eswatini", "id": "5294312482477724867"},
        "251": {"char": "🇪🇹", "iso": "ET", "name": "Ethiopia", "id": "5292245976143124155"},
        "388": {"char": "🇪🇺", "iso": "EU", "name": "European Union", "id": "5291992809295861098"},
        "358": {"char": "🇫🇮", "iso": "FI", "name": "Finland", "id": "5294049961191690629"},
        "33": {"char": "🇫🇷", "iso": "FR", "name": "France", "id": "5291817660529533837"},
        "241": {"char": "🇬🇦", "iso": "GA", "name": "Gabon", "id": "5294321325815389139"},
        "220": {"char": "🇬🇲", "iso": "GM", "name": "Gambia", "id": "5294399820637688352"},
        "995": {"char": "🇬🇪", "iso": "GE", "name": "Georgia", "id": "5294349389131697267"},
        "49": {"char": "🇩🇪", "iso": "DE", "name": "Germany", "id": "5292013274815028523"},
        "233": {"char": "🇬🇭", "iso": "GH", "name": "Ghana", "id": "5294347396266873249"},
        "350": {"char": "🇬🇮", "iso": "GI", "name": "Gibraltar", "id": "5292055799286224027"},
        "30": {"char": "🇬🇷", "iso": "GR", "name": "Greece", "id": "5291948395039054764"},
        "299": {"char": "🇬🇱", "iso": "GL", "name": "Greenland", "id": "5292014752283774878"},
        "502": {"char": "🇬🇹", "iso": "GT", "name": "Guatemala", "id": "5294336633078831209"},
        "224": {"char": "🇬🇳", "iso": "GN", "name": "Guinea", "id": "5291892096607739008"},
        "245": {"char": "🇬🇼", "iso": "GW", "name": "Guinea-Bissau", "id": "5294409819321550432"},
        "592": {"char": "🇬🇾", "iso": "GY", "name": "Guyana", "id": "5292062692708736193"},
        "509": {"char": "🇭🇹", "iso": "HT", "name": "Haiti", "id": "5292045130587462814"},
        "504": {"char": "🇭🇳", "iso": "HN", "name": "Honduras", "id": "5291901034434682297"},
        "852": {"char": "🇭🇰", "iso": "HK", "name": "Hong Kong", "id": "5292166459118606932"},
        "36": {"char": "🇭🇺", "iso": "HU", "name": "Hungary", "id": "5294229581018975260"},
        "354": {"char": "🇮🇸", "iso": "IS", "name": "Iceland", "id": "5294354358408859664"},
        "91": {"char": "🇮🇳", "iso": "IN", "name": "India", "id": "5291933173674957761"},
        "98": {"char": "🇮🇷", "iso": "IR", "name": "Iran", "id": "5294220170745630736"},
        "964": {"char": "🇮🇶", "iso": "IQ", "name": "Iraq", "id": "5294325010897327367"},
        "353": {"char": "🇮🇪", "iso": "IE", "name": "Ireland", "id": "5294471971793293647"},
        "972": {"char": "🇮🇱", "iso": "IL", "name": "Israel", "id": "5294069056616289553"},
        "39": {"char": "🇮🇹", "iso": "IT", "name": "Italy", "id": "5291826830284709120"},
        "1876": {"char": "🇯🇲", "iso": "JM", "name": "Jamaica", "id": "5294505107465982830"},
        "81": {"char": "🇯🇵", "iso": "JP", "name": "Japan", "id": "5291799063321139445"},
        "962": {"char": "🇯🇴", "iso": "JO", "name": "Jordan", "id": "5291988613112814801"},
        "254": {"char": "🇰🇪", "iso": "KE", "name": "Kenya", "id": "5292111852904416801"},
        "686": {"char": "🇰🇮", "iso": "KI", "name": "Kiribati", "id": "5294538934628405146"},
        "965": {"char": "🇰🇼", "iso": "KW", "name": "Kuwait", "id": "5292066437920218075"},
        "996": {"char": "🇰🇬", "iso": "KG", "name": "Kyrgyzstan", "id": "5292091954320922577"},
        "856": {"char": "🇱🇦", "iso": "LA", "name": "Laos", "id": "5291981530711746037"},
        "371": {"char": "🇱🇻", "iso": "LV", "name": "Latvia", "id": "5292236016113966127"},
        "961": {"char": "🇱🇧", "iso": "LB", "name": "Lebanon", "id": "5294193108156699621"},
        "266": {"char": "🇱🇸", "iso": "LS", "name": "Lesotho", "id": "5292040693886247604"},
        "231": {"char": "🇱🇷", "iso": "LR", "name": "Liberia", "id": "5291793810576137439"},
        "218": {"char": "🇱🇾", "iso": "LY", "name": "Libya", "id": "5291858711826946840"},
        "423": {"char": "🇱🇮", "iso": "LI", "name": "Liechtenstein", "id": "5292048742654957785"},
        "370": {"char": "🇱🇹", "iso": "LT", "name": "Lithuania", "id": "5294343084119708700"},
        "352": {"char": "🇱🇺", "iso": "LU", "name": "Luxembourg", "id": "5294423709245787718"},
        "389": {"char": "🇲🇰", "iso": "MK", "name": "Macedonia", "id": "5294023611567332075"},
        "261": {"char": "🇲🇬", "iso": "MG", "name": "Madagascar", "id": "5291991568050312348"},
        "265": {"char": "🇲🇼", "iso": "MW", "name": "Malawi", "id": "5294241881805312589"},
        "60": {"char": "🇲🇾", "iso": "MY", "name": "Malaysia", "id": "5291858351049696702"},
        "960": {"char": "🇲🇻", "iso": "MV", "name": "Maldives", "id": "5292004203844097218"},
        "223": {"char": "🇲🇱", "iso": "ML", "name": "Mali", "id": "5292086972158858331"},
        "356": {"char": "🇲🇹", "iso": "MT", "name": "Malta", "id": "5294532213004588353"},
        "692": {"char": "🇲🇭", "iso": "MH", "name": "Marshall Islands", "id": "5294180730060954484"},
        "222": {"char": "🇲🇷", "iso": "MR", "name": "Mauritania", "id": "5294429743674840973"},
        "230": {"char": "🇲🇺", "iso": "MU", "name": "Mauritius", "id": "5294127824653797277"},
        "52": {"char": "🇲🇽", "iso": "MX", "name": "Mexico", "id": "5294535073452809778"},
        "691": {"char": "🇫🇲", "iso": "FM", "name": "Micronesia", "id": "5291838156113470124"},
        "373": {"char": "🇲🇩", "iso": "MD", "name": "Moldova", "id": "5294158486425325375"},
        "377": {"char": "🇲🇨", "iso": "MC", "name": "Monaco", "id": "5294378161117614233"},
        "976": {"char": "🇲🇳", "iso": "MN", "name": "Mongolia", "id": "5294316532631883496"},
        "212": {"char": "🇲🇦", "iso": "MA", "name": "Morocco", "id": "5292108962391414885"},
        "258": {"char": "🇲🇿", "iso": "MZ", "name": "Mozambique", "id": "5294086708931874940"},
        "95": {"char": "🇲🇲", "iso": "MM", "name": "Myanmar", "id": "5294254478944393569"},
        "264": {"char": "🇳🇦", "iso": "NA", "name": "Namibia", "id": "5292021761670404922"},
        "674": {"char": "🇳🇷", "iso": "NR", "name": "Nauru", "id": "5294463274484521342"},
        "977": {"char": "🇳🇵", "iso": "NP", "name": "Nepal", "id": "5294458756178924088"},
        "31": {"char": "🇳🇱", "iso": "NL", "name": "Netherlands", "id": "5291917797692042265"},
        "64": {"char": "🇳🇿", "iso": "NZ", "name": "New Zealand", "id": "5294189019347833274"},
        "505": {"char": "🇳🇮", "iso": "NI", "name": "Nicaragua", "id": "5294240825243358100"},
        "227": {"char": "🇳🇪", "iso": "NE", "name": "Niger", "id": "5291809418487290691"},
        "234": {"char": "🇳🇬", "iso": "NG", "name": "Nigeria", "id": "5294456308047563965"},
        "683": {"char": "🇳🇺", "iso": "NU", "name": "Niue", "id": "5294471336138134209"},
        "850": {"char": "🇰🇵", "iso": "KP", "name": "North Korea", "id": "5294193812531333564"},
        "47": {"char": "🇳🇴", "iso": "NO", "name": "Norway", "id": "5291761718580502030"},
        "968": {"char": "🇴🇲", "iso": "OM", "name": "Oman", "id": "5291813666209946812"},
        "92": {"char": "🇵🇰", "iso": "PK", "name": "Pakistan", "id": "5291825606219029010"},
        "970": {"char": "🇵🇸", "iso": "PS", "name": "Palestine", "id": "5294289826525238172"},
        "507": {"char": "🇵🇦", "iso": "PA", "name": "Panama", "id": "5291959935616178405"},
        "675": {"char": "🇵🇬", "iso": "PG", "name": "Papua New Guinea", "id": "5291917995260533077"},
        "595": {"char": "🇵🇾", "iso": "PY", "name": "Paraguay", "id": "5294525611639852679"},
        "51": {"char": "🇵🇪", "iso": "PE", "name": "Peru", "id": "5292099427564018941"},
        "63": {"char": "🇵🇭", "iso": "PH", "name": "Philippines", "id": "5291798075478661634"},
        "48": {"char": "🇵🇱", "iso": "PL", "name": "Poland", "id": "5292190970496963836"},
        "351": {"char": "🇵🇹", "iso": "PT", "name": "Portugal", "id": "5294436555492973610"},
        "1787": {"char": "🇵🇷", "iso": "PR", "name": "Puerto Rico", "id": "5292121516580820347"},
        "974": {"char": "🇶🇦", "iso": "QA", "name": "Qatar", "id": "5292166360334357676"},
        "40": {"char": "🇷🇴", "iso": "RO", "name": "Romania", "id": "5294107724206856227"},
        "7": {"char": "🇷🇺", "iso": "RU", "name": "Russia", "id": "5294335323113807278"},
        "250": {"char": "🇷🇼", "iso": "RW", "name": "Rwanda", "id": "5294191265615729158"},
        "378": {"char": "🇸🇲", "iso": "SM", "name": "San Marino", "id": "5292147350809106831"},
        "239": {"char": "🇸🇹", "iso": "ST", "name": "Sao Tome & Principe", "id": "5292183188016222701"},
        "966": {"char": "🇸🇦", "iso": "SA", "name": "Saudi Arabia", "id": "5294163983983463099"},
        "221": {"char": "🇸🇳", "iso": "SN", "name": "Senegal", "id": "5292087023698466689"},
        "381": {"char": "🇷🇸", "iso": "RS", "name": "Serbia", "id": "5294458584380230360"},
        "248": {"char": "🇸🇨", "iso": "SC", "name": "Seychelles", "id": "5291891186074672309"},
        "232": {"char": "🇸🇱", "iso": "SL", "name": "Sierra Leone", "id": "5294494314213167952"},
        "65": {"char": "🇸🇬", "iso": "SG", "name": "Singapore", "id": "5294451304410663668"},
        "421": {"char": "🇸🇰", "iso": "SK", "name": "Slovakia", "id": "5294538440707166931"},
        "386": {"char": "🇸🇮", "iso": "SI", "name": "Slovenia", "id": "5294279359689938006"},
        "677": {"char": "🇸🇧", "iso": "SB", "name": "Solomon Islands", "id": "5294283890880433237"},
        "252": {"char": "🇸🇴", "iso": "SO", "name": "Somalia", "id": "5294058817414255960"},
        "27": {"char": "🇿🇦", "iso": "ZA", "name": "South Africa", "id": "5294325281480266304"},
        "82": {"char": "🇰🇷", "iso": "KR", "name": "South Korea", "id": "5294408281723262763"},
        "34": {"char": "🇪🇸", "iso": "ES", "name": "Spain", "id": "5294513087515216901"},
        "94": {"char": "🇱🇰", "iso": "LK", "name": "Sri Lanka", "id": "5292102670264328257"},
        "249": {"char": "🇸🇩", "iso": "SD", "name": "Sudan", "id": "5294177148058228060"},
        "597": {"char": "🇸🇷", "iso": "SR", "name": "Suriname", "id": "5294396668131692138"},
        "46": {"char": "🇸🇪", "iso": "SE", "name": "Sweden", "id": "5291737091238026321"},
        "41": {"char": "🇨🇭", "iso": "CH", "name": "Switzerland", "id": "5291791748991835084"},
        "963": {"char": "🇸🇾", "iso": "SY", "name": "Syria", "id": "5294013428199869487"},
        "886": {"char": "🇹🇼", "iso": "TW", "name": "Taiwan", "id": "5294095745543069603"},
        "992": {"char": "🇹🇯", "iso": "TJ", "name": "Tajikistan", "id": "5294120269806328883"},
        "255": {"char": "🇹🇿", "iso": "TZ", "name": "Tanzania", "id": "5292146096678658977"},
        "66": {"char": "🇹🇭", "iso": "TH", "name": "Thailand", "id": "5293994384314882755"},
        "228": {"char": "🇹🇬", "iso": "TG", "name": "Togo", "id": "5294097669688415562"},
        "676": {"char": "🇹🇴", "iso": "TO", "name": "Tonga", "id": "5294283689016973348"},
        "1868": {"char": "🇹🇹", "iso": "TT", "name": "Trinidad & Tobago", "id": "5294362935458548705"},
        "216": {"char": "🇹🇳", "iso": "TN", "name": "Tunisia", "id": "5294484680601521871"},
        "90": {"char": "🇹🇷", "iso": "TR", "name": "Turkey", "id": "5293993400767367408"},
        "993": {"char": "🇹🇲", "iso": "TM", "name": "Turkmenistan", "id": "5294098958178603764"},
        "1649": {"char": "🇹🇨", "iso": "TC", "name": "Turks & Caicos", "id": "5294320866253884749"},
        "971": {"char": "🇦🇪", "iso": "AE", "name": "UAE", "id": "5294314831824835370"},
        "256": {"char": "🇺🇬", "iso": "UG", "name": "Uganda", "id": "5294192317882716626"},
        "380": {"char": "🇺🇦", "iso": "UA", "name": "Ukraine", "id": "5294263837678131580"},
        "44": {"char": "🇬🇧", "iso": "GB", "name": "United Kingdom", "id": "5293993521026453119"},
        "1": {"char": "🇺🇸", "iso": "US", "name": "United States", "id": "5294244076533600593"},
        "598": {"char": "🇺🇾", "iso": "UY", "name": "Uruguay", "id": "5291928449210932974"},
        "1340": {"char": "🇻🇮", "iso": "VI", "name": "US Virgin Islands", "id": "5294228039125718124"},
        "998": {"char": "🇺🇿", "iso": "UZ", "name": "Uzbekistan", "id": "5294217645304864345"},
        "678": {"char": "🇻🇺", "iso": "VU", "name": "Vanuatu", "id": "5294448585696368047"},
        "58": {"char": "🇻🇪", "iso": "VE", "name": "Venezuela", "id": "5294476442854247878"},
        "84": {"char": "🇻🇳", "iso": "VN", "name": "Vietnam", "id": "5294235963340379688"},
        "967": {"char": "🇾🇪", "iso": "YE", "name": "Yemen", "id": "5294058972033076492"},
        "260": {"char": "🇿🇲", "iso": "ZM", "name": "Zambia", "id": "5294100109229838880"},
        "263": {"char": "🇿🇼", "iso": "ZW", "name": "Zimbabwe", "id": "5294422158762592930"},
    },
    "premium_apps": {
        "FACEBOOK": {"char": "📘", "id": "5323261730283863478", "name": "Facebook"},
        "INSTAGRAM": {"char": "📸", "id": "5319160079465857105", "name": "Instagram"},
        "MESSENGER": {"char": "💬", "id": "5323687726615119535", "name": "Messenger"},
        "META": {"char": "🌐", "id": "5321447183910716259", "name": "Meta"},
        "DISCORD": {"char": "🎮", "id": "5325612636467903082", "name": "Discord"},
        "SIGNAL": {"char": "🔒", "id": "5328050550099427291", "name": "Signal"},
        "TELEGRAM": {"char": "✈️", "id": "5330237710655306682", "name": "Telegram"},
        "THREADS": {"char": "🧵", "id": "5334592721594105691", "name": "Threads"},
        "REDNOTE": {"char": "📝", "id": "5334707727933390944", "name": "Rednote"},
        "VK": {"char": "🔵", "id": "5334853932915114338", "name": "VK"},
        "WECHAT": {"char": "💬", "id": "5332524123610430820", "name": "WeChat"},
        "TIKTOK": {"char": "🎵", "id": "5280662183057825163", "name": "TikTok"},
        "SNAPCHAT": {"char": "👻", "id": "5330248916224983855", "name": "Snapchat"},
        "REDDIT": {"char": "🤖", "id": "5330321861949539755", "name": "Reddit"},
        "APPLE": {"char": "🍎", "id": "5307884768111631358", "name": "Apple"},
        "TWITTER": {"char": "🐦", "id": "5330337435500951363", "name": "X/Twitter"},
        "X": {"char": "✖️", "id": "5330337435500951363", "name": "X/Twitter"},
        "NETFLIX": {"char": "🎬", "id": "5296258364655805333", "name": "Netflix"},
        "WHATSAPP": {"char": "📞", "id": "5334998226636390258", "name": "WhatsApp"},
        "BOLT": {"char": "🚗", "id": "5346188613602263703", "name": "Bolt"},
        "SPOTIFY": {"char": "🎶", "id": "5346074681004801565", "name": "Spotify"},
        "PAYPAL": {"char": "💰", "id": "5364111181415996352", "name": "PayPal"},
        "MASTERCARD": {"char": "💳", "id": "5364036341610858181", "name": "Mastercard"},
        "TETHER": {"char": "💵", "id": "5359437015752401733", "name": "Tether"},
        "CHATGPT": {"char": "🤖", "id": "5359726582447487916", "name": "ChatGPT"},
        "MICROSOFT": {"char": "🪟", "id": "5370857634440170316", "name": "Microsoft"},
        "STEAM": {"char": "🎮", "id": "5298975451161565553", "name": "Steam"},
        "BINANCE": {"char": "💹", "id": "5888561507557447441", "name": "Binance"},
        "TEAMS": {"char": "💼", "id": "5453866707888152017", "name": "Teams"},
        "GMAIL": {"char": "📧", "id": "5303416490295304868", "name": "Gmail"},
        "GOOGLEDRIVE": {"char": "📁", "id": "5303051181851943323", "name": "Google Drive"},
        "UBER": {"char": "🚖", "id": "5298715455316303708", "name": "Uber"},
        "GROKAI": {"char": "🤖", "id": "5454065032298009119", "name": "Grok AI"},
        "GITHUB": {"char": "💻", "id": "5303382121967001310", "name": "GitHub"},
        "CANVA": {"char": "🎨", "id": "5429229538527690282", "name": "Canva"},
    },
    "custom_messages": DEFAULT_CUSTOM_MESSAGES.copy()
}

CURRENCY_SYMBOLS = {"BDT": "BDT"}

CURRENCY_EMOJI_IDS = {
    "BDT": "5291824687096027834",
}

def _bdt_rate():
    """Internal balance unit -> BDT multiplier. The bot now shows BDT only."""
    try:
        return float(bot_settings.get("currency_rates", {}).get("BDT", 110)) or 110.0
    except (TypeError, ValueError):
        return 110.0
SETTINGS_EMOJI_ID = "5226961519761199044"
OTP_EMOJI_ID = "6068830682359010545"

def format_currency(amount):
    """Format a balance/price (always stored internally in USDT) into the
    admin-selected display currency using bot_settings['currency_rates'].
    Always displays in BDT (Bangladeshi Taka).

    Uses a *dynamic* number of decimal places instead of a hard-coded
    ``.2f`` — tiny OTP prices like 0.0001 used to round straight down to
    0.00 and look like a free/zero reward. Amounts of 1 or more still show
    the usual 2 decimals; smaller amounts show as many decimals as needed
    (up to 8) to keep the value visibly non-zero, with trailing zeros
    trimmed."""
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        amount = 0.0
    # BDT only: ignore any old saved currency (USDT/PKR/INR) from the database.
    rate = _bdt_rate()
    symbol = "BDT"
    converted = amount * rate

    if converted == 0:
        return "৳0.00"

    if abs(converted) >= 1:
        formatted = f"{converted:.2f}"
    else:
        # Small value: show enough decimals to keep it non-zero (up to 8),
        # then trim trailing zeros but always keep at least 2 decimals.
        formatted = f"{converted:.8f}".rstrip("0")
        if formatted.endswith("."):
            formatted += "00"
        else:
            dec_len = len(formatted.split(".")[1])
            if dec_len < 2:
                formatted += "0" * (2 - dec_len)

    return f"৳{formatted}"

def parse_currency_input(entered_amount):
    """Convert a price the admin typed in the currently-selected display
    currency back into the internal USDT base unit, so it round-trips
    correctly through format_currency() later (avoids double conversion)."""
    try:
        entered_amount = float(entered_amount)
    except (TypeError, ValueError):
        return 0.0
    return entered_amount / _bdt_rate()

def format_bdt(amount):
    """Always show an internal (USDT-based) amount in BDT (Bangladeshi Taka),
    regardless of the global display-currency setting. Used by User Management."""
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        amount = 0.0
    rate = bot_settings.get("currency_rates", {}).get("BDT", 110)
    return f"{amount * rate:.2f} BDT"

def bdt_to_internal(entered_bdt):
    """Convert an amount typed in BDT back to the internal USDT base unit."""
    try:
        entered_bdt = float(entered_bdt)
    except (TypeError, ValueError):
        return 0.0
    rate = bot_settings.get("currency_rates", {}).get("BDT", 110) or 1
    return entered_bdt / rate


number_batches = {}
used_numbers_list = []
voltx_assigned_numbers = {}
VOLTX_BASE_URL = "https://api.2oo9.cloud/MXS47FLFX0U/tnevs/@public/api"
stex_assigned_numbers = {}
STEX_BASE_URL = "https://api.2oo9.cloud/MXS47FLFX0U/tness/@public/api"
ivasms_assigned_numbers = {}
IVASMS_BASE_URL = "https://www.ivasms.com/api/v1"
_ivasms_backoff_until = {}   # {api_key: unix_ts} — respects 429 Retry-After
_ivasms_num_cache = {}       # {(api_key, range_key): (ts, nums_list, last_page)}
_ivasms_cache_lock = threading.Lock()
_ivasms_seeded_keys = set()  # keys that completed initial /messages seed

def _ivasms_api_get(api_key, endpoint, params=None, timeout=15):
    """GET helper for iVASMS API v1 with Bearer auth and 429 Retry-After handling."""
    now = time.time()
    wait_until = _ivasms_backoff_until.get(api_key, 0)
    if wait_until > now:
        return 429, {"success": False, "error": {"code": "RATE_LIMIT_EXCEEDED", "retry_after": int(wait_until - now) + 1}}
    headers = {
        "Authorization": f"Bearer {str(api_key).strip()}",
        "Accept": "application/json",
    }
    url = f"{IVASMS_BASE_URL}/{endpoint.lstrip('/')}"
    res = _get_session().get(url, headers=headers, params=params or {}, timeout=timeout)
    try:
        resp_data = res.json()
    except Exception:
        resp_data = {}
    if res.status_code == 429:
        retry_after = 10
        try:
            retry_after = int(
                res.headers.get("Retry-After")
                or (resp_data.get("error") or {}).get("retry_after")
                or resp_data.get("retry_after")
                or 10
            )
        except Exception:
            retry_after = 10
        _ivasms_backoff_until[api_key] = time.time() + max(1, retry_after)
    return res.status_code, resp_data

mknetwork_assigned_numbers = {}
MKNETWORK_BASE_URL = "https://v1mknetwork.com/api/v3/public"
_mknetwork_backoff_until = {}      # {api_key: unix_ts} — respects 429 rate limit
_mknetwork_pending_requests = {}   # {request_id: {"api_key", "number", "user_id", "service", "country", "created_at", "expires_at"}}
_mknetwork_lock = threading.Lock()


def _mknetwork_api_request(api_key, method, endpoint, payload=None, params=None, timeout=15):
    """HTTP helper for MK NETWORK API v3 (mknetwork-key header + JSON envelope + 429 backoff)."""
    now = time.time()
    wait_until = _mknetwork_backoff_until.get(api_key, 0)
    if wait_until > now:
        return 429, {"meta": {"code": 429, "status": "error"}, "message": f"Rate limited ({int(wait_until - now) + 1}s)"}
    headers = {
        "mknetwork-key": str(api_key).strip(),
        "Accept": "application/json",
    }
    url = f"{MKNETWORK_BASE_URL}/{endpoint.lstrip('/')}"
    sess = _get_session()
    if method.upper() == "POST":
        headers["Content-Type"] = "application/json"
        res = sess.post(url, headers=headers, json=payload or {}, params=params or {}, timeout=timeout)
    else:
        res = sess.get(url, headers=headers, params=params or {}, timeout=timeout)
    try:
        resp_data = res.json()
    except Exception:
        resp_data = {}
    if res.status_code == 429:
        retry_after = 10
        try:
            retry_after = int(
                res.headers.get("Retry-After")
                or (resp_data.get("data") or {}).get("retry_after")
                or resp_data.get("retry_after")
                or 10
            )
        except Exception:
            retry_after = 10
        _mknetwork_backoff_until[api_key] = time.time() + max(1, retry_after)
    return res.status_code, resp_data


def _mknetwork_reserve_number(api_key, range_str, chat_id, service="", country="", timeout=12):
    """Reserve a number for 15 minutes via POST /getnum/number and register its request_id for polling."""
    rng_clean = str(range_str or "").strip()
    if not rng_clean:
        return None
    st_code, resp_data = _mknetwork_api_request(
        api_key, "POST", "getnum/number", payload={"range": rng_clean}, timeout=timeout
    )
    if st_code != 200:
        return None
    meta = resp_data.get("meta") or {}
    if meta and meta.get("code") not in (200, "200", None) and meta.get("status") != "success":
        return None
    data = resp_data.get("data") or {}
    req_id = data.get("request_id")
    raw_num = str(data.get("full_number") or data.get("number") or "").replace("+", "").replace(" ", "").replace("-", "").strip()
    if not raw_num:
        return None
    now = time.time()
    sec_rem = 900
    try:
        sec_rem = max(60, int(data.get("seconds_remaining") or 900))
    except Exception:
        sec_rem = 900
    mknetwork_assigned_numbers[raw_num] = chat_id
    if req_id is not None:
        with _mknetwork_lock:
            _mknetwork_pending_requests[req_id] = {
                "api_key": api_key,
                "number": raw_num,
                "user_id": chat_id,
                "service": service,
                "country": country or str(data.get("country") or ""),
                "created_at": now,
                "expires_at": now + sec_rem + 60,
            }
    return raw_num

total_uploaded_stats = 0
total_assigned_stats = 0
import collections as _collections

# ─── Thread-safe bounded OTP dedup set ───────────────────────────────────────
# Uses deque to evict OLDEST entries instead of clearing everything at once.
# Clearing all at once (the old approach) caused already-seen OTPs to be
# re-forwarded immediately after the clear — the primary source of missed /
# duplicate OTPs.
_otp_dedup_lock = threading.Lock()
_otp_dedup_deque = _collections.deque(maxlen=20000)  # keeps last 20 k unique IDs
_otp_dedup_set   = set()

def _otp_seen(uid: str) -> bool:
    with _otp_dedup_lock:
        return uid in _otp_dedup_set

def _otp_mark(uid: str):
    with _otp_dedup_lock:
        if uid in _otp_dedup_set:
            return False
        if len(_otp_dedup_deque) == _otp_dedup_deque.maxlen:
            oldest = _otp_dedup_deque[0]
            _otp_dedup_set.discard(oldest)
        _otp_dedup_deque.append(uid)
        _otp_dedup_set.add(uid)
        # Push to background writer — NO per-OTP thread spawn
        _dedup_write_queue.append(uid)
        _dedup_write_queue_event.set()
        return True

# ── Background dedup writer (single thread, batched SQLite writes) ────────────
# Previously a new thread was spawned per OTP. Under high volume (thousands of
# OTPs/hour) that created thousands of short-lived threads → OS scheduler
# thrash → gradual speed degradation. One persistent writer thread eliminates
# all that overhead.
_dedup_write_queue       = _collections.deque()   # thread-safe append/popleft
_dedup_write_queue_event = threading.Event()

def _dedup_writer_thread():
    """Drain _dedup_write_queue and batch-insert into SQLite every 2 s."""
    while True:
        _dedup_write_queue_event.wait(timeout=2.0)
        _dedup_write_queue_event.clear()
        batch = []
        while True:
            try:
                batch.append(_dedup_write_queue.popleft())
            except IndexError:
                break
        if not batch:
            continue
        ts = time.time()
        try:
            conn = get_db_conn()
            conn.executemany(
                "INSERT OR IGNORE INTO otp_dedup (uid, ts) VALUES (?,?)",
                [(u, ts) for u in batch]
            )
            conn.commit()
            conn.close()
        except Exception:
            pass

threading.Thread(target=_dedup_writer_thread, daemon=True, name="dedup-writer").start()

def _load_dedup_from_db():
    """On startup: load last 24h of dedup UIDs from SQLite into memory.
    This prevents re-forwarding old OTPs that were already sent before a restart."""
    try:
        cutoff = time.time() - 86400  # keep last 24 hours
        conn = get_db_conn()
        rows = conn.execute(
            "SELECT uid FROM otp_dedup WHERE ts > ?", (cutoff,)
        ).fetchall()
        # Also clean up entries older than 24h to keep table small
        conn.execute("DELETE FROM otp_dedup WHERE ts <= ?", (cutoff,))
        conn.commit()
        conn.close()
        with _otp_dedup_lock:
            for (uid,) in rows:
                if uid not in _otp_dedup_set:
                    if len(_otp_dedup_deque) == _otp_dedup_deque.maxlen:
                        oldest = _otp_dedup_deque[0]
                        _otp_dedup_set.discard(oldest)
                    _otp_dedup_deque.append(uid)
                    _otp_dedup_set.add(uid)
        print(f"✅ Dedup restored: {len(rows)} OTP IDs loaded from DB (no re-forwarding on restart)")
    except Exception as e:
        print(f"[dedup] DB load failed: {e}")

# ── Speed tracker (shared across all panel worker threads) ───────────────────
_speed_tracker = {
    "count":       0,      # total OTPs forwarded since last reset
    "last_otp_ts": 0.0,    # time.time() of last forwarded OTP
}

# ── Timestamp extraction helper ───────────────────────────────────────────────
_DT_PATTERN = re.compile(
    r'\d{4}[-/]\d{1,2}[-/]\d{1,2}[\sT]\d{1,2}:\d{2}(:\d{2})?'
)

def _parse_row_timestamp(row_val) -> float | None:
    """Extract a Unix timestamp from a panel row (list, dict, or string).
    Returns None if no recognisable datetime is found."""
    from datetime import datetime as _dt
    candidates = []
    if isinstance(row_val, str):
        # scraper2 passes received_ts as a raw datetime string — handle it directly.
        candidates = [row_val]
    elif isinstance(row_val, list):
        candidates = [str(v) for v in row_val]
    elif isinstance(row_val, dict):
        # Check common timestamp key names first
        for k in ["datetime", "date", "time", "created_at", "timestamp",
                   "received_at", "created", "receive_time", "sms_time"]:
            v = row_val.get(k) or row_val.get(k.upper())
            if v:
                candidates = [str(v)]
                break
        if not candidates:
            candidates = [str(v) for v in row_val.values()]
    for s in candidates:
        m = _DT_PATTERN.search(s)
        if m:
            dt_str = m.group(0).strip()
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S",
                        "%Y-%m-%d %H:%M",    "%Y/%m/%d %H:%M",
                        "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
                try:
                    return _dt.strptime(dt_str, fmt).timestamp()
                except ValueError:
                    pass
    return None

# ── Message normaliser for dedup keys ────────────────────────────────────────
def _msg_dedup_key(text: str) -> str:
    """Return a normalised, length-capped representation of an SMS message
    suitable for embedding in a dedup UID.

    Why: two different delivery paths for the *same* SMS (e.g. an API panel
    and scraper2) may produce slightly different whitespace or HTML wrapping.
    Stripping HTML and collapsing whitespace makes the key stable across paths
    so cross-source dedup still works.  Capping at 120 chars keeps UIDs short
    while preserving enough signal to distinguish genuinely different messages.
    """
    if not text:
        return ""
    t = re.sub(r"<[^>]+>", "", str(text))   # strip HTML tags
    t = " ".join(t.split())                  # collapse whitespace
    return t[:120]

# ── Identical-row handling ───────────────────────────────────────────────────
# Same number + same OTP + same SMS text + same (second/minute-level) timestamp,
# or a panel with NO timestamp, used to collapse into ONE dedup key, so when a
# service re-sent the same code 3-5 times only the first reached the user.
# _annotate_dup_idx() numbers identical rows within one poll (0,1,2,...). Row 0
# keeps the legacy key (so history/dedup stays valid); rows 1,2,.. get "#n".
_otp_drop_stats  = {"zero_payout": 0, "repeat_delivered": 0, "no_owner": 0}
_otp_drop_recent = _collections.deque(maxlen=8)   # last zero-payout skips

def _otp_row_uid(item):
    ts   = item.get("received_ts")
    base = f"{item['number']}_{item['otp']}_{_msg_dedup_key(item.get('message', ''))}"
    if ts is not None:
        base += f"_{int(ts)}"
    d = int(item.get("_dup_idx", 0) or 0)
    return base + (f"#{d}" if d else "")

def _annotate_dup_idx(items):
    seen = {}
    for it in items:
        it.pop("_dup_idx", None)
        k = _otp_row_uid(it)
        n = seen.get(k, 0)
        seen[k] = n + 1
        if n:
            it["_dup_idx"] = n

# Keep the old name as an alias so existing code that checks `unique_id not in processed_otps`
# still works — we shadow it with the real set but add/remove via the safe helpers above.
processed_otps = _otp_dedup_set

# Bounded deque — auto-evicts oldest entries; never grows unbounded
recent_traffic = _collections.deque(maxlen=1000)

# ─── OTP Forwarding Queue ─────────────────────────────────────────────────────
# All send_message / send_inbox calls are pushed here so monitoring threads
# are NEVER blocked waiting for Telegram.  16 dedicated sender threads drain
# the queue in parallel.
import queue as _otp_q_mod
_otp_forward_queue = _otp_q_mod.Queue(maxsize=0)

def _otp_sender_worker():
    """Drain _otp_forward_queue and execute each forwarding task.
    25 of these threads are started in main() so all OTP sends are
    fully non-blocking to the panel-poller and scraper2 threads."""
    while True:
        try:
            task = _otp_forward_queue.get()
            fn   = task[0]
            args = task[1:]
            fn(*args)
        except Exception as e:
            # Was silently swallowed before — a failure here (e.g. inside
            # _dispatch_otp_to_users) meant an OTP vanished with zero trace.
            # Log it so a real delivery failure is visible instead of hidden.
            print(f"[OTP-SEND] task failed: {e}")
        finally:
            try:
                _otp_forward_queue.task_done()
            except Exception:
                pass

def _enqueue_otp_send(fn, *args):
    """Non-blocking push to OTP forward queue."""
    try:
        _otp_forward_queue.put_nowait((fn, *args))
    except Exception as _eq_err:
        # BUG FIX: was `except: pass` — silent swallow meant OTPs could be
        # permanently lost without any trace. Log so failures are visible.
        print(f"[OTP-QUEUE] ❌ enqueue failed ({fn.__name__ if callable(fn) else fn}): {_eq_err}")

# ─── OTP Persistent Retry Queue ───────────────────────────────────────────────
# When send_otp_message exhausts all 8 normal rapid retries (e.g. during heavy
# panel load causing sustained 429 flood), the OTP is NOT dropped. Instead it
# is written to SQLite and placed in _otp_retry_q. A dedicated retry worker
# thread re-attempts with exponential backoff (30s → 60s → 120s → 300s → 600s).
# On bot restart, all pending rows are loaded back from DB so nothing is lost.
_otp_retry_q = _otp_q_mod.Queue(maxsize=0)

def _push_to_retry_queue(chat_id, text, reply_markup, parse_mode):
    """Save a failed OTP send to the persistent retry queue (SQLite + memory).
    Called only when send_otp_message has exhausted all rapid-retry attempts.

    BUG FIX: previously the in-memory _otp_retry_q.put() ran INSIDE the same
    try block as the SQLite INSERT, AFTER it. Under high load db_lock contention
    can cause the INSERT to fail → the except fires → _otp_retry_q.put() is
    NEVER called → OTP silently dropped forever.

    Fix: enqueue in-memory FIRST (guaranteed, never skipped), then attempt the
    SQLite write as a best-effort persistence step. row_id=None signals the
    retry worker to skip SQLite update/delete for these in-memory-only entries.
    """
    rm_json = json.dumps(reply_markup) if reply_markup else None
    now = time.time()
    next_retry = now + 1   # first retry after 1 second

    # ── Step 1: in-memory enqueue — ALWAYS succeeds (unbounded queue) ─────────
    # row_id=None → _otp_retry_worker skips SQLite update/delete calls.
    _otp_retry_q.put((None, chat_id, text, rm_json, parse_mode, 0, next_retry))
    print(f"[OTP-RETRY] 📥 chat_id={chat_id} queued for retry in 1s")

    # ── Step 2: SQLite persistence — best-effort, for restart recovery only ───
    try:
        with db_lock:
            conn = get_db_conn()
            conn.execute(
                """INSERT INTO otp_retry_queue
                   (chat_id, text, reply_markup, parse_mode, retry_count, created_at, next_retry_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (chat_id, text, rm_json, parse_mode, 0, now, next_retry)
            )
            conn.commit()
            conn.close()
    except Exception as e:
        # OTP is still safe in the in-memory queue above — log only.
        print(f"[OTP-RETRY] ⚠️ SQLite persist skipped (OTP still in memory queue): {e}")

def _retry_queue_update(row_id, retry_count, next_retry_at):
    """Update a retry row with new count and next-attempt timestamp."""
    try:
        with db_lock:
            conn = get_db_conn()
            conn.execute(
                "UPDATE otp_retry_queue SET retry_count=?, next_retry_at=? WHERE id=?",
                (retry_count, next_retry_at, row_id)
            )
            conn.commit()
            conn.close()
    except Exception as e:
        print(f"[OTP-RETRY] ❌ update failed: {e}")

def _retry_queue_remove(row_id):
    """Delete a completed/failed row from the persistent retry queue."""
    try:
        with db_lock:
            conn = get_db_conn()
            conn.execute("DELETE FROM otp_retry_queue WHERE id=?", (row_id,))
            conn.commit()
            conn.close()
    except Exception as e:
        print(f"[OTP-RETRY] ❌ remove failed: {e}")

def _load_retry_queue_from_db():
    """On startup, reload any pending retry rows from SQLite back into memory
    so OTPs that were queued before a bot restart are not permanently lost."""
    try:
        with db_lock:
            conn = get_db_conn()
            rows = conn.execute(
                """SELECT id, chat_id, text, reply_markup, parse_mode,
                          retry_count, next_retry_at
                   FROM otp_retry_queue"""
            ).fetchall()
            conn.close()
        for row in rows:
            _otp_retry_q.put(tuple(row))
        if rows:
            print(f"[OTP-RETRY] 🔄 Restored {len(rows)} pending retry items from DB")
    except Exception as e:
        print(f"[OTP-RETRY] ❌ load from DB failed: {e}")

# Retry interval — every attempt waits exactly 1 second before re-sending
_RETRY_BACKOFF = [1, 1, 1, 1, 1]
_RETRY_MAX_ROUNDS = len(_RETRY_BACKOFF)   # 5 rounds of 1s each → then discard

def _otp_retry_worker():
    """Single dedicated thread that drains _otp_retry_q with exponential
    backoff. Keeps its own rate-limiting via _otp_wait_global_slot so it
    plays nicely with the 25 normal sender threads and does not hammer
    Telegram when it is already flood-controlling."""
    while True:
        try:
            item = _otp_retry_q.get(timeout=5)
        except _otp_q_mod.Empty:
            continue
        try:
            row_id, chat_id, text, rm_json, parse_mode, retry_count, next_retry_at = item

            # Honour the scheduled delay — sleep only the remaining gap
            gap = next_retry_at - time.time()
            if gap > 0:
                time.sleep(gap)

            reply_markup = json.loads(rm_json) if rm_json else None

            # Call send_message directly (not send_otp_message) to avoid
            # re-entering the retry queue recursively on a second failure.
            _otp_wait_global_slot()
            result = send_message(chat_id, text, reply_markup, parse_mode) or {}

            if result.get("ok"):
                # row_id=None → in-memory-only entry (no SQLite row to delete)
                if row_id is not None:
                    _retry_queue_remove(row_id)
                print(f"[OTP-RETRY] ✅ Delivered to chat_id={chat_id} (round {retry_count + 1})")
            else:
                err_code = result.get("error_code")
                if err_code in (400, 403):
                    # Permanent failure — bot blocked or chat gone; no point retrying
                    if row_id is not None:
                        _retry_queue_remove(row_id)
                    print(f"[OTP-RETRY] ❌ Permanent {err_code} for chat_id={chat_id}, discarded")
                elif retry_count + 1 >= _RETRY_MAX_ROUNDS:
                    # Exhausted all backoff rounds
                    if row_id is not None:
                        _retry_queue_remove(row_id)
                    print(f"[OTP-RETRY] ❌ Max rounds reached for chat_id={chat_id}, discarded")
                else:
                    # Schedule next backoff round
                    new_count = retry_count + 1
                    backoff   = _RETRY_BACKOFF[new_count]
                    new_next  = time.time() + backoff
                    # row_id=None → in-memory-only entry, skip SQLite update
                    if row_id is not None:
                        _retry_queue_update(row_id, new_count, new_next)
                    _otp_retry_q.put((row_id, chat_id, text, rm_json, parse_mode, new_count, new_next))
                    print(f"[OTP-RETRY] ⏳ chat_id={chat_id} re-queued, next in {backoff}s (round {new_count + 1})")
        except Exception as e:
            print(f"[OTP-RETRY] ❌ worker error: {e}")
        finally:
            try:
                _otp_retry_q.task_done()
            except Exception:
                pass
user_banned_cache = {}

# Active HTTP sessions for Auto Captcha Panels
panel_sessions = {}


def _is_session_expired(html_text: str) -> bool:
    """
    Return True ONLY when the server has redirected us to the login page.
    Uses multiple signals to avoid false positives (e.g. a page that contains
    the word 'login' in a nav link or footer while the user IS logged in).
    """
    lower = html_text.lower()

    # Strong signals — a login <form> is present on the page
    has_login_form = bool(re.search(
        r'<form[^>]*(?:action|id|class)[^>]*login',
        html_text, re.I
    ))
    has_password_field = bool(re.search(
        r'<input[^>]*type=["\']password["\']',
        html_text, re.I
    ))

    # Definitive "you are not logged in" phrases
    hard_phrases = [
        "sign in to your account", "please sign in",
        "invalid username", "invalid password",
        "authentication required", "you must log in",
        "please login to continue", "session expired",
        "your session has expired"
    ]
    has_hard_phrase = any(ph in lower for ph in hard_phrases)

    # A login form WITH a password field = definitely logged out
    if has_login_form and has_password_field:
        return True

    # Hard phrase alone (without a form) is also conclusive
    if has_hard_phrase:
        return True

    return False


# Zero-payout rows: unique_id -> time first seen with payout 0.
# A row that stays at 0 longer than the grace period is marked "seen" for good,
# so a payout the panel fills in much later can never forward an OLD OTP.
_cpt_zero_first_seen = {}
_CPT_ZERO_GRACE_SECS = 90

def _cpt_note_zero_row(uid, info=None):
    now = time.time()
    first = _cpt_zero_first_seen.get(uid)
    if first is None:
        if len(_cpt_zero_first_seen) > 20000:
            for k in sorted(_cpt_zero_first_seen, key=_cpt_zero_first_seen.get)[:5000]:
                _cpt_zero_first_seen.pop(k, None)
        _cpt_zero_first_seen[uid] = now
        _otp_drop_stats["zero_payout"] += 1
        if info:
            _otp_drop_recent.append((now,) + tuple(info))
    elif now - first > _CPT_ZERO_GRACE_SECS:
        _otp_mark(uid)               # never forward this row, even if payout appears later
        _cpt_zero_first_seen.pop(uid, None)

def fetch_cpt_panel_cdrs(p, session, check_url):
    res = session.get(check_url, timeout=15)
    html_text = res.text

    if _is_session_expired(html_text):
        raise Exception("Session expired")

    soup = BeautifulSoup(html_text, 'html.parser')
    s_ajax_source = ""
    for script in soup.find_all("script"):
        script_text = script.string or ""
        match = re.search(r'sAjaxSource":\s*"([^"]+)"', script_text)
        if match:
            s_ajax_source = match.group(1)
            break
    # Header titles of the page's CDR table — used to find the "My Payout" column.
    _page_headers = []
    for _th in soup.find_all("th"):
        _page_headers.append(_th.get_text(strip=True).lower())
    soup.decompose()  # BUG FIX: free parsed HTML tree — large panels held MBs in memory per poll

    results = []

    def _find_payout_idx(col_names):
        """Index of the "My Payout" column (revenue paid for the OTP), or -1.
        Prefers 'my payout'; falls back to any 'payout' column that isn't the client's."""
        names = [str(n).lower().strip() for n in col_names]
        for i, nm in enumerate(names):
            if "my payout" in nm:
                return i
        for i, nm in enumerate(names):
            if "payout" in nm and "client" not in nm:
                return i
        return -1

    def _zero_payout(cell):
        """True only when the payout cell is a number that is 0 (or blank 0-like)."""
        txt = re.sub(r"<[^>]*>", "", str(cell)).strip()
        txt = re.sub(r"[^0-9.\-]", "", txt)
        if not txt or txt in (".", "-"):
            return False
        try:
            return float(txt) <= 0
        except ValueError:
            return False

    n_col_name = p.get("num_col_name", "number").lower()
    m_col_name = p.get("msg_col_name", "message").lower()
    # Convert 1-based user config to 0-based; None/0 means "auto-detect"
    _nu = p.get("num_col_idx")
    _mu = p.get("msg_col_idx")
    n_idx_cfg = int(_nu) - 1 if _nu and str(_nu).isdigit() and int(_nu) > 0 else None
    m_idx_cfg = int(_mu) - 1 if _mu and str(_mu).isdigit() and int(_mu) > 0 else None

    _N_WORDS = ["number", "num", "phone", "msisdn", "mobile", "destination", "dest", "caller"]
    _M_WORDS = ["message", "msg", "sms", "text", "content", "body"]
    _C_WORDS = ["cli", "client", "service", "app", "provider", "application", "sender", "source"]

    def _auto_detect_cols(col_names):
        """Given a list of column name strings, return (n_idx, m_idx, c_idx)."""
        n_i = m_i = c_i = -1
        for i, name in enumerate(col_names):
            nl = str(name).lower().strip()
            if n_i == -1 and any(w in nl for w in _N_WORDS):
                n_i = i
            if m_i == -1 and any(w in nl for w in _M_WORDS):
                m_i = i
            if c_i == -1 and any(w in nl for w in _C_WORDS):
                c_i = i
        return n_i, m_i, c_i

    def _smart_detect_from_data(rows_sample):
        """Scan first few data rows to guess number and message column indices."""
        if not rows_sample:
            return -1, -1, -1
        n_i = m_i = c_i = -1
        num_counts = {}
        msg_len = {}
        for row_val in rows_sample[:10]:
            if not isinstance(row_val, list):
                continue
            for ci, cell in enumerate(row_val):
                s = str(cell).strip()
                digits = re.sub(r'\D', '', s)
                if 7 <= len(digits) <= 15 and len(digits) == len(s.replace('+', '').replace(' ', '')):
                    num_counts[ci] = num_counts.get(ci, 0) + 1
                if len(s) > 15:
                    msg_len[ci] = msg_len.get(ci, 0) + len(s)
        if num_counts:
            n_i = max(num_counts, key=num_counts.get)
        if msg_len:
            m_i = max(msg_len, key=msg_len.get)
        return n_i, m_i, c_i

    if s_ajax_source:
        baseUrl = p.get("login_url", "").split("/client")[0].split("/login")[0].strip()
        if not baseUrl.startswith("http"):
            baseUrl = "http://" + baseUrl

        full_ajax_url = ""
        if s_ajax_source.startswith("http"):
            full_ajax_url = s_ajax_source
        elif s_ajax_source.startswith("/"):
            full_ajax_url = f"{baseUrl}{s_ajax_source}"
        else:
            last_slash_idx = check_url.rfind("/")
            current_dir = check_url[:last_slash_idx]
            full_ajax_url = f"{current_dir}/{s_ajax_source}"

        if "iDisplayLength" not in full_ajax_url:
            query_params = "sEcho=1&iColumns=10&iDisplayStart=0&iDisplayLength=250&sSearch=&iSortingCols=1&iSortCol_0=0&sSortDir_0=desc"
            divider = "&" if "?" in full_ajax_url else "?"
            full_ajax_url += f"{divider}{query_params}"

        ajax_headers = {"Referer": check_url, "X-Requested-With": "XMLHttpRequest"}
        ajax_res = session.get(full_ajax_url, headers=ajax_headers, timeout=15)
        data_dict = ajax_res.json()
        rows = data_dict.get("aaData", [])

        # Detect columns from aoColumns or sColumns in AJAX response
        n_i = n_idx_cfg if n_idx_cfg is not None else -1
        m_i = m_idx_cfg if m_idx_cfg is not None else -1
        c_i = -1
        pay_i = -1
        _ao_all = data_dict.get("aoColumns", data_dict.get("columns", []))
        if _ao_all:
            _names_all = []
            for col in _ao_all:
                if isinstance(col, dict):
                    _names_all.append(col.get("sTitle", col.get("title", col.get("data", ""))))
                else:
                    _names_all.append(str(col))
            if rows and isinstance(rows[0], list) and len(rows[0]) == len(_names_all):
                pay_i = _find_payout_idx(_names_all)
        if pay_i == -1 and rows and isinstance(rows[0], list) and len(rows[0]) == len(_page_headers):
            # Only trust the page's <th> titles when they line up with the data columns.
            pay_i = _find_payout_idx(_page_headers)

        if n_i == -1 or m_i == -1:
            ao_cols = data_dict.get("aoColumns", data_dict.get("columns", []))
            if ao_cols:
                col_names = []
                for col in ao_cols:
                    if isinstance(col, dict):
                        col_names.append(col.get("sTitle", col.get("title", col.get("data", ""))))
                    else:
                        col_names.append(str(col))
                dn, dm, dc = _auto_detect_cols(col_names)
                if n_i == -1 and dn >= 0: n_i = dn
                if m_i == -1 and dm >= 0: m_i = dm
                if c_i == -1 and dc >= 0: c_i = dc

            # Still not found → smart scan data rows
            if n_i == -1 or m_i == -1:
                dn, dm, dc = _smart_detect_from_data(rows)
                if n_i == -1 and dn >= 0: n_i = dn
                if m_i == -1 and dm >= 0: m_i = dm
                if c_i == -1 and dc >= 0: c_i = dc

            # Final fallback defaults (Number=col0, SMS=col3 for typical CDR panels)
            if n_i == -1: n_i = 0
            if m_i == -1: m_i = 3

        # Sanity: the chosen payout column must hold plain numbers in every sampled
        # row. Anything else means the column index is misaligned → don't filter.
        if pay_i >= 0:
            _num_re = re.compile(r"^\s*\$?\s*-?\d*\.?\d+\s*\$?\s*$")
            for _r in rows[:30]:
                if isinstance(_r, list) and pay_i < len(_r):
                    _c = re.sub(r"<[^>]*>", "", str(_r[pay_i])).strip()
                    if _c and not _num_re.match(_c):
                        print(f"[CPT] '{p.get('name')}': payout col #{pay_i + 1} not numeric ({_c[:20]!r}) — payout filter disabled")
                        pay_i = -1
                        break
        _skipped_zero = 0

        for row_val in rows:
            if not isinstance(row_val, list) or len(row_val) <= max(n_i, m_i):
                continue

            # "My Payout" = 0 → panel earned nothing for this OTP → skip it.
            if 0 <= pay_i < len(row_val) and bot_settings.get("skip_zero_payout", True) and _zero_payout(row_val[pay_i]):
                _skipped_zero += 1
                try:
                    _zn = re.sub(r'\D', '', str(row_val[n_i])) if 0 <= n_i < len(row_val) else ""
                    _zm = str(row_val[m_i]) if 0 <= m_i < len(row_val) else ""
                    _zo = extract_otp_code(_zm)
                    if _zn and _zo:
                        _zts = _parse_row_timestamp(row_val)
                        _zk = _msg_dedup_key(_zm)
                        _zuid = (f"{_zn}_{_zo}_{_zk}_{int(_zts)}" if _zts is not None
                                 else f"{_zn}_{_zo}_{_zk}")
                        _cpt_note_zero_row(_zuid, (p.get("name"), _zn, _zo))
                except Exception as _ze:
                    print(f"[CPT] zero-row tracking failed: {_ze}")
                continue

            num_val = str(row_val[n_i]) if 0 <= n_i < len(row_val) else ""
            msg_val = str(row_val[m_i]) if 0 <= m_i < len(row_val) else ""
            cli_val = ""
            if 0 <= c_i < len(row_val):
                raw_c = str(row_val[c_i]).strip()
                if raw_c and not re.match(r'^\+?[\d\s\-]+$', raw_c):
                    cli_val = raw_c

            clean_num = re.sub(r'\D', '', num_val)
            if clean_num and 5 <= len(clean_num) <= 18:
                otp = extract_otp_code(msg_val)
                if otp and len(msg_val) > 4:
                    if not cli_val:
                        cli_val = detect_service(msg_val) or ""
                    received_ts = _parse_row_timestamp(row_val)
                    results.append({"number": clean_num, "message": msg_val, "otp": otp, "cli": cli_val, "received_ts": received_ts})

        if pay_i >= 0 and _skipped_zero:
            print(f"[CPT] '{p.get('name')}': payout col #{pay_i + 1} — skipped {_skipped_zero} zero-payout row(s), kept {len(results)}")

    else:
        tables = soup.find_all('table')
        for table in tables:
            rows = table.find_all('tr')
            if not rows:
                continue

            final_n_idx = n_idx_cfg if n_idx_cfg is not None else 0
            final_m_idx = m_idx_cfg if m_idx_cfg is not None else 3
            final_c_idx = -1

            # Auto-detect from header row
            header_cells = rows[0].find_all(['th', 'td'])
            for i, cell in enumerate(header_cells):
                c_text = cell.get_text(strip=True).lower()
                if n_idx_cfg is None and any(w in c_text for w in [n_col_name] + _N_WORDS):
                    final_n_idx = i
                if m_idx_cfg is None and any(w in c_text for w in [m_col_name] + _M_WORDS):
                    final_m_idx = i
                if any(w in c_text for w in _C_WORDS):
                    final_c_idx = i

            for row in rows:
                cols = row.find_all(['td', 'th'])
                if all(c.name == 'th' for c in cols):
                    continue
                if len(cols) <= max(final_n_idx, final_m_idx):
                    continue

                num_text = cols[final_n_idx].get_text(separator=" ", strip=True)
                msg_text = cols[final_m_idx].get_text(separator=" ", strip=True)
                cli_val = ""
                if 0 <= final_c_idx < len(cols):
                    raw_c = cols[final_c_idx].get_text(strip=True)
                    if raw_c and not re.match(r'^\+?[\d\s\-]+$', raw_c):
                        cli_val = raw_c

                clean_num = re.sub(r'\D', '', num_text)
                if clean_num and 5 <= len(clean_num) <= 18:
                    otp = extract_otp_code(msg_text)
                    if otp and len(msg_text) > 4:
                        if not cli_val:
                            cli_val = detect_service(msg_text) or ""
                        row_cells = [c.get_text(separator=" ", strip=True) for c in cols]
                        received_ts = _parse_row_timestamp(row_cells)
                        results.append({"number": clean_num, "message": msg_text, "otp": otp, "cli": cli_val, "received_ts": received_ts})

    return results, html_text

# Track active number sessions to expire them automatically
user_active_sessions = {}

# ==========================================
# Bulk Number System Helpers & Persistence
# ==========================================
bulk_sessions = {}
bulk_sessions_lock = threading.Lock()
_bulk_route_map = {}


def _bulk_svc_hash(service: str) -> str:
    h = hashlib.md5(f"SVC||{service}".encode("utf-8", errors="ignore")).hexdigest()[:10]
    _bulk_route_map[f"s:{h}"] = service
    return h


def _bulk_cnt_hash(service: str, country: str) -> str:
    h = hashlib.md5(f"CNT||{service}||{country}".encode("utf-8", errors="ignore")).hexdigest()[:10]
    _bulk_route_map[f"c:{h}"] = (service, country)
    return h


def _resolve_bulk_service(svc_h: str):
    if f"s:{svc_h}" in _bulk_route_map:
        return _bulk_route_map[f"s:{svc_h}"]
    local_srvs = {b["service"] for b in number_batches.values() if b.get("numbers")}
    all_s = (
        local_srvs
        | set(bot_settings.get("voltx_services", {}).keys())
        | set(bot_settings.get("stex_services", {}).keys())
        | set(bot_settings.get("ivasms_services", {}).keys())
        | set(bot_settings.get("mknetwork_services", {}).keys())
    )
    for s in all_s:
        if _bulk_svc_hash(s) == svc_h:
            return s
    return None


def _resolve_bulk_country(cnt_h: str):
    if f"c:{cnt_h}" in _bulk_route_map:
        return _bulk_route_map[f"c:{cnt_h}"]
    for b in number_batches.values():
        s, c = b.get("service", ""), b.get("country", "")
        if s and c and _bulk_cnt_hash(s, c) == cnt_h:
            return (s, c)
    for src_key in ("voltx_services", "stex_services", "ivasms_services", "mknetwork_services"):
        for s, cmap in bot_settings.get(src_key, {}).items():
            for c in cmap.keys():
                if _bulk_cnt_hash(s, c) == cnt_h:
                    return (s, c)
    return (None, None)


def _bulk_save_session(sess: dict):
    import json as _json
    try:
        with db_lock:
            conn = get_db_conn()
            conn.execute(
                """INSERT INTO bulk_sessions
                   (bulk_id, user_id, service, country, numbers_json, otps_json, rate, created_at, expires_at)
                   VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(bulk_id) DO UPDATE SET
                     numbers_json=excluded.numbers_json,
                     otps_json=excluded.otps_json,
                     expires_at=excluded.expires_at""",
                (
                    sess["bulk_id"],
                    int(sess["user_id"]),
                    str(sess["service"]),
                    str(sess["country"]),
                    _json.dumps(sess.get("numbers", [])),
                    _json.dumps(sess.get("otps", [])),
                    float(sess.get("rate", 0.0)),
                    float(sess.get("created_at", time.time())),
                    float(sess.get("expires_at", time.time() + 3600)),
                ),
            )
            conn.commit()
            conn.close()
    except Exception as _e:
        print(f"[BULK] DB save error: {_e}")


def _load_bulk_sessions():
    import json as _json
    try:
        cutoff = time.time() - 86400  # Keep last 24h for DOWNLOAD OTP
        with db_lock:
            conn = get_db_conn()
            rows = conn.execute(
                "SELECT bulk_id, user_id, service, country, numbers_json, otps_json, rate, created_at, expires_at "
                "FROM bulk_sessions WHERE created_at >= ?",
                (cutoff,),
            ).fetchall()
            conn.close()
        with bulk_sessions_lock:
            for r in rows:
                try:
                    nums = _json.loads(r[4]) if r[4] else []
                    otps = _json.loads(r[5]) if r[5] else []
                except Exception:
                    nums, otps = [], []
                bulk_sessions[r[0]] = {
                    "bulk_id": r[0],
                    "user_id": int(r[1]),
                    "service": r[2],
                    "country": r[3],
                    "numbers": nums,
                    "otps": otps,
                    "rate": float(r[6] or 0.0),
                    "created_at": float(r[7] or 0.0),
                    "expires_at": float(r[8] or 0.0),
                }
        if rows:
            print(f"✅ Restored {len(rows)} bulk session(s) from DB")
    except Exception as _e:
        print(f"[BULK] DB load error: {_e}")


def _bulk_get_limits(uid: int):
    min_q = max(1, int(bot_settings.get("bulk_min", 10) or 10))
    base_max = max(min_q, int(bot_settings.get("bulk_max", 50) or 50))
    user_limits = bot_settings.get("bulk_user_limits", {})
    custom_max = user_limits.get(str(uid))
    if custom_max is not None:
        try:
            max_q = max(min_q, int(custom_max))
        except (TypeError, ValueError):
            max_q = base_max
    else:
        max_q = base_max
    return min_q, max_q


def _bulk_rate_texts(service: str, country: str):
    rate_internal = _get_batch_price(service, country)
    try:
        converted = float(rate_internal) * _bdt_rate()
    except (TypeError, ValueError):
        converted = 0.0
    if converted <= 0:
        num_str = "0"
    else:
        num_str = f"{converted:.4f}".rstrip("0").rstrip(".")
        if not num_str:
            num_str = "0"
    return f"{num_str}৳", f"{num_str} ৳"


def _bulk_country_flag_char(country: str) -> str:
    c_str = str(country or "").strip()
    c_upper = c_str.upper()
    flags_db = bot_settings.get("premium_flags", {})
    parts = c_str.rsplit(" ", 1)
    base_code = parts[0] if len(parts) == 2 and parts[1].isdigit() else c_str

    for fc, fd in flags_db.items():
        iso = fd.get("iso", "").upper()
        name = fd.get("name", "").upper()
        if (
            fc == c_str
            or _country_code_matches(c_str, iso, name)
            or (base_code != c_str and (fc == base_code or _country_code_matches(base_code, iso, name)))
        ):
            return fd.get("char", "🌐")

    # Word-level / alias lookup (e.g. "UK FRESH NUMBER MB-04", "GERMANY NX", "ITALY NXR")
    alias_check = c_upper
    if re.search(r'\bUK\b', alias_check):
        for fc, fd in flags_db.items():
            if fd.get("iso", "").upper() in ("GB", "UK"):
                return fd.get("char", "🇬🇧")
        return "🇬🇧"
    if re.search(r'\bUSA\b|\bUS\b', alias_check):
        for fc, fd in flags_db.items():
            if fd.get("iso", "").upper() == "US":
                return fd.get("char", "🇺🇸")
        return "🇺🇸"
    best_match = None
    best_len = 0
    for fc, fd in flags_db.items():
        fname = fd.get("name", "").upper()
        if fname and len(fname) > best_len and (fname in alias_check or alias_check.startswith(fname)):
            best_len = len(fname)
            best_match = fd.get("char", "🌐")
    if best_match:
        return best_match
    return "🌐"


def _bulk_admin_contact_html() -> str:
    custom = (bot_settings.get("bulk_admin_contact", "") or "").strip()
    if custom:
        if custom.startswith("@") or custom.startswith("http"):
            return html.escape(custom)
        return f"<a href='tg://user?id={OWNER_ID}'>{html.escape(custom)}</a>"
    u = get_user(OWNER_ID)
    owner_name = (u.get("first_name") or u.get("username") or "").strip()
    if owner_name:
        return f"<a href='tg://user?id={OWNER_ID}'>{html.escape(owner_name)}</a>"
    sup = (bot_settings.get("support_link", "") or "").strip()
    if sup.startswith("https://t.me/") and not sup.startswith("https://t.me/+"):
        return "@" + html.escape(sup.split("https://t.me/", 1)[1].strip("/"))
    return f"<a href='tg://user?id={OWNER_ID}'>Admin</a>"


def _build_bulk_service_ui():
    local_srvs = {b["service"] for b in number_batches.values() if b.get("numbers")}
    voltx_srvs = set(bot_settings.get("voltx_services", {}).keys())
    stex_srvs = set(bot_settings.get("stex_services", {}).keys())
    ivasms_srvs = set(bot_settings.get("ivasms_services", {}).keys())
    mk_srvs = set(bot_settings.get("mknetwork_services", {}).keys())
    all_services = local_srvs | voltx_srvs | stex_srvs | ivasms_srvs | mk_srvs
    all_services = {s for s in all_services if _service_visible_to_users(s)}

    if not all_services:
        return (
            render_body_text("❌ <b>No services currently available for Bulk Number!</b>"),
            {"inline_keyboard": [[{"text": "❌ CLOSE", "callback_data": "close_msg", "style": "danger"}]]},
        )
    txt = render_body_text("📁 <b>BULK NUMBER — SELECT SERVICE</b>")
    kb = []
    for s in sorted(all_services):
        svc_h = _bulk_svc_hash(s)
        lbl = _svc_display_name(s).upper()
        kb.append([_svc_btn(s, f"bulk_svc_{svc_h}", "primary", label_override=lbl)])
    kb.append([{"text": "❌ CLOSE", "callback_data": "close_msg", "style": "danger"}])
    return txt, {"inline_keyboard": kb}


def _build_bulk_country_ui(service: str):
    local_cnts = {b["country"] for b in number_batches.values() if b.get("service") == service and b.get("numbers")}
    voltx_cnts = set(bot_settings.get("voltx_services", {}).get(service, {}).keys())
    stex_cnts = set(bot_settings.get("stex_services", {}).get(service, {}).keys())
    ivasms_cnts = set(bot_settings.get("ivasms_services", {}).get(service, {}).keys())
    mk_cnts = set(bot_settings.get("mknetwork_services", {}).get(service, {}).keys())
    all_countries = {
        c for c in (local_cnts | voltx_cnts | stex_cnts | ivasms_cnts | mk_cnts)
        if not is_country_locked(service, c)
    }
    svc_upper = _svc_display_name(service).upper()
    if not all_countries:
        return (
            render_body_text(f"🌐 <b>BULK ({html.escape(svc_upper)}) — SELECT COUNTRY</b>\n\n❌ No countries available right now."),
            {"inline_keyboard": [[{"text": "⬅️ BACK", "callback_data": "bulk_menu", "style": "danger"}]]},
        )
    txt = render_body_text(f"🌐 <b>BULK ({html.escape(svc_upper)}) — SELECT COUNTRY</b>")
    kb = []
    for c in sorted(all_countries):
        flag_char = _bulk_country_flag_char(c)
        c_stock = sum(
            len(b["numbers"])
            for b in number_batches.values()
            if b.get("service") == service and b.get("country") == c and b.get("numbers")
        )
        rate_compact, _ = _bulk_rate_texts(service, c)
        c_disp = str(c).upper()
        cnt_h = _bulk_cnt_hash(service, c)
        if c_stock > 0:
            btn_lbl = f"{flag_char} {c_disp} - {rate_compact} ({c_stock})"
        else:
            btn_lbl = f"{flag_char} {c_disp} - {rate_compact}"
        kb.append([{"text": btn_lbl, "callback_data": f"bulk_cnt_{cnt_h}", "style": "success"}])
    kb.append([{"text": "⬅️ BACK", "callback_data": "bulk_menu", "style": "danger"}])
    return txt, {"inline_keyboard": kb}


def _build_bulk_qty_ui(uid: int, service: str, country: str):
    svc_upper = _svc_display_name(service).upper()
    country_upper = str(country).upper()
    c_stock = sum(
        len(b["numbers"])
        for b in number_batches.values()
        if b.get("service") == service and b.get("country") == country and b.get("numbers")
    )
    _, rate_spaced = _bulk_rate_texts(service, country)
    min_q, max_q = _bulk_get_limits(uid)
    admin_html = _bulk_admin_contact_html()
    stock_line = f"{c_stock} Numbers" if c_stock > 0 else "API Live Pool"

    txt = render_body_text(
        f"📁 <b>BULK: {html.escape(country_upper)} ({html.escape(svc_upper)})</b>\n"
        f"1️⃣ <b>Available Stock:</b> {stock_line}\n"
        f"💰 <b>আপনার OTP রেট:</b> {rate_spaced} / OTP\n"
        f"👤 <i>যাদের PC টুলস আছে তারা নাম্বার লিমিট বাড়াতে এডমিনের সাথে যোগাযোগ করুন। এডমিন:</i> {admin_html}\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"👉 কতটি নম্বরের TXT ফাইল নিতে চান ({min_q}-{max_q})?"
    )

    svc_h = _bulk_svc_hash(service)
    cnt_h = _bulk_cnt_hash(service, country)
    if max_q <= 50:
        presets = [q for q in (10, 20, 30, 40, 50) if min_q <= q <= max_q]
        if not presets:
            presets = [min_q, max_q] if min_q != max_q else [min_q]
    else:
        step = max(1, (max_q - min_q) // 4)
        presets = sorted(list({min_q, min_q + step, min_q + step * 2, min_q + step * 3, max_q}))[:5]

    kb = []
    row1 = []
    row2 = []
    for idx, q in enumerate(presets):
        if idx == 0 or idx == 1:
            st = "success"
        elif idx == len(presets) - 1 and len(presets) >= 4:
            st = "danger"
        else:
            st = "primary"
        btn = {"text": f"🆕 {q}", "callback_data": f"bulk_gen_{cnt_h}_{q}", "style": st}
        if idx < 3:
            row1.append(btn)
        else:
            row2.append(btn)
    if row1:
        kb.append(row1)
    if row2:
        kb.append(row2)
    kb.append([{"text": f"🆔 CUSTOM ({min_q}-{max_q})", "callback_data": f"bulk_cust_{cnt_h}", "style": "primary"}])
    kb.append([{"text": "⬅️ BACK", "callback_data": f"bulk_svc_{svc_h}", "style": "danger"}])
    return txt, {"inline_keyboard": kb}


def _parallel_fetch_api_numbers(fetch_one_fn, range_key_pairs, target_count: int, max_workers: int = 8):
    """Fetch up to target_count numbers concurrently across range/key pairs so
    Get Number and Bulk Number finish in 1-2 waves instead of serial 1-by-1 HTTP waits."""
    nums = []
    seen = set()
    if not range_key_pairs or target_count <= 0:
        return nums
    pairs = list(range_key_pairs)
    random.shuffle(pairs)
    workers = min(max_workers, max(1, target_count))
    if workers <= 1:
        # Fast path for single number: try sequentially with short timeout
        max_att = min(len(pairs), 6)
        for idx in range(max_att):
            fn = fetch_one_fn(*pairs[idx])
            if fn and fn not in seen:
                seen.add(fn)
                nums.append(fn)
                break
        return nums

    from concurrent.futures import ThreadPoolExecutor, as_completed
    max_waves = max(4, (target_count // workers) + 3)
    pair_cursor = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for _wave in range(max_waves):
            need = target_count - len(nums)
            if need <= 0:
                break
            batch_size = min(need + (2 if need > 1 else 0), workers * 2)
            futs = []
            for _ in range(batch_size):
                p = pairs[pair_cursor % len(pairs)]
                pair_cursor += 1
                futs.append(pool.submit(fetch_one_fn, *p))
            got_in_wave = 0
            for fut in as_completed(futs):
                try:
                    fn = fut.result()
                except Exception:
                    fn = None
                if fn and fn not in seen:
                    seen.add(fn)
                    nums.append(fn)
                    got_in_wave += 1
                    if len(nums) >= target_count:
                        break
            if got_in_wave == 0:
                break
    return nums[:target_count]


def _pull_bulk_numbers(chat_id: int, service: str, country: str, qty: int):
    """Pull `qty` numbers atomically from local stock or API panels (Voltx/STEX/iVASMS/MK Network)."""
    fetched = []
    with number_batches_lock:
        avail = []
        for b_id, b_data in number_batches.items():
            if b_data.get("service") == service and b_data.get("country") == country:
                for idx, n_obj in enumerate(b_data.get("numbers", [])):
                    if not n_obj.get("exhausted") and chat_id not in n_obj.get("used_by", []):
                        avail.append((b_id, idx))
        if avail:
            random.shuffle(avail)
            to_del = []
            affected = set()
            for b_id, idx in avail:
                if len(fetched) >= qty:
                    break
                if b_id not in number_batches or idx >= len(number_batches[b_id]["numbers"]):
                    continue
                n_obj = number_batches[b_id]["numbers"][idx]
                fetched.append(n_obj["num"])
                used_numbers_list.append({
                    "num": n_obj.get("num"),
                    "service": number_batches[b_id].get("service"),
                    "country": number_batches[b_id].get("country"),
                })
                to_del.append((b_id, idx))
                affected.add(b_id)
            for b_id, idx in sorted(to_del, key=lambda x: x[1], reverse=True):
                if b_id in number_batches and idx < len(number_batches[b_id]["numbers"]):
                    del number_batches[b_id]["numbers"][idx]
            for b_id in list(affected):
                if b_id in number_batches and not number_batches[b_id].get("numbers"):
                    b = number_batches.pop(b_id)
                    _fs_remove_file_for(b.get("service", "UNKNOWN"), b.get("country", "UNKNOWN"))
                    affected.discard(b_id)
        else:
            affected = set()

    if fetched:
        save_db()
        if affected:
            _aff_copy = list(affected)
            threading.Thread(target=lambda: [_fs_sync_batch(bid) for bid in _aff_copy], daemon=True).start()
        return fetched

    # Parallel API fallback (Voltx -> STEX -> iVASMS -> MK Network)
    def _api_bulk(base_url, api_keys, srv_data, assigned_dict):
        if not (srv_data and api_keys):
            return []
        pairs = [(r, k) for r in srv_data for k in api_keys]
        def _one(t_range, api_key):
            try:
                res = _get_session().post(f"{base_url}/getnum", headers={"mauthapi": api_key}, json={"rid": t_range}, timeout=7)
                rd = res.json()
                if rd.get("meta", {}).get("code") == 200 and "data" in rd:
                    fn = str(rd["data"].get("full_number") or rd["data"].get("no_plus_number") or "").replace("+", "").strip()
                    if fn:
                        assigned_dict[fn] = chat_id
                        return fn
            except Exception:
                pass
            return None
        return _parallel_fetch_api_numbers(_one, pairs, qty, max_workers=8)

    v_srv = bot_settings.get("voltx_services", {}).get(service, {}).get(country)
    v_keys = bot_settings.get("voltx_keys", [])
    fetched = _api_bulk(VOLTX_BASE_URL, v_keys, v_srv, voltx_assigned_numbers)

    if not fetched:
        s_srv = bot_settings.get("stex_services", {}).get(service, {}).get(country)
        s_keys = bot_settings.get("stex_keys", [])
        fetched = _api_bulk(STEX_BASE_URL, s_keys, s_srv, stex_assigned_numbers)

    if not fetched:
        i_srv = bot_settings.get("ivasms_services", {}).get(service, {}).get(country)
        i_keys = bot_settings.get("ivasms_keys", [])
        if i_srv and i_keys:
            busy = {re.sub(r'[^\d]', '', str(n)) for sdata in list(user_active_sessions.values()) for n in sdata.get("nums", [])}
            for target_range in i_srv:
                if len(fetched) >= qty:
                    break
                for api_key in i_keys:
                    if len(fetched) >= qty:
                        break
                    try:
                        params = {"per_page": 100}
                        rng_clean = str(target_range).strip()
                        if rng_clean and rng_clean.upper() not in ("ALL", "*"):
                            params["range_name"] = rng_clean
                        st_code, resp_data = _ivasms_api_get(api_key, "numbers", params=params, timeout=8)
                        if st_code == 200 and resp_data.get("success") and resp_data.get("data"):
                            pool = [re.sub(r'[^\d]', '', str(it.get("number", ""))) for it in resp_data["data"] if it.get("number")]
                            free = [n for n in pool if n and n not in busy and n not in fetched]
                            rest = [n for n in pool if n and n not in free and n not in fetched]
                            random.shuffle(free)
                            for fn in (free + rest):
                                if len(fetched) >= qty:
                                    break
                                fetched.append(fn)
                                ivasms_assigned_numbers[fn] = chat_id
                    except Exception:
                        continue

    if not fetched:
        mk_srv = bot_settings.get("mknetwork_services", {}).get(service, {}).get(country)
        mk_keys = bot_settings.get("mknetwork_keys", [])
        if mk_srv and mk_keys:
            pairs = [(r, k) for r in mk_srv for k in mk_keys]
            def _mk_one(t_range, api_key):
                try:
                    return _mknetwork_reserve_number(api_key, t_range, chat_id, service=service, country=country, timeout=7)
                except Exception:
                    return None
            fetched = _parallel_fetch_api_numbers(_mk_one, pairs, qty, max_workers=8)
    return fetched


def _execute_bulk_generation(chat_id: int, service: str, country: str, qty: int, msg_id_to_delete=None):
    global total_assigned_stats
    if not bot_settings.get("bulk_enabled", True):
        send_message(chat_id, render_body_text("🚫 <b>Bulk Number system is currently disabled by admin.</b>"))
        return False

    min_q, max_q = _bulk_get_limits(chat_id)
    if qty < min_q or qty > max_q:
        send_message(chat_id, render_body_text(f"❌ Please select a quantity between <b>{min_q}</b> and <b>{max_q}</b>."))
        return False

    now = time.time()
    cd = int(bot_settings.get("cooldown", 10) or 0)
    if cd > 0 and (now - user_cooldowns.get(chat_id, 0) < cd):
        wait_s = max(1, int(cd - (now - user_cooldowns.get(chat_id, 0))))
        send_message(chat_id, render_body_text(f"⌛ Please wait <b>{wait_s}s</b> before requesting again."))
        return False

    nums = _pull_bulk_numbers(chat_id, service, country, qty)
    if not nums:
        send_message(chat_id, render_body_text("❌ <b>Not enough numbers in stock!</b> Please try a smaller quantity or another country."))
        return False

    user_cooldowns[chat_id] = now
    total_assigned_stats += len(nums)

    active_min = max(1, int(bot_settings.get("bulk_active_minutes", 60) or 60))
    rate_val = _get_batch_price(service, country)
    _, rate_spaced = _bulk_rate_texts(service, country)

    bulk_id = uuid.uuid4().hex[:10]
    sess = {
        "bulk_id": bulk_id,
        "user_id": chat_id,
        "service": service,
        "country": country,
        "numbers": [re.sub(r'[^\d]', '', str(n)) or str(n) for n in nums],
        "otps": [],
        "rate": rate_val,
        "created_at": now,
        "expires_at": now + (active_min * 60),
    }
    with bulk_sessions_lock:
        bulk_sessions[bulk_id] = sess

    # Run DB persist, history log, and old-menu cleanup off the critical send path
    def _bulk_bg_cleanup():
        try:
            _bulk_save_session(sess)
        except Exception:
            pass
        try:
            at_log_number(chat_id, nums, service, country)
        except Exception:
            pass
        if msg_id_to_delete:
            try:
                delete_message(chat_id, msg_id_to_delete)
            except Exception:
                pass
    threading.Thread(target=_bulk_bg_cleanup, daemon=True).start()

    svc_upper = _svc_display_name(service).upper()
    country_upper = str(country).upper()
    safe_svc = re.sub(r'[^A-Za-z0-9_-]+', '_', svc_upper).strip('_') or "SERVICE"
    safe_cnt = re.sub(r'[^A-Za-z0-9 _-]+', '', country_upper).strip() or "COUNTRY"
    filename = f"{safe_svc}_{safe_cnt}_{len(nums)}.txt"

    lines = []
    for n in nums:
        s = str(n).strip()
        if s and not s.startswith("+"):
            s = f"+{s}"
        lines.append(s)
    txt_body = "\n".join(lines) + "\n"
    send_document(chat_id, filename, txt_body)

    summary_txt = render_body_text(
        f"✅ <b>BULK FILE GENERATED!</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"🌐 <b>Country:</b> {html.escape(country_upper)} ({html.escape(svc_upper)})\n"
        f"📁 <b>Total Numbers:</b> {len(nums)}\n"
        f"💰 <b>Rate:</b> {rate_spaced} / OTP\n"
        f"🕒 <b>Active Window:</b> {active_min} Minutes"
    )
    otp_url = str(bot_settings.get("otp_link") or "").strip()
    kb = [
        [{"text": "📂 DOWNLOAD OTP", "callback_data": f"bulk_dl_{bulk_id}", "style": "success"}],
    ]
    if otp_url.startswith(("http://", "https://", "tg://")):
        kb.append([{"text": "🔗 OTP GROUP", "url": otp_url, "style": "primary"}])
    kb.append([{"text": "❌ CLOSE", "callback_data": "close_msg", "style": "danger"}])
    send_message(chat_id, summary_txt, reply_markup={"inline_keyboard": kb})
    return True


def _build_bulk_admin_ui():
    enabled = bot_settings.get("bulk_enabled", True)
    min_q = int(bot_settings.get("bulk_min", 10) or 10)
    max_q = int(bot_settings.get("bulk_max", 50) or 50)
    win_m = int(bot_settings.get("bulk_active_minutes", 60) or 60)
    custom_cnt = len(bot_settings.get("bulk_user_limits", {}))
    adm_name = bot_settings.get("bulk_admin_contact", "") or "Auto (Owner)"
    txt = render_body_text(
        f"📁 <b>BULK NUMBER CONTROL</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"• Status: <b>{'🟢 ON' if enabled else '🔴 OFF'}</b>\n"
        f"• Min Qty: <b>{min_q}</b>\n"
        f"• Max Qty: <b>{max_q}</b>\n"
        f"• Active Window: <b>{win_m} min</b>\n"
        f"• Custom PC Limits: <b>{custom_cnt} user(s)</b>\n"
        f"• Admin Contact: <b>{html.escape(str(adm_name))}</b>"
    )
    kb = [
        [{"text": f"Bulk System: {'ON' if enabled else 'OFF'}", "callback_data": "toggle_bulk_on", "style": "success" if enabled else "danger"}],
        [
            {"text": f"Min Qty ({min_q})", "callback_data": "set_bulk_min", "style": "primary"},
            {"text": f"Max Qty ({max_q})", "callback_data": "set_bulk_max", "style": "primary"},
        ],
        [
            {"text": f"Window ({win_m}m)", "callback_data": "set_bulk_window", "style": "primary"},
            {"text": "PC User Limit", "callback_data": "set_bulk_user_limit", "style": "success"},
        ],
        [{"text": "Set Admin Name", "callback_data": "set_bulk_admin_name", "style": "primary"}],
        [{"text": "Back", "callback_data": "system_settings", "style": "danger"}],
    ]
    return txt, {"inline_keyboard": kb}



def load_db():
    global bot_settings, total_uploaded_stats, total_assigned_stats, pending_withdrawals, number_batches
    import json as _json
    # ── Load all bot_settings from DB ──────────────────────────────────────
    with db_lock:
        conn = get_db_conn()
        rows = conn.execute("SELECT key, value FROM bot_settings_store").fetchall()
        conn.close()
    RESERVED = {"__stats__", "__number_batches__"}
    # NOTE: premium_flags/premium_apps used to be force-skipped here (and in
    # save_local_db's SKIP set below) on the assumption they're static
    # code-only defaults. They aren't — the "Add Single Emoji" admin flow and
    # the bulk .txt upload both write directly into these dicts at runtime.
    # Skipping them meant every admin-added emoji (flags or apps) was silently
    # wiped back to the hardcoded defaults on the next restart. Now persisted
    # like every other setting; the hardcoded literals above still act as the
    # first-run default before any DB row exists.
    PROTECTED_DEFAULTS = set()
    for key, val in rows:
        if key in RESERVED or key in PROTECTED_DEFAULTS:
            continue
        try:
            bot_settings[key] = _json.loads(val)
        except Exception:
            bot_settings[key] = val
    # ── Load number_batches (uploaded numbers survive restarts) ─────────────
    with db_lock:
        conn = get_db_conn()
        nb_row = conn.execute("SELECT value FROM bot_settings_store WHERE key='__number_batches__'").fetchone()
        conn.close()
    if nb_row:
        try:
            loaded_batches = _json.loads(nb_row[0])
            if isinstance(loaded_batches, dict):
                number_batches = loaded_batches
                print(f"✅ Loaded {len(number_batches)} number batch(es) from DB")
        except Exception:
            pass
    # ── Restore user_active_sessions (so Add CC / Change Number work after restart) ──
    with db_lock:
        conn = get_db_conn()
        ses_row = conn.execute("SELECT value FROM bot_settings_store WHERE key='__user_sessions__'").fetchone()
        conn.close()
    if ses_row:
        try:
            loaded_sessions = _json.loads(ses_row[0])
            if isinstance(loaded_sessions, dict):
                # JSON keys are always strings; restore as int chat_ids
                user_active_sessions.update({int(k): v for k, v in loaded_sessions.items()})
                print(f"✅ Restored {len(user_active_sessions)} active user session(s) from DB")
        except Exception:
            pass
    # ── Restore recent_traffic so OTP history survives restarts ────────────────
    with db_lock:
        conn = get_db_conn()
        rt_row = conn.execute("SELECT value FROM bot_settings_store WHERE key='__recent_traffic__'").fetchone()
        conn.close()
    if rt_row:
        try:
            loaded_traffic = _json.loads(rt_row[0])
            if isinstance(loaded_traffic, list):
                _tw_sec = bot_settings.get("traffic_window", 60) * 60
                _now = time.time()
                for entry in loaded_traffic:
                    if isinstance(entry, dict) and _now - entry.get("time", 0) <= _tw_sec:
                        recent_traffic.append(entry)
                print(f"✅ Restored {len(recent_traffic)} traffic entry/entries from DB")
        except Exception:
            pass
    # ── Restore bulk_sessions from SQLite ──
    _load_bulk_sessions()
    # ── Restore any stock backed up in numbers/*.txt (survives even a DB reset) ──
    load_numbers_from_folder()
    # Always ensure OWNER_ID is in admins list after loading
    if OWNER_ID not in bot_settings.get("admins", []):
        bot_settings.setdefault("admins", []).insert(0, OWNER_ID)
    # ── Load stats ─────────────────────────────────────────────────────────
    with db_lock:
        conn = get_db_conn()
        stats_row = conn.execute("SELECT value FROM bot_settings_store WHERE key='__stats__'").fetchone()
        # ── Reload pending withdrawals from DB ──────────────────────────────
        pending_rows = conn.execute(
            "SELECT id, user_id, amount, method, account, request_id, COALESCE(fee,0) "
            "FROM withdrawals WHERE status='pending'"
        ).fetchall()
        conn.close()
    if stats_row:
        try:
            parsed = _json.loads(stats_row[0])
            total_uploaded_stats = parsed.get("uploaded", 0)
            total_assigned_stats = parsed.get("assigned", 0)
        except Exception:
            pass
    for row in pending_rows:
        db_id, uid, amt, method, account, stored_req_id, _fee_db = row
        req_id = stored_req_id or f"DB_{db_id}"
        pending_withdrawals[req_id] = {
            "user_id": uid, "amount": amt,
            "method": method, "number": account,
            "full_name": "", "db_id": db_id, "fee": _fee_db or 0
        }
    print("✅ SQLite DB Loaded!")

def save_local_db():
    import json as _json
    # Serialize JSON snapshots OUTSIDE db_lock so concurrent reads (get_user,
    # is_user_banned, Get Number, Bulk Number) never stall waiting on JSON dumps!
    rows_to_upsert = []
    for k, v in list(bot_settings.items()):
        try:
            serialised = _json.dumps(v)
            rows_to_upsert.append((k, serialised, serialised))
        except Exception:
            pass
    try:
        with number_batches_lock:
            nb_json = _json.dumps(number_batches)
        rows_to_upsert.append(("__number_batches__", nb_json, nb_json))
    except Exception:
        pass
    try:
        ses_json = _json.dumps({str(k): v for k, v in list(user_active_sessions.items())})
        rows_to_upsert.append(("__user_sessions__", ses_json, ses_json))
    except Exception:
        pass
    try:
        st_json = _json.dumps({"uploaded": total_uploaded_stats, "assigned": total_assigned_stats})
        rows_to_upsert.append(("__stats__", st_json, st_json))
    except Exception:
        pass
    try:
        _tw_sec = bot_settings.get("traffic_window", 60) * 60
        _now = time.time()
        rt_snapshot = [e for e in list(recent_traffic) if _now - e.get("time", 0) <= _tw_sec]
        rt_json = _json.dumps(rt_snapshot)
        rows_to_upsert.append(("__recent_traffic__", rt_json, rt_json))
    except Exception:
        pass

    with db_lock:
        conn = get_db_conn()
        if rows_to_upsert:
            conn.executemany(
                "INSERT INTO bot_settings_store (key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=?",
                rows_to_upsert,
            )
        conn.commit()
        conn.close()

    # Write users.txt for backup/export
    try:
        with db_lock:
            conn2 = get_db_conn()
            user_rows = conn2.execute("SELECT user_id, username, first_name FROM users").fetchall()
            conn2.close()
        os.makedirs("data", exist_ok=True)
        with open("data/users.txt", "w", encoding="utf-8") as uf:
            uf.write("user_id|username|first_name\n")
            for row in user_rows:
                uid2, uname2, fname2 = row[0], row[1] or "", row[2] or ""
                uf.write(f"{uid2}|{uname2}|{fname2}\n")
    except Exception:
        pass

_save_db_running = threading.Event()
_save_db_dirty = threading.Event()

def save_db():
    """Fire-and-forget DB save with short coalescing & dirty-retry so concurrent mutations are fast and never lost."""
    _save_db_dirty.set()
    if _save_db_running.is_set():
        return  # active saver will loop and pick up _save_db_dirty
    _save_db_running.set()
    def _run():
        try:
            while True:
                _save_db_dirty.clear()
                save_local_db()
                if _firebase_sync is not None and _firebase_sync.enabled:
                    _firebase_sync.mark_dirty()
                if not _save_db_dirty.is_set():
                    break
                time.sleep(0.4)
        finally:
            _save_db_running.clear()
            if _save_db_dirty.is_set():
                save_db()
    threading.Thread(target=_run, daemon=True, name="save-db").start()

def _fs_sanitize(s):
    """Turn a service/country label into a safe lowercase filename fragment."""
    s = re.sub(r'[^a-z0-9]+', '_', str(s or "unknown").strip().lower())
    return s.strip('_') or "unknown"

def _fs_batch_id(service, country):
    """Deterministic batch id so every upload for the same service+country
    merges into ONE local backup file instead of scattering across many."""
    return f"fs_{_fs_sanitize(country)}_{_fs_sanitize(service)}"

def _fs_file_path(service, country):
    return os.path.join(NUMBERS_DIR, f"{_fs_sanitize(country)}_{_fs_sanitize(service)}.txt")

_fs_sync_pending = set()
_fs_sync_lock = threading.Lock()
_fs_sync_running = threading.Event()

def _fs_sync_batch_now(batch_id):
    """Actual disk write for one batch's numbers/*.txt mirror."""
    b = number_batches.get(batch_id)
    try:
        if not b:
            return
        service, country = b.get("service", "UNKNOWN"), b.get("country", "UNKNOWN")
        path = _fs_file_path(service, country)
        with number_batches_lock:
            b_cur = number_batches.get(batch_id)
            nums = [str(n.get("num", "")) for n in (b_cur.get("numbers", []) if b_cur else []) if n.get("num")]
        if nums:
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(nums) + "\n")
        elif os.path.exists(path):
            os.remove(path)
    except Exception:
        pass

def _fs_sync_batch(batch_id):
    """Non-blocking coalesced mirror write so Get Number / Change Number never wait on disk I/O."""
    if not batch_id:
        return
    with _fs_sync_lock:
        _fs_sync_pending.add(batch_id)
    if _fs_sync_running.is_set():
        return
    _fs_sync_running.set()
    def _flush_loop():
        try:
            while True:
                time.sleep(0.25)
                with _fs_sync_lock:
                    if not _fs_sync_pending:
                        break
                    todo = list(_fs_sync_pending)
                    _fs_sync_pending.clear()
                for bid in todo:
                    _fs_sync_batch_now(bid)
        finally:
            _fs_sync_running.clear()
            with _fs_sync_lock:
                has_more = bool(_fs_sync_pending)
            if has_more:
                _fs_sync_batch(next(iter(_fs_sync_pending), None))
    threading.Thread(target=_flush_loop, daemon=True, name="fs-sync").start()

def _fs_remove_file_for(service, country):
    try:
        path = _fs_file_path(service, country)
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass

def load_numbers_from_folder():
    """On startup, restore any stock found in numbers/*.txt that isn't
    already loaded from the DB (e.g. DB was wiped/reset). Files are named
    <country>_<service>.txt and use the same deterministic fs_ batch id, so
    re-running this is always safe/idempotent."""
    restored_files = 0
    try:
        for fname in os.listdir(NUMBERS_DIR):
            if not fname.endswith(".txt"):
                continue
            fpath = os.path.join(NUMBERS_DIR, fname)
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    file_nums = [line.strip() for line in f if line.strip()]
            except Exception:
                continue
            if not file_nums:
                continue
            # Find any existing batch (fs_-based or legacy) already covering
            # this exact file so we don't duplicate numbers already in DB.
            existing_nums_all = set()
            for b in number_batches.values():
                for n in b.get("numbers", []):
                    existing_nums_all.add(str(n.get("num", "")).replace("+", "").replace(" ", "").replace("-", "").strip())
            base = fname[:-4]
            # base is "<country>_<service>" (both sanitized) — recover a
            # best-effort display service/country by matching sanitized parts
            # against premium_apps/premium_flags, falling back to raw text.
            service_guess, country_guess = "UNKNOWN", "UNKNOWN"
            for app_key, app_data in bot_settings.get("premium_apps", {}).items():
                if _fs_sanitize(app_key) and base.endswith("_" + _fs_sanitize(app_key)):
                    service_guess = app_key
                    country_guess = base[: -(len(_fs_sanitize(app_key)) + 1)]
                    break
            if service_guess == "UNKNOWN":
                # Fall back: split on last underscore
                if "_" in base:
                    country_guess, service_guess = base.rsplit("_", 1)
                else:
                    service_guess = base
            new_nums = [n for n in file_nums if n.replace("+", "").replace(" ", "").replace("-", "").strip() not in existing_nums_all]
            if not new_nums:
                continue
            b_id = _fs_batch_id(service_guess, country_guess)
            with number_batches_lock:
                if b_id in number_batches:
                    number_batches[b_id]["numbers"].extend({"num": n, "shares": 0, "used_by": []} for n in new_nums)
                else:
                    number_batches[b_id] = {
                        "filename": fname, "service": service_guess, "country": country_guess,
                        "numbers": [{"num": n, "shares": 0, "used_by": []} for n in new_nums]
                    }
            restored_files += 1
        if restored_files:
            print(f"✅ Restored stock from {restored_files} local numbers/*.txt file(s)")
    except Exception as e:
        print(f"⚠️ load_numbers_from_folder error: {e}")

def _numbers_match(a, b):
    """
    True if `a` and `b` are the SAME phone number, allowing for one side
    missing its country code (a common formatting inconsistency between the
    number-stock list and the OTP panel's own record of the number).

    This intentionally does NOT use a blind "last 8 digits match" check.
    At high concurrency (thousands of numbers active at once) a bare
    last-8-digit comparison collides by pure chance between two totally
    different numbers (birthday-paradox math: with ~10k concurrent numbers
    sharing an 8-digit suffix space of 10^8, a collision is likely, not
    rare) — that caused OTPs meant for one user's number to be delivered to
    a different user whose number merely happened to share the same last 8
    digits. Requiring the ENTIRE shorter number to match as a suffix, with
    only a small (<=4 digit) length gap reserved for a country code,
    removes that collision risk.
    """
    a = str(a).replace("+", "").replace(" ", "").replace("-", "").strip()
    b = str(b).replace("+", "").replace(" ", "").replace("-", "").strip()
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    diff = len(long_) - len(short)
    return len(short) >= 6 and 0 < diff <= 4 and long_.endswith(short)


def remove_number_after_otp(raw_num):
    """
    Called only when an OTP has actually been received for a number.
    Removes the matching number from stock (number_batches) and records it in
    used_numbers_list (with service/country) so it can be restocked later.
    Numbers that were merely assigned/shared to a user but never received an
    OTP are left untouched in stock.
    """
    clean_target = str(raw_num).replace("+", "").replace(" ", "").replace("-", "").strip()
    if not clean_target:
        return False
    for b_id, b_data in list(number_batches.items()):
        numbers = b_data.get("numbers", [])
        for idx, n_obj in enumerate(numbers):
            n_clean = str(n_obj.get("num", "")).replace("+", "").replace(" ", "").replace("-", "").strip()
            if _numbers_match(n_clean, clean_target):
                used_numbers_list.append({
                    "num": n_obj.get("num"),
                    "service": b_data.get("service"),
                    "country": b_data.get("country")
                })
                del numbers[idx]
                save_db()
                _fs_sync_batch(b_id)
                return True
    return False

class _TimestampedDict(dict):
    """dict subclass that auto-records a timestamp on every __setitem__ so
    housekeeping can evict stale entries without touching 60+ call sites."""
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._ts = {}
    def __setitem__(self, key, value):
        self._ts[key] = time.time()
        super().__setitem__(key, value)
    def __delitem__(self, key):
        self._ts.pop(key, None)
        super().__delitem__(key)
    def pop(self, key, *args):
        self._ts.pop(key, None)
        return super().pop(key, *args)
    def get_ts(self, key):
        return self._ts.get(key, 0)

user_states = _TimestampedDict()
temp_data = {}
user_cooldowns = {}

# --- Callback debounce (fixes "single click opens double menu") ---
# 4 dispatcher threads pull updates off the same queue concurrently. A fast
# double-tap (or a client resending a callback while the previous one is
# still animating) produces two callback_query updates with the SAME
# chat_id+data within a fraction of a second, and two threads can process
# them in parallel — some menu actions call send_message (a new message)
# rather than edit_message, so this visibly stacks two menus in the chat.
# Guard against it by dropping a repeat of the same (chat_id, data) that
# arrives within a short window of the first.
_recent_callbacks = {}
_recent_callbacks_lock = threading.Lock()
_CALLBACK_DEBOUNCE_SEC = 0.3

def _is_duplicate_callback(chat_id, data, message_id=None):
    now = time.time()
    # Include the message id.  The same callback data is intentionally reused
    # by refreshed menus and pagination buttons; debouncing only identical
    # clicks on the same message prevents a real click from being discarded.
    key = (chat_id, message_id, data)
    with _recent_callbacks_lock:
        last = _recent_callbacks.get(key, 0)
        _recent_callbacks[key] = now
        if now - last < _CALLBACK_DEBOUNCE_SEC:
            return True
        # Occasionally prune old entries so this dict doesn't grow forever.
        if len(_recent_callbacks) > 5000:
            cutoff = now - 60
            for k, v in list(_recent_callbacks.items()):
                if v < cutoff:
                    del _recent_callbacks[k]
    return False
pending_withdrawals = {}
daily_otps = {}  # {user_id: {"date": "YYYY-MM-DD", "count": N}}  ← kept for OTP Status panel
today_stats = {"date": "", "earned": 0.0, "by_service": {}}  # {service: {iso: count}} — reset each day

def lb_record_otp(user_id):
    """Persist one OTP for user_id into the daily_leaderboard DB table.
    This is the single source of truth for Today and Weekly leaderboards —
    it survives bot restarts unlike the in-memory daily_otps dict.
    Also mirrors the count into daily_otps for the OTP Status panel.
    """
    _today = datetime.now().strftime("%Y-%m-%d")
    # ── DB write ──────────────────────────────────────────────────────────
    try:
        with db_lock:
            _c = get_db_conn()
            _c.execute(
                """INSERT INTO daily_leaderboard (user_id, date, count)
                   VALUES (?, ?, 1)
                   ON CONFLICT(user_id, date) DO UPDATE SET count = count + 1""",
                (user_id, _today)
            )
            _c.commit()
            _c.close()
    except Exception as _e:
        print(f"[lb_record_otp] DB error: {_e}")
    # ── In-memory mirror (OTP Status panel uses this) ─────────────────────
    if daily_otps.get(user_id, {}).get("date") != _today:
        daily_otps[user_id] = {"date": _today, "count": 0}
    daily_otps[user_id]["count"] = daily_otps[user_id].get("count", 0) + 1

load_db()
_load_dedup_from_db()        # restore seen-OTP dedup from SQLite → prevents re-forwarding after restart
_load_retry_queue_from_db()  # restore any OTPs that failed delivery before last restart

def _load_daily_otps_from_db():
    """Load today's per-user OTP counts and today_stats from DB so OTP Status
    and Today leaderboard survive restarts."""
    global daily_otps, today_stats
    today_str = datetime.now().strftime("%Y-%m-%d")
    try:
        with db_lock:
            conn = get_db_conn()
            row_otps  = conn.execute("SELECT value FROM bot_settings_store WHERE key='daily_otps'").fetchone()
            row_stats = conn.execute("SELECT value FROM bot_settings_store WHERE key='today_stats'").fetchone()
            conn.close()

        if row_otps and row_otps[0]:
            data = json.loads(row_otps[0])
            cleaned = {int(uid): v for uid, v in data.items() if v.get("date") == today_str}
            daily_otps.update(cleaned)
            print(f"✅ daily_otps restored: {len(cleaned)} users for today")

        if row_stats and row_stats[0]:
            data = json.loads(row_stats[0])
            if data.get("date") == today_str:
                today_stats.update(data)
                print(f"✅ today_stats restored: earned={data.get('earned', 0):.4f}, services={len(data.get('by_service', {}))}")
    except Exception as e:
        print(f"[daily_otps load] error: {e}")

_load_daily_otps_from_db()

def _housekeeping_thread():
    """Runs every 30 minutes — cleans up all unbounded in-memory structures so
    the bot never degrades in speed after hours of uptime."""
    while True:
        time.sleep(300)    # every 5 min — was 1800 (30 min); long interval lets user_states,
                           # temp_data, user_cooldowns, daily_otps grow unboundedly between runs
        try:
            now = time.time()

            # 1. daily_otps — remove keys from previous days (they never auto-delete)
            today = datetime.now().strftime("%Y-%m-%d")
            stale_users = [uid for uid, v in list(daily_otps.items())
                           if v.get("date") != today]
            for uid in stale_users:
                daily_otps.pop(uid, None)

            # 2. otp_dedup SQLite table — delete rows older than 24 h
            cutoff = now - 86400
            try:
                conn = get_db_conn()
                deleted = conn.execute(
                    "DELETE FROM otp_dedup WHERE ts <= ?", (cutoff,)
                ).rowcount
                conn.commit()
                conn.close()
            except Exception:
                deleted = 0

            # 2b. otp_retry_queue — purge rows older than 24 h that are still
            # sitting in the DB (should not happen normally, but guards against
            # a stuck item never being cleaned up).
            try:
                conn = get_db_conn()
                purged = conn.execute(
                    "DELETE FROM otp_retry_queue WHERE created_at <= ?", (cutoff,)
                ).rowcount
                conn.commit()
                conn.close()
                if purged:
                    print(f"[OTP-RETRY] 🗑️ Purged {purged} stale retry rows (>24h old)")
            except Exception:
                pass

            # 3. user_cache — trim if too large
            trimmed = 0
            while len(user_cache) > 8000:
                try:
                    user_cache.pop(next(iter(user_cache)))
                    trimmed += 1
                except (StopIteration, RuntimeError):
                    break

            # 4. recent_traffic — trim entries older than the configured window
            _tw_sec = bot_settings.get("traffic_window", 60) * 60
            while recent_traffic and now - recent_traffic[0].get("time", 0) > _tw_sec:
                recent_traffic.popleft()

            # 5. user_states / temp_data — evict abandoned flows (>30 min old)
            #    Users who close the bot mid-flow leave stale state forever;
            #    this is the main long-running memory leak.
            STATE_TTL = 1800  # 30 minutes
            stale_states = [uid for uid in list(user_states.keys())
                            if now - user_states.get_ts(uid) > STATE_TTL]
            for uid in stale_states:
                user_states.pop(uid, None)
                temp_data.pop(uid, None)

            # 6. user_cooldowns — remove entries older than 10 minutes
            stale_cd = [uid for uid, ts in list(user_cooldowns.items())
                        if now - ts > 600]
            for uid in stale_cd:
                user_cooldowns.pop(uid, None)

            # 6b. Prune old expired bulk_sessions (>12h past expiry) from RAM & SQLite
            try:
                stale_bulk_ids = []
                with bulk_sessions_lock:
                    for bsid, bs in list(bulk_sessions.items()):
                        if float(bs.get("expires_at") or 0) < now - 43200:
                            bulk_sessions.pop(bsid, None)
                            stale_bulk_ids.append(bsid)
                if stale_bulk_ids:
                    with db_lock:
                        _cb = get_db_conn()
                        _cb.executemany("DELETE FROM bulk_sessions WHERE session_id=?", [(x,) for x in stale_bulk_ids])
                        _cb.commit()
                        _cb.close()
            except Exception:
                pass

            # 7. Persist daily_otps + today_stats → DB so OTP Status / Today leaderboard survive restarts
            try:
                with db_lock:
                    _conn_hk = get_db_conn()
                    _conn_hk.execute(
                        "INSERT OR REPLACE INTO bot_settings_store (key, value) VALUES ('daily_otps', ?)",
                        (json.dumps({str(k): v for k, v in list(daily_otps.items())}),)
                    )
                    _conn_hk.execute(
                        "INSERT OR REPLACE INTO bot_settings_store (key, value) VALUES ('today_stats', ?)",
                        (json.dumps(today_stats),)
                    )
                    _conn_hk.commit()
                    _conn_hk.close()
            except Exception as _hk_e:
                print(f"[housekeeping] persist error: {_hk_e}")

            print(f"[housekeeping] daily_otps={len(stale_users)} | "
                  f"dedup_deleted={deleted} | cache_trimmed={trimmed} | "
                  f"stale_states={len(stale_states)} | stale_cd={len(stale_cd)} | "
                  f"user_cache={len(user_cache)} | traffic={len(recent_traffic)}")
        except Exception as e:
            print(f"[housekeeping] error: {e}")

threading.Thread(target=_housekeeping_thread, daemon=True, name="housekeeping").start()

# ── Daily Leaderboard Midnight Announcement ────────────────────────────────
def _daily_leaderboard_thread():
    """Fires at midnight every day — reads winners from DB, broadcasts announcement,
    then the new day automatically starts fresh (DB rows keyed by date)."""
    from datetime import timedelta
    while True:
        # ── Sleep until next midnight ────────────────────────────────────────
        try:
            _now = datetime.now()
            _target = _now.replace(hour=0, minute=0, second=5, microsecond=0)
            if _target <= _now:
                _target += timedelta(days=1)
            time.sleep((_target - _now).total_seconds())
        except Exception as _e:
            print(f"[daily_lb] sleep error: {_e}")
            time.sleep(86400)
            continue

        try:
            if not bot_settings.get("leaderboard_on", True):
                continue

            # Yesterday's date (we just crossed midnight so "yesterday" = finished day)
            yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

            # Read top-3 from DB
            try:
                with db_lock:
                    _c = get_db_conn()
                    _rows = _c.execute(
                        "SELECT user_id, count FROM daily_leaderboard "
                        "WHERE date = ? AND count > 0 ORDER BY count DESC LIMIT 3",
                        (yesterday,)
                    ).fetchall()
                    _c.close()
            except Exception as _de:
                print(f"[daily_lb] DB read error: {_de}")
                continue

            if not _rows:
                print(f"[daily_lb] No winners for {yesterday} — skipping announcement.")
                continue

            _MEDALS = ["🥇", "🥈", "🥉"]
            winner_lines = ""
            for rank, row in enumerate(_rows):
                medal = _MEDALS[rank] if rank < len(_MEDALS) else f"{rank+1}."
                name  = _lb_get_name(row["user_id"])
                winner_lines += f"{medal} <b>{name}</b> — <code>{row['count']}</code> OTPs\n"

            announcement = (
                "━━━━━━━━━━━━━━━━━━\n"
                "🏆 <b>DAILY LEADERBOARD RESULTS</b> 🏆\n"
                f"📅 <i>{yesterday}</i>\n"
                "━━━━━━━━━━━━━━━━━━\n\n"
                f"{winner_lines}\n"
                "━━━━━━━━━━━━━━━━━━\n"
                "🎉 Congratulations to today's top performers!\n"
                "<i>Daily leaderboard resets at midnight. Good luck tomorrow!</i>"
            )
            ann_text = render_body_text(announcement)

            # Send to admin/withdrawal group if configured
            w_group = bot_settings.get("w_group")
            if w_group:
                try:
                    send_message(w_group, ann_text)
                except Exception as _ge:
                    print(f"[daily_lb] group send error: {_ge}")

            # Broadcast to all active users
            try:
                with db_lock:
                    _lb_conn = get_db_conn()
                    user_rows = _lb_conn.execute(
                        "SELECT user_id FROM users WHERE banned=0"
                    ).fetchall()
                    _lb_conn.close()
                sent_count = 0
                for _urow in user_rows:
                    try:
                        send_message(_urow[0], ann_text)
                        sent_count += 1
                        time.sleep(0.05)   # ~20 msgs/sec — stay within Telegram limits
                    except Exception:
                        pass
                print(f"[daily_lb] Announced to {sent_count} users.")
            except Exception as _be:
                print(f"[daily_lb] broadcast error: {_be}")

        except Exception as e:
            print(f"[daily_lb] error: {e}")

threading.Thread(target=_daily_leaderboard_thread, daemon=True, name="daily-leaderboard").start()

# Numbers a user released by pressing "Change Number": clean_num -> list of
# {"uid", "service", "released_at"}.  Used so an OTP that still arrives on the
# old number within the admin-set window ("old_num_window", minutes) goes to
# the user who had it.
_released_numbers = {}
_released_numbers_lock = threading.Lock()

def _clean_num_str(n):
    return str(n).replace("+", "").replace(" ", "").replace("-", "").strip()

def _record_released_numbers(uid, nums, service, country=None):
    if not nums or int(bot_settings.get("old_num_window", 0) or 0) <= 0:
        return
    now = time.time()
    with _released_numbers_lock:
        for n in nums:
            cn = _clean_num_str(n)
            if not cn:
                continue
            lst = [e for e in _released_numbers.get(cn, []) if e["uid"] != uid]
            lst.append({"uid": uid, "service": service, "country": country, "released_at": now})
            _released_numbers[cn] = lst

def _find_released_owner(clean_num):
    """Latest user who released `clean_num` within the admin-set window, or None."""
    window = int(bot_settings.get("old_num_window", 0) or 0)
    if window <= 0:
        return None
    limit = window * 60
    now = time.time()
    best = None
    with _released_numbers_lock:
        for cn in list(_released_numbers.keys()):
            fresh = [e for e in _released_numbers[cn] if now - e["released_at"] <= limit]
            if fresh:
                _released_numbers[cn] = fresh
            else:
                del _released_numbers[cn]
                continue
            if _numbers_match(cn, clean_num):
                cand = max(fresh, key=lambda e: e["released_at"])
                if best is None or cand["released_at"] > best["released_at"]:
                    best = cand
    return best

def _number_expiry_thread():
    """Checks every 30 seconds for expired number sessions and returns them to stock."""
    while True:
        time.sleep(30)
        try:
            expiry_min = bot_settings.get("num_expiry", 0)
            if not expiry_min or expiry_min <= 0:
                continue
            expiry_sec = expiry_min * 60
            now = time.time()
            expired_users = [
                uid for uid, sess in list(user_active_sessions.items())
                if sess.get("assigned_at") and (now - sess["assigned_at"]) >= expiry_sec
            ]
            for uid in expired_users:
                try:
                    print(f"[expiry] Auto-expiring number for user {uid} (limit={expiry_min}min)")
                    expire_previous_number(uid, return_to_stock=True)
                except Exception as ex:
                    print(f"[expiry] Error expiring user {uid}: {ex}")
        except Exception as e:
            print(f"[expiry] Thread error: {e}")

threading.Thread(target=_number_expiry_thread, daemon=True, name="num-expiry").start()

# ==========================================
# Telegram API & Helpers
# ==========================================
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry as _Retry

# ─── Thread-local sessions ────────────────────────────────────────────────────
# Each worker thread gets its own Session so there is ZERO lock contention on
# the shared connection pool — the single biggest throughput bottleneck at high
# concurrency.  Each session keeps its own small pool (4 conns) which is plenty
# because one thread can only be in one api_call at a time.
_tl = threading.local()

def _get_session() -> requests.Session:
    if not hasattr(_tl, "session"):
        s = requests.Session()
        a = HTTPAdapter(
            pool_connections=16,
            pool_maxsize=32,
            max_retries=_Retry(total=0),  # retries handled in api_call below
        )
        s.mount("https://", a)
        s.mount("http://", a)
        _tl.session = s
    return _tl.session

# Keep a single shared session ONLY for the main polling thread (getUpdates).
# This session uses a large pool so the poller itself never stalls.
tg_session = requests.Session()
_poll_adapter = HTTPAdapter(pool_connections=8, pool_maxsize=16, max_retries=_Retry(total=0))
tg_session.mount("https://", _poll_adapter)
tg_session.mount("http://", _poll_adapter)

# Reusable warm background pool for fire-and-forget Telegram calls (answerCallbackQuery,
# async message cleanups, etc.). Reusing these threads keeps their thread-local TLS sockets
# alive instead of spawning new threads and repeating DNS+TLS handshakes on every click!
_BG_TG_POOL = ThreadPoolExecutor(max_workers=10, thread_name_prefix="bg-tg")

def _bg_tg_submit(fn, *args, **kwargs):
    try:
        _BG_TG_POOL.submit(fn, *args, **kwargs)
    except Exception:
        pass

def api_call(method, payload=None, _retry=3, _timeout=10, _session=None):
    url = f"{BASE_URL}/{method}"
    sess = _session or _get_session()
    for attempt in range(_retry):
        try:
            res = sess.post(url, json=payload, timeout=_timeout)
            data = res.json()
            # Handle Telegram rate-limit (429) — wait then retry
            if not data.get("ok") and data.get("error_code") == 429:
                wait = min(data.get("parameters", {}).get("retry_after", 2), 10)
                if attempt < _retry - 1:
                    time.sleep(wait)
                    continue
            if not data.get("ok") and data.get("error_code") in (401, 404, 409):
                print(f"[TG API ERROR] {method} -> {data.get('error_code')}: {data.get('description')}", flush=True)
            return data
        except Exception as _api_exc:
            if attempt < _retry - 1:
                time.sleep(0.2)
                continue
            print(f"[TG API EXC] {method} -> {type(_api_exc).__name__}: {_api_exc}", flush=True)
            return {}
    return {}

_custom_emoji_lock = threading.Lock()
_VALID_CUSTOM_EMOJI_IDS = set()
_INVALID_CUSTOM_EMOJI_IDS = set()
_TG_EMOJI_TAG_RE = re.compile(r'<tg-emoji\b[^>]*\bemoji-id=["\']([^"\']*)["\'][^>]*>(.*?)</tg-emoji>', re.DOTALL)


def _strip_tg_emojis(txt: str) -> str:
    if not isinstance(txt, str):
        return txt
    return re.sub(r'<tg-emoji\b[^>]*>(.*?)</tg-emoji>', r'\1', txt, flags=re.DOTALL)


def _strip_invalid_tg_emojis(txt: str) -> str:
    if not isinstance(txt, str) or "<tg-emoji" not in txt:
        return txt
    def _repl(m):
        eid = (m.group(1) or "").strip()
        inner = m.group(2)
        if not eid.isdigit() or eid in _INVALID_CUSTOM_EMOJI_IDS:
            return inner
        return m.group(0)
    return _TG_EMOJI_TAG_RE.sub(_repl, txt)


def _extract_custom_emoji_ids(text=None, reply_markup=None):
    ids = set()
    if isinstance(text, str) and "<tg-emoji" in text:
        for m in _TG_EMOJI_TAG_RE.finditer(text):
            eid = (m.group(1) or "").strip()
            if eid.isdigit():
                ids.add(eid)
    if isinstance(reply_markup, dict):
        for key in ("inline_keyboard", "keyboard"):
            for row in reply_markup.get(key) or []:
                if not isinstance(row, list):
                    continue
                for btn in row:
                    if isinstance(btn, dict):
                        eid = str(btn.get("icon_custom_emoji_id") or "").strip()
                        if eid.isdigit():
                            ids.add(eid)
    return ids


def _validate_custom_emoji_ids(ids):
    """Query Telegram getCustomEmojiStickers for unchecked IDs so only truly
    invalid custom emoji IDs are stripped while all valid Premium Emojis stay intact."""
    with _custom_emoji_lock:
        unchecked = [
            str(x).strip() for x in (ids or ())
            if str(x).strip().isdigit()
            and str(x).strip() not in _VALID_CUSTOM_EMOJI_IDS
            and str(x).strip() not in _INVALID_CUSTOM_EMOJI_IDS
        ]
    if not unchecked:
        return set()
    newly_invalid = set()
    for i in range(0, len(unchecked), 100):
        chunk = unchecked[i:i + 100]
        res = api_call("getCustomEmojiStickers", {"custom_emoji_ids": chunk}, _retry=1, _timeout=8)
        if not res.get("ok"):
            # Do not mark as invalid on transient network error
            continue
        found = {str(s.get("custom_emoji_id")) for s in (res.get("result") or []) if s.get("custom_emoji_id")}
        with _custom_emoji_lock:
            for cid in chunk:
                if cid in found:
                    _VALID_CUSTOM_EMOJI_IDS.add(cid)
                else:
                    _INVALID_CUSTOM_EMOJI_IDS.add(cid)
                    newly_invalid.add(cid)
    return newly_invalid


def _audit_all_custom_emoji_ids():
    """Background startup check for configured custom emoji IDs."""
    try:
        pool = set()
        for v in GLOBAL_BODY_EMOJIS.values():
            if isinstance(v, str) and v.isdigit():
                pool.add(v)
        for v in PEM.values():
            if isinstance(v, str):
                pool.update(_extract_custom_emoji_ids(v))
        for v in CURRENCY_EMOJI_IDS.values():
            if isinstance(v, str) and v.isdigit():
                pool.add(v)
        for v in (SETTINGS_EMOJI_ID, OTP_EMOJI_ID):
            if isinstance(v, str) and v.isdigit():
                pool.add(v)
        for d in (bot_settings.get("premium_flags") or {}).values():
            if isinstance(d, dict) and str(d.get("id", "")).isdigit():
                pool.add(str(d["id"]))
        for d in (bot_settings.get("premium_apps") or {}).values():
            if isinstance(d, dict) and str(d.get("id", "")).isdigit():
                pool.add(str(d["id"]))
        if pool:
            bad = _validate_custom_emoji_ids(pool)
            print(
                f"✨ [emoji-check] checked={len(pool)} valid={len(_VALID_CUSTOM_EMOJI_IDS)} invalid={len(_INVALID_CUSTOM_EMOJI_IDS)}"
                + (f" bad={sorted(bad)[:10]}" if bad else ""),
                flush=True,
            )
    except Exception as _ec_exc:
        print(f"[emoji-check] skipped: {_ec_exc}", flush=True)


def _ensure_nonempty_tg_text(txt) -> str:
    s = str(txt or "")
    # Telegram rejects empty strings or invisible filler characters (e.g. Hangul Filler U+3164) as MESSAGE_EMPTY
    visible = re.sub(r'[\s\u3164\u2800\u200b\u200c\u200d\ufeff]+', '', re.sub(r'<[^>]+>', '', s))
    if not visible:
        return "•"
    return s


def _truncate_tg_text(txt, limit: int = 4090) -> str:
    if not isinstance(txt, str):
        txt = str(txt or "")
    txt = _ensure_nonempty_tg_text(_strip_invalid_tg_emojis(txt))
    if len(txt) <= limit:
        return txt
    cut = txt[:limit - 12]
    # Avoid splitting inside an open HTML tag
    last_lt = cut.rfind("<")
    last_gt = cut.rfind(">")
    if last_lt > last_gt:
        cut = cut[:last_lt]
    return cut + "\n…(trimmed)"


def _trim_cb_data(val: str) -> str:
    s = str(val or "")
    raw = s.encode("utf-8")
    if len(raw) <= 64:
        return s
    return raw[:64].decode("utf-8", errors="ignore")


def _clean_reply_markup_copy(reply_markup, strip_emoji=False, strip_style=False, strip_copy_text=False):
    if not isinstance(reply_markup, dict):
        return reply_markup
    import copy
    rm = copy.deepcopy(reply_markup)
    for key in ("inline_keyboard", "keyboard"):
        rows = rm.get(key)
        if not isinstance(rows, list):
            continue
        cleaned_rows = []
        for row in rows:
            if not isinstance(row, list):
                continue
            cleaned_row = []
            for btn in row:
                if isinstance(btn, dict):
                    _fb_em = btn.pop("_fallback_emoji", None)
                    if strip_emoji:
                        _had_icon = bool(btn.pop("icon_custom_emoji_id", None))
                        if _had_icon and _fb_em:
                            _bt = str(btn.get("text") or "")
                            if not _bt.startswith(_fb_em):
                                btn["text"] = f"{_fb_em} {_bt}" if _bt else _fb_em
                    elif "icon_custom_emoji_id" in btn:
                        _eid = str(btn.get("icon_custom_emoji_id") or "").strip()
                        if (not _eid.isdigit()) or (_eid in _INVALID_CUSTOM_EMOJI_IDS):
                            btn.pop("icon_custom_emoji_id", None)
                            if _fb_em:
                                _bt = str(btn.get("text") or "")
                                if not _bt.startswith(_fb_em):
                                    btn["text"] = f"{_fb_em} {_bt}" if _bt else _fb_em
                        else:
                            btn["icon_custom_emoji_id"] = _eid
                    if strip_style:
                        btn.pop("style", None)
                    if strip_copy_text and "copy_text" in btn:
                        btn.pop("copy_text", None)
                        if not any(k in btn for k in ("callback_data", "url", "web_app", "switch_inline_query", "switch_inline_query_current_chat")):
                            btn["callback_data"] = "ignore"
                    if "callback_data" in btn:
                        btn["callback_data"] = _trim_cb_data(btn["callback_data"])
                    if "url" in btn:
                        u = str(btn.get("url") or "").strip()
                        if not u.startswith(("http://", "https://", "tg://")):
                            continue
                    cleaned_row.append(btn)
            if cleaned_row:
                cleaned_rows.append(cleaned_row)
        rm[key] = cleaned_rows
    if "inline_keyboard" in rm and not rm["inline_keyboard"]:
        return None
    if "keyboard" in rm and not rm["keyboard"]:
        return None
    return rm


_bot_btn_icons_blocked = False


def send_message(chat_id, text, reply_markup=None, parse_mode="HTML"):
    global _bot_btn_icons_blocked
    safe_text = _truncate_tg_text(text)
    init_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=_bot_btn_icons_blocked, strip_style=False) if reply_markup else None
    payload = {"chat_id": chat_id, "text": safe_text, "parse_mode": parse_mode, "disable_web_page_preview": True}
    if init_rm:
        payload["reply_markup"] = init_rm
    res = api_call("sendMessage", payload)
    if res.get("ok"):
        return res
    if res.get("error_code") == 400:
        desc0 = str(res.get("description", ""))
        print(f"[sendMessage 400] chat={chat_id} err={desc0} -> retrying fallback", flush=True)
        _btn_ids_checked_ok = False
        # Surgical fallback for DOCUMENT_INVALID: identify & strip ONLY bad emoji IDs so valid ones stay!
        if "DOCUMENT_INVALID" in desc0.upper():
            all_eids = _extract_custom_emoji_ids(text, reply_markup)
            bad_ids = _validate_custom_emoji_ids(all_eids)
            if bad_ids:
                print(f"[sendMessage] stripped invalid custom emoji IDs: {sorted(bad_ids)}", flush=True)
                surg_text = _truncate_tg_text(text)
                surg_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=_bot_btn_icons_blocked, strip_style=False) if reply_markup else None
                surg = {"chat_id": chat_id, "text": surg_text, "parse_mode": parse_mode, "disable_web_page_preview": True}
                if surg_rm:
                    surg["reply_markup"] = surg_rm
                res_surg = api_call("sendMessage", surg)
                if res_surg.get("ok"):
                    return res_surg
                safe_text = surg_text
            _btn_eids = _extract_custom_emoji_ids(None, reply_markup)
            if _btn_eids and all(eid in _VALID_CUSTOM_EMOJI_IDS for eid in _btn_eids):
                _btn_ids_checked_ok = True
        # Fallback 1: keep body <tg-emoji> and button style; only strip button icon_custom_emoji_id
        if reply_markup:
            fb0_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=True, strip_style=False)
            fb0 = {"chat_id": chat_id, "text": safe_text, "parse_mode": parse_mode, "disable_web_page_preview": True}
            if fb0_rm:
                fb0["reply_markup"] = fb0_rm
            res0 = api_call("sendMessage", fb0)
            if res0.get("ok"):
                _d0_up = desc0.upper()
                if (_btn_ids_checked_ok or any(k in _d0_up for k in ("BUTTON_ICON", "CUSTOM_EMOJI", "DOCUMENT_INVALID"))) and not _bot_btn_icons_blocked:
                    _bot_btn_icons_blocked = True
                    print("⚡ [fast-mode] Telegram rejected button icon_custom_emoji_id for this bot; using instant fallback emojis (body <tg-emoji> & button colors kept).", flush=True)
                return res0
        # Fallback 2: strip <tg-emoji> from text + button icons, keep button style
        fb1_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=True, strip_style=False) if reply_markup else None
        fb1 = {
            "chat_id": chat_id,
            "text": _truncate_tg_text(_strip_tg_emojis(text)),
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        if fb1_rm:
            fb1["reply_markup"] = fb1_rm
        res1 = api_call("sendMessage", fb1)
        if res1.get("ok"):
            return res1
        if res1.get("error_code") == 400:
            # Fallback 3: also strip button style
            fb2_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=True, strip_style=True) if reply_markup else None
            fb2 = {
                "chat_id": chat_id,
                "text": _truncate_tg_text(_strip_tg_emojis(text)),
                "parse_mode": parse_mode,
                "disable_web_page_preview": True,
            }
            if fb2_rm:
                fb2["reply_markup"] = fb2_rm
            res2 = api_call("sendMessage", fb2)
            if res2.get("ok"):
                return res2
            if res2.get("error_code") == 400:
                # Fallback 4: plain text + strip copy_text
                fb3_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=True, strip_style=True, strip_copy_text=True) if reply_markup else None
                fb3 = {
                    "chat_id": chat_id,
                    "text": _truncate_tg_text(re.sub(r'<[^>]+>', '', _strip_tg_emojis(text))),
                    "disable_web_page_preview": True,
                }
                if fb3_rm:
                    fb3["reply_markup"] = fb3_rm
                return api_call("sendMessage", fb3)
            return res2
        return res1
    return res

# ─── OTP delivery: instant-send + guaranteed retry ────────────────────────────
# Telegram enforces about 30 messages/second bot-wide, and a stricter ceiling
# on any single chat (private OR group) if you sustain a high rate to it for
# too long. Previously the 16 OTP sender threads hammered Telegram
# concurrently for the SAME group/user; when Telegram flood-controlled a
# send (HTTP 429), `api_call()` only retried 3 times with short waits and
# then returned silently — nothing re-checked that result, so the OTP was
# just lost. That silent loss is the "OTP skip" bug.
#
# `send_otp_message()` replaces direct `send_message()` calls in every OTP
# forwarding path (group forwards + user inbox). Per the requested behaviour,
# it does NOT pre-emptively delay a send that might succeed — every OTP is
# forwarded instantly the moment it's picked up:
#   1. It only waits for a global token-bucket slot (~25 msgs/sec, safely
#      under Telegram's ~30/sec bot-wide ceiling) — this is a hard Telegram
#      rule for the whole bot, not an artificial slowdown for one chat.
#   2. It sends immediately — no forced per-chat gap.
#   3. If Telegram actually rejects the send (429 flood-control or a network
#      hiccup), it is automatically RE-QUEUED to fire ~1 second later instead
#      of being dropped — a "skipped" OTP lands in the very next available
#      second rather than never arriving. Permanent failures (bot blocked by
#      the user, chat not found) are not retried.

_otp_global_rate_lock = threading.Lock()
_otp_global_tokens = 25.0
_otp_global_last_refill = time.time()
_OTP_GLOBAL_RATE = 25.0    # tokens refilled per second
_OTP_GLOBAL_BURST = 25.0   # max tokens banked at once

def _otp_wait_global_slot():
    global _otp_global_tokens, _otp_global_last_refill
    while True:
        with _otp_global_rate_lock:
            now = time.time()
            elapsed = now - _otp_global_last_refill
            _otp_global_last_refill = now
            _otp_global_tokens = min(_OTP_GLOBAL_BURST, _otp_global_tokens + elapsed * _OTP_GLOBAL_RATE)
            if _otp_global_tokens >= 1:
                _otp_global_tokens -= 1
                return
            deficit = 1 - _otp_global_tokens
        time.sleep(min(max(deficit / _OTP_GLOBAL_RATE, 0.01), 0.5))

def send_otp_message(chat_id, text, reply_markup=None, parse_mode="HTML", _attempt=1, _max_attempts=8):
    """Instant-send OTP forwarding (group forwards + user inbox) with
    guaranteed next-second retry on failure. See module notes above
    _otp_wait_global_slot."""
    _otp_wait_global_slot()
    result = send_message(chat_id, text, reply_markup, parse_mode) or {}

    if result.get("ok"):
        return result

    err_code = result.get("error_code")
    # Permanent failures (bot blocked / chat not found / bad request) — retrying
    # would never succeed, so stop here instead of looping forever.
    if err_code in (400, 403):
        return result

    if _attempt >= _max_attempts:
        # All rapid retries exhausted — hand off to the persistent retry queue
        # so the OTP is NOT lost. The retry worker will re-attempt with longer
        # backoff (30s → 60s → 120s → 300s → 600s) and survives a bot restart.
        _push_to_retry_queue(chat_id, text, reply_markup, parse_mode)
        return result

    # Transient failure (429 flood-control or a dropped connection) — hand it
    # back to the OTP queue a little over a second later so it goes out in
    # the next available slot instead of being lost.
    delay = 1.1 * _attempt
    timer = threading.Timer(
        delay, _enqueue_otp_send,
        args=(send_otp_message, chat_id, text, reply_markup, parse_mode, _attempt + 1, _max_attempts)
    )
    timer.daemon = True
    timer.start()
    return result


def send_photo(chat_id, photo_url_or_file_id, caption="", reply_markup=None, parse_mode="HTML"):
    safe_cap = _truncate_tg_text(caption, limit=1020)
    init_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=_bot_btn_icons_blocked, strip_style=False) if reply_markup else None
    payload = {"chat_id": chat_id, "photo": photo_url_or_file_id, "caption": safe_cap, "parse_mode": parse_mode}
    if init_rm:
        payload["reply_markup"] = init_rm
    res = api_call("sendPhoto", payload)
    if res.get("ok"):
        return res
    if res.get("error_code") == 400:
        fb = {"chat_id": chat_id, "photo": photo_url_or_file_id, "caption": _truncate_tg_text(_strip_tg_emojis(caption), limit=1020), "parse_mode": parse_mode}
        fb_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=True, strip_style=True) if reply_markup else None
        if fb_rm:
            fb["reply_markup"] = fb_rm
        res2 = api_call("sendPhoto", fb)
        if res2.get("ok"):
            return res2
        fb3 = {"chat_id": chat_id, "photo": photo_url_or_file_id, "caption": _truncate_tg_text(re.sub(r'<[^>]+>', '', _strip_tg_emojis(caption)), limit=1020)}
        if fb_rm:
            fb3["reply_markup"] = fb_rm
        return api_call("sendPhoto", fb3)
    return res

def edit_message(chat_id, message_id, text, reply_markup=None, parse_mode="HTML"):
    global _bot_btn_icons_blocked
    safe_text = _truncate_tg_text(text)
    init_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=_bot_btn_icons_blocked, strip_style=False) if reply_markup else None
    payload = {"chat_id": chat_id, "message_id": message_id, "text": safe_text, "parse_mode": parse_mode, "disable_web_page_preview": True}
    if init_rm:
        payload["reply_markup"] = init_rm
    res = api_call("editMessageText", payload)
    if res.get("ok"):
        return res
    desc = str(res.get("description", ""))
    desc_low = desc.lower()
    if "message is not modified" in desc_low:
        return res
    if res.get("error_code") == 400 and any(
        k in desc_low for k in ("message to edit not found", "message can't be edited", "there is no text in the message to edit")
    ):
        return send_message(chat_id, text, reply_markup=reply_markup, parse_mode=parse_mode)
    if res.get("error_code") == 400:
        print(f"[editMessageText 400] chat={chat_id} msg={message_id} err={desc} -> retrying fallback", flush=True)
        _btn_ids_checked_ok = False
        # Surgical fallback for DOCUMENT_INVALID: identify & strip ONLY bad emoji IDs so valid ones stay!
        if "DOCUMENT_INVALID" in desc.upper():
            all_eids = _extract_custom_emoji_ids(text, reply_markup)
            bad_ids = _validate_custom_emoji_ids(all_eids)
            if bad_ids:
                print(f"[editMessageText] stripped invalid custom emoji IDs: {sorted(bad_ids)}", flush=True)
                surg_text = _truncate_tg_text(text)
                surg_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=_bot_btn_icons_blocked, strip_style=False) if reply_markup else None
                surg = {"chat_id": chat_id, "message_id": message_id, "text": surg_text, "parse_mode": parse_mode, "disable_web_page_preview": True}
                if surg_rm:
                    surg["reply_markup"] = surg_rm
                res_surg = api_call("editMessageText", surg)
                if res_surg.get("ok") or "message is not modified" in str(res_surg.get("description", "")).lower():
                    return res_surg
                safe_text = surg_text
            _btn_eids = _extract_custom_emoji_ids(None, reply_markup)
            if _btn_eids and all(eid in _VALID_CUSTOM_EMOJI_IDS for eid in _btn_eids):
                _btn_ids_checked_ok = True
        # Fallback 1: keep body <tg-emoji> and button style; only strip button icon_custom_emoji_id
        if reply_markup:
            fb0_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=True, strip_style=False)
            fb0 = {"chat_id": chat_id, "message_id": message_id, "text": safe_text, "parse_mode": parse_mode, "disable_web_page_preview": True}
            if fb0_rm:
                fb0["reply_markup"] = fb0_rm
            res0 = api_call("editMessageText", fb0)
            if res0.get("ok") or "message is not modified" in str(res0.get("description", "")).lower():
                _d_up = desc.upper()
                if (_btn_ids_checked_ok or any(k in _d_up for k in ("BUTTON_ICON", "CUSTOM_EMOJI", "DOCUMENT_INVALID"))) and not _bot_btn_icons_blocked:
                    _bot_btn_icons_blocked = True
                    print("⚡ [fast-mode] Telegram rejected button icon_custom_emoji_id for this bot; using instant fallback emojis (body <tg-emoji> & button colors kept).", flush=True)
                return res0
        # Fallback 2: strip <tg-emoji> + button icons, keep button style
        fb1_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=True, strip_style=False) if reply_markup else None
        fb1 = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": _truncate_tg_text(_strip_tg_emojis(text)),
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        if fb1_rm:
            fb1["reply_markup"] = fb1_rm
        res1 = api_call("editMessageText", fb1)
        if res1.get("ok") or "message is not modified" in str(res1.get("description", "")).lower():
            return res1
        if res1.get("error_code") == 400:
            # Fallback 3: also strip button style
            fb2_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=True, strip_style=True) if reply_markup else None
            fb2 = {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": _truncate_tg_text(_strip_tg_emojis(text)),
                "parse_mode": parse_mode,
                "disable_web_page_preview": True,
            }
            if fb2_rm:
                fb2["reply_markup"] = fb2_rm
            res2 = api_call("editMessageText", fb2)
            if res2.get("ok") or "message is not modified" in str(res2.get("description", "")).lower():
                return res2
            if res2.get("error_code") == 400:
                fb3_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=True, strip_style=True, strip_copy_text=True) if reply_markup else None
                fb3 = {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "text": _truncate_tg_text(re.sub(r'<[^>]+>', '', _strip_tg_emojis(text))),
                    "disable_web_page_preview": True,
                }
                if fb3_rm:
                    fb3["reply_markup"] = fb3_rm
                return api_call("editMessageText", fb3)
            return res2
        return res1
    return res

_rich_msg_unsupported = False


def _send_rich_fallback_clean(html_content, strip_emoji=False):
    out = _strip_tg_emojis(html_content) if strip_emoji else html_content
    return out


def send_rich_message(chat_id, rich_html, fallback_text, reply_markup=None):
    """Send a Telegram Bot API 10.1+ rich message (native <table>, <blockquote>, etc.)
    with automatic fallback to regular sendMessage if unsupported or rejected."""
    global _rich_msg_unsupported, _bot_btn_icons_blocked
    if _rich_msg_unsupported:
        return send_message(chat_id, fallback_text, reply_markup=reply_markup)

    init_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=_bot_btn_icons_blocked, strip_style=False) if reply_markup else None
    payload = {
        "chat_id": chat_id,
        "rich_message": {"html": rich_html},
    }
    if init_rm:
        payload["reply_markup"] = init_rm

    res = api_call("sendRichMessage", payload)
    if isinstance(res, dict) and res.get("ok"):
        return res

    desc = str((res or {}).get("description", ""))
    code = (res or {}).get("error_code")
    desc_up = desc.upper()
    if code == 404 or "METHOD NOT FOUND" in desc_up or "NOT FOUND" in desc_up:
        _rich_msg_unsupported = True
        print(f"[sendRichMessage] unsupported ({code}: {desc}); using standard fallback.", flush=True)
        return send_message(chat_id, fallback_text, reply_markup=reply_markup)

    print(f"[sendRichMessage {code}] chat={chat_id} err={desc} -> trying fallbacks", flush=True)
    # Fallback 1: strip <tg-emoji> and button custom emoji icons, keep native <table> & button colors
    fb_html = _send_rich_fallback_clean(rich_html, strip_emoji=True)
    fb_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=True, strip_style=False) if reply_markup else None
    fb_payload = {"chat_id": chat_id, "rich_message": {"html": fb_html}}
    if fb_rm:
        fb_payload["reply_markup"] = fb_rm
    res1 = api_call("sendRichMessage", fb_payload)
    if isinstance(res1, dict) and res1.get("ok"):
        return res1

    # Fallback 2: strip button styles too
    if reply_markup:
        fb2_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=True, strip_style=True)
        fb2_payload = {"chat_id": chat_id, "rich_message": {"html": fb_html}}
        if fb2_rm:
            fb2_payload["reply_markup"] = fb2_rm
        res2 = api_call("sendRichMessage", fb2_payload)
        if isinstance(res2, dict) and res2.get("ok"):
            return res2

    # Final fallback: standard sendMessage
    return send_message(chat_id, fallback_text, reply_markup=reply_markup)


def edit_rich_message(chat_id, message_id, rich_html, fallback_text, reply_markup=None):
    """Edit a message into a Telegram Bot API 10.1+ rich message with automatic fallback."""
    global _rich_msg_unsupported, _bot_btn_icons_blocked
    if _rich_msg_unsupported or not message_id:
        return edit_message(chat_id, message_id, fallback_text, reply_markup=reply_markup)

    init_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=_bot_btn_icons_blocked, strip_style=False) if reply_markup else None
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "rich_message": {"html": rich_html},
    }
    if init_rm:
        payload["reply_markup"] = init_rm

    res = api_call("editMessageText", payload)
    if isinstance(res, dict) and (res.get("ok") or "message is not modified" in str(res.get("description", "")).lower()):
        return res

    desc = str((res or {}).get("description", ""))
    code = (res or {}).get("error_code")
    if code == 400 and "RICH_MESSAGE" in desc.upper() and "UNSUPPORTED" in desc.upper():
        _rich_msg_unsupported = True
        return edit_message(chat_id, message_id, fallback_text, reply_markup=reply_markup)

    # Fallback 1: strip <tg-emoji> & button custom emoji icons, keep native <table>
    fb_html = _send_rich_fallback_clean(rich_html, strip_emoji=True)
    fb_rm = _clean_reply_markup_copy(reply_markup, strip_emoji=True, strip_style=False) if reply_markup else None
    fb_payload = {"chat_id": chat_id, "message_id": message_id, "rich_message": {"html": fb_html}}
    if fb_rm:
        fb_payload["reply_markup"] = fb_rm
    res1 = api_call("editMessageText", fb_payload)
    if isinstance(res1, dict) and (res1.get("ok") or "message is not modified" in str(res1.get("description", "")).lower()):
        return res1

    # Fallback 2: standard edit_message
    return edit_message(chat_id, message_id, fallback_text, reply_markup=reply_markup)


def delete_message(chat_id, message_id):
    if not message_id:
        return {}
    return api_call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})

def answer_callback(callback_id, text="", show_alert=False):
    _tl.cb_answered = True
    if not callback_id or callback_id == "internal":
        return {}
    payload = {"callback_query_id": callback_id, "text": text, "show_alert": show_alert}
    if not text and not show_alert:
        # Empty spinner-clear ack: fire-and-forget on warm keep-alive pool (0ms handler delay!)
        _bg_tg_submit(api_call, "answerCallbackQuery", payload, 1, 4)
        return {"ok": True}
    return api_call("answerCallbackQuery", payload, _retry=1, _timeout=6)

def _edit_or_send(chat_id, message_id, text, reply_markup=None, parse_mode="HTML"):
    """Edit an inline-menu message, falling back to a new message.

    Telegram can reject an edit when the original message is stale, already
    edited, or contains a payload it no longer accepts.  A menu must not leave
    the user on an endless loading screen in that case.
    """
    result = edit_message(
        chat_id,
        message_id,
        text,
        reply_markup=reply_markup,
        parse_mode=parse_mode,
    )
    if result.get("ok"):
        return result
    print(
        f"[menu] edit failed method=editMessageText "
        f"error={result.get('description', 'unknown')}"
    )
    fallback = send_message(
        chat_id,
        text,
        reply_markup=reply_markup,
        parse_mode=parse_mode,
    )
    if not fallback.get("ok"):
        print(
            f"[menu] fallback send failed "
            f"error={fallback.get('description', 'unknown')}"
        )
    return fallback

def send_document(chat_id, filename, text_content):
    url = f"{BASE_URL}/sendDocument"
    raw_bytes = text_content.encode("utf-8") if isinstance(text_content, str) else text_content
    files = {"document": (filename, io.BytesIO(raw_bytes), "text/plain")}
    data = {"chat_id": chat_id}
    try:
        res = _get_session().post(url, data=data, files=files, timeout=30)
        body = res.json()
        if not body.get("ok"):
            print(f"[sendDocument ERROR] chat={chat_id} file={filename} -> {body.get('error_code')}: {body.get('description')}", flush=True)
        return body
    except Exception as _doc_exc:
        print(f"[sendDocument EXC] chat={chat_id} file={filename} -> {type(_doc_exc).__name__}: {_doc_exc}", flush=True)
        return {}

all_known_users = set()

def sync_users_list():
    global all_known_users
    with db_lock:
        conn = get_db_conn()
        rows = conn.execute("SELECT user_id FROM users").fetchall()
        conn.close()
    all_known_users = set(str(r[0]) for r in rows)

threading.Thread(target=sync_users_list, daemon=True).start()

_user_write_q     = _collections.deque()
_user_write_event = threading.Event()

def _bg_user_writer():
    """Drain _user_write_q and batch-insert into SQLite every 2 s."""
    while True:
        _user_write_event.wait(timeout=2.0)
        _user_write_event.clear()
        batch = []
        while _user_write_q:
            try: batch.append(_user_write_q.popleft())
            except IndexError: break
        if not batch: continue
        try:
            with db_lock:
                conn = get_db_conn()
                for _uid, _uname, _fname, _uts in batch:
                    conn.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (_uid,))
                    conn.execute(
                        "UPDATE users SET last_active=?, blocked=0, joined_at=COALESCE(joined_at, ?) WHERE user_id=?",
                        (_uts, _uts, _uid)
                    )
                    if _uname or _fname:
                        conn.execute(
                            "UPDATE users SET username=COALESCE(?,username), first_name=COALESCE(?,first_name) WHERE user_id=?",
                            (_uname or None, _fname or None, _uid)
                        )
                conn.commit()
                conn.close()
        except Exception as _e:
            print(f"[bg_user_writer] DB error: {_e}")

threading.Thread(target=_bg_user_writer, daemon=True, name="bg-user-writer").start()

def register_user_local(uid, username=None, first_name=None):
    uid_str = str(uid)
    all_known_users.add(uid_str)
    # Non-blocking: push to background queue so callers (button handlers) return instantly.
    _user_write_q.append((uid, username, first_name, time.time()))
    _user_write_event.set()

def broadcast_copymessage(from_chat_id, msg_id):
    users = list(all_known_users)
    url = f"{BASE_URL}/copyMessage"
    results = {"success": 0, "failed": 0}
    lock = threading.Lock()

    def _send_one(user_id):
        payload = {"chat_id": user_id, "from_chat_id": from_chat_id, "message_id": msg_id}
        try:
            res = _get_session().post(url, json=payload, timeout=10).json()
            with lock:
                if res.get("ok"): results["success"] += 1
                else: results["failed"] += 1
        except:
            with lock:
                results["failed"] += 1

    # 🚀 ULTRA FAST: 20 concurrent workers, 25 dispatched/sec to respect Telegram limits
    with ThreadPoolExecutor(max_workers=20) as executor:
        for i, user_id in enumerate(users):
            executor.submit(_send_one, user_id)
            if i % 25 == 24:   # every 25 dispatches wait 1 sec → ~25 msg/sec rate
                time.sleep(1.0)

    send_message(from_chat_id, render_body_text(
        f"📢 <b>Broadcast Completed!</b>\n✅ Success: {results['success']}\n"
        f"❌ Failed: {results['failed']}\n👥 Total Sent: {len(users)}"
    ))

_GLOBAL_EMOJI_KEYS_SORTED = sorted(GLOBAL_BODY_EMOJIS.keys(), key=len, reverse=True)
_GLOBAL_EMOJI_RE = re.compile("|".join(re.escape(k) for k in _GLOBAL_EMOJI_KEYS_SORTED)) if _GLOBAL_EMOJI_KEYS_SORTED else None
_TG_EMOJI_SPLIT_RE = re.compile(r'(<tg-emoji.*?</tg-emoji>)', re.DOTALL)

def _replace_global_emoji(match):
    ch = match.group(0)
    prem_id = GLOBAL_BODY_EMOJIS.get(ch)
    if prem_id and prem_id not in _INVALID_CUSTOM_EMOJI_IDS:
        return f'<tg-emoji emoji-id="{prem_id}">{ch}</tg-emoji>'
    return ch

def render_body_text(text):
    if not text: return str(text)
    s = str(text)
    if _GLOBAL_EMOJI_RE is None:
        return s
    if "<tg-emoji" not in s:
        return _GLOBAL_EMOJI_RE.sub(_replace_global_emoji, s)
    parts = _TG_EMOJI_SPLIT_RE.split(s)
    for i in range(len(parts)):
        if parts[i] and not parts[i].startswith('<tg-emoji'):
            parts[i] = _GLOBAL_EMOJI_RE.sub(_replace_global_emoji, parts[i])
    return "".join(parts)

def extract_premium_html(msg):
    text = msg.get("text", msg.get("caption", ""))
    entities = msg.get("entities", msg.get("caption_entities", []))
    if not entities: return text
    try:
        b_text = text.encode('utf-16-le')
        c_entities = [e for e in entities if e.get("type") == "custom_emoji"]
        c_entities.sort(key=lambda x: x["offset"], reverse=True)
        for ent in c_entities:
            offset = ent["offset"] * 2
            length = ent["length"] * 2
            eid = ent["custom_emoji_id"]
            emoji_char = b_text[offset:offset+length].decode('utf-16-le')
            html_tag = f'<tg-emoji emoji-id="{eid}">{emoji_char}</tg-emoji>'
            replacement = html_tag.encode('utf-16-le')
            b_text = b_text[:offset] + replacement + b_text[offset+length:]
        return b_text.decode('utf-16-le')
    except Exception as e:
        return text 

def _normalize_number_digits(num):
    """Strip everything except digits, then drop a leading international-dial
    prefix ('00') so numbers like '00447700900000', '(44) 7700-900000' or
    '+44 7700 900000' all normalize to the same digit string for matching."""
    digits = re.sub(r"\D", "", str(num or ""))
    if digits.startswith("00") and len(digits) > 2:
        digits = digits[2:]
    return digits

def get_flag_info_from_num(num):
    flags_db = bot_settings.get("premium_flags", {})
    info = detect_country_from_number(num, flags_db)
    if info:
        return info["char"], info.get("iso", "XX"), info.get("id")
    return "🌍", "XX", None

def get_flag_and_code(num):
    char, iso, _ = get_flag_info_from_num(num)
    return char, iso

def _get_phone_prefix(num):
    """Return the phone-country-prefix code (e.g. '880', '39', '1') that matches num, or '' if unknown."""
    flags_db = bot_settings.get("premium_flags", {})
    info = detect_country_from_number(num, flags_db)
    if info:
        return info.get("dial") or info.get("key") or ""
    return ""

def get_flag_info_html(num_or_iso):
    flags_db = bot_settings.get("premium_flags", {})
    if len(str(num_or_iso or "")) == 2:
        info = lookup_country_by_key(num_or_iso, flags_db)
        if info:
            return info["flag_html"]
        return "🌍"
        
    char, _, eid = get_flag_info_from_num(num_or_iso)
    if eid:
        return f'<tg-emoji emoji-id="{eid}">{char}</tg-emoji>'
    return char

def generate_emoji_txt(mode):
    if mode == "flags":
        flags_db = bot_settings.get("premium_flags", {})
        if not flags_db:
            return None
        lines = []
        for code, data in flags_db.items():
            char = data.get("char", "")
            iso = data.get("iso", "XX")
            name = data.get("name", "")
            eid = data.get("id", "")
            json_part = json.dumps({"emoji": char, "id": eid}, ensure_ascii=False)
            lines.append(f"{name} ({code}) ({iso}) {char} {json_part}")
        return "\n".join(lines)
    else:
        apps_db = bot_settings.get("premium_apps", {})
        if not apps_db:
            return None
        lines = []
        for key, data in apps_db.items():
            char = data.get("char", "")
            name = data.get("name", key)
            eid = data.get("id", "")
            json_part = json.dumps({"emoji": char, "id": eid}, ensure_ascii=False)
            lines.append(f"{name} {char} {json_part}")
        return "\n".join(lines)

def mask_number(num):
    clean = re.sub(r'[^\d]', '', str(num))
    prefix = _get_phone_prefix(clean)
    lead = prefix if prefix and len(prefix) <= 3 else clean[:2]
    if len(clean) > len(lead) + 4:
        return f"{lead}******{clean[-4:]}"
    elif len(clean) > 4:
        return f"{clean[:2]}******{clean[-2:]}"
    return clean

# ==========================================
# 🌟 ADVANCED SERVICE & LANGUAGE DETECTION
# ==========================================

SERVICE_SMS_KEYWORDS = {
    # 🟢 Social Media & Chat
    "whatsapp":      ["whatsapp", "wa.me", "whatsapp business", "wa code", "واتساب", "واتساپ", "واٹس ایپ", "व्हाट्सएप", "వాట్సాప్", "왓츠앱", "whatsapp验证码", "וואטסאפ"],
    "facebook":      ["facebook", "fb", "fbook", "fb code", "facebook code", "facebook verification", "facebook account", "فيسبوك", "فيس بوك", "فیسبوک"],
    "instagram":     ["instagram", "insta", "ig code", "instagram code", "instagram confirmation", "انستغرام", "انستقرام", "اینستاگرام"],
    "telegram":      ["telegram", "tg", "tele", "telegram code", "tg code", "t.me", "تيليجرام", "تليجرام", "تلگرام"],
    "tiktok":        ["tiktok", "tik tok", "tikvideo", "tiktok code", "تيك توك", "تیک توک"],
    "snapchat":      ["snapchat", "snap code", "سناب شات", "سناپ چت"],
    "twitter":       ["twitter", "x.com", "twitter code", "تويتر", "توییتر"],
    "discord":       ["discord", "discord code", "ديسكورد"],
    "viber":         ["viber", "viber code", "فايبر", "وایبر"],
    "line":          ["line app", "line code", "line verification", "لاين"],
    "wechat":        ["wechat", "we chat", "wechat code", "微信", "وي تشات"],
    "signal":        ["signal app", "signal code", "سيجنال"],
    "linkedin":      ["linkedin", "linked in", "linkedin code", "لينكد إن"],
    "imo":           ["imo", "imo code", "imo verification", "ايمو"],
    "kakaotalk":     ["kakao", "kakaotalk", "kakao code", "كاكاو"],
    "qq":            ["tencent qq", "qq验证码"],
    "vk":            ["vkontakte", "vk code", "vk verification"],
    "messenger":     ["messenger", "fb messenger", "facebook messenger"],
    "meta":          ["meta code", "meta verification", "meta account", "meta platforms"],
    "threads":       ["threads", "threads code", "threads app", "threads verification"],
    "rednote":       ["rednote", "xiaohongshu", "red note", "小红书"],
    "reddit":        ["reddit", "redd.it", "reddit code", "reddit verification"],
    "skype":         ["skype", "skype code", "skype verification", "سكايب"],
    "zoom":          ["zoom", "zoom code", "zoom meeting", "zoom verification"],
    "pinterest":     ["pinterest", "pinterest code", "pinterest verification"],
    "twitch":        ["twitch", "twitch code", "twitch verification"],
    "likee":         ["likee", "likee code", "likee verification"],
    "zalo":          ["zalo", "zalo code", "zalo verification"],
    "kik":           ["kik messenger", "kik code"],
    "tumblr":        ["tumblr", "tumblr code"],
    "clubhouse":     ["clubhouse", "clubhouse code"],
    "bigo":          ["bigo", "bigo live", "bigo code"],
    "kwai":          ["kwai", "kwai code"],
    "hike":          ["hike messenger", "hike code"],

    # 🔵 Tech & Mail
    "teams":         ["microsoft teams", "ms teams", "teams code", "teams verification"],
    "gmail":         ["gmail", "google mail", "gmail code", "gmail verification"],
    "googledrive":   ["google drive", "googledrive", "gdrive", "drive.google"],
    "grokai":        ["grok", "grok ai", "xai", "grok code"],
    "github":        ["github", "git hub", "github code", "gh code"],
    "canva":         ["canva", "canva code", "canva verification"],
    "chatgpt":       ["chatgpt", "chat gpt", "openai", "chatgpt code", "openai code"],
    "google":        ["google account", "google voice", "جوجل", "غوغل"],
    "microsoft":     ["microsoft", "outlook", "live.com", "hotmail", "msn"],
    "apple":         ["apple", "icloud", "itunes", "apple id", "apple account"],
    "yahoo":         ["yahoo", "yahoo code", "ymail", "yahoo mail"],
    "protonmail":    ["proton", "protonmail", "proton mail"],
    "dropbox":       ["dropbox", "dropbox code"],
    "slack":         ["slack", "slack code", "slack verification"],
    "notion":        ["notion", "notion code"],
    "adobe":         ["adobe", "adobe id", "adobe code"],
    "cloudflare":    ["cloudflare", "cloudflare code"],
    "shopify":       ["shopify", "shopify code"],
    "netflix":       ["netflix", "netflix code", "netflix verification"],
    "spotify":       ["spotify", "spotify code", "spotify verification"],
    "youtube":       ["youtube", "youtube code", "youtube premium"],
    "disneyplus":    ["disney", "disney+", "disneyplus", "disney plus"],
    "hbo":           ["hbo", "hbo max", "hbo code"],
    "hulu":          ["hulu", "hulu code"],
    "amazonprime":   ["prime video", "amazon prime", "primevideo"],
    "deezer":        ["deezer", "deezer code"],
    "soundcloud":    ["soundcloud", "sound cloud"],

    # 💰 Crypto & Trading
    "binance":       ["binance", "bnb", "binance code", "binance verification"],
    "coinbase":      ["coinbase", "coinbase code"],
    "okx":           ["okx", "okex", "okx code"],
    "kucoin":        ["kucoin", "kucoin code"],
    "bybit":         ["bybit", "bybit code"],
    "huobi":         ["huobi", "htx", "huobi code"],
    "mexc":          ["mexc", "mexc code"],
    "trustwallet":   ["trust wallet", "trustwallet"],
    "kraken":        ["kraken", "kraken code"],
    "gateio":        ["gate.io", "gateio", "gate code"],
    "bitfinex":      ["bitfinex", "bitfinex code"],
    "crypto":        ["crypto.com", "crypto code", "crypto verification"],
    "metamask":      ["metamask", "meta mask", "metamask code"],
    "bitget":        ["bitget", "bitget code"],
    "pionex":        ["pionex", "pionex code"],
    "phemex":        ["phemex", "phemex code"],
    "bitmex":        ["bitmex", "bitmex code"],
    "etoro":         ["etoro", "etoro code"],

    # 💳 Finance & Wallets
    "bkash":         ["bkash", "b-kash", "bkash code", "bkash verification"],
    "nagad":         ["nagad", "nagad code", "nagad verification"],
    "rocket":        ["dutch bangla", "dutch-bangla"],
    "upay":          ["upay", "upay code"],
    "paypal":        ["paypal", "pay pal", "paypal code", "paypal verification"],
    "paytm":         ["paytm", "paytm code"],
    "cashapp":       ["cash app", "cashapp", "cash app code"],
    "wise":          ["wise", "transferwise", "wise transfer"],
    "mastercard":    ["mastercard", "master card", "mastercard code"],
    "tether":        ["tether", "usdt", "tether code"],
    "bolt":          ["bolt food", "bolt ride", "bolt driver", "bolt verification"],
    "gpay":          ["google pay", "gpay", "g pay", "google payment"],
    "applepay":      ["apple pay", "applepay"],
    "stripe":        ["stripe", "stripe code"],
    "skrill":        ["skrill", "skrill code"],
    "neteller":      ["neteller", "neteller code"],
    "revolut":       ["revolut", "revolut code"],
    "monzo":         ["monzo", "monzo code"],
    "chime":         ["chime", "chime code"],
    "zelle":         ["zelle", "zelle code"],
    "venmo":         ["venmo", "venmo code"],
    "payoneer":      ["payoneer", "payoneer code"],
    "momo":          ["mtn momo", "momo code"],
    "mpesa":         ["m-pesa", "mpesa", "safaricom"],
    "dana":          ["dana", "dana code", "dana verification"],
    "ovo":           ["ovo", "ovo code", "ovo verification"],
    "gopay":         ["gopay", "go-pay", "gojek pay"],
    "grab":          ["grabpay", "grab code"],
    "truemoney":     ["truemoney", "true money", "truewallet"],
    "alipay":        ["alipay", "ali pay", "alipay code", "支付宝"],
    "jazzcash":      ["jazzcash", "jazz cash", "jazzcash code"],
    "easypaisa":     ["easypaisa", "easy paisa", "easypaisa code"],
    "sadapay":       ["sadapay", "sada pay"],
    "nayapay":       ["nayapay", "naya pay"],
    "interac":       ["interac", "interac code"],
    "pix":           ["pix code", "pix verification"],
    "hsbc":          ["hsbc", "hsbc bank", "hsbc code", "hsbc verification"],

    # 🛒 E-commerce & Delivery
    "amazon":        ["amazon", "amzn", "amazon code", "amazon verification"],
    "ebay":          ["ebay", "ebay code"],
    "aliexpress":    ["aliexpress", "ali express", "aliexpress code"],
    "alibaba":       ["alibaba", "alibaba code"],
    "daraz":         ["daraz", "daraz code", "daraz verification"],
    "foodpanda":     ["foodpanda", "food panda"],
    "uber":          ["uber", "uber code", "uber verification", "uber eats"],
    "pathao":        ["pathao", "pathao ride"],
    "shein":         ["shein", "shein code", "shein verification"],
    "lazada":        ["lazada", "lazada code"],
    "shopee":        ["shopee", "shopee code", "shopee verification"],
    "tokopedia":     ["tokopedia", "tokopedia code"],
    "flipkart":      ["flipkart", "flipkart code"],
    "meesho":        ["meesho", "meesho code"],
    "noon":          ["noon code", "noon verification"],
    "temu":          ["temu", "temu code", "temu verification"],
    "olx":           ["olx", "olx code", "olx verification"],
    "careem":        ["careem", "careem code", "careem verification"],
    "zomato":        ["zomato", "zomato code"],
    "swiggy":        ["swiggy", "swiggy code"],
    "doordash":      ["doordash", "door dash"],
    "lyft":          ["lyft", "lyft code"],
    "instacart":     ["instacart", "instacart code"],
    "gojek":         ["gojek", "go-jek"],
    "rappi":         ["rappi", "rappi code"],

    # 🎮 Gaming
    "steam":         ["steam", "steam guard", "steam code"],
    "epicgames":     ["epic games", "epicgames", "epic code"],
    "roblox":        ["roblox", "roblox code"],
    "riotgames":     ["riot games", "valorant", "league of legends"],
    "garena":        ["garena", "free fire", "freefire"],
    "playstation":   ["playstation", "psn", "ps4", "ps5", "playstation code"],
    "xbox":          ["xbox", "xbox live", "xbox code", "xbox verification"],
    "nintendo":      ["nintendo", "nintendo code", "nintendo switch"],
    "pubg":          ["pubg", "pubg mobile", "battlegrounds"],
    "mobilelegends": ["mobile legends", "mobilelegends", "mlbb"],
    "codm":          ["call of duty", "codm", "cod mobile"],
    "apex":          ["apex legends", "apex code"],

    # 🎲 Betting & Casino
    "1xbet":         ["1xbet", "1x bet", "1xbet code"],
    "melbet":        ["melbet", "melbet code"],
    "linebet":       ["linebet", "linebet code"],
    "bet365":        ["bet365", "bet 365"],
    "megapari":      ["megapari", "megapari code"],
    "betwinner":     ["betwinner", "bet winner"],
    "mostbet":       ["mostbet", "most bet"],
    "pinup":         ["pin-up bet", "pinup bet", "pin up casino"],
    "parimatch":     ["parimatch", "pari match"],
    "betway":        ["betway", "betway code"],
    "draftkings":    ["draftkings", "draft kings"],
    "fanduel":       ["fanduel", "fan duel"],

    # ❤️ Dating
    "tinder":        ["tinder", "tinder code"],
    "bumble":        ["bumble", "bumble code"],
    "badoo":         ["badoo", "badoo code"],
    "hinge":         ["hinge", "hinge code"],
    "okcupid":       ["okcupid", "ok cupid"],
    "grindr":        ["grindr", "grindr code"],

    # 🚗 Ride & Transport
    "indriver":      ["indriver", "indrive", "in driver"],
    "yandex":        ["yandex", "yandex go", "yandex taxi"],
    "ola":           ["ola cab", "ola code"],
}


def _country_code_matches(c, iso, name):
    """Match a stored country code/name (e.g. voltx country key) against a flag
    entry's iso/name. Always requires an EXACT match (after normalizing case
    and separators) — substring matching is unsafe for country names because
    many real country names contain another real country name as a substring,
    e.g. 'GUINEA' is inside both 'EQUATORIAL GUINEA' and 'GUINEA-BISSAU',
    'NIGER' is inside 'NIGERIA', 'SUDAN' is inside 'SOUTH SUDAN', 'KOREA' is
    inside both 'NORTH KOREA' and 'SOUTH KOREA', and short ISO codes like 'SL'
    are literally contained inside unrelated words like 'ISLANDS'. Any of
    these previously caused the wrong flag/country to be shown."""
    c_up = re.sub(r"[\s\-_]+", " ", str(c).upper().strip())
    if not c_up:
        return False
    name_up = re.sub(r"[\s\-_]+", " ", str(name).upper().strip())
    iso_up = str(iso).upper().strip()
    return c_up == iso_up or c_up == name_up

def _kw_matches(kw, text_lower):
    """Match keyword against lowercase text. Short keywords (≤3 chars) require word boundaries
    to prevent false positives like 'wa' matching 'was', 'want', 'swap' etc."""
    if len(kw) <= 3:
        return bool(re.search(r'(?<![a-z0-9])' + re.escape(kw) + r'(?![a-z0-9])', text_lower))
    return kw in text_lower

def detect_service(text):
    text_lower = str(text).lower()
    for service_key, keywords in SERVICE_SMS_KEYWORDS.items():
        for kw in keywords:
            if _kw_matches(kw, text_lower):
                return service_key.upper()
    return None

def _e(name, char, eid):
    return (name, f'<tg-emoji emoji-id="{eid}">{char}</tg-emoji>')

def _eu(name, char):
    """Unknown/generic service emoji using the default unknown emoji ID."""
    return name, f'<tg-emoji emoji-id="5253742260054409879">{char}</tg-emoji>'

_GENERIC_EMOJI_ID = "5253742260054409879"

def _format_svc(app_full_name: str, prem_app_html: str) -> str:
    """Return the correct service display string.
    If the service has a real specific premium emoji ID → show the emoji AND
    the service name next to it so users see both the icon and the label.
    If it uses the generic placeholder ID or has no tg-emoji tag at all → the
    service is "unknown", so show the bold service name instead of an emoji.
    """
    if ('<tg-emoji emoji-id="' in prem_app_html
            and _GENERIC_EMOJI_ID not in prem_app_html):
        return f"{prem_app_html} <b>{app_full_name}</b>"
    return f"<b>{app_full_name}</b>"

def _normalize_svc_name(name: str) -> str:
    """Normalize a service name for loose matching.
    Strips spaces, underscores, and hyphens, then uppercases.
    e.g. "TIK TOK" → "TIKTOK", "HSBC_UK" → "HSBCUK"
    """
    return re.sub(r'[\s_\-]+', '', name).upper()

def _svc_name_matches(service_key: str, app_key: str) -> bool:
    """Return True if service_key and app_key refer to the same service.
    Tries both raw substring matching AND normalized (space-stripped) matching
    so names like 'TIK TOK' match the 'TIKTOK' key, and 'HSBC UK' matches 'HSBC'.
    """
    su = service_key.upper()
    ak = app_key.upper()
    if su == ak or su in ak or ak in su:
        return True
    sn = _normalize_svc_name(service_key)
    an = _normalize_svc_name(app_key)
    return sn == an or sn in an or an in sn

def _get_svc_icon_info(service_key: str) -> tuple:
    """Return (emoji_id, emoji_char) for a service.

    emoji_id  — custom-emoji ID to use as icon_custom_emoji_id (any pack).
                None only if the service has the generic placeholder or no match.
    emoji_char — plain Unicode fallback character (e.g. '📞'), or '' if unknown.

    Matching is done with _svc_name_matches() so names with spaces/underscores
    (e.g. 'TIK TOK', 'HSBC UK', 'MARI BANK') correctly find their premium_apps
    entry regardless of whether the key uses spaces or not.
    """
    # 1. Check admin-configured premium_apps DB first (highest priority)
    apps_db = bot_settings.get("premium_apps", {})
    for app_key, app_data in apps_db.items():
        if _svc_name_matches(service_key, app_key):
            eid = app_data.get("id", "")
            char = app_data.get("char", "")
            if eid and eid != _GENERIC_EMOJI_ID:
                return eid, char
            # Found the service but only has generic/no emoji ID — return char only
            return None, char

    # 2. Fall back to built-in _DEFAULT_SERVICE_EMOJIS
    s_upper = service_key.upper()
    entry = _DEFAULT_SERVICE_EMOJIS.get(s_upper)
    if not entry:
        # Try normalized lookup in case the built-in key differs slightly
        s_norm = _normalize_svc_name(service_key)
        for key, val in _DEFAULT_SERVICE_EMOJIS.items():
            if _normalize_svc_name(key) == s_norm:
                entry = val
                break
    if entry:
        _, html_str = entry
        m_id = re.search(r'emoji-id="(\d+)"', html_str)
        m_ch = re.search(r'>(.*?)</tg-emoji>', html_str)
        char = m_ch.group(1) if m_ch else ""
        if m_id:
            eid = m_id.group(1)
            if eid != _GENERIC_EMOJI_ID:
                return eid, char
        return None, char

    return None, ""

def _get_svc_icon_id(service_key: str) -> str | None:
    """Return the custom-emoji ID for a service button icon (backwards compat).
    Use _get_svc_icon_info() when you also need the fallback char.
    """
    eid, _ = _get_svc_icon_info(service_key)
    return eid

def _svc_display_name(service_key: str) -> str:
    """Return clean display name for a service key (e.g. FACEBOOK -> Facebook)."""
    if not service_key:
        return "Service"
    up = str(service_key).strip().upper()
    entry = _DEFAULT_SERVICE_EMOJIS.get(up)
    if isinstance(entry, (tuple, list)) and entry and entry[0]:
        return str(entry[0])
    if isinstance(entry, dict) and entry.get("name"):
        return str(entry["name"])
    s = str(service_key).strip()
    if s.isupper() and len(s) > 3:
        return s.capitalize()
    return s

def _svc_btn(service_key: str, callback_data: str, style: str = "primary", label_override: str = None) -> dict:
    """Build an inline keyboard button for a service.
    Uses icon_custom_emoji_id when a real emoji ID is found (any pack).
    Falls back to prepending the plain Unicode char to the button text when no
    compatible icon ID exists, so users always see *some* emoji for the service.
    """
    icon_id, icon_char = _get_svc_icon_info(service_key)
    btn_text = label_override if label_override is not None else service_key
    if icon_id:
        return {"text": btn_text, "icon_custom_emoji_id": icon_id,
                "callback_data": callback_data, "style": style}
    elif icon_char:
        return {"text": f"{icon_char} {btn_text}", "callback_data": callback_data, "style": style}
    else:
        return {"text": btn_text, "callback_data": callback_data, "style": style}

_DEFAULT_SERVICE_EMOJIS = {
    # Social & Chat
    "WHATSAPP":      _e("WhatsApp",        "💬", "5334998226636390258"),
    "FACEBOOK":      _e("Facebook",        "📘", "5323261730283863478"),
    "INSTAGRAM":     _e("Instagram",       "📸", "5319160079465857105"),
    "MESSENGER":     _e("Messenger",       "💬", "5323687726615119535"),
    "META":          _e("Meta",            "🔵", "5321447183910716259"),
    "TELEGRAM":      _e("Telegram",        "✈️", "5330237710655306682"),
    "TIKTOK":        _e("TikTok",          "🎵", "5327982530702359565"),
    "SNAPCHAT":      _e("Snapchat",        "👻", "5330248916224983855"),
    "TWITTER":       _e("Twitter/X",       "🐦", "5330337435500951363"),
    "DISCORD":       _e("Discord",         "🎮", "5325612636467903082"),
    "SIGNAL":        _e("Signal",          "🔵", "5328050550099427291"),
    "THREADS":       _e("Threads",         "🔗", "5334592721594105691"),
    "REDNOTE":       _e("RedNote",         "📕", "5334707727933390944"),
    "VK":            _e("VK",              "💙", "5334853932915114338"),
    "WECHAT":        _e("WeChat",          "🟢", "5332524123610430820"),
    "REDDIT":        _e("Reddit",          "🔴", "5330321861949539755"),
    "VIBER":         _eu("Viber",          "📳"),
    "LINE":          _eu("Line",           "💚"),
    "LINKEDIN":      _eu("LinkedIn",       "💼"),
    "IMO":           _e("Imo",              "📞", "5226479577185949100"),
    "KAKAOTALK":     _eu("KakaoTalk",      "💛"),
    "SKYPE":         _eu("Skype",          "🔵"),
    "ZOOM":          _eu("Zoom",           "🎦"),
    "PINTEREST":     _eu("Pinterest",      "📌"),
    "TWITCH":        _eu("Twitch",         "🟣"),
    "LIKEE":         _eu("Likee",          "🎬"),
    "ZALO":          _eu("Zalo",           "🔵"),
    "KIK":           _eu("Kik",            "🟢"),
    "TUMBLR":        _eu("Tumblr",         "🔵"),
    "CLUBHOUSE":     _eu("Clubhouse",      "🟢"),
    "BIGO":          _eu("Bigo Live",      "🎥"),
    "KWAI":          _eu("Kwai",           "🎵"),
    "QQ":            _eu("QQ",             "🐧"),
    # Tech & Mail
    "GMAIL":         _e("Gmail",           "📧", "5303416490295304868"),
    "GOOGLEDRIVE":   _e("Google Drive",    "📁", "5303051181851943323"),
    "GROKAI":        _e("Grok AI",         "🤖", "5454065032298009119"),
    "GITHUB":        _e("GitHub",          "🐙", "5303382121967001310"),
    "CANVA":         _e("Canva",           "🎨", "5429229538527690282"),
    "CHATGPT":       _e("ChatGPT",         "🤖", "5359726582447487916"),
    "MICROSOFT":     _e("Microsoft",       "🪟", "5370857634440170316"),
    "APPLE":         _e("Apple",           "🍎", "5334955749409834455"),
    "TEAMS":         _e("Teams",           "🟦", "5453866707888152017"),
    "GOOGLE":        _eu("Google",         "🔍"),
    "YAHOO":         _eu("Yahoo",          "🟣"),
    "PROTONMAIL":    _eu("ProtonMail",     "🟣"),
    "SLACK":         _eu("Slack",          "💬"),
    "NOTION":        _eu("Notion",         "📝"),
    "ADOBE":         _eu("Adobe",          "🔴"),
    "DROPBOX":       _eu("Dropbox",        "🔵"),
    # Entertainment
    "NETFLIX":       _e("Netflix",         "🎬", "5318911503938634641"),
    "SPOTIFY":       _e("Spotify",         "🎧", "5346074681004801565"),
    "YOUTUBE":       _eu("YouTube",        "▶️"),
    "DISNEYPLUS":    _eu("Disney+",        "🏰"),
    "HBO":           _eu("HBO Max",        "🎬"),
    "HULU":          _eu("Hulu",           "🟢"),
    "AMAZONPRIME":   _eu("Prime Video",    "📦"),
    "DEEZER":        _eu("Deezer",         "🎵"),
    "SOUNDCLOUD":    _eu("SoundCloud",     "🔶"),
    # Finance
    "PAYPAL":        _e("PayPal",          "💳", "5364111181415996352"),
    "MASTERCARD":    _e("Mastercard",      "💳", "5364036341610858181"),
    "TETHER":        _e("Tether",          "💵", "5359437015752401733"),
    "PAYTM":         _eu("Paytm",          "💰"),
    "CASHAPP":       _eu("Cash App",       "💵"),
    "WISE":          _eu("Wise",           "💸"),
    "BKASH":         _eu("bKash",          "🩷"),
    "NAGAD":         _eu("Nagad",          "🟠"),
    "ROCKET":        _eu("Rocket",         "🚀"),
    "UPAY":          _eu("Upay",           "💳"),
    "GPAY":          _eu("Google Pay",     "💳"),
    "APPLEPAY":      _eu("Apple Pay",      "💳"),
    "STRIPE":        _eu("Stripe",         "🔵"),
    "SKRILL":        _eu("Skrill",         "🟣"),
    "NETELLER":      _eu("Neteller",       "🔵"),
    "REVOLUT":       _eu("Revolut",        "🔵"),
    "MONZO":         _eu("Monzo",          "🔥"),
    "CHIME":         _eu("Chime",          "🟢"),
    "ZELLE":         _eu("Zelle",          "🔵"),
    "VENMO":         _eu("Venmo",          "🔵"),
    "PAYONEER":      _eu("Payoneer",       "🟠"),
    "MOMO":          _eu("MoMo",           "🟣"),
    "MPESA":         _eu("M-Pesa",         "🟢"),
    "DANA":          _eu("Dana",           "🔵"),
    "OVO":           _eu("OVO",            "🟣"),
    "GOPAY":         _eu("GoPay",          "🟢"),
    "GRAB":          _eu("GrabPay",        "🟢"),
    "TRUEMONEY":     _eu("TrueMoney",      "🔵"),
    "ALIPAY":        _eu("Alipay",         "💙"),
    "JAZZCASH":      _eu("JazzCash",       "🔴"),
    "EASYPAISA":     _eu("EasyPaisa",      "🟢"),
    "SADAPAY":       _eu("SadaPay",        "🟣"),
    "NAYAPAY":       _eu("NayaPay",        "🔵"),
    "INTERAC":       _eu("Interac",        "🔴"),
    "PIX":           _eu("Pix",            "🔵"),
    "HSBC":          _e("HSBC",            "🏦", "5161439019111810521"),
    # Crypto
    "BINANCE":       _e("Binance",         "🪙", "5888561507557447441"),
    "COINBASE":      _eu("Coinbase",       "🔵"),
    "OKX":           _eu("OKX",            "⬛"),
    "BYBIT":         _eu("Bybit",          "🟠"),
    "KUCOIN":        _eu("KuCoin",         "🟢"),
    "HUOBI":         _eu("Huobi",          "🔵"),
    "MEXC":          _eu("MEXC",           "🔵"),
    "TRUSTWALLET":   _eu("Trust Wallet",   "🔵"),
    "KRAKEN":        _eu("Kraken",         "🟣"),
    "GATEIO":        _eu("Gate.io",        "🔵"),
    "BITFINEX":      _eu("Bitfinex",       "🟢"),
    "CRYPTO":        _eu("Crypto.com",     "🔵"),
    "METAMASK":      _eu("MetaMask",       "🦊"),
    "BITGET":        _eu("Bitget",         "🔵"),
    "ETORO":         _eu("eToro",          "🟢"),
    # E-commerce & Delivery
    "UBER":          _e("Uber",            "🚗", "5298715455316303708"),
    "BOLT":          _e("Bolt",            "⚡", "5346188613602263703"),
    "AMAZON":        _eu("Amazon",         "📦"),
    "EBAY":          _eu("eBay",           "🛒"),
    "ALIEXPRESS":    _eu("AliExpress",     "🛍️"),
    "ALIBABA":       _eu("Alibaba",        "🛒"),
    "DARAZ":         _eu("Daraz",          "🛍️"),
    "FOODPANDA":     _eu("foodpanda",      "🐼"),
    "PATHAO":        _eu("Pathao",         "🚗"),
    "SHEIN":         _eu("Shein",          "👗"),
    "LAZADA":        _eu("Lazada",         "🛒"),
    "SHOPEE":        _eu("Shopee",         "🛒"),
    "TOKOPEDIA":     _eu("Tokopedia",      "🟢"),
    "FLIPKART":      _eu("Flipkart",       "🛒"),
    "MEESHO":        _eu("Meesho",         "🛍️"),
    "NOON":          _eu("Noon",           "🛒"),
    "TEMU":          _eu("Temu",           "🛒"),
    "OLX":           _eu("OLX",            "🟢"),
    "CAREEM":        _eu("Careem",         "🚗"),
    "ZOMATO":        _eu("Zomato",         "🔴"),
    "SWIGGY":        _eu("Swiggy",         "🟠"),
    "DOORDASH":      _eu("DoorDash",       "🔴"),
    "LYFT":          _eu("Lyft",           "🩷"),
    "INSTACART":     _eu("Instacart",      "🟢"),
    "GOJEK":         _eu("GoJek",          "🟢"),
    "RAPPI":         _eu("Rappi",          "🟡"),
    # Gaming
    "STEAM":         _e("Steam",           "🎮", "5373144051690258848"),
    "ROBLOX":        _eu("Roblox",         "🎲"),
    "GARENA":        _eu("Garena",         "🔥"),
    "PLAYSTATION":   _eu("PlayStation",    "🎮"),
    "EPICGAMES":     _eu("Epic Games",     "🎮"),
    "RIOTGAMES":     _eu("Riot Games",     "⚔️"),
    "XBOX":          _eu("Xbox",           "🟢"),
    "NINTENDO":      _eu("Nintendo",       "🔴"),
    "PUBG":          _eu("PUBG",           "🎯"),
    "MOBILELEGENDS": _eu("Mobile Legends", "⚔️"),
    "CODM":          _eu("Call of Duty",   "🎮"),
    "APEX":          _eu("Apex Legends",   "🎯"),
    # Betting
    "1XBET":         _eu("1xBet",          "🎲"),
    "MELBET":        _eu("Melbet",         "🎲"),
    "LINEBET":       _eu("LineBet",        "🎲"),
    "BET365":        _eu("Bet365",         "🎲"),
    "MEGAPARI":      _eu("Megapari",       "🎲"),
    "BETWINNER":     _eu("BetWinner",      "🎲"),
    "MOSTBET":       _eu("Mostbet",        "🎲"),
    "PINUP":         _eu("Pin-Up",         "🎲"),
    "PARIMATCH":     _eu("Parimatch",      "🎲"),
    "BETWAY":        _eu("Betway",         "🎲"),
    "DRAFTKINGS":    _eu("DraftKings",     "🏈"),
    "FANDUEL":       _eu("FanDuel",        "🏈"),
    # Dating
    "TINDER":        _eu("Tinder",         "🔥"),
    "BUMBLE":        _eu("Bumble",         "🐝"),
    "BADOO":         _eu("Badoo",          "❤️"),
    "HINGE":         _eu("Hinge",          "❤️"),
    "OKCUPID":       _eu("OkCupid",        "❤️"),
    "GRINDR":        _eu("Grindr",         "🟡"),
    # Transport
    "INDRIVER":      _eu("inDriver",       "🚗"),
    "YANDEX":        _eu("Yandex Go",      "🚖"),
    "OLA":           _eu("Ola",            "🚖"),
}


def get_service_info_html(service_text, msg_text=""):
    s = str(service_text).upper().strip()
    m = str(msg_text).lower().strip()
    apps = bot_settings.get("premium_apps", {})

    # Is service_text purely numeric? (e.g. CLI="372828") → not a service name
    _is_numeric = bool(re.match(r'^\+?[\d\s\-]+$', s.strip())) if s else True

    detected_service = s

    if s and not _is_numeric:
        # Priority 1: CLI/service_text is a real name — try to match against known services
        cli_mapped = None
        s_lower = s.lower()
        for service_key, keywords in SERVICE_SMS_KEYWORDS.items():
            for kw in keywords:
                if _kw_matches(kw, s_lower):
                    cli_mapped = service_key.upper()
                    break
            if cli_mapped:
                break
        if cli_mapped:
            detected_service = cli_mapped
        else:
            # CLI name not found in keywords (e.g. "Panel 1", unknown panel name)
            # → Priority 2: try message body
            if m:
                for service_key, keywords in SERVICE_SMS_KEYWORDS.items():
                    for kw in keywords:
                        if _kw_matches(kw, m):
                            detected_service = service_key.upper()
                            break
                    if detected_service != s:
                        break
    else:
        # CLI is numeric or empty → Priority 2: detect from message body
        if m:
            for service_key, keywords in SERVICE_SMS_KEYWORDS.items():
                for kw in keywords:
                    if _kw_matches(kw, m):
                        detected_service = service_key.upper()
                        break
                if detected_service != s:
                    break

    clean_s = re.sub(r'[^\w\s]', '', detected_service).strip()

    # 1. Check admin-configured premium_apps first
    for app_name, data in apps.items():
        if app_name == detected_service or app_name == clean_s or app_name in detected_service or detected_service in app_name:
            full_name = data.get("name", app_name.title())
            char = data.get("char", "📱")
            eid = data.get("id")
            if eid: return full_name, f'<tg-emoji emoji-id="{eid}">{char}</tg-emoji>'
            return full_name, char

    # 2. Fall back to built-in emoji map for common services
    if clean_s in _DEFAULT_SERVICE_EMOJIS:
        return _DEFAULT_SERVICE_EMOJIS[clean_s]
    for key, val in _DEFAULT_SERVICE_EMOJIS.items():
        if key in clean_s or clean_s in key:
            return val

    if len(detected_service) > 20:
        return "Message", '<tg-emoji emoji-id="5253742260054409879">💬</tg-emoji>'

    # Empty detected_service means no CLI and no keyword match — show "SMS"
    # instead of a blank name (callers now pass "" instead of panel_name).
    if not detected_service.strip():
        return "SMS", '<tg-emoji emoji-id="5253742260054409879">📱</tg-emoji>'

    return detected_service.title(), '<tg-emoji emoji-id="5253742260054409879">📱</tg-emoji>'

def detect_language(text):
    if not text: return "#EN"
    text_str = str(text)


    if any('\u0600' <= c <= '\u06ff' for c in text_str): return "#AR" # Arabic / Persian / Urdu
    if any('\u0980' <= c <= '\u09ff' for c in text_str): return "#BN" # Bengali
    if any('\u0900' <= c <= '\u097f' for c in text_str): return "#HI" # Hindi / Marathi / Nepali
    if any('\u0a00' <= c <= '\u0a7f' for c in text_str): return "#PA" # Punjabi (Gurmukhi)
    if any('\u0a80' <= c <= '\u0aff' for c in text_str): return "#GU" # Gujarati
    if any('\u0b00' <= c <= '\u0b7f' for c in text_str): return "#OR" # Odia
    if any('\u0b80' <= c <= '\u0bff' for c in text_str): return "#TA" # Tamil
    if any('\u0c00' <= c <= '\u0c7f' for c in text_str): return "#TE" # Telugu
    if any('\u0c80' <= c <= '\u0cff' for c in text_str): return "#KN" # Kannada
    if any('\u0d00' <= c <= '\u0d7f' for c in text_str): return "#ML" # Malayalam
    if any('\u0d80' <= c <= '\u0dff' for c in text_str): return "#SI" # Sinhala
    if any('\u0e00' <= c <= '\u0e7f' for c in text_str): return "#TH" # Thai
    if any('\u0e80' <= c <= '\u0eff' for c in text_str): return "#LO" # Lao
    if any('\u0f00' <= c <= '\u0fff' for c in text_str): return "#BO" # Tibetan
    if any('\u1000' <= c <= '\u109f' for c in text_str): return "#MY" # Burmese (Myanmar)
    if any('\u1200' <= c <= '\u137f' for c in text_str): return "#AM" # Amharic (Ethiopic)
    if any('\u1780' <= c <= '\u17ff' for c in text_str): return "#KM" # Khmer
    if any('\u10a0' <= c <= '\u10ff' for c in text_str): return "#KA" # Georgian
    if any('\u0530' <= c <= '\u058f' for c in text_str): return "#HY" # Armenian
    if any('\u0590' <= c <= '\u05ff' for c in text_str): return "#HE" # Hebrew
    if any('\u0370' <= c <= '\u03ff' for c in text_str): return "#EL" # Greek
    if any('\u0400' <= c <= '\u04ff' for c in text_str): return "#RU" # Russian / Ukrainian (Cyrillic)
    if any('\u4e00' <= c <= '\u9fff' for c in text_str): return "#ZH" # Chinese
    if any('\u3040' <= c <= '\u309f' or '\u30a0' <= c <= '\u30ff' for c in text_str): return "#JA" # Japanese
    if any('\uac00' <= c <= '\ud7af' for c in text_str): return "#KO" # Korean


    text_lower = text_str.lower()
    
    # Asian / Pacific
    if any(w in text_lower for w in ["kode verifikasi", "jangan bagikan", "rahasia"]): return "#ID" # Indonesian
    if any(w in text_lower for w in ["kod pengesahan", "jangan kongsi"]): return "#MS" # Malay
    if any(w in text_lower for w in ["mã của bạn", "không chia sẻ", "mã xác minh"]): return "#VN" # Vietnamese
    if any(w in text_lower for w in ["ang iyong code", "huwag ibahagi"]): return "#TL" # Tagalog / Filipino
    
    # European / Americas
    if any(w in text_lower for w in ["código", "tu código", "verificación", "no compartas"]): return "#ES" # Spanish
    if any(w in text_lower for w in ["seu código", "código de verificação", "não compartilhe"]): return "#PT" # Portuguese
    if any(w in text_lower for w in ["code secret", "ne partagez pas", "votre code"]): return "#FR" # French
    if any(w in text_lower for w in ["dein code", "bestätigungscode", "nicht teilen"]): return "#DE" # German
    if any(w in text_lower for w in ["il tuo codice", "codice di verifica", "non condividere"]): return "#IT" # Italian
    if any(w in text_lower for w in ["twój kod", "nie udostępniaj", "kod weryfikacyjny"]): return "#PL" # Polish
    if any(w in text_lower for w in ["doğrulama kodu", "paylaşmayın", "onay kodu"]): return "#TR" # Turkish
    if any(w in text_lower for w in ["jouw code", "verificatiecode", "niet delen"]): return "#NL" # Dutch
    if any(w in text_lower for w in ["din kod", "verifieringskod", "dela inte"]): return "#SV" # Swedish
    if any(w in text_lower for w in ["bekræftelseskode", "del ikke"]): return "#DA" # Danish
    if any(w in text_lower for w in ["bekreftelseskode", "ikke del"]): return "#NO" # Norwegian
    if any(w in text_lower for w in ["vahvistuskoodi", "älä jaa"]): return "#FI" # Finnish
    if any(w in text_lower for w in ["váš kód", "ověřovací kód", "nesdílejte"]): return "#CS" # Czech
    if any(w in text_lower for w in ["overovací kód", "nezdieľajte"]): return "#SK" # Slovak
    if any(w in text_lower for w in ["ellenőrző kód", "ne oszd meg"]): return "#HU" # Hungarian
    if any(w in text_lower for w in ["codul tău", "codul de verificare", "nu partaja"]): return "#RO" # Romanian
    if any(w in text_lower for w in ["kontrolni kod", "kod za potvrdu", "ne delite"]): return "#HR" # Croatian/Serbian
    if any(w in text_lower for w in ["код за потвърждение", "не споделяйте"]): return "#BG" # Bulgarian
    if any(w in text_lower for w in ["ваш код", "код підтвердження"]): return "#UK" # Ukrainian
    
    # African
    if any(w in text_lower for w in ["msimbo wako", "usishiriki"]): return "#SW" # Swahili
    if any(w in text_lower for w in ["verifikasiekode", "moenie deel nie"]): return "#AF" # Afrikaans
    

    return "#EN"

def parse_chat_id(text):
    text = text.strip()
    if text.startswith("-100") or (text.startswith("-") and text[1:].isdigit()):
        return text
    if "t.me/" in text:
        parts = text.split("/")
        username = parts[-1]
        if username: return "@" + username if not username.startswith("@") else username
    if text.startswith("@"):
        return text
    return "@" + text

def is_admin(user_id):
    return user_id in bot_settings["admins"] or user_id == OWNER_ID

def is_country_locked(service: str, country: str) -> bool:
    """Return True if this service+country combination is locked by admin."""
    locked = bot_settings.get("locked_countries", {})
    return country in locked.get(service, [])

def _service_visible_to_users(service: str) -> bool:
    """Return True if this service has at least one unlocked country visible to users."""
    local_cnts = set(b["country"] for b in number_batches.values() if b["service"] == service and b["numbers"])
    voltx_cnts  = set(bot_settings.get("voltx_services", {}).get(service, {}).keys())
    stex_cnts   = set(bot_settings.get("stex_services",  {}).get(service, {}).keys())
    ivasms_cnts = set(bot_settings.get("ivasms_services", {}).get(service, {}).keys())
    mk_cnts     = set(bot_settings.get("mknetwork_services", {}).get(service, {}).keys())
    all_cnts = local_cnts.union(voltx_cnts).union(stex_cnts).union(ivasms_cnts).union(mk_cnts)
    # Service is visible only if at least one country is NOT locked
    return any(not is_country_locked(service, c) for c in all_cnts)

_fj_cache = {}      # {user_id: (result_bool, timestamp)}
_FJ_CACHE_TTL = 120  # seconds — avoid live API call on every button press

_fj_meta_cache = {}  # {ch: (url, title, ts)}

def check_force_join(user_id):
    if not bot_settings["fj_on"] or not bot_settings["fj_channels"]: return True
    if is_admin(user_id): return True
    _now = time.time()
    cached = _fj_cache.get(user_id)
    if cached and (_now - cached[1] < _FJ_CACHE_TTL):
        return cached[0]
    channels = list(bot_settings["fj_channels"])

    def _check_one(ch):
        try:
            res = api_call("getChatMember", {"chat_id": ch, "user_id": user_id}, _retry=1, _timeout=6)
            if res.get("ok"):
                return res["result"].get("status", "left") not in ("left", "kicked")
            return False
        except Exception:
            return False

    if len(channels) == 1:
        ok = _check_one(channels[0])
    else:
        with ThreadPoolExecutor(max_workers=min(6, len(channels))) as pool:
            ok = all(pool.map(_check_one, channels))

    _fj_cache[user_id] = (ok, _now)
    return ok

def _get_fj_invite_link(ch):
    ch_s = str(ch)
    if ch_s.startswith("@"):
        return f"https://t.me/{ch_s.lstrip('@')}"
    cached = _fj_meta_cache.get(("link", ch_s))
    if cached and (time.time() - cached[1] < 600):
        return cached[0]
    inv = api_call("exportChatInviteLink", {"chat_id": ch}, _retry=1, _timeout=6)
    url = inv["result"] if inv.get("ok") else ""
    if not url:
        chat_info = api_call("getChat", {"chat_id": ch}, _retry=1, _timeout=6)
        url = chat_info.get("result", {}).get("invite_link", "")
    if url:
        _fj_meta_cache[("link", ch_s)] = (url, time.time())
    return url

def _get_chat_title(ch):
    """Fetch the title/name of a channel or group from Telegram (cached 10 min)."""
    ch_str = str(ch)
    cached = _fj_meta_cache.get(("title", ch_str))
    if cached and (time.time() - cached[1] < 600):
        return cached[0]
    try:
        ch_info = api_call("getChat", {"chat_id": ch}, _retry=1, _timeout=6)
        result = ch_info.get("result", {})
        username = result.get("username")
        title = result.get("title")
        val = username or title
        if val:
            _fj_meta_cache[("title", ch_str)] = (val, time.time())
            return val
    except Exception:
        pass
    return ch_str[1:] if ch_str.startswith("@") else ch_str

def send_force_join_msg(chat_id):
    kb = []
    for ch in bot_settings["fj_channels"]:
        url = _get_fj_invite_link(ch)
        if url and str(url).startswith("http"):
            ch_name = _get_chat_title(ch)
            btn_label = ch_name if ch_name else "Join Channel"
            kb.append([{"text": btn_label, "icon_custom_emoji_id": "5789428375261023681", "url": url, "style": "primary"}])
    kb.append([{"text": "I Joined — Check Now", "icon_custom_emoji_id": "5352694861990501856", "callback_data": "check_fj", "style": "success"}])
    send_message(chat_id, render_body_text(f"{PEM['warn']} <b>Join our channel(s) first to use the bot!</b>\n\n{PEM['link']} Click the button below, join, then press <b>I Joined</b>."), reply_markup={"inline_keyboard": kb})

def is_user_banned(user_id):
    if is_admin(user_id): return False
    now_b = time.time()
    cached_b = user_banned_cache.get(user_id)
    if cached_b and now_b - cached_b['time'] < 60:
        return cached_b['banned']
    u_cached = user_cache.get(user_id)
    if u_cached is not None:
        banned = bool(u_cached.get("banned", False))
        user_banned_cache[user_id] = {'banned': banned, 'time': now_b}
        return banned
    with db_lock:
        conn = get_db_conn()
        row = conn.execute("SELECT banned FROM users WHERE user_id=?", (user_id,)).fetchone()
        conn.close()
    banned = bool(row[0]) if row else False
    user_banned_cache[user_id] = {'banned': banned, 'time': now_b}
    return banned


# ==========================================
# Captcha Auto Login & Parsing Core
# ==========================================
def extract_otp_code(text):
    clean_text = re.sub(r'[\u200B-\u200D\uFEFF]', '', str(text))

    # 0. Strip date/timestamp patterns FIRST — before ANY digit-pattern
    # matching. Without this, a plain timestamp like "2026-07-13 08:13:13"
    # gets misread by the 2-part/3-part rules below as a multi-segment OTP
    # (e.g. "07-13 08" -> "071308"), because those rules only ran the
    # date-exclusion check for a month-like middle segment (01-12) — a day
    # segment like "13" slipped right past it. Stripping real dates/times
    # up front removes the false-positive at the source, for every branch.
    clean_text = re.sub(r'\d{4}[-/]\d{2}[-/]\d{2}(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?', ' ', clean_text)
    clean_text = re.sub(r'\d{1,2}[-/]\d{1,2}[-/]\d{4}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?', ' ', clean_text)
    clean_text = re.sub(r'(?<!\d)\d{1,2}:\d{2}(?::\d{2})?(?!\d)', ' ', clean_text)

    # 1. Keyword-based — HIGHEST PRIORITY
    # Broad match: keyword + up to 60 non-digit/non-newline chars (lazy) + number.
    # Handles all forms:
    #   "Your code is 04870"            keyword → connector → number
    #   "Votre code est 1759227"         French "est" connector
    #   "Code Snapchat : 121059"         word between keyword and ":"
    #   "OTP: 1234"  "رمز: 9999"         direct separator
    otp_keywords = [
        'your code', 'votre code', 'code secret', 'code',
        'otp', 'pin', 'verification', 'auth',
        'secret', 'رمز', 'كود', 'كد', 'код',
    ]
    keywords_pattern = '|'.join(re.escape(k) for k in otp_keywords)
    keyword_match = re.search(
        rf'(?:{keywords_pattern})\b[^0-9\n]{{0,60}}?([0-9]{{4,10}})(?!\d)',
        clean_text, re.I
    )
    if keyword_match:
        return keyword_match.group(1)

    # Reverse form: "08076 is your code / OTP / account"
    keyword_match_rev = re.search(r'([0-9]{4,10})\s+is\s+(?:your|the)\b', clean_text, re.I)
    if keyword_match_rev:
        return keyword_match_rev.group(1)

    # 2. Multi-part OTPs (e.g. 123-456 or 809-761) — date patterns explicitly excluded
    # 2-part: 123-456 or 536 714
    two_part = re.search(r'(?<!\d)(\d{3})[-\s](\d{3})(?!\d)', clean_text)
    if two_part:
        return two_part.group(1) + two_part.group(2)
    # 3-part: 80-97-61 — skip if middle segment is 01-12 (date month)
    for cand in re.finditer(r'(?<!\d)\d{2}[-\s]\d{2}[-\s]\d{2}(?!\d)', clean_text):
        parts = re.split(r'[-\s]+', cand.group(0))
        try:
            if 1 <= int(parts[1]) <= 12:
                continue
        except (ValueError, IndexError):
            pass
        return cand.group(0).replace('-', '').replace(' ', '')

    # 3. Google OTP
    g_match = re.search(r'G-(\d{6})', clean_text, re.IGNORECASE)
    if g_match: return g_match.group(1)

    # 4. Digit fallback — strip date/time stamps first to avoid extracting year (e.g. "2026")
    clean_fallback = re.sub(r'\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2}:\d{2})?', '', clean_text)
    clean_fallback = re.sub(r'\d{2}/\d{2}/\d{4}', '', clean_fallback)
    digit_matches = re.findall(r'(?<!\d)\d{4,8}(?!\d)', clean_fallback)
    if digit_matches: return digit_matches[0]

    return None

_panel_parse_err_ts = {}

def parse_panel_response(response_text, p_config=None):
    results = []
    p_type = p_config.get("type", "API Panel") if p_config else "API Panel"
    
    n_col_name = p_config.get("num_col_name", "number").lower() if p_config else "number"
    m_col_name = p_config.get("msg_col_name", "message").lower() if p_config else "message"
    n_idx = int(p_config.get("num_col_idx", 1)) - 1 if p_config and p_config.get("num_col_idx") else 1
    m_idx = int(p_config.get("msg_col_idx", 2)) - 1 if p_config and p_config.get("msg_col_idx") else 2

    _CLI_HDR_WORDS = ["cli", "client", "service", "app", "provider", "application", "sender", "source"]

    if p_type == "Auto Captcha Panel":
        try:
            soup = BeautifulSoup(response_text, 'html.parser')
            tables = soup.find_all('table')
            
            for table in tables:
                rows = table.find_all('tr')
                if not rows: continue

                final_n_idx = n_idx
                final_m_idx = m_idx
                final_c_idx = -1  # CLI column index; -1 = not found

                header_cells = rows[0].find_all(['th', 'td'])
                for i, cell in enumerate(header_cells):
                    c_text = cell.get_text(strip=True).lower()
                    if n_col_name in c_text or "number" in c_text or "phone" in c_text or "msisdn" in c_text:
                        final_n_idx = i
                    if m_col_name in c_text or "message" in c_text or "sms" in c_text or "text" in c_text:
                        final_m_idx = i
                    if any(w in c_text for w in _CLI_HDR_WORDS):
                        final_c_idx = i

                for row in rows:
                    cols = row.find_all(['td', 'th'])

                    if all(c.name == 'th' for c in cols): continue
                    
                    if len(cols) > max(final_n_idx, final_m_idx):

                        num_text = cols[final_n_idx].get_text(separator=" ", strip=True)
                        msg_text = cols[final_m_idx].get_text(separator=" ", strip=True)
                        clean_num = re.sub(r'\D', '', num_text)

                        # Extract CLI from dedicated column if detected
                        cli_val = ""
                        if final_c_idx >= 0 and final_c_idx < len(cols):
                            raw_cli = cols[final_c_idx].get_text(strip=True)
                            if raw_cli and not re.match(r'^\+?[\d\s\-]+$', raw_cli):
                                cli_val = raw_cli

                        # If no CLI column, detect service from message body
                        if not cli_val:
                            cli_val = detect_service(msg_text) or ""

                        if clean_num and 5 <= len(clean_num) <= 18:
                            otp = extract_otp_code(msg_text)
                            if otp and len(msg_text) > 4:
                                row_cells2 = [c.get_text(separator=" ", strip=True) for c in cols]
                                results.append({"number": clean_num, "message": msg_text, "otp": otp, "cli": cli_val, "received_ts": _parse_row_timestamp(row_cells2)})
        except Exception as e:
            pass
        finally:
            soup.decompose()  # BUG FIX: free BeautifulSoup tree — prevents memory growth per poll cycle
    else:
        raw_stripped = (response_text or "").strip()
        if not raw_stripped or raw_stripped.startswith("<"):
            return results
        try:
            data = json.loads(raw_stripped)
            temp_results = []
            
            def process_item(item):
                pot_nums_list = []
                pot_msg = None
                pot_msg_is_bare = False
                values = []
                cli_hint = None  # initialised here so it's always defined

                if isinstance(item, dict):
                    lower_keys = {str(k).lower(): v for k, v in item.items()}
                    for k in ["number", "num", "phone", "msisdn", "sender", "to", "destination", "dest", "receiver", "mobile"]:
                        if k in lower_keys:
                            clean_val = re.sub(r'\D', '', str(lower_keys[k]))
                            if 5 <= len(clean_val) <= 18:
                                if clean_val not in pot_nums_list: pot_nums_list.append(clean_val)
                    for k in ["message", "msg", "sms", "content", "text", "body", "sms_text", "otp_message"]:
                        if k in lower_keys:
                            val = str(lower_keys[k])
                            # BUG FIX: was `> 4` which silently dropped valid 4-digit OTP
                            # messages like "1234" or "Your code: 1234" with short text.
                            # Changed to `>= 1` — the OTP extractor (extract_otp_code)
                            # decides whether the string contains a usable OTP; we must
                            # not pre-filter by length here.
                            if len(val) >= 1:
                                pot_msg = val
                                break
                    for k in ["cli", "client", "service", "app", "provider", "application", "from", "sender"]:
                        if k in lower_keys and str(lower_keys[k]).strip():
                            cli_hint = str(lower_keys[k]).strip()
                            break
                    values = list(item.values())
                elif isinstance(item, list):
                    values = item
                    # Format 1: [CLI, NUMBER, MESSAGE, DATETIME]
                    # e.g. ["HSBC", "966558961415", "Your one-time code...", "2026-07-13 06:42:52"]
                    # Detect CLI from first element if it looks like a service name
                    if values:
                        v0 = str(values[0]).strip()
                        # Service name: non-empty, ≤40 chars, no pure-digit sequence (4+),
                        # not a phone number (no string of 5+ digits)
                        if (v0 and 1 <= len(v0) <= 40
                                and not re.match(r'^\+?[\d\s\-]+$', v0)
                                and not re.search(r'\d{5,}', v0)):
                            cli_hint = v0


                for v in values:
                    if isinstance(v, (dict, list)) or v is None: continue
                    v_str = str(v).strip()
                    

                    clean_v = re.sub(r'\D', '', v_str)
                    if 7 <= len(clean_v) <= 18 and not re.search(r'[a-zA-Z]', v_str):

                        if not re.search(r'\d{4}[-/]\d{2}[-/]\d{2}', v_str) and not re.search(r'\d{2}:\d{2}:\d{2}', v_str) and "." not in v_str:
                            if clean_v not in pot_nums_list:
                                pot_nums_list.append(clean_v)
                    

                    # A message candidate is either normal text containing an OTP
                    # (len > 4, has non-digit chars) OR a BARE digit-only value that
                    # is itself the OTP (some panels return the raw code with no
                    # surrounding text at all, e.g. "63191"). Bare candidates must be
                    # OTP-length (4-8 digits) — anything 7+ digits could collide with
                    # a phone number, so only accept those if they weren't already
                    # captured as a phone-number candidate above.
                    is_bare_otp = (v_str.isdigit() and 4 <= len(v_str) <= 8
                                   and v_str not in pot_nums_list)
                    if (len(v_str) > 4 and not v_str.isdigit()) or is_bare_otp:
                        if extract_otp_code(v_str):
                            # A bare digit-only field (e.g. a time value with its
                            # colons stripped, like "17:13:13" -> "171313") is
                            # indistinguishable from a real bare OTP by pattern
                            # alone, and used to win here purely on string length.
                            # A real message WITH context (has "code"/keyword,
                            # non-digit chars, etc.) is always more trustworthy
                            # than a bare digit run, so it must never be displaced
                            # by one — only fall back to a bare candidate when no
                            # contextual message was found at all.
                            if pot_msg is None:
                                pot_msg = v_str
                                pot_msg_is_bare = is_bare_otp
                            elif is_bare_otp:
                                pass  # never override an existing candidate with a bare one
                            elif pot_msg_is_bare or len(v_str) > len(pot_msg):
                                pot_msg = v_str
                                pot_msg_is_bare = False
                                

                pot_num = None
                if pot_nums_list:
                    # Try to find a number that is actually assigned to an active
                    # user session.  The old loop was broken — it always did
                    # `matched_user_num = n; break` on the first iteration, making
                    # the session-match attempt a no-op and leaving the
                    # `elif len >= 2: pot_nums_list[1]` branch permanently dead.
                    # That caused panels whose JSON puts the SENDER number first
                    # (e.g. [sender, destination, message, datetime]) to always
                    # deliver the OTP to the sender's number instead of the
                    # user's rented destination number.
                    matched_user_num = None
                    for n in pot_nums_list:
                        n_clean = str(n).replace("+", "").replace(" ", "").replace("-", "").strip()
                        for _uid, _sess in list(user_active_sessions.items()):
                            for _act in _sess.get("nums", []):
                                _act_c = str(_act).replace("+", "").replace(" ", "").replace("-", "").strip()
                                if _numbers_match(_act_c, n_clean):
                                    matched_user_num = n
                                    break
                            if matched_user_num:
                                break
                        if matched_user_num:
                            break

                    if matched_user_num:
                        pot_num = matched_user_num
                    elif len(pot_nums_list) >= 2:
                        # No active-session match — prefer index 1 since many
                        # panels put a CLI/sender at index 0 and the destination
                        # (the rented number) at index 1.
                        pot_num = pot_nums_list[1]
                    else:
                        pot_num = pot_nums_list[0]
                            
                if pot_num and pot_msg:
                    otp = extract_otp_code(pot_msg)
                    if otp:
                        # cli_hint may come from dict keys OR list[0] (Format 1).
                        # Fall back to message-body detection if still empty.
                        final_cli = cli_hint or detect_service(pot_msg) or ""
                        received_ts = _parse_row_timestamp(item)
                        temp_results.append({"number": pot_num, "message": pot_msg, "otp": otp, "cli": final_cli, "received_ts": received_ts})
                        
            def traverse_json(node):
                if isinstance(node, list):
                    if len(node) > 0 and not isinstance(node[0], (dict, list)):
                        # It's a flat list representing one record
                        process_item(node)
                    for child in node:
                        if isinstance(child, (dict, list)):
                            traverse_json(child)
                elif isinstance(node, dict):
                    process_item(node)
                    for val in node.values():
                        if isinstance(val, (dict, list)):
                            traverse_json(val)

            traverse_json(data)
            
            # Remove duplicates that arise when traverse_json visits the same
            # record via multiple paths (e.g., a top-level list AND a nested
            # object within the same response).  The key intentionally does NOT
            # include CLI — the same JSON record may be reached once with a CLI
            # value and once without, producing different keys and two identical
            # OTP deliveries.  CLI is NOT a distinguishing identity field here;
            # it is enrichment data.  Two genuinely different OTPs from the same
            # number with the same code but different message text DO get different
            # keys because message is included.
            #
            # BUG FIX: received_ts MUST be included when available so that two
            # legitimately different OTPs (same number, same code, same message
            # text) that arrive at different seconds are NOT collapsed into one.
            # Example: number X sends OTP 1234 at 12:55:10 and again at 12:55:11
            # — previously both had the same uid and only the first was forwarded.
            # Now the per-second timestamp makes each uid unique, so both forward.
            # When received_ts is None (panel provides no timestamps) the old
            # ts-less key is used — two truly identical records with no timestamp
            # cannot be distinguished, so deduping them is still correct.
            seen = set()
            for r in temp_results:
                _r_ts = r.get("received_ts")
                uid = (
                    f"{r['number']}_{r['otp']}_{_msg_dedup_key(r.get('message', ''))}_{ int(_r_ts)}"
                    if _r_ts is not None
                    else f"{r['number']}_{r['otp']}_{_msg_dedup_key(r.get('message', ''))}"
                )
                if uid not in seen:
                    seen.add(uid)
                    results.append(r)
        except Exception as _parse_err:
            _p_lbl = (p_config.get("name") if isinstance(p_config, dict) else None) or "Panel"
            _now_pe = time.time()
            if _now_pe - _panel_parse_err_ts.get(_p_lbl, 0.0) >= 60.0:
                _panel_parse_err_ts[_p_lbl] = _now_pe
                print(f"[parse_panel_response] ({_p_lbl}) non-JSON/parse error: {_parse_err} | body={raw_stripped[:80]!r}")
        
    return results

# 🌟 Advanced Automated Background Captcha Solver 🌟
def attempt_auto_login(p, idx):
    login_url = p.get("login_url", "").strip()
    if not login_url.startswith("http"):
        login_url = "http://" + login_url
        
    if not login_url.lower().endswith('/login') and not login_url.lower().endswith('.php'):
        login_url = f"{login_url.rstrip('/')}/login"
        
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'
    })
    
    try:
        res = session.get(login_url, timeout=15)
        soup = BeautifulSoup(res.text, 'html.parser')
        all_text = res.text
        
        # 1. SOLVE CAPTCHA (Exact bot 3.py logic)
        captcha_match = re.search(r'(\d+\s*[\+\-\*]\s*\d+)\s*[=\?:]', all_text)
        if not captcha_match:
            captcha_match = re.search(r'what is\s*(\d+\s*[\+\-\*]\s*\d+)', all_text, re.I)
        if not captcha_match:
            elements = soup.find_all(["label", "div", "span", "p", "strong"])
            for el in elements:
                txt = el.get_text(separator=" ", strip=True)
                if any(op in txt for op in ["+", "-", "*"]):
                    m = re.search(r'(\d+\s*[\+\-\*]\s*\d+)', txt)
                    if m:
                        captcha_match = m
                        break
                        
        captcha_text = captcha_match.group(1) if captcha_match else "0 + 0"
        answer = "0"
        m2 = re.search(r'(\d+)\s*([\+\-\*])\s*(\d+)', captcha_text)
        if m2:
            a, op, b = int(m2.group(1)), m2.group(2), int(m2.group(3))
            if op == '+': answer = str(a + b)
            elif op == '-': answer = str(a - b)
            elif op == '*': answer = str(a * b)

        # 2. FIND FORM
        form = soup.find("form")
        if not form:
            p["login_status"] = "❌ No login form found"
            return False
            
        action = form.get("action")
        from urllib.parse import urljoin
        post_url = urljoin(login_url, action) if action else login_url

        form_data = {}
        for hidden in form.find_all("input", type="hidden"):
            name = hidden.get("name")
            if name: form_data[name] = hidden.get("value") or ""
        
        user_input = form.find("input", {"name": re.compile(r"user|email|id", re.I)}) or \
                     form.find("input", {"type": "text", "placeholder": re.compile(r"user|email", re.I)}) or \
                     form.find("input", {"type": "text"})
                     
        pass_input = form.find("input", {"name": re.compile(r"pass", re.I)}) or \
                     form.find("input", {"type": "password"})
                     
        captcha_input = form.find("input", {"placeholder": re.compile(r"answer|ans|code|verification|value|captcha", re.I)}) or \
                        form.find("input", {"name": re.compile(r"ans|captcha|ver|code", re.I)})
        
        user_field = user_input.get("name") if user_input else "username"
        pass_field = pass_input.get("name") if pass_input else "password"
        captcha_field = captcha_input.get("name") if captcha_input else "answer"

        form_data[user_field] = p.get("username", "")
        form_data[pass_field] = p.get("password", "")
        if captcha_field:
            form_data[captcha_field] = answer
        soup.decompose()  # BUG FIX: free login-page HTML tree — last use of soup is above

        # 3. SUBMIT
        login_req = session.post(post_url, data=form_data, allow_redirects=True, timeout=15)
        
        # 4. VERIFY (Exact bot 3.py check logic)
        msg_link = p.get("msg_link", "").strip()
        if not msg_link.startswith("http") and msg_link != "":
            msg_link = "http://" + msg_link
            
        check_url = msg_link if msg_link else f"{login_url.split('/login')[0]}/client/SMSCDRStats"
        
        check_res = session.get(check_url, timeout=10)
        
        if 'logout' in login_req.text.lower() or 'logout' in check_res.text.lower() or 'sms reports' in check_res.text.lower() or 'dashboard' in check_res.text.lower() or 'cdrs' in check_res.text.lower():
            panel_sessions[idx] = session
            p["login_status"] = "✅ Active & Fetching"
            return True
        else:

            p["login_status"] = f"❌ Login Failed (Math: {captcha_text} = {answer})"
            return False
            
    except Exception as e:
        p["login_status"] = f"❌ Error: {str(e)[:20]}"
        
    return False

def _wd_fee_for(amount):
    """Withdraw fee (set in DEV CONTROL) charged on this request; never more than the amount."""
    try:
        fee = float(bot_settings.get("withdraw_fee", 0) or 0)
    except Exception:
        fee = 0.0
    return round(min(max(fee, 0.0), float(amount)), 6)

def _wd_amount_lines(amount, fee, label="WITHDRAWAL"):
    """Admin-side amount lines: what to PAY (amount - fee) and what the user REQUESTED."""
    if fee and fee > 0:
        return (f"💳 <b>PAY AMOUNT:</b> {format_currency(max(amount - fee, 0.0))}\n"
                f"📥 <b>REQUESTED:</b> {format_currency(amount)} (fee {format_currency(fee)})")
    return f"💳 <b>{label}:</b> {format_currency(amount)}"

def _user_info_text(uid):
    """Compact user card for the USER INFO popup (Telegram alerts are limited to 200 chars)."""
    with db_lock:
        c = get_db_conn()
        u = c.execute("SELECT balance, total_otps, total_refers, banned, username, first_name FROM users WHERE user_id=?", (uid,)).fetchone()
        w = c.execute("SELECT COUNT(*), COALESCE(SUM(amount),0) FROM withdrawals WHERE user_id=? AND status='approved'", (uid,)).fetchone()
        c.close()
    if not u:
        return f"ID: {uid}\nUser not found in DB"
    uname = f"@{u[4]}" if u[4] else "no username"
    return (f"ID: {uid}\n{u[5] or '-'} | {uname}\n"
            f"Balance: {format_currency(u[0] or 0)}\n"
            f"OTP: {u[1] or 0} | Refer: {u[2] or 0}\n"
            f"Paid: {w[0]} ({format_currency(w[1])})\n"
            f"Banned: {'Yes' if u[3] else 'No'}")[:200]

def _otp_source_label(panel_name):
    """Human label for where an OTP came from: panel name + type (API / Panel)."""
    try:
        for p in bot_settings.get("panels", []):
            if p.get("name") == panel_name:
                kind = "API" if (p.get("api_url") or p.get("full_api_url")) else (p.get("type") or "Panel")
                return f"{panel_name} ({kind})"
    except Exception:
        pass
    return str(panel_name)

def _admin_otp_log(num, otp, service, source, owner_id=None, reward=0.0, assigned_service=None, iso=None, dup=0):
    """Admin-only log: every OTP, who received it (or that nobody owns it), the
    service and the panel/API it arrived from. Sent to bot_settings['otp_admin_group']."""
    grp = bot_settings.get("otp_admin_group")
    if not grp:
        return
    try:
        if not _otp_mark(f"adminlog_{owner_id}_{num}_{otp}_{dup}_{int(time.time() // 30)}"):
            return
        display = f"+{num}" if not str(num).startswith("+") else str(num)
        if owner_id:
            u = get_user(owner_id)
            nm = html.escape(str(u.get("first_name") or u.get("username") or owner_id))
            un = f" @{html.escape(str(u['username']))}" if u.get("username") else ""
            recv = f"<a href='tg://user?id={owner_id}'>{nm}</a>{un} (<code>{owner_id}</code>)"
        else:
            recv = "⚠️ <b>No owner</b> — arrived automatically, not assigned to any user"
        svc = html.escape(str(service or "Unknown"))
        if assigned_service and str(assigned_service).strip().lower() != str(service or "").strip().lower():
            svc += f" (assigned: {html.escape(str(assigned_service))})"
        lines = [
            "🛰 <b>OTP LOG</b>",
            f"🔑 OTP: <code>{html.escape(str(otp))}</code>",
            f"📞 Number: <code>{html.escape(display)}</code>" + (f" · {html.escape(str(iso))}" if iso else ""),
            f"🧩 Service: {svc}",
            f"📡 Source: {html.escape(str(source))}",
            f"👤 Received by: {recv}",
        ]
        if owner_id:
            lines.append(f"💰 Reward: {format_currency(reward or 0)}")
        lines.append(f"🕒 {_fmt_bdt(time.time())}")
        _kb = ({"inline_keyboard": [[{"text": "USER INFO", "callback_data": f"ouinfo_{owner_id}", "style": "primary"}]]}
               if owner_id else None)
        _enqueue_otp_send(send_otp_message, grp, render_body_text("\n".join(lines)), _kb)
    except Exception as e:
        print(f"[OTP-LOG] failed: {e}")

def _dispatch_otp_to_users(num, otp, msg_text, app_full_name, prem_app_html, panel_name="Panel", received_ts=None, dup_idx=0):
    """
    Find owners of `num`, send inbox OTP message, credit balance, update DB.
    Called via _enqueue_otp_send so it NEVER blocks the polling/monitor threads.
    received_ts: float Unix timestamp of the OTP record (used in inbox dedup key
    so that the same OTP code re-sent at a different time is still delivered).
    """
    display_num = f"+{num}" if not str(num).startswith("+") else str(num)
    lang = detect_language(msg_text)
    clean_api_num = str(num).replace("+", "").replace(" ", "").replace("-", "").strip()
    # `iso` (country code, used below in the inbox message) was never computed
    # in this function — every call raised a silent NameError inside the OTP
    # sender thread, so the inbox message was never built/sent at all. This
    # was the actual cause of "inbox OTPs not arriving".
    _char, iso = get_flag_and_code(num)

    remove_number_after_otp(clean_api_num)

    owners = []
    owner_assigned_service = {}
    owner_assigned_country = {}
    owner_assigned_at = {}
    for uid, session_data in list(user_active_sessions.items()):
        for act_num in session_data.get("nums", []):
            act_clean = str(act_num).replace("+", "").replace(" ", "").replace("-", "").strip()
            if _numbers_match(act_clean, clean_api_num):
                owners.append(uid)
                owner_assigned_service[uid] = session_data.get("service")
                owner_assigned_country[uid] = session_data.get("country")
                owner_assigned_at[uid] = session_data.get("assigned_at", 0)
                break

    # If the same number somehow ended up in multiple sessions, only forward
    # to the latest owner (highest assigned_at). Normal case = 1 owner.
    if len(owners) > 1:
        owners = [max(owners, key=lambda uid: owner_assigned_at.get(uid, 0))]
    else:
        owners = list(set(owners))

    # Nobody holds this number right now: check active bulk sessions first, then released owner window.
    if not owners:
        _now_b = time.time()
        with bulk_sessions_lock:
            _matched_bulks = [
                bs for bs in bulk_sessions.values()
                if bs.get("expires_at", 0) >= _now_b
                and any(_numbers_match(_clean_num_str(bn), clean_api_num) for bn in bs.get("numbers", []))
            ]
        if _matched_bulks:
            _best_bs = max(_matched_bulks, key=lambda b: b.get("created_at", 0))
            owners = [_best_bs["user_id"]]
            owner_assigned_service[_best_bs["user_id"]] = _best_bs.get("service")
            owner_assigned_country[_best_bs["user_id"]] = _best_bs.get("country")

    if not owners:
        _old = _find_released_owner(clean_api_num)
        if _old:
            owners = [_old["uid"]]
            owner_assigned_service[_old["uid"]] = _old.get("service")
            owner_assigned_country[_old["uid"]] = _old.get("country")

    # Record OTP into any matching active bulk session so DOWNLOAD OTP always stays up to date
    try:
        _now_rec = time.time()
        _updated_bulk = []
        with bulk_sessions_lock:
            for bs in bulk_sessions.values():
                if bs.get("expires_at", 0) >= _now_rec and any(_numbers_match(_clean_num_str(bn), clean_api_num) for bn in bs.get("numbers", [])):
                    _entry = {"number": display_num, "otp": str(otp), "message": str(msg_text or ""), "ts": _now_rec}
                    if not any(o.get("number") == _entry["number"] and o.get("otp") == _entry["otp"] and abs(_now_rec - o.get("ts", 0)) < 5 for o in bs.get("otps", [])):
                        bs.setdefault("otps", []).append(_entry)
                        _updated_bulk.append(dict(bs))
        for _ubs in _updated_bulk:
            _bulk_save_session(_ubs)
    except Exception as _be:
        print(f"[BULK] OTP log error: {_be}")
    for owner_id in owners:
        # One owner's send/DB failure must never stop the inbox OTP from
        # reaching the other owners of the same number.
        try:
            # Per-user inbox dedup: blocks the same OTP arriving via two
            # different paths (API panel + scraper2) from being delivered
            # twice to the same user's inbox.  Key includes the normalised
            # message text so that two distinct SMS messages that happen to
            # carry the same OTP code at the same second (different message
            # body, different sender) are still delivered separately.
            # A genuine re-send at a different timestamp always produces a
            # different key and is delivered correctly.
            _inbox_msg_key = _msg_dedup_key(msg_text)
            inbox_uid = (
                f"inbox_{owner_id}_{num}_{otp}_{_inbox_msg_key}_{int(received_ts)}"
                if received_ts is not None
                else f"inbox_{owner_id}_{num}_{otp}_{_inbox_msg_key}"
            )
            if dup_idx:
                inbox_uid += f"#{dup_idx}"
            if not _otp_mark(inbox_uid):
                continue

            assigned_service = owner_assigned_service.get(owner_id)
            if assigned_service:
                owner_app_full_name, owner_prem_app_html = get_service_info_html(assigned_service)
            else:
                owner_app_full_name, owner_prem_app_html = app_full_name, prem_app_html

            inbox_msg = _build_otp_inbox_msg(display_num, otp, msg_text, owner_app_full_name, owner_prem_app_html, iso)
            inbox_kb = [[{"text": f"{otp}", "icon_custom_emoji_id": "6068830682359010545",
                          "copy_text": {"text": otp}, "style": "primary"}]]

            reward = get_service_otp_reward(owner_app_full_name, owner_assigned_country.get(owner_id), assigned_service)
            if reward > 0:
                update_balance(owner_id, reward)
                inbox_kb.append([{"text": f"Added {format_currency(reward)}",
                                   "icon_custom_emoji_id": "5409048419211682843",
                                   "callback_data": "ignore", "style": "success"}])
            pay_ref_commission(owner_id, reward)
            at_log_otp(owner_id, num, assigned_service or app_full_name, owner_assigned_country.get(owner_id), reward)   # [admin-tools] history

            send_otp_message(owner_id, inbox_msg, reply_markup={"inline_keyboard": inbox_kb})
            _admin_otp_log(num, otp, app_full_name, _otp_source_label(panel_name), owner_id, reward, assigned_service, iso, dup_idx)

            with db_lock:
                conn = get_db_conn()
                conn.execute("UPDATE users SET total_otps=total_otps+1 WHERE user_id=?", (owner_id,))
                conn.commit()
                conn.close()
            if owner_id in user_cache:
                user_cache[owner_id]["total_otps"] = user_cache[owner_id].get("total_otps", 0) + 1
            lb_record_otp(owner_id)   # ← DB-backed leaderboard entry
            _today = datetime.now().strftime("%Y-%m-%d")
            # Track today's total earned (by_service already counted above for all OTPs)
            if today_stats.get("date") != _today:
                today_stats.update({"date": _today, "earned": 0.0, "by_service": {}})
            today_stats["earned"] = today_stats.get("earned", 0.0) + reward
        except Exception as e:
            print(f"[OTP] inbox dispatch failed for owner {owner_id}: {e}")
    if not owners:
        _otp_drop_stats["no_owner"] += 1
        _admin_otp_log(num, otp, app_full_name, _otp_source_label(panel_name), None, 0.0, None, iso, dup_idx)


def _process_otp_item(item, panel_name="Panel"):
    """
    Panel-worker HOT PATH — ONLY dedup + enqueue. Returns in microseconds.

    Under high panel load (50-200 new OTPs per poll cycle) the old approach
    blocked the panel worker thread for every OTP doing synchronous enrichment
    (flag lookup, service detect, regex, string formatting).  100 OTPs × 5ms
    each = 500 ms the panel cannot poll again — OTPs pile up on the server and
    the next cycle gets even more, compounding the delay.

    Fix: dedup here (fast — just a set lookup + lock), then hand the raw item
    to a sender thread via _enqueue_otp_send.  All enrichment runs in
    _enrich_and_forward_otp which executes in one of the 25 sender threads,
    completely independent of the panel poller.
    """
    num      = item["number"]
    otp      = item["otp"]
    msg_text = item["message"]
    # Dedup key — see full rule comment in _enrich_and_forward_otp below.
    _recv_ts  = item.get("received_ts")
    unique_id = _otp_row_uid(item)   # includes "#n" for identical repeat rows
    if not _otp_mark(unique_id):
        return  # already seen — panel worker done in ~1 µs
    if item.get("_dup_idx"):
        _otp_drop_stats["repeat_delivered"] += 1
    # All heavy work delegated — panel worker is back to polling immediately
    _enqueue_otp_send(_enrich_and_forward_otp, item, panel_name, _recv_ts)


def _enrich_and_forward_otp(item, panel_name, _recv_ts):
    """
    Runs in a sender thread (one of 25). Performs all enrichment and forwards
    to fw_groups + owner inbox. Panel worker never touches this code.

    Dedup key rules (for reference — the actual check is done in _process_otp_item):
      • Same number + same OTP + same message + different received time
        → different key → BOTH forwarded  ✅
      • Same number + same OTP + same message + same received time
        (true duplicate / same SMS seen from two sources) → forward ONCE  ✅
      • Same number + same time + different OTP or different message
        → different key → BOTH forwarded  ✅
    """
    num      = item["number"]
    otp      = item["otp"]
    msg_text = item["message"]

    # ── Flag + ISO ──────────────────────────────────────────────────────────
    try:
        char, iso = get_flag_and_code(num)
    except Exception as e:
        print(f"[OTP] get_flag_and_code failed: {e}")
        char, iso = "🌐", "??"

    # ── Service detection ────────────────────────────────────────────────────
    try:
        _cli        = (item.get("cli") or "").strip()
        _is_numeric = bool(re.match(r'^\+?[\d\s\-]+$', _cli)) if _cli else True
        # Never fall back to panel_name — it shows the panel's own name
        # ("Its Sms", "Panel 1", etc.) instead of the actual app/service.
        _svc_hint   = _cli if (_cli and not _is_numeric) else (detect_service(msg_text) or "")
        app_full_name, prem_app_html = get_service_info_html(_svc_hint, msg_text)
    except Exception as e:
        print(f"[OTP] service detection failed: {e}")
        app_full_name, prem_app_html = "SMS", "SMS"

    # ── Traffic + today_stats ────────────────────────────────────────────────
    try:
        recent_traffic.append({"service": app_full_name, "iso": iso,
                                "flag": char, "number": num, "time": time.time()})
        _rt_today = datetime.now().strftime("%Y-%m-%d")
        if today_stats.get("date") != _rt_today:
            today_stats.update({"date": _rt_today, "earned": 0.0, "by_service": {}})
        _rt_svc = (app_full_name or "Unknown").strip()
        _rt_iso = iso or "??"
        today_stats["by_service"].setdefault(_rt_svc, {})
        today_stats["by_service"][_rt_svc][_rt_iso] = today_stats["by_service"][_rt_svc].get(_rt_iso, 0) + 1
    except Exception:
        pass

    # ── Build forwarding message ─────────────────────────────────────────────
    display_num = f"+{num}" if not str(num).startswith("+") else str(num)
    try:
        display_msg = _build_otp_group_msg(display_num, otp, msg_text, app_full_name, prem_app_html, iso)
    except Exception as e:
        print(f"[OTP] display_msg build failed, using plain fallback: {e}")
        display_msg = f"🔔 OTP: {otp}\n{display_num}"

    # ── Forward to fw_groups — each isolated so one broken config can't
    # stop others or the inbox dispatch below ────────────────────────────────
    for fw in bot_settings.get("fw_groups", []):
        try:
            kb = build_otp_fw_kb(otp, fw, msg_text=msg_text)
            _enqueue_otp_send(send_otp_message, fw["chat_id"], display_msg, {"inline_keyboard": kb})
        except Exception as e:
            print(f"[OTP] fw_group send failed ({fw.get('chat_id')}): {e}")

    # ── Enqueue owner inbox dispatch — non-blocking ──────────────────────────
    _enqueue_otp_send(_dispatch_otp_to_users, num, otp, msg_text, app_full_name, prem_app_html, panel_name, _recv_ts, int(item.get("_dup_idx", 0) or 0))


# ─── Nexor-IPRN per-number API helper (/api/sms/message + /api/sms/numbers) ──
# Nexor-IPRN enforces strict per-key rate limits:
#   • GET /api/sms/numbers : 30 req/min  (we cache 120 s = 0.5 req/min)
#   • GET /api/sms/message : 60 req/min  (we enforce <= 50 req/60s sliding window)
# Polling 40-50 numbers every 2 s immediately tripped HTTP 429 lockouts and
# starved newly assigned user numbers behind hours-old stale sessions.
_nexor_alloc_cache = {}   # {(base_url, token): {"ts": float, "nums": set, "suffix_map": dict, "total": int, "samples": list, "ranges": dict}}
_nexor_backoff_until = {} # {token: unix_ts}
_nexor_req_times = {}     # {token: [unix_ts, ...]} sliding 60 s window
_nexor_rr_state = {}      # {token: {"hot": int, "warm": int, "cold": int, "cycle": int, "last_log": float, "last_rem": str}}
_nexor_lock = threading.Lock()
_NEXOR_MAX_REQ_PER_MIN = 55
_support_ticket_map = {}  # {(admin_id, msg_id): user_id} for native Telegram swipe-reply
_support_ticket_lock = threading.Lock()


def _is_nexor_iprn_panel(p: dict) -> bool:
    if not isinstance(p, dict):
        return False
    u1 = str(p.get("api_url") or "").lower()
    u2 = str(p.get("full_api_url") or "").lower()
    combined = f"{u1} {u2}"
    return ("nexor-iprn" in combined) or ("/api/sms/message" in combined) or ("/api/sms/numbers" in combined)


def _nexor_iprn_config(p: dict):
    """Return (base_origin, token, configured_number) for a Nexor-IPRN panel."""
    from urllib.parse import urlparse, parse_qs
    raw_url = (p.get("full_api_url") or p.get("api_url") or "").strip()
    token = str(p.get("token") or "").strip()
    cfg_num = ""
    base_origin = "https://nexor-iprn.com"
    if raw_url:
        if not raw_url.startswith(("http://", "https://")):
            raw_url = "https://" + raw_url
        parsed_u = urlparse(raw_url)
        if parsed_u.scheme and parsed_u.netloc:
            base_origin = f"{parsed_u.scheme}://{parsed_u.netloc}"
        qs = parse_qs(parsed_u.query)
        if not token:
            token = (qs.get("client_key") or qs.get("token") or qs.get("key") or [""])[0].strip()
        num_q = (qs.get("number") or [""])[0]
        cfg_num = re.sub(r'\D', '', num_q)
    return base_origin, token, cfg_num


def _nexor_canonical_num(raw_num: str, alloc_nums: set, suffix_map: dict):
    """Match a user/bulk number against Nexor's allocated set (handles +, 00, spaces)."""
    nc = re.sub(r'\D', '', str(raw_num or ""))
    if nc.startswith("00") and len(nc) > 8:
        nc = nc[2:]
    if not nc:
        return None
    if not alloc_nums:
        return nc
    if nc in alloc_nums:
        return nc
    if len(nc) >= 10 and nc[-10:] in suffix_map:
        return suffix_map[nc[-10:]]
    return None


def _nexor_iprn_get_allocated_numbers(base_origin: str, token: str, force_refresh: bool = False):
    """Fetch & cache GET /api/sms/numbers (30 req/min limit -> cache 120 s)."""
    ck = (base_origin, token)
    now = time.time()
    if not force_refresh:
        with _nexor_lock:
            cached = _nexor_alloc_cache.get(ck)
            if cached and (now - cached["ts"] < 120):
                return 200, cached["total"], cached["nums"], cached["samples"], cached["ranges"], ""
    if _nexor_backoff_until.get(token, 0) > now:
        with _nexor_lock:
            cached = _nexor_alloc_cache.get(ck)
            if cached:
                return 200, cached["total"], cached["nums"], cached["samples"], cached["ranges"], ""
        return 429, 0, set(), [], {}, '{"error":"Rate limited"}'
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0",
    }
    try:
        res = _get_session().get(f"{base_origin}/api/sms/numbers", headers=headers, timeout=12)
        raw = res.text
        if res.status_code == 429:
            ra = 15
            try:
                ra = max(5, min(65, int(res.headers.get("Retry-After") or 15)))
            except Exception:
                ra = 15
            _nexor_backoff_until[token] = time.time() + ra
            with _nexor_lock:
                cached = _nexor_alloc_cache.get(ck)
                if cached:
                    return 200, cached["total"], cached["nums"], cached["samples"], cached["ranges"], ""
            return 429, 0, set(), [], {}, raw
        if res.status_code != 200:
            return res.status_code, 0, set(), [], {}, raw
        body = res.json() if raw else {}
        data_list = body.get("data") or []
        total = int(body.get("total") or len(data_list))
        nums_set = set()
        suffix_map = {}
        samples = []
        ranges = {}
        for row in data_list:
            if not isinstance(row, dict):
                continue
            n_clean = re.sub(r'\D', '', str(row.get("number") or ""))
            rng = str(row.get("range") or "").strip()
            if n_clean:
                nums_set.add(n_clean)
                if len(n_clean) >= 10:
                    suffix_map[n_clean[-10:]] = n_clean
                if len(samples) < 5:
                    samples.append(n_clean)
            if rng:
                ranges[rng] = ranges.get(rng, 0) + 1
        with _nexor_lock:
            _nexor_alloc_cache[ck] = {
                "ts": time.time(),
                "nums": nums_set,
                "suffix_map": suffix_map,
                "total": total,
                "samples": samples,
                "ranges": ranges,
            }
        return 200, total, nums_set, samples, ranges, raw
    except Exception as exc:
        return 0, 0, set(), [], {}, str(exc)


def _nexor_iprn_fetch_sms_for_number(base_origin: str, token: str, number: str):
    """Call GET /api/sms/message?number=<digits> with Bearer auth + rate-limit header awareness."""
    num_clean = re.sub(r'\D', '', str(number or ""))
    if not num_clean:
        return 0, None, ""
    now = time.time()
    if _nexor_backoff_until.get(token, 0) > now:
        return 429, None, ""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0",
    }
    try:
        with _nexor_lock:
            ts_list = [t for t in _nexor_req_times.get(token, []) if now - t < 60.0]
            ts_list.append(now)
            _nexor_req_times[token] = ts_list

        res = _get_session().get(
            f"{base_origin}/api/sms/message",
            headers=headers,
            params={"number": num_clean, "client_key": token},
            timeout=8,
        )
        raw = res.text

        # Track Nexor's X-RateLimit-Remaining header so we slow down BEFORE hitting 429
        rem_hdr = res.headers.get("X-RateLimit-Remaining")
        if rem_hdr is not None:
            with _nexor_lock:
                st_rec = _nexor_rr_state.setdefault(token, {"hot": 0, "warm": 0, "cold": 0, "cycle": 0, "last_log": 0.0, "last_rem": "?"})
                st_rec["last_rem"] = str(rem_hdr)
            try:
                if int(rem_hdr) <= 3:
                    _nexor_backoff_until[token] = max(_nexor_backoff_until.get(token, 0), time.time() + 6)
            except Exception:
                pass

        if res.status_code == 429:
            ra = 15
            try:
                ra = max(5, min(65, int(res.headers.get("Retry-After") or 15)))
            except Exception:
                ra = 15
            _nexor_backoff_until[token] = time.time() + ra
            print(f"[Nexor-IPRN] HTTP 429 rate-limited on {num_clean} — pausing {ra}s", flush=True)
            return 429, None, raw
        if res.status_code != 200:
            return res.status_code, None, raw

        body = res.json() if raw else {}
        if isinstance(body, list):
            body = body[0] if body and isinstance(body[0], dict) else {}
        elif isinstance(body, dict) and isinstance(body.get("data"), dict):
            body = body["data"]
        if not isinstance(body, dict) or body.get("error"):
            return 200, None, raw

        msg_text = ""
        for mk in ("msg", "message", "text", "sms", "body", "content"):
            mv = body.get(mk)
            if mv is not None and str(mv).strip():
                msg_text = str(mv).strip()
                break
        if not msg_text:
            return 200, None, raw
        otp = extract_otp_code(msg_text)
        if not otp:
            return 200, None, raw
        ret_num = re.sub(r'\D', '', str(body.get("number") or num_clean)) or num_clean
        sender_cli = str(body.get("from") or body.get("sender") or body.get("cli") or "").strip() or (detect_service(msg_text) or "")
        recv_ts = _parse_row_timestamp(body)
        print(f"[Nexor-IPRN] OTP received: num={ret_num} otp={otp} cli={sender_cli}", flush=True)
        return 200, {
            "number": ret_num,
            "message": msg_text,
            "otp": otp,
            "cli": sender_cli,
            "received_ts": recv_ts,
        }, raw
    except Exception as exc:
        return 0, None, str(exc)


def _poll_nexor_iprn_panel(p: dict):
    """Rate-limit-safe, newest-first 3-tier priority round-robin poller for Nexor-IPRN.
    Stays strictly under Nexor's 60 req/min limit (<= 50 req/60s) so it NEVER triggers
    60-second HTTP 429 lockouts, and always prioritizes freshly assigned user numbers."""
    base_origin, token, cfg_num = _nexor_iprn_config(p)
    if not token:
        return []
    now = time.time()
    if _nexor_backoff_until.get(token, 0) > now:
        return []

    st_alloc, _total, alloc_nums, _samples, _ranges, _raw = _nexor_iprn_get_allocated_numbers(base_origin, token)
    if st_alloc == 401:
        return []
    with _nexor_lock:
        suffix_map = (_nexor_alloc_cache.get((base_origin, token)) or {}).get("suffix_map") or {}

    # Check sliding-window rate budget (max 50 req / 60 s -> ~2-4 req per 3 s cycle)
    with _nexor_lock:
        recent_reqs = [t for t in _nexor_req_times.get(token, []) if now - t < 60.0]
        _nexor_req_times[token] = recent_reqs
        avail_budget = max(0, _NEXOR_MAX_REQ_PER_MIN - len(recent_reqs))
    if avail_budget <= 0:
        return []

    # Build 3 fair priority lanes sorted NEWEST-FIRST so single-number users NEVER
    # get starved behind 50-number bulk sessions, and older sessions (>2h when num_expiry==0)
    # still get polled regularly:
    #   HOT  : active single-number sessions (<=20 min) + recently released numbers (<=10 min)
    #   WARM : active single-number sessions (20 min – 6 h) + active bulk sessions
    #   COLD : older single-number sessions (>6 h) + configured test number
    hot_list, warm_list, cold_list = [], [], []
    seen = set()

    def _add_to(bucket, raw_n):
        canon = _nexor_canonical_num(raw_n, alloc_nums, suffix_map)
        if canon and canon not in seen:
            seen.add(canon)
            bucket.append(canon)

    # 1. User active sessions sorted NEWEST assigned_at first
    sess_items = []
    for _uid, _sess in list(user_active_sessions.items()):
        if isinstance(_sess, dict) and _sess.get("nums"):
            sess_items.append((float(_sess.get("assigned_at") or 0.0), _sess.get("nums") or []))
    sess_items.sort(key=lambda x: x[0], reverse=True)
    for ts_a, nums in sess_items:
        age = (now - ts_a) if ts_a > 0 else 999999.0
        target_bucket = hot_list if age <= 1200.0 else (warm_list if age <= 21600.0 else cold_list)
        for n in nums:
            _add_to(target_bucket, n)

    # 2. Recently released numbers (last 10 min) — catches OTPs arriving right after Change Number
    try:
        with _released_numbers_lock:
            rel_snap = list(_released_numbers.items())
        rel_recent = []
        for rn, entries in rel_snap:
            latest_rel = max((float(e.get("released_at") or 0.0) for e in entries), default=0.0)
            if now - latest_rel <= 600.0:
                rel_recent.append((latest_rel, rn))
        rel_recent.sort(key=lambda x: x[0], reverse=True)
        for _, rn in rel_recent:
            _add_to(hot_list, rn)
    except Exception:
        pass

    # 3. Active bulk sessions sorted NEWEST created_at first (placed in WARM so bulk never starves fresh singles)
    try:
        with bulk_sessions_lock:
            _b_snap = [dict(bs) for bs in bulk_sessions.values() if float(bs.get("expires_at") or 0) >= now]
        _b_snap.sort(key=lambda b: float(b.get("created_at") or 0.0), reverse=True)
        for bs in _b_snap:
            for n in (bs.get("numbers") or []):
                _add_to(warm_list, n)
    except Exception:
        pass

    # 4. If no active user/bulk sessions at all, poll configured test number (if valid) gently
    if not hot_list and not warm_list and not cold_list and cfg_num:
        canon_cfg = _nexor_canonical_num(cfg_num, alloc_nums, suffix_map)
        if canon_cfg:
            cold_list.append(canon_cfg)

    if not hot_list and not warm_list and not cold_list:
        return []

    # Pick a paced batch of up to 3 numbers per ~2.3 s cycle (~52 req/min max, zero 429s!)
    max_this_cycle = min(3, avail_budget)
    targets = []
    with _nexor_lock:
        rr = _nexor_rr_state.setdefault(token, {"hot": 0, "warm": 0, "cold": 0, "cycle": 0, "last_log": 0.0, "last_rem": "?"})
        rr["cycle"] = int(rr.get("cycle", 0)) + 1
        cyc = rr["cycle"]

        def _take_rr(bucket, key, count):
            picked = []
            blen = len(bucket)
            if blen == 0 or count <= 0:
                return picked
            start = rr[key] % blen
            take = min(count, blen)
            for i in range(take):
                picked.append(bucket[(start + i) % blen])
            rr[key] = (start + take) % blen
            return picked

        slots_left = max_this_cycle
        # Give cold lane 1 slot every 3rd cycle so >6h sessions are never starved
        if cold_list and (cyc % 3 == 0) and slots_left >= 2:
            targets.extend(_take_rr(cold_list, "cold", 1))
            slots_left -= 1

        if hot_list and warm_list:
            warm_n = 1 if slots_left >= 2 else 0
            hot_n = slots_left - warm_n
            targets.extend(_take_rr(hot_list, "hot", hot_n))
            if warm_n:
                targets.extend(_take_rr(warm_list, "warm", warm_n))
        elif hot_list:
            targets.extend(_take_rr(hot_list, "hot", slots_left))
        elif warm_list:
            targets.extend(_take_rr(warm_list, "warm", slots_left))
        elif cold_list and not targets:
            targets.extend(_take_rr(cold_list, "cold", min(2, slots_left)))

        if now - rr["last_log"] >= 60.0:
            rr["last_log"] = now
            print(
                f"[Nexor-IPRN] active poll: hot={len(hot_list)} warm={len(warm_list)} cold={len(cold_list)} "
                f"| reqs_60s={len(recent_reqs)}/{_NEXOR_MAX_REQ_PER_MIN} | rem={rr['last_rem']}",
                flush=True,
            )

    if not targets:
        return []

    # Fetch the 1-3 selected numbers concurrently so a 3-number batch completes in ~0.35 s
    found = []
    if len(targets) == 1:
        st, item, _ = _nexor_iprn_fetch_sms_for_number(base_origin, token, targets[0])
        if st == 200 and item:
            found.append(item)
    else:
        futs = [_BG_TG_POOL.submit(_nexor_iprn_fetch_sms_for_number, base_origin, token, num) for num in targets]
        for f in futs:
            try:
                st, item, _ = f.result(timeout=10)
                if st == 200 and item:
                    found.append(item)
            except Exception:
                pass
    return found


# ─── Per-panel worker: each panel runs in its own thread ─────────────────────
# Previously ALL panels ran sequentially in one loop.  A single slow panel
# (e.g. 15 s network timeout on login) would freeze every other panel for the
# same duration.  Now each panel is fully independent.

def _single_panel_worker(idx_ref):
    """
    idx_ref is a list [idx] so we can update the index if panels are reordered.
    (We key off idx for panel_sessions compatibility.)
    """
    # Stagger startup so all panels don't hammer the server at the same second.
    time.sleep(idx_ref[0] * 0.3)

    _api_headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                      '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'application/json, text/plain, */*',
    }
    _last_save_ts = [0.0]   # mutable so inner logic can update it
    _seeded = [False]       # first poll after start: don't re-deliver old repeat rows

    while True:
        # BUG FIX: initialize dispatched BEFORE try: so the adaptive sleep
        # logic (outside the try block) never raises NameError when an exception
        # occurs before the inner "dispatched = 0" is reached.  Without this,
        # any early exception (panel OFF, index out of range, network error)
        # would crash the sleep block → panel sleeps for the full base interval
        # instead of hot-mode 0.2 s, delaying the next poll under load.
        dispatched = 0
        p = {}
        try:
            panels = bot_settings.get("panels", [])
            idx    = idx_ref[0]
            if idx >= len(panels):
                time.sleep(5)
                continue

            p = panels[idx]
            if p.get("status") != "ON":
                time.sleep(3)
                continue

            parsed_data = []

            # ── Auto Captcha Panel ──────────────────────────────────────────
            if p.get("type") == "Auto Captcha Panel":
                sess = panel_sessions.get(idx)

                if not sess:
                    now = time.time()
                    # Cooldown only applies between repeated login FAILURES.
                    # A fresh expiry (last_login_attempt reset to 0) bypasses it.
                    cooldown_remaining = 30 - (now - p.get("last_login_attempt", 0))
                    if cooldown_remaining > 0:
                        time.sleep(min(cooldown_remaining, 3))
                        continue

                    p["last_login_attempt"] = now
                    p["login_status"] = "⏳ Logging in..."

                    success = attempt_auto_login(p, idx)
                    save_db()

                    if not success:
                        # Failed login — wait before retry
                        time.sleep(10)
                        continue

                    sess = panel_sessions.get(idx)
                    if not sess:
                        time.sleep(10)
                        continue

                    p["login_status"] = "✅ Logged In — Fetching..."

                try:
                    parsed_data, _ = fetch_cpt_panel_cdrs(p, sess, p.get("msg_link", ""))
                    p["login_status"] = "✅ Active & Fetching"

                except Exception as _sess_err:
                    # ── Session expired: clean up and re-login immediately ──
                    p["login_status"] = "🔄 Session Expired — Re-logging in..."

                    # Close old session (releases connections)
                    old_sess = panel_sessions.pop(idx, None)
                    if old_sess:
                        try:
                            old_sess.close()
                        except Exception:
                            pass

                    # Reset cooldown so re-login starts on NEXT iteration
                    # without waiting 30 s unnecessarily.
                    p["last_login_attempt"] = 0

                    save_db()
                    # Brief pause — server may need a moment after expiry
                    time.sleep(2)
                    continue

            # ── API Panel ───────────────────────────────────────────────────
            elif p.get("api_url") or p.get("full_api_url"):
                if _is_nexor_iprn_panel(p):
                    parsed_data = _poll_nexor_iprn_panel(p)
                else:
                    full_url = p.get("full_api_url", "").strip()
                    url      = p.get("api_url", "").strip()
                    token    = p.get("token", "").strip()
                    if not full_url and not url:
                        time.sleep(5)
                        continue

                    urls_to_try = []
                    if full_url:
                        urls_to_try.append(full_url)
                    else:
                        if "{token}" in url or "{key}" in url:
                            urls_to_try.append(url.replace("{token}", token).replace("{key}", token))
                        elif "token=" in url or "key=" in url:
                            urls_to_try.append(url)
                        else:
                            sep = '&' if '?' in url else '?'
                            urls_to_try.append(f"{url}{sep}token={token}")
                            urls_to_try.append(f"{url}{sep}client_key={token}")
                            urls_to_try.append(f"{url}{sep}key={token}&start=0")
                            urls_to_try.append(f"{url}{sep}key={token}")

                    req_hdrs = dict(_api_headers)
                    if token:
                        req_hdrs["Authorization"] = f"Bearer {token}"

                    _last_http_err = None
                    _got_ok_200 = False
                    for try_url in urls_to_try:
                        try:
                            res = _get_session().get(try_url, headers=req_hdrs, timeout=10)
                            body_txt = (res.text or "").strip()
                            if res.status_code >= 400:
                                _last_http_err = (res.status_code, body_txt[:80])
                                continue
                            _got_ok_200 = True
                            if not body_txt:
                                continue
                            parsed_data = parse_panel_response(body_txt, p)
                            if parsed_data:
                                if not full_url and try_url != url and token:
                                    p["api_url"] = try_url.replace(token, "{token}")
                                    save_db()
                                break
                        except Exception:
                            continue
                    if not _got_ok_200 and _last_http_err:
                        _p_lbl = p.get("name", f"Panel{idx}")
                        _now_he = time.time()
                        if _now_he - _panel_parse_err_ts.get(f"http:{_p_lbl}", 0.0) >= 60.0:
                            _panel_parse_err_ts[f"http:{_p_lbl}"] = _now_he
                            print(f"[API Panel] {_p_lbl}: HTTP {_last_http_err[0]} — {_last_http_err[1]!r}")
                        time.sleep(8)
                        continue
            else:
                time.sleep(5)
                continue

            # ── Number identical rows (same OTP re-sent) so none is collapsed ─
            _annotate_dup_idx(parsed_data)
            if parsed_data and not _seeded[0]:
                _seeded[0] = True
                _kept = []
                for _it in parsed_data:
                    if _it.get("_dup_idx"):
                        _otp_mark(_otp_row_uid(_it))     # old repeat row: mark seen, don't forward
                    else:
                        _kept.append(_it)
                parsed_data = _kept

            # ── Apply record limit (API panels only) ────────────────────────
            # IMPORTANT: filter already-seen OTPs BEFORE applying the limit.
            # Without this, when a number receives 2 different OTPs and the
            # panel returns them newest-first, the already-seen OTP at
            # position 1 permanently blocks the unprocessed OTP at position 2
            # because the limit slices the list before the new OTP is reached.
            # Pre-filtering ensures the limit only counts UNSEEN records, so
            # every new OTP eventually gets forwarded regardless of limit size.
            if p.get("type") != "Auto Captcha Panel":
                limit = p.get("records", 0)
                if limit > 0:
                    unseen_data = [
                        item for item in parsed_data
                        if not _otp_seen(_otp_row_uid(item))
                    ]
                    parsed_data = unseen_data[:limit]

            # ── Dispatch each new OTP immediately ───────────────────────────
            panel_name = p.get("name", f"Panel{idx}")
            dispatched = 0  # NOTE: also initialised before try: — see below
            for item in parsed_data:
                _process_otp_item(item, panel_name)
                dispatched += 1

            # ── Speed tracker: rolling 60-s OTP counter ──────────────────────
            if dispatched > 0:
                _speed_tracker["count"] += dispatched
                _speed_tracker["last_otp_ts"] = time.time()

            # Batch-save traffic every 30 s instead of on every OTP
            now = time.time()
            if now - _last_save_ts[0] >= 30:
                _last_save_ts[0] = now
                threading.Thread(target=save_local_db, daemon=True).start()

        except Exception as e:
            print(f"[Panel#{idx_ref[0]}] fetch cycle error: {e}")

        # ── Adaptive hot-polling ──────────────────────────────────────────────
        # If we just forwarded OTPs → poll again in 0.2 s (hot mode).
        # If OTPs came in the last 30 s → stay fast at 1 s.
        # Otherwise fall back to the configured interval (default 2 s).
        # Captcha panels always use 4 s (login is expensive).
        if p.get("type") == "Auto Captcha Panel":
            sleep_secs = 4
        elif _is_nexor_iprn_panel(p):
            # Nexor-IPRN enforces 60 req/min total across /api/sms/message;
            # pacing ~2.3 s per parallel 1-3 number batch keeps us smoothly under 55 req/min with zero 429s.
            sleep_secs = 2.3
        else:
            base_interval = p.get("fetch_interval", 2)
            since_last = time.time() - _speed_tracker.get("last_otp_ts", 0)
            if dispatched > 0:
                sleep_secs = 0.2          # hot: OTPs just found → re-poll instantly
            elif since_last < 30:
                sleep_secs = min(1.0, base_interval)   # warm: active recently
            else:
                sleep_secs = base_interval             # idle: normal pace
        time.sleep(sleep_secs)


def panel_monitor_thread():
    """
    Supervisor: watches bot_settings['panels'] and spawns/kills per-panel threads.
    Replaces the old single-threaded sequential loop.
    """
    _panel_threads = {}   # idx -> (thread, idx_ref)
    while True:
        try:
            panels = bot_settings.get("panels", [])
            for idx in range(len(panels)):
                entry = _panel_threads.get(idx)
                if entry is None or not entry[0].is_alive():
                    idx_ref = [idx]
                    t = threading.Thread(
                        target=_single_panel_worker,
                        args=(idx_ref,),
                        daemon=True,
                        name=f"panel-worker-{idx}"
                    )
                    t.start()
                    _panel_threads[idx] = (t, idx_ref)

            # Clean up threads for removed panels
            for idx in list(_panel_threads.keys()):
                if idx >= len(panels):
                    del _panel_threads[idx]
        except Exception:
            pass
        time.sleep(5)

# ==========================================
# User Data (SQLite)
# ==========================================
user_cache = {}

def get_user(user_id):
    if user_id in user_cache: return user_cache[user_id]
    with db_lock:
        conn = get_db_conn()
        row = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
        if row:
            data = dict(row)
        else:
            conn.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
            conn.commit()
            data = {"user_id": user_id, "balance": 0.0, "total_refers": 0, "total_otps": 0,
                    "banned": 0, "verified": 0, "referred_by": None, "ref_paid": 0}
        conn.close()
    data["banned"] = bool(data.get("banned", 0))
    data["verified"] = bool(data.get("verified", 0))
    # NULL columns (e.g. from an imported DB) must never break PROFILE/balance math
    for _k in ("balance", "deposit_balance", "ref_commission_earned", "ref_bonus_earned"):
        if data.get(_k) is None:
            data[_k] = 0.0
    for _k in ("total_refers", "total_otps", "ref_paid"):
        if data.get(_k) is None:
            data[_k] = 0
    user_cache[user_id] = data
    # Evict oldest entry when cache exceeds limit (prevents unbounded growth)
    if len(user_cache) > 8000:
        try:
            user_cache.pop(next(iter(user_cache)))
        except (StopIteration, RuntimeError):
            pass
    return data

def _get_batch_price(service, country_key=""):
    """Return OTP rate for a specific service+country batch.
    Lookup order:
      1. service_country_prices[service][country_key]  ← per-batch (e.g. "58 1", "58 2")
      2. service_otp_prices[service]                   ← per-service fallback
      3. global otp_reward                             ← bot-wide default
    This ensures suffixed batches like Venezuela 1 / Venezuela 2 each keep
    their own rate and don't overwrite each other.
    """
    if country_key:
        per_country = bot_settings.get("service_country_prices", {}).get(service, {})
        if country_key in per_country:
            return float(per_country[country_key])
    svc_price = bot_settings.get("service_otp_prices", {}).get(service)
    if svc_price is not None:
        return float(svc_price)
    return float(bot_settings.get("otp_reward", 0.1))

def get_service_otp_reward(app_full_name, country_key=None, service=None):
    # Per-batch rate first: "Venezuela 1" and "Venezuela 2" each keep their own
    # rate. Only when this country has NO rate of its own do we fall back to the
    # service-level / global rate below.
    if country_key:
        _names = {str(app_full_name or "").strip().upper(), str(service or "").strip().upper()}
        _names.discard("")
        for _svc_key, _per_country in bot_settings.get("service_country_prices", {}).items():
            if str(_svc_key).strip().upper() in _names and country_key in _per_country:
                try:
                    return float(_per_country[country_key])
                except (TypeError, ValueError):
                    pass
    prices = bot_settings.get("service_otp_prices", {})
    name   = (app_full_name or "").strip()
    # BUG FIX 1: case-insensitive lookup — admin panel stores keys in their
    # original case (e.g. "WhatsApp") but callers pass the resolved full name
    # which may have different casing.  Uppercasing only the lookup key and
    # comparing against uppercased dict keys ensures a match regardless of how
    # the admin typed the service name.
    name_upper = name.upper()
    for k, v in prices.items():
        if str(k).upper() == name_upper:
            return float(v)
    # BUG FIX 2: was returning 0.0 as default, ignoring the global `otp_reward`
    # setting configured by the admin.  Now correctly falls back to that value
    # (default 0.1) so users always receive at least the configured base reward.
    return float(bot_settings.get("otp_reward", 0.1))

def update_balance(user_id, amount):
    if user_id in user_cache:
        user_cache[user_id]["balance"] = user_cache[user_id].get("balance", 0.0) + float(amount)
    with db_lock:
        conn = get_db_conn()
        conn.execute(
            "INSERT INTO users (user_id, balance) VALUES (?,?) ON CONFLICT(user_id) DO UPDATE SET balance=balance+?",
            (user_id, float(amount), float(amount))
        )
        conn.commit()
        conn.close()

# Commission tiers: (min_refs, rate_per_otp, short_name, long_name, emoji_html, emoji_id_next)
REF_TIERS = [
    (0,   0.0002, "L1", "Level 1", '<tg-emoji emoji-id="5294205834144795719">🥇</tg-emoji>', "6206222099132978580"),
    (50,  0.0004, "L2", "Level 2", '<tg-emoji emoji-id="6206222099132978580">🥈</tg-emoji>', "5453902265922376865"),
    (100, 0.0006, "L3", "Level 3", '<tg-emoji emoji-id="5453902265922376865">🥉</tg-emoji>', "5039999772300149658"),
    (150, 0.0008, "L4", "Level 4", '<tg-emoji emoji-id="5039999772300149658">💎</tg-emoji>', "6125115309650089324"),
    (200, 0.0010, "L5", "Level 5", '<tg-emoji emoji-id="6125115309650089324">👑</tg-emoji>', ""),
]

def get_ref_tier(total_refers):
    """Return the current tier tuple for a user with total_refers referrals."""
    tier = REF_TIERS[0]
    for t in REF_TIERS:
        if total_refers >= t[0]:
            tier = t
    return tier  # (min_refs, rate, short, long, icon)

def pay_ref_commission(owner_id, otp_reward):
    """Pay the admin-set per-OTP referral commission to the inviter of owner_id."""
    try:
        # Refer & Earn switched OFF in the admin panel -> no commission at all
        if not bot_settings.get("refer_on", True):
            return
        rate = float(bot_settings.get("ref_commission", 0.0) or 0.0)
        if rate <= 0:
            return
        _owner = get_user(owner_id)
        inviter_id = _owner.get("referred_by")
        if not inviter_id or inviter_id == owner_id:
            return
        update_balance(inviter_id, rate)
        try:
            if inviter_id in user_cache:
                user_cache[inviter_id]["ref_commission_earned"] = float(user_cache[inviter_id].get("ref_commission_earned", 0.0) or 0.0) + rate
            with db_lock:
                _rc = get_db_conn()
                _rc.execute("UPDATE users SET ref_commission_earned = COALESCE(ref_commission_earned, 0) + ? WHERE user_id=?", (rate, inviter_id))
                _rc.commit()
                _rc.close()
        except Exception:
            pass
        if bot_settings.get("ref_notify_on", True):
            _name = html.escape(str(_owner.get("first_name") or _owner.get("username") or owner_id))
            # total_otps is incremented right AFTER this call by the OTP flow, so
            # +1 here = this OTP counted. Read now (not in the thread) to avoid a race.
            _otp_no = int(_owner.get("total_otps", 0) or 0) + 1
            def _notify(_inv=inviter_id, _nm=_name, _rate=rate, _no=_otp_no):
                try:
                    _bal = get_user(_inv).get("balance", 0.0)
                    send_message(_inv, render_body_text(
                        f"💸 <b>Referral Commission!</b>\n"
                        f"━━━━━━━━━━━━━━━━━\n"
                        f"👤 <b>{_nm}</b> received an OTP\n"
                        f"📨 OTPs from this user: <b>{_no}</b>\n"
                        f"💰 You earned: <b>+{format_currency(_rate)}</b>\n"
                        f"💳 Balance: <b>{format_currency(_bal)}</b>"
                    ))
                except Exception as _ne:
                    print(f"[ref_notify] failed for inviter={_inv}: {_ne}")
            # background thread so the OTP delivery path is never slowed down
            threading.Thread(target=_notify, daemon=True).start()
    except Exception as _ref_err:
        print(f"[ref_commission] failed for owner={owner_id}: {_ref_err}")

def add_referral(inviter_id, new_user_id):
    existing = get_user(new_user_id)
    if existing.get("ref_paid"): return
    with db_lock:
        conn = get_db_conn()
        conn.execute("UPDATE users SET total_refers=total_refers+1 WHERE user_id=?", (inviter_id,))
        conn.commit()
        conn.close()
    if inviter_id in user_cache:
        user_cache[inviter_id]["total_refers"] = user_cache[inviter_id].get("total_refers", 0) + 1
    total_refs = get_user(inviter_id).get("total_refers", 0)
    ref_msg = (
        f"🎉 <b>New Referral!</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"👥 <b>Total Referrals:</b> {total_refs}\n"
        f"💰 <b>Commission:</b> {format_currency(bot_settings.get('ref_commission', 0.0))}/OTP\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"Every OTP your referral receives earns you commission!"
    )
    send_message(inviter_id, render_body_text(ref_msg))


# ==========================================
# User-data import / export helpers
#   * Only USER data is exported/imported: users, withdrawals, daily_leaderboard.
#   * Numbers (number_batches / sessions), panel API data and admin settings
#     (bot_settings_store) are NEVER exported and NEVER overwritten on import.
# ==========================================
def refresh_after_user_import():
    """Drop every in-memory copy of user data so the bot re-reads the DB.
    (Without this, PROFILE keeps showing the old cached balance while the
    admin panel - which reads the DB directly - shows the new one.)"""
    user_cache.clear()
    with db_lock:
        conn = get_db_conn()
        pend = conn.execute(
            "SELECT id, user_id, amount, method, account, request_id, COALESCE(fee,0) "
            "FROM withdrawals WHERE status='pending'").fetchall()
        _today = datetime.now().strftime("%Y-%m-%d")
        lb = conn.execute(
            "SELECT user_id, count FROM daily_leaderboard WHERE date=?", (_today,)).fetchall()
        conn.close()
    pending_withdrawals.clear()
    for db_id, uid, amt, method, account, req, _fee_db in pend:
        pending_withdrawals[req or f"DB_{db_id}"] = {
            "user_id": uid, "amount": amt, "method": method,
            "number": account, "full_name": "", "db_id": db_id, "fee": _fee_db or 0}
    daily_otps.clear()
    for uid, cnt in lb:
        daily_otps[uid] = {"date": _today, "count": cnt}

def is_native_users_db(path):
    """True if `path` is a SQLite file that has a `users` table."""
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        c.close()
        return "users" in names
    except Exception:
        return False

def import_native_db(path):
    """Restore USER data from a database exported by this bot.

    Replaces the live `users`, `withdrawals` and `daily_leaderboard` tables with
    the file's rows. `bot_settings_store` (admin settings, panel API data,
    numbers, sessions), otp_dedup and otp_retry_queue are NOT touched, even if
    the uploaded file contains them. A safety copy of the live DB is written to
    DB_PATH + ".backup" first. Returns counts.
    """
    with db_lock:
        conn = get_db_conn()
        try:
            try:
                bk = sqlite3.connect(DB_PATH + ".backup")
                conn.backup(bk)
                bk.close()
            except Exception as _e:
                print(f"[IMPORT] backup copy failed: {_e}")
            conn.execute("ATTACH DATABASE ? AS imp", (path,))
            try:
                imp_tables = {r[0] for r in conn.execute(
                    "SELECT name FROM imp.sqlite_master WHERE type='table'")}
                if "users" not in imp_tables:
                    raise ValueError("this file has no users table")
                for table in ("users", "withdrawals", "daily_leaderboard"):
                    if table not in imp_tables:
                        continue
                    src_cols = {r[1] for r in conn.execute(f"PRAGMA imp.table_info({table})")}
                    live_cols = [r[1] for r in conn.execute(f"PRAGMA main.table_info({table})")]
                    common = [c for c in live_cols if c in src_cols]
                    if table == "users" and "user_id" not in common:
                        raise ValueError("users table has no user_id column")
                    cl = ",".join(common)
                    conn.execute(f"DELETE FROM main.{table}")
                    conn.execute(f"INSERT OR REPLACE INTO main.{table} ({cl}) SELECT {cl} FROM imp.{table}")
                # NULL guards - a NULL balance would make PROFILE crash
                for col in ("balance", "total_refers", "total_otps", "banned", "verified", "ref_paid"):
                    conn.execute(f"UPDATE main.users SET {col}=0 WHERE {col} IS NULL")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                try: conn.execute("DETACH DATABASE imp")
                except Exception: pass
            st = {
                "users": conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                "balance_internal": conn.execute("SELECT COALESCE(SUM(balance),0) FROM users").fetchone()[0],
                "withdrawals": conn.execute("SELECT COUNT(*) FROM withdrawals").fetchone()[0],
                "leaderboard": conn.execute("SELECT COUNT(*) FROM daily_leaderboard").fetchone()[0],
            }
        finally:
            conn.close()
    st["balance"] = st["balance_internal"] * _bdt_rate()
    return st

def build_export_db_bytes():
    """Return bytes of a clean export that contains ONLY user data.
    No numbers, no panel API data, no admin settings, no sessions/traffic."""
    import tempfile
    tmp = os.path.join(tempfile.gettempdir(), f"_export_{int(time.time()*1000)}.db")
    try:
        with db_lock:
            live = get_db_conn()
            try:
                live.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
            out = sqlite3.connect(tmp)
            live.backup(out)
            live.close()
        try:
            for t in ("bot_settings_store", "otp_dedup", "otp_retry_queue"):
                out.execute(f"DELETE FROM {t}")
            out.commit()
            _strip_numbers_inplace(out)
            out.execute("PRAGMA journal_mode=DELETE")
            out.execute("VACUUM")
        finally:
            out.close()
        with open(tmp, "rb") as f:
            return f.read()
    finally:
        for ext in ("", "-wal", "-shm", "-journal"):
            try: os.remove(tmp + ext)
            except Exception: pass


# ==========================================
# FULL BACKUP / FULL RESTORE
#   Backup  = users, withdrawals, leaderboard, history, admin-tools tables and
#             ALL bot settings (panels, groups, prices, methods, emojis, admins...)
#   NEVER contains numbers: no stock, no used numbers, no user sessions, no
#   traffic, no number lots, no scheduled uploads, and history numbers are masked.
# ==========================================
_NUMBER_STORE_KEYS = ("__number_batches__", "__user_sessions__", "__recent_traffic__",
                      "number_lots", "scheduled_uploads")
_RESTORE_SKIP_KEYS = _NUMBER_STORE_KEYS + ("__stats__",)
_BACKUP_TABLES = ("users", "withdrawals", "daily_leaderboard", "number_history",
                  "otp_history", "scheduled_broadcasts", "admin_audit")

def _mask_num_for_backup(n):
    d = re.sub(r"\D", "", str(n or ""))
    return (d[:4] + "***" + d[-3:]) if len(d) > 7 else ("***" if d else "")

def _strip_numbers_inplace(out):
    """Remove every real phone number from a copied DB (history numbers are masked)."""
    out.create_function("mask_num", 1, _mask_num_for_backup)
    for t in ("number_history", "otp_history"):
        try: out.execute(f"UPDATE {t} SET number = mask_num(number)")
        except Exception: pass
    for k in _NUMBER_STORE_KEYS:
        try: out.execute("DELETE FROM bot_settings_store WHERE key=?", (k,))
        except Exception: pass
    out.commit()

def build_full_backup_bytes():
    import tempfile
    tmp = os.path.join(tempfile.gettempdir(), f"_fullbk_{int(time.time()*1000)}.db")
    try:
        with db_lock:
            live = get_db_conn()
            try: live.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception: pass
            out = sqlite3.connect(tmp)
            live.backup(out)
            live.close()
        try:
            for t in ("otp_dedup", "otp_retry_queue"):
                try: out.execute(f"DELETE FROM {t}")
                except Exception: pass
            out.commit()
            _strip_numbers_inplace(out)
            out.execute("PRAGMA journal_mode=DELETE")
            out.execute("VACUUM")
        finally:
            out.close()
        with open(tmp, "rb") as f:
            return f.read()
    finally:
        for ext in ("", "-wal", "-shm", "-journal"):
            try: os.remove(tmp + ext)
            except Exception: pass

_FBK_PART_MAX = 19 * 1024 * 1024      # Telegram bots can download files up to 20 MB only
_FBK_DIR = os.path.join("data", "_fbk_parts")

def _fbk_pack(raw, stamp, max_part=_FBK_PART_MAX):
    """gzip the backup and split it into parts a bot can later download again.
    Returns [(filename, bytes), ...]; one part -> plain '<name>.db.gz'."""
    import gzip as _gz
    z = _gz.compress(raw, 6)
    base = f"bot_FULL_backup_{stamp}.db.gz"
    chunks = [z[i:i + max_part] for i in range(0, len(z), max_part)] or [z]
    if len(chunks) == 1:
        return [(base, chunks[0])]
    return [(f"{base}.part{i}of{len(chunks)}", c) for i, c in enumerate(chunks, 1)]

def _tg_download(file_id):
    r = requests.get(f"{BASE_URL}/getFile?file_id={file_id}", timeout=30).json()
    if not r.get("ok"):
        d = str(r.get("description", ""))
        if "too big" in d.lower():
            raise ValueError("Telegram bots can download files up to 20 MB only. Use a backup made by this bot "
                             "(it is split into 19 MB parts automatically) or the 'From Server File' option.")
        raise ValueError(d or "could not fetch the file from Telegram")
    resp = requests.get(f"{FILE_URL}{r['result']['file_path']}", timeout=180)
    if resp.status_code != 200:
        raise ValueError(f"download failed (HTTP {resp.status_code})")
    return resp.content

def _fbk_clear_parts():
    import shutil as _sh
    try: _sh.rmtree(_FBK_DIR)
    except Exception: pass

def _fbk_join_gunzip(paths):
    """Join part files (already in order) and gunzip them; returns raw .db bytes."""
    import gzip as _gz
    blob = b"".join(open(pp, "rb").read() for pp in paths)
    return _gz.decompress(blob)

def _fbk_preview(chat_id, tmp_path):
    """Inspect a ready-to-restore .db file and ask the admin to confirm."""
    info = inspect_full_backup(tmp_path)
    with db_lock:
        _c = get_db_conn()
        live_users = _c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        _c.close()
    user_states.pop(chat_id, None)
    temp_data[chat_id] = {"fbk_path": tmp_path}
    settings_line = (f"⚙️ Settings: <b>{info['settings']}</b> keys (panels: <b>{info['panels']}</b>) — will overwrite current ones"
                     if info["settings"] else "⚙️ No settings in this file — only user data will be restored")
    send_message(chat_id, render_body_text(
        f"📦 <b>Backup found</b>\n\n"
        f"👤 Users: <b>{info['users']}</b> (live now: {live_users})\n"
        f"🏧 Withdrawals: <b>{info['withdrawals']}</b>\n🗂 History rows: <b>{info['history']}</b>\n{settings_line}\n\n"
        f"⚠️ Users, withdrawals, leaderboard and history in the live database will be <b>replaced</b> by this file "
        f"(users who joined after the backup are lost).\n🔒 Numbers are not touched. A safety copy is saved first."
    ), reply_markup={"inline_keyboard": [[
        {"text": "✅ Restore", "callback_data": "fbk_confirm", "style": "success"},
        {"text": "❌ Cancel", "callback_data": "fbk_cancel", "style": "danger"}]]})

def inspect_full_backup(path):
    """Read-only summary of an uploaded backup. Raises ValueError if it is not one."""
    import json as _json
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "users" not in names:
            raise ValueError("this file has no users table")
        def cnt(t):
            return c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] if t in names else 0
        info = {"users": cnt("users"), "withdrawals": cnt("withdrawals"),
                "history": cnt("otp_history") + cnt("number_history"),
                "settings": 0, "panels": 0}
        if "bot_settings_store" in names:
            keys = [r[0] for r in c.execute("SELECT key FROM bot_settings_store")]
            info["settings"] = len([k for k in keys if k not in _RESTORE_SKIP_KEYS])
            r = c.execute("SELECT value FROM bot_settings_store WHERE key='panels'").fetchone()
            if r:
                try: info["panels"] = len(_json.loads(r[0]))
                except Exception: pass
        return info
    finally:
        c.close()

def import_full_backup(path):
    """Restore a full backup. Replaces users/withdrawals/leaderboard/history tables and
    overwrites the settings keys present in the file. Numbers (stock, sessions, lots,
    scheduled uploads) are NEVER touched. A timestamped safety copy is kept (last 5)."""
    import json as _json, glob
    stats = {t: 0 for t in _BACKUP_TABLES}
    restored = {}
    with db_lock:
        conn = get_db_conn()
        try:
            try:
                bk_path = f"{DB_PATH}.backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
                bk = sqlite3.connect(bk_path); conn.backup(bk); bk.close()
                for old in sorted(glob.glob(DB_PATH + ".backup_*"))[:-5]:
                    try: os.remove(old)
                    except Exception: pass
            except Exception as _e:
                print(f"[FULL-RESTORE] safety copy failed: {_e}")
            conn.execute("ATTACH DATABASE ? AS imp", (path,))
            try:
                imp_tables = {r[0] for r in conn.execute("SELECT name FROM imp.sqlite_master WHERE type='table'")}
                if "users" not in imp_tables:
                    raise ValueError("this file has no users table")
                for table in _BACKUP_TABLES:
                    if table not in imp_tables:
                        continue
                    src_cols = {r[1] for r in conn.execute(f"PRAGMA imp.table_info({table})")}
                    live_cols = [r[1] for r in conn.execute(f"PRAGMA main.table_info({table})")]
                    common = [c for c in live_cols if c in src_cols]
                    if not common:
                        continue
                    cl = ",".join(common)
                    conn.execute(f"DELETE FROM main.{table}")
                    conn.execute(f"INSERT OR REPLACE INTO main.{table} ({cl}) SELECT {cl} FROM imp.{table}")
                    stats[table] = conn.execute(f"SELECT COUNT(*) FROM main.{table}").fetchone()[0]
                if "bot_settings_store" in imp_tables:
                    for k, v in conn.execute("SELECT key, value FROM imp.bot_settings_store").fetchall():
                        if k in _RESTORE_SKIP_KEYS:
                            continue
                        conn.execute("INSERT INTO main.bot_settings_store (key,value) VALUES (?,?) "
                                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
                        restored[k] = v
                for col in ("balance", "total_refers", "total_otps", "banned", "verified", "ref_paid"):
                    conn.execute(f"UPDATE main.users SET {col}=0 WHERE {col} IS NULL")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                try: conn.execute("DETACH DATABASE imp")
                except Exception: pass
        finally:
            conn.close()
    # Update the in-memory settings too — otherwise the next auto-save would
    # write the OLD in-memory values straight back over the restored ones.
    for k, v in restored.items():
        if k.startswith("__"):
            continue
        try: bot_settings[k] = _json.loads(v)
        except Exception: bot_settings[k] = v
    if OWNER_ID not in bot_settings.get("admins", []):
        bot_settings.setdefault("admins", []).insert(0, OWNER_ID)
    for _s in list(panel_sessions.values()):      # panels re-login with restored credentials
        try: _s.close()
        except Exception: pass
    panel_sessions.clear()
    stats["settings"] = len(restored)
    return stats


# ==========================================
# External Backup Importer (key-value "docs" format -> this bot's tables)
# ==========================================
def is_docs_backup(path):
    """True if `path` is a key-value backup (table `docs`) instead of this
    bot's native SQLite file (table `users`)."""
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        c.close()
        return "docs" in names and "users" not in names
    except Exception:
        return False

def import_docs_backup(path):
    """Merge a docs-format backup into the live DB.

    Imports: users (balance, total_refers, total_otps, banned, verified,
    referred_by, name/username), withdrawals and the daily OTP leaderboard.
    Users already in the live DB are updated from the backup; users that exist
    only in the live DB are left untouched. Nothing is deleted.
    The backup stores money in BDT, but this bot stores it internally in USDT
    (shown to users as internal * BDT-rate), so balances and withdrawal amounts
    are divided by the BDT rate here. Re-importing the same file is safe and
    also repairs rows imported earlier with the wrong unit.
    Returns a dict of counts (stats["balance"] is the total in BDT).
    """
    import json as _json
    rate = _bdt_rate()
    if not rate or rate <= 0:
        rate = 110.0
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)

    def _docs(coll):
        out = []
        for _id, _data in src.execute("SELECT id, data FROM docs WHERE collection=?", (coll,)):
            try:
                out.append((_id, _json.loads(_data)))
            except Exception:
                pass
        return out

    users = _docs("users")
    wds = _docs("withdrawals")
    otp_daily = _docs("otp_daily")
    src.close()

    def _int(v, d=None):
        try: return int(v)
        except (TypeError, ValueError): return d
    def _flt(v, d=0.0):
        try: return float(v)
        except (TypeError, ValueError): return d

    stats = {"users": 0, "balance": 0.0, "referred": 0, "withdrawals": 0, "leaderboard": 0}
    with db_lock:
        conn = get_db_conn()
        # Safety copy of the live DB (sqlite backup API is WAL-safe)
        try:
            bk = sqlite3.connect(DB_PATH + ".backup")
            conn.backup(bk)
            bk.close()
        except Exception as _e:
            print(f"[IMPORT] backup copy failed: {_e}")
        try:
            for _id, u in users:
                uid = _int(u.get("user_id"), _int(_id))
                if uid is None:
                    continue
                ref_by = _int(u.get("referred_by"))
                if ref_by == uid:
                    ref_by = None
                # ref_paid=1 when there is an inviter: the backup's total_refers
                # already counts this user, so add_referral() must not run again
                # on their next /start (that would double-count the referral).
                ref_paid = 1 if ref_by else 0
                conn.execute(
                    "INSERT INTO users (user_id,balance,total_refers,total_otps,banned,verified,"
                    "referred_by,ref_paid,username,first_name) VALUES (?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(user_id) DO UPDATE SET balance=excluded.balance,"
                    "total_refers=excluded.total_refers,total_otps=excluded.total_otps,"
                    "banned=excluded.banned,verified=excluded.verified,"
                    "referred_by=excluded.referred_by,ref_paid=excluded.ref_paid,"
                    "username=COALESCE(excluded.username,users.username),"
                    "first_name=COALESCE(excluded.first_name,users.first_name)",
                    (uid, _flt(u.get("balance")) / rate, _int(u.get("total_refers"), 0),
                     _int(u.get("total_otps"), 0), 1 if u.get("banned") else 0,
                     1 if u.get("verified") else 0, ref_by, ref_paid,
                     (u.get("username") or None), (u.get("first_name") or None))
                )
                stats["users"] += 1
                stats["balance"] += _flt(u.get("balance"))
                if ref_by: stats["referred"] += 1

            for req_id, w in wds:
                uid = _int(w.get("user_id"))
                if uid is None:
                    continue
                if conn.execute("SELECT 1 FROM withdrawals WHERE request_id=?", (req_id,)).fetchone():
                    # already imported earlier -> just fix its amount unit
                    conn.execute("UPDATE withdrawals SET amount=? WHERE request_id=?",
                                 (_flt(w.get("amount")) / rate, req_id))
                    continue
                conn.execute(
                    "INSERT INTO withdrawals (user_id,amount,method,account,request_id,status,timestamp) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (uid, _flt(w.get("amount")) / rate, w.get("method"), w.get("number"), req_id,
                     str(w.get("status") or "pending").lower(), _flt(w.get("timestamp")))
                )
                stats["withdrawals"] += 1

            for _id, d in otp_daily:
                uid = _int(d.get("user_id")); day = d.get("day")
                if uid is None or not day:
                    continue
                conn.execute(
                    "INSERT INTO daily_leaderboard (user_id,date,count) VALUES (?,?,?) "
                    "ON CONFLICT(user_id,date) DO UPDATE SET count=excluded.count",
                    (uid, day, _int(d.get("count"), 0))
                )
                stats["leaderboard"] += 1
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    user_cache.clear()
    return stats


# ==========================================
# UI Keyboards & Menu Builders
# ==========================================
def get_cancel_kb():
    return {"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "cancel_state", "style": "danger"}]]}

def main_menu(user_id):
    kb = [
        [
            {"text": "Get Number", "icon_custom_emoji_id": "5420618897898381296", "_fallback_emoji": "➡️", "style": "primary"},
        ],
        [
            {"text": "Live Traffic", "icon_custom_emoji_id": "5352877703043258544", "_fallback_emoji": "📊", "style": "primary"},
            {"text": "2FA Auth", "icon_custom_emoji_id": "5190447043545438788", "_fallback_emoji": "🛡", "style": "primary"},
        ],
        [
            {"text": "Balance", "icon_custom_emoji_id": "5190576863226933563", "_fallback_emoji": "💰", "style": "success"},
            {"text": "Support", "icon_custom_emoji_id": "5192805934073685937", "_fallback_emoji": "👍", "style": "success"},
        ],
        [
            {"text": "Leaderboard", "icon_custom_emoji_id": "5361409666476013371", "_fallback_emoji": "🏆", "style": "primary"},
        ],
        [
            {"text": "Bulk Number", "icon_custom_emoji_id": "5352838545826420397", "_fallback_emoji": "💎", "style": "success"},
        ],
    ]
    if is_admin(user_id):
        kb.append([{"text": "Admin Panel", "icon_custom_emoji_id": "5420155432272438703", "_fallback_emoji": "⚙️", "style": "danger"}])
    return {"keyboard": kb, "resize_keyboard": True}

def get_admin_text():
    users_count = len(all_known_users) # 🌟 Zero Cost User Count!
    total_files = len(number_batches)
    # Live counts (not stale lifetime counters) so numbers/available drop to 0
    # once their batches are actually deleted from stock.
    numbers_in_stock = sum(len(b["numbers"]) for b in number_batches.values())
    available_nums = sum(
        1 for b in number_batches.values()
        for n in b.get("numbers", []) if not n.get("exhausted")
    )

    txt = f"""
{PEM['admin']} <b>ADMIN CONTROL PANEL</b> {PEM['admin']}
━━━━━━━━━━━━━━━━━━

{PEM['graph']} <b>DATABASE OVERVIEW</b>
— — — — — — — — — —
{PEM['user']} Users      » {users_count}
{PEM['file']} Files      » {total_files}
{PEM['num']} Numbers    » {numbers_in_stock}
{PEM['ok']} Assigned   » {total_assigned_stats}
{PEM['rocket']} Available  » {available_nums}

{PEM['graph']} <b>STOCK LEVEL</b>
— — — — — — — — — —
[██████░░░░░░░░░] {available_nums} free
"""
    return render_body_text(txt)

def admin_panel_keyboard():
    return {"inline_keyboard": [
        [{"text": "LEADER BOARD SYSTEM", "icon_custom_emoji_id": "5353032893096567467", "callback_data": "lb_main", "style": "success"}],
        [{"text": "NUMBER Mgmt", "icon_custom_emoji_id": "5271837459783638319", "callback_data": "num_mgmt", "style": "primary"},
         {"text": "Stock", "icon_custom_emoji_id": "5352877703043258544", "callback_data": "view_stock", "style": "primary"}],
        [{"text": "Broadcast", "icon_custom_emoji_id": "5789428375261023681", "callback_data": "broadcast_msg", "style": "success"},
         {"text": "System", "icon_custom_emoji_id": "5420155432272438703", "callback_data": "system_settings", "style": "primary"}],
        [{"text": "Used number", "icon_custom_emoji_id": "5352694861990501856", "callback_data": "show_used", "style": "success"},
         {"text": "Unused number", "icon_custom_emoji_id": "5352597830089347330", "callback_data": "show_unused", "style": "success"}],
        [{"text": "🛠 Admin Tools", "callback_data": "at_main", "style": "success"}],
        [{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}]
    ]}

def num_mgmt_keyboard():
    return {"inline_keyboard": [
        [{"text": "Upload Number", "icon_custom_emoji_id": "5445355530111437729", "callback_data": "upload_num", "style": "primary"},
         {"text": "Delete Files", "icon_custom_emoji_id": "5422557736330106570", "callback_data": "delete_files", "style": "danger"}],
        [{"text": "Update Number", "icon_custom_emoji_id": "5395444784611480792", "callback_data": "update_num", "style": "success"},
         {"text": "Number Lock", "icon_custom_emoji_id": "6068830682359010545", "callback_data": "num_lock", "style": "danger"}],
        [{"text": "Manage Rate", "icon_custom_emoji_id": "5431456208487716895", "callback_data": "manage_rate", "style": "primary"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]
    ]}


def build_total_balance_text():
    """Sum of every user's balance (admin-only view, shown in BDT)."""
    try:
        with db_lock:
            conn = get_db_conn()
            row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(balance),0), "
                "COALESCE(SUM(CASE WHEN balance>0 THEN 1 ELSE 0 END),0) FROM users"
            ).fetchone()
            conn.close()
        total_users, total_bal, funded_users = row[0], float(row[1] or 0.0), row[2]
    except Exception as e:
        return f"{PEM['no']} <b>Failed to calculate total balance:</b> <code>{html.escape(str(e))}</code>"
    return (
        f"{PEM['money']} <b>TOTAL BALANCE (All Users)</b>\n"
        f"➖➖➖➖➖➖➖\n"
        f"{PEM['group']} Total Users: <b>{total_users}</b>\n"
        f"{PEM['user']} Users with Balance: <b>{funded_users}</b>\n"
        f"➖➖➖➖➖➖➖\n"
        f"{PEM['card']} Total Balance: <b>{total_bal * _bdt_rate():.2f} BDT</b>\n"
        f"➖➖➖➖➖➖➖"
    )

# ==========================================
# Low Stock Alert
# ==========================================
LOW_STOCK_DEFAULT_THRESHOLD = 50     # alert when a service+country has <= this many numbers
LOW_STOCK_CHECK_INTERVAL = 60        # seconds between background checks
_low_stock_alerted = set()           # (service, country) already alerted; cleared once restocked

def get_low_stock_items(threshold=None):
    """Return [(service, country, count)] for every service+country whose
    remaining stock is <= threshold, lowest stock first."""
    if threshold is None:
        try:
            threshold = int(bot_settings.get("low_stock_threshold", LOW_STOCK_DEFAULT_THRESHOLD))
        except (TypeError, ValueError):
            threshold = LOW_STOCK_DEFAULT_THRESHOLD
    agg = {}
    with number_batches_lock:
        for b in number_batches.values():
            key = (b.get("service", "UNKNOWN"), b.get("country", "UNKNOWN"))
            agg[key] = agg.get(key, 0) + len(b.get("numbers", []))
    items = [(svc, cnt, n) for (svc, cnt), n in agg.items() if n <= threshold]
    items.sort(key=lambda x: (x[2], str(x[0]), str(x[1])))
    return items

def _low_stock_lines(items, limit=20):
    lines = []
    for svc, cnt, n in items[:limit]:
        tag = "🚫 OUT OF STOCK" if n == 0 else f"⚠️ {n} left"
        lines.append(f"• <b>{html.escape(str(svc))}</b> — {html.escape(str(cnt))}: {tag}")
    if len(items) > limit:
        lines.append(f"… and {len(items) - limit} more")
    return "\n".join(lines)

def build_low_stock_text():
    on = bot_settings.get("low_stock_alert_on", True)
    th = int(bot_settings.get("low_stock_threshold", LOW_STOCK_DEFAULT_THRESHOLD))
    items = get_low_stock_items(th)
    body = _low_stock_lines(items) if items else f"{PEM['ok']} All stocks are above the limit."
    return (
        f"{PEM['warn']} <b>LOW STOCK ALERT</b>\n"
        f"➖➖➖➖➖➖➖\n"
        f"Status: <b>{'ON 🟢' if on else 'OFF 🔴'}</b>\n"
        f"Alert when stock ≤ <b>{th}</b> numbers\n"
        f"➖➖➖➖➖➖➖\n"
        f"{body}"
    )

def low_stock_keyboard():
    on = bot_settings.get("low_stock_alert_on", True)
    th = int(bot_settings.get("low_stock_threshold", LOW_STOCK_DEFAULT_THRESHOLD))
    return {"inline_keyboard": [
        [{"text": f"Alert: {'ON' if on else 'OFF'}", "icon_custom_emoji_id": "5336944168944047463",
          "callback_data": "low_stock_toggle", "style": "success" if on else "danger"},
         {"text": f"Limit: {th}", "icon_custom_emoji_id": "5420155432272438703",
          "callback_data": "low_stock_set", "style": "primary"}],
        [{"text": "🔄 Refresh", "icon_custom_emoji_id": "5395444784611480792",
          "callback_data": "low_stock_alert", "style": "success"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176",
          "callback_data": "system_settings", "style": "danger"}]
    ]}

def low_stock_monitor_thread():
    """Background checker: DMs every admin when a service+country drops to the
    limit. Each one alerts once and re-arms after it is restocked above the limit."""
    time.sleep(30)
    while True:
        try:
            if bot_settings.get("low_stock_alert_on", True):
                items = get_low_stock_items()
                current = {(s, c) for s, c, n in items}
                _low_stock_alerted.intersection_update(current)   # restocked -> re-arm
                new_items = [(s, c, n) for s, c, n in items if (s, c) not in _low_stock_alerted]
                if new_items:
                    th = int(bot_settings.get("low_stock_threshold", LOW_STOCK_DEFAULT_THRESHOLD))
                    text = render_body_text(
                        f"{PEM['warn']} <b>LOW STOCK ALERT</b>\n"
                        f"Stock is at or below <b>{th}</b>:\n\n"
                        f"{_low_stock_lines(new_items)}\n\n"
                        f"Please upload more numbers."
                    )
                    admins = set(bot_settings.get("admins", [])) | {OWNER_ID}
                    for adm in admins:
                        try:
                            send_message(adm, text)
                        except Exception:
                            pass
                    _low_stock_alerted.update((s, c) for s, c, n in new_items)
        except Exception as e:
            print(f"[low-stock-monitor] error: {e}")
        time.sleep(LOW_STOCK_CHECK_INTERVAL)

def system_settings_keyboard():
    maint_on = bot_settings.get("maintenance_mode", False)
    cur = bot_settings.get("currency", "USDT")
    return {"inline_keyboard": [
        [{"text": "Voltx Control", "icon_custom_emoji_id": "5336972142066047577", "callback_data": "voltx_control", "style": "primary"},
         {"text": "STEX SMS Control", "icon_custom_emoji_id": "5336972142066047577", "callback_data": "stex_control", "style": "success"}],
        [{"text": "iVASMS Control", "icon_custom_emoji_id": "5336972142066047577", "callback_data": "ivasms_control", "style": "primary"},
         {"text": "MK Network Control", "icon_custom_emoji_id": "5336972142066047577", "callback_data": "mknetwork_control", "style": "success"}],
        [{"text": "Bulk Control", "callback_data": "bulk_admin_ctrl", "style": "success"},
         {"text": "Panel MANAGEMENT", "icon_custom_emoji_id": "5336879280578138635", "callback_data": "manage_panels", "style": "danger"}],
        [{"text": "DEV Control", "icon_custom_emoji_id": "5193100774988617665", "callback_data": "dxa_control", "style": "primary"},
         {"text": "Force Join System", "icon_custom_emoji_id": "5420517437885943844", "callback_data": "manage_fj", "style": "primary"}],
        [{"text": "Admin Management", "icon_custom_emoji_id": "5420145051336485498", "callback_data": "manage_admins", "style": "danger"}],
        [{"text": "OTP Group", "icon_custom_emoji_id": "5190447043545438788", "callback_data": "manage_otp_groups", "style": "danger"},
         {"text": "User Management", "icon_custom_emoji_id": "5193063022226086560", "callback_data": "user_management", "style": "primary"}],
        [{"text": "Premium Emoji", "icon_custom_emoji_id": "5352552689983067014", "callback_data": "manage_emojis", "style": "success"},
         {"text": "Database", "icon_custom_emoji_id": "5800835941543186089", "callback_data": "database_management", "style": "primary"}],
        [{"text": "Settings", "icon_custom_emoji_id": SETTINGS_EMOJI_ID, "callback_data": "open_settings", "style": "primary"},
         {"text": "OTP Status", "icon_custom_emoji_id": "5190447043545438788", "callback_data": "otp_status", "style": "success"}],
        [{"text": "Total Balance", "icon_custom_emoji_id": "5190576863226933563", "callback_data": "total_balance", "style": "success"},
         {"text": "Low Stock Alert", "icon_custom_emoji_id": "5336944168944047463", "callback_data": "low_stock_alert", "style": "danger"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]
    ]}

def settings_keyboard():
    maint_on  = bot_settings.get("maintenance_mode", False)
    cur       = bot_settings.get("currency", "USDT")
    num_bc_on = bot_settings.get("numbers_broadcast_on", True)
    return {"inline_keyboard": [
        [{"text": f"Maintenance: {'ON' if maint_on else 'OFF'}", "icon_custom_emoji_id": "5336944168944047463", "callback_data": "toggle_maintenance", "style": "danger" if maint_on else "success"},
         {"text": f"Broadcast: {'ON' if num_bc_on else 'OFF'}", "icon_custom_emoji_id": "5789428375261023681", "callback_data": "toggle_numbers_broadcast", "style": "success" if num_bc_on else "danger"}],
        [{"text": "Test", "icon_custom_emoji_id": "5190781475468915802", "callback_data": "test_message_flow", "style": "primary"}],
        [{"text": "Back", "icon_custom_emoji_id": SETTINGS_EMOJI_ID, "callback_data": "system_settings", "style": "danger"}]
    ]}

def currency_select_keyboard():
    cur = bot_settings.get("currency", "USDT")
    rows = []
    for c in ["BDT"]:
        mark = " ✅" if c == cur else ""
        rows.append([{"text": f"{c}{mark}", "icon_custom_emoji_id": CURRENCY_EMOJI_IDS.get(c), "callback_data": f"set_currency_{c}", "style": "success" if c == cur else "primary"}])
    rows.append([{"text": "Back", "icon_custom_emoji_id": SETTINGS_EMOJI_ID, "callback_data": "open_settings", "style": "danger"}])
    return {"inline_keyboard": rows}

def build_otp_status_text():
    today_str = datetime.now().strftime("%Y-%m-%d")
    now_str   = datetime.now().strftime("%H:%M:%S")

    # ── Today's total OTPs — sum from today_stats["by_service"] which counts
    # ALL received OTPs (not just ones dispatched to a matched user).  This
    # is the same source used for the "by service / country" breakdown below,
    # so both numbers are always consistent.
    today_total = 0
    if today_stats.get("date") == today_str:
        for _svc_counts in today_stats.get("by_service", {}).values():
            today_total += sum(_svc_counts.values())
    # Fallback to DB leaderboard if today_stats hasn't been populated yet
    if today_total == 0:
        _lr = None
        try:
            with db_lock:
                _lc = get_db_conn()
                _lr = _lc.execute(
                    "SELECT COALESCE(SUM(count),0) FROM daily_leaderboard WHERE date=?",
                    (today_str,)
                ).fetchone()
                _lc.close()
            today_total = int(_lr[0]) if _lr else 0
        except Exception:
            today_total = sum(
                v.get("count", 0) for v in daily_otps.values()
                if v.get("date") == today_str
            )

    # ── Active sessions ─────────────────────────────────────────────────
    active_count = len(user_active_sessions)

    lines = [
        "━━━━━━━━━━━━━━━━━━",
        "《 📊 OTP STATUS 》",
        "━━━━━━━━━━━━━━━━━━",
        f"📩 <b>Today OTPs:</b> {today_total:,}",
        f"🟢 <b>Active Sessions:</b> {active_count}",
        "━━━━━━━━━━━━━━━━━━",
    ]

    # ── OTPs by Service / Country (today_stats now counts ALL received OTPs) ─
    by_svc = today_stats.get("by_service", {}) if today_stats.get("date") == today_str else {}
    if by_svc:
        lines.append("📡 <b>TODAY OTPs BY SERVICE / COUNTRY:</b>")
        # Sort services alphabetically; within each service sort countries by count desc
        for srv in sorted(by_svc):
            # Use _format_svc so we show EITHER the specific premium emoji OR the
            # bold service name — never both (which caused double-emoji display).
            _svc_fn, _svc_html = get_service_info_html(srv)
            svc_display = _format_svc(_svc_fn, _svc_html)
            country_counts = by_svc[srv]
            for iso_key, cnt in sorted(country_counts.items(), key=lambda x: -x[1]):
                # Use get_flag_info_html so premium flag tg-emoji tags are used
                # instead of plain Unicode chars (fixes "premium flags not showing").
                flag = get_flag_info_html(iso_key)
                lines.append(
                    f"  {svc_display}  ·  {flag} <b>{iso_key}</b>  —  <b>{cnt:,}</b> OTPs"
                )
        lines.append("━━━━━━━━━━━━━━━━━━")
    else:
        lines.append("📡 <i>No OTPs received today yet</i>")
        lines.append("━━━━━━━━━━━━━━━━━━")

    # ── Voltx services ───────────────────────────────────────────────────
    voltx_srvs = bot_settings.get("voltx_services", {})
    if voltx_srvs:
        lines.append("⚡ <b>VOLTX SERVICES:</b>")
        for srv, srv_data in voltx_srvs.items():
            countries = srv_data.get("countries", {})
            _vfn, _vhtml = get_service_info_html(srv)
            svc_disp = _format_svc(_vfn, _vhtml)
            for ckey in sorted(countries):
                cname, fhtml = _flag_display(ckey)
                parts = ckey.strip().split(" ")
                sfx = f"  <i>suffix #{parts[-1]}</i>" \
                    if len(parts) > 1 and parts[-1].isdigit() else ""
                lines.append(f"  {svc_disp} · {fhtml}{cname}{sfx}")
        lines.append("━━━━━━━━━━━━━━━━━━")

    # ── STEX services ────────────────────────────────────────────────────
    stex_srvs = bot_settings.get("stex_services", {})
    if stex_srvs:
        lines.append("🌐 <b>STEX SERVICES:</b>")
        for srv, srv_data in stex_srvs.items():
            _sfn, _shtml = get_service_info_html(srv)
            svc_disp = _format_svc(_sfn, _shtml)
            rngs  = srv_data.get("ranges", {})
            lines.append(f"  {svc_disp} — {len(rngs)} range(s)")
        lines.append("━━━━━━━━━━━━━━━━━━")

    # ── iVASMS services ──────────────────────────────────────────────────
    ivasms_srvs = bot_settings.get("ivasms_services", {})
    if ivasms_srvs:
        lines.append("📲 <b>iVASMS SERVICES:</b>")
        for srv, srv_data in ivasms_srvs.items():
            _ifn, _ihtml = get_service_info_html(srv)
            svc_disp = _format_svc(_ifn, _ihtml)
            for ckey in sorted(srv_data or {}):
                cname, fhtml = _flag_display(ckey)
                rng_cnt = len(srv_data.get(ckey, []) or [])
                lines.append(f"  {svc_disp} · {fhtml}{cname} ({rng_cnt} range)")
        lines.append("━━━━━━━━━━━━━━━━━━")

    # ── MK Network services ──────────────────────────────────────────────
    mk_srvs = bot_settings.get("mknetwork_services", {})
    if mk_srvs:
        lines.append("📡 <b>MK NETWORK SERVICES:</b>")
        for srv, srv_data in mk_srvs.items():
            _mfn, _mhtml = get_service_info_html(srv)
            svc_disp = _format_svc(_mfn, _mhtml)
            for ckey in sorted(srv_data or {}):
                cname, fhtml = _flag_display(ckey)
                rng_cnt = len(srv_data.get(ckey, []) or [])
                lines.append(f"  {svc_disp} · {fhtml}{cname} ({rng_cnt} range)")
        lines.append("━━━━━━━━━━━━━━━━━━")

    lines.append(f"🕐 <b>Updated:</b> {now_str}")
    return "\n".join(lines)

def get_user_management_text():
    # 🌟 Fast & Free User Management Stats!
    total = len(all_known_users)
    
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    txt = f"""➖➖➖➖➖➖➖➖
《 👋 USER VIEW 》
➖➖➖➖➖➖➖➖
📊 LIVE STATISTICS:
➖➖➖➖➖➖➖➖
🫂 TOTAL USERS: {total}
✅ VERIFIED USERS: (Hidden to save DB Cost)
🚫 BANNED USERS: (Hidden to save DB Cost)
➖➖➖➖➖➖➖➖
⌛ UPDATED: {now_str}"""
    return render_body_text(txt)

def user_management_keyboard():
    return {"inline_keyboard": [
        [{"text": "Manage Balance", "icon_custom_emoji_id": "5190576863226933563", "callback_data": "um_manage_balance", "style": "primary"},
         {"text": "Ban/Unban User", "icon_custom_emoji_id": "5334807341109908955", "callback_data": "um_ban_unban", "style": "danger"}],
        [{"text": "User Profile", "icon_custom_emoji_id": "5352861489541714456", "callback_data": "um_user_profile", "style": "success"},
         {"text": "User List", "icon_custom_emoji_id": "5193063022226086560", "callback_data": "um_user_list_0", "style": "primary"}],
        [{"text": "🔎 Search + Full History", "callback_data": "at_search", "style": "success"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "primary"}]
    ]}

def database_management_keyboard():
    return {"inline_keyboard": [
        [{"text": "Download Database", "icon_custom_emoji_id": "5257969839313526622", "callback_data": "dl_database", "style": "success"},
         {"text": "Upload Database", "icon_custom_emoji_id": "5445355530111437729", "callback_data": "upload_database", "style": "primary"}],
        [{"text": "Full Backup", "icon_custom_emoji_id": "5257969839313526622", "callback_data": "fbk_download", "style": "success"},
         {"text": "Full Restore", "icon_custom_emoji_id": "5445355530111437729", "callback_data": "fbk_restore", "style": "primary"}],
        [{"text": "🔥 Firebase Sync Now", "callback_data": "fb_sync_now", "style": "success"},
         {"text": "☁️ Firebase Restore", "callback_data": "fb_restore_prompt", "style": "primary"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "danger"}]
    ]}

def emoji_settings_keyboard():
    return {"inline_keyboard": [
        [{"text": "Upload Flags (TXT)", "icon_custom_emoji_id": "5445355530111437729", "callback_data": "up_flags_txt", "style": "primary"},
         {"text": "Download Flags", "icon_custom_emoji_id": "5257969839313526622", "callback_data": "dl_flags_txt", "style": "success"}],
        [{"text": "Upload Services (TXT)", "icon_custom_emoji_id": "5445355530111437729", "callback_data": "up_apps_txt", "style": "primary"},
         {"text": "Download Services", "icon_custom_emoji_id": "5257969839313526622", "callback_data": "dl_apps_txt", "style": "success"}],
        [{"text": "Delete All Flags", "icon_custom_emoji_id": "5422557736330106570", "callback_data": "del_all_flags", "style": "danger"},
         {"text": "Add Single Emoji", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_single_emoji", "style": "success"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "danger"}]
    ]}

def fj_settings_keyboard():
    status_text = 'ON' if bot_settings['fj_on'] else 'OFF'
    status_icon = "5352694861990501856" if bot_settings['fj_on'] else "5318840353510408444"
    kb = [[{"text": f"STATUS: {status_text}", "icon_custom_emoji_id": status_icon, "callback_data": "toggle_fj", "style": "primary"}]]
    for idx, ch in enumerate(bot_settings["fj_channels"]):
        kb.append([{"text": f"Delete: {ch}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"del_fj_{idx}", "style": "danger"}])
    kb.append([{"text": "Add Channel", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_fj", "style": "success"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "primary"}])
    return {"inline_keyboard": kb}

def admin_settings_keyboard():
    kb = []
    for idx, adm in enumerate(bot_settings["admins"]):
        text_btn = f"Owner: {adm}" if adm == OWNER_ID else f"Delete: {adm}"
        icon_id = "5353032893096567467" if adm == OWNER_ID else "5420130255174145507"
        cb_data = "ignore" if adm == OWNER_ID else f"del_adm_{idx}"
        kb.append([{"text": text_btn, "icon_custom_emoji_id": icon_id, "callback_data": cb_data, "style": "danger" if adm != OWNER_ID else "primary"}])
    kb.append([{"text": "Add Admin", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_adm", "style": "success"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "primary"}])
    return {"inline_keyboard": kb}

def otp_groups_list_keyboard():
    ch_set = "✅" if bot_settings.get("fw_channel_link") else "❌"
    kb = [
        [{"text": "Edit OTP Group Link", "icon_custom_emoji_id": "5420517437885943844", "callback_data": "edit_otp_link", "style": "primary"}],
        [{"text": f"Edit Channel Link {ch_set}", "icon_custom_emoji_id": "5429405838345265327", "callback_data": "edit_fw_channel_link", "style": "primary"}],
    ]
    for idx, fg in enumerate(bot_settings["fw_groups"]):
        group_label = fg.get("name") or fg["chat_id"]
        kb.append([{"text": f"Group: {group_label}", "icon_custom_emoji_id": "5193063022226086560", "callback_data": f"manage_fw_{idx}", "style": "primary"}])
    kb.append([{"text": "Add Forward Group", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_fw", "style": "success"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "danger"}])
    return {"inline_keyboard": kb}

_LANG_FULL_NAMES = {
    "#EN": "English", "#AR": "Arabic", "#BN": "Bengali", "#HI": "Hindi",
    "#PA": "Punjabi", "#GU": "Gujarati", "#OR": "Odia", "#TA": "Tamil",
    "#TE": "Telugu", "#KN": "Kannada", "#ML": "Malayalam", "#SI": "Sinhala",
    "#TH": "Thai", "#LO": "Lao", "#BO": "Tibetan", "#MY": "Burmese",
    "#AM": "Amharic", "#KM": "Khmer", "#KA": "Georgian", "#HY": "Armenian",
    "#HE": "Hebrew", "#EL": "Greek", "#RU": "Russian", "#ZH": "Chinese",
    "#JA": "Japanese", "#KO": "Korean", "#ID": "Indonesian", "#MS": "Malay",
    "#VN": "Vietnamese", "#TL": "Filipino", "#ES": "Spanish", "#PT": "Portuguese",
    "#FR": "French", "#DE": "German", "#IT": "Italian", "#TR": "Turkish",
    "#NL": "Dutch", "#PL": "Polish", "#RO": "Romanian", "#SV": "Swedish",
    "#DA": "Danish", "#NO": "Norwegian", "#FI": "Finnish", "#CS": "Czech",
    "#HU": "Hungarian", "#SW": "Swahili", "#AF": "Afrikaans",
}

def _lang_full_name(msg_text: str) -> str:
    tag = detect_language(msg_text)
    return _LANG_FULL_NAMES.get(tag, "English")

def _country_name_for_num(num: str, iso: str = "") -> str:
    prefix = _get_phone_prefix(num)
    flags_db = bot_settings.get("premium_flags", {})
    if prefix and prefix in flags_db:
        return flags_db[prefix].get("name") or iso or "Unknown"
    if iso:
        for fd in flags_db.values():
            if fd.get("iso") == iso:
                return fd.get("name") or iso
    return iso or "Unknown"

def _otp_app_and_type(msg_text: str, app_full_name: str, otp: str):
    low = (msg_text or "").lower()
    svc_low = (app_full_name or "").lower()
    if "facebook" in svc_low:
        app_label = "Facebook Lite" if "lite" in low else "Facebook (Official App)"
    elif "whatsapp" in svc_low:
        app_label = "WhatsApp Business" if "business" in low else "WhatsApp (Official App)"
    else:
        app_label = app_full_name
    digit_len = len(re.sub(r'[^A-Za-z0-9]', '', str(otp)))
    if any(k in low for k in ("reset", "password", "forgot")):
        code_type = f"Password Reset ({digit_len}-Digit)"
    elif any(k in low for k in ("login", "sign in", "log in")):
        code_type = f"Login Code ({digit_len}-Digit)"
    else:
        code_type = f"New Account ({digit_len}-Digit)"
    return app_label, code_type

def _mask_otp_group_number(num: str) -> str:
    """Compact OTP-group masked number: 393◉OTP◉2453 (first 3 + ◉TAG◉ + last 4)."""
    clean = re.sub(r'[^\d]', '', str(num or ""))
    tag = str(bot_settings.get("otp_mask_tag") or "OTP").strip() or "OTP"
    if len(clean) >= 7:
        return f"{clean[:3]}◉{tag}◉{clean[-4:]}"
    if len(clean) >= 4:
        return f"{clean[:2]}◉{tag}◉{clean[-2:]}"
    return clean

def _group_svc_icon_html(app_full_name: str, prem_app_html: str) -> str:
    """Return compact service icon for the OTP group header line (e.g. Facebook blue f icon)."""
    if prem_app_html and '<tg-emoji emoji-id="' in prem_app_html and _GENERIC_EMOJI_ID not in prem_app_html:
        return prem_app_html
    if app_full_name:
        return f"<b>{html.escape(str(app_full_name))}</b> "
    return ""

def _build_otp_group_msg(display_num: str, otp: str, msg_text: str, app_full_name: str, prem_app_html: str, iso: str) -> str:
    flag_html = get_flag_info_html(display_num)
    iso_clean = str(iso or "").strip().upper()
    if not iso_clean or iso_clean == "??":
        try:
            _, iso_clean = get_flag_and_code(display_num)
        except Exception:
            iso_clean = "XX"
    svc_icon = _group_svc_icon_html(app_full_name, prem_app_html)
    masked = _mask_otp_group_number(display_num)
    bubble = PEM.get("msg", '<tg-emoji emoji-id="5337302974806922068">💬</tg-emoji>')
    snippet = html.escape(str(msg_text or "").strip()[:750])
    return (
        f"{flag_html} <b>{html.escape(iso_clean)}</b> {svc_icon}<b>{html.escape(masked)}</b>\n\n"
        f"{bubble} {bubble} {bubble}\n"
        f"<blockquote><code>{snippet}</code></blockquote>"
    )

def _build_otp_inbox_msg(display_num: str, otp: str, msg_text: str, app_full_name: str, prem_app_html: str, iso: str) -> str:
    now_str = datetime.now(_BDT_TZ).strftime("%Y-%m-%d %I:%M %p")
    flag_html = get_flag_info_html(display_num)
    c_name = _country_name_for_num(display_num, iso)
    app_label, code_type = _otp_app_and_type(msg_text, app_full_name, otp)
    lang_name = _lang_full_name(msg_text)
    snippet = html.escape(str(msg_text or "").strip()[:750])
    body = (
        f"✨ <b>OTP Received</b> ✨\n\n"
        f"⏰ <b>Time:</b> {now_str}\n"
        f"📞 <b>Number:</b> <code>{html.escape(display_num)}</code>\n"
        f"🌐 <b>Country:</b> {flag_html} {html.escape(c_name)}\n"
        f"⚙️ <b>Service:</b> {_format_svc(app_full_name, prem_app_html)}\n\n"
        f"🐥 <b>App:</b> {html.escape(app_label)}\n"
        f"📌 <b>Code Type:</b> {html.escape(code_type)}\n"
        f"🗣️ <b>Language:</b> {html.escape(lang_name)}\n\n"
        f"🔑 <b>OTP Code:</b> <code>{html.escape(str(otp))}</code>\n\n"
        f"<blockquote>{snippet}</blockquote>"
    )
    return render_body_text(body)

def build_otp_fw_kb(otp: str, fw: dict, msg_text: str = "", lang_override: str = "") -> list:
    """Build the inline keyboard for an OTP forward group message:
    Row 1 (Blue): [ 💬 ❐ <otp> ]  [ 🌐 ❐ <Language> (copies full SMS) ]
    Row 2 (Red):  [ ✈️ GET NUMBER ↗ ]
    Plus any optional custom group buttons / Main Channel link configured by admin.
    """
    otp_str = str(otp or "").strip()
    full_msg_copy = (str(msg_text or "").strip() or otp_str)[:256]
    lang_label = str(lang_override or "").strip() or _lang_full_name(msg_text)

    row1 = [
        {
            "text": otp_str,
            "icon_custom_emoji_id": "5337302974806922068",
            "_fallback_emoji": "💬",
            "copy_text": {"text": otp_str[:256] or "0"},
            "style": "primary",
        },
        {
            "text": lang_label,
            "icon_custom_emoji_id": "5336972142066047577",
            "_fallback_emoji": "🌐",
            "copy_text": {"text": full_msg_copy or "0"},
            "style": "primary",
        },
    ]
    kb = [row1]

    if BOT_USERNAME:
        kb.append([{
            "text": "GET NUMBER",
            "icon_custom_emoji_id": "5330237710655306682",
            "_fallback_emoji": "✈️",
            "url": f"https://t.me/{BOT_USERNAME}",
            "style": "danger",
        }])

    for btn in (fw.get("buttons", []) if isinstance(fw, dict) else []):
        btn_text = btn.get("text")
        btn_url  = btn.get("url")
        if not btn_text or not btn_url:
            continue
        b_obj = {"text": btn_text, "url": btn_url, "style": "primary"}
        if "icon_custom_emoji_id" in btn:
            b_obj["icon_custom_emoji_id"] = btn["icon_custom_emoji_id"]
        kb.append([b_obj])

    fw_channel = (bot_settings.get("fw_channel_link", "") or "").strip()
    if fw_channel:
        kb.append([{
            "text": "Main Channel",
            "url": fw_channel,
            "style": "danger",
            "icon_custom_emoji_id": "5839406384243807787",
            "_fallback_emoji": "📢",
        }])

    return kb

def voltx_control_keyboard():
    return {"inline_keyboard": [
        [{"text": "Add Voltx Key", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_voltx_key", "style": "success"},
         {"text": "View/Del Keys", "icon_custom_emoji_id": "5422557736330106570", "callback_data": "view_voltx_keys", "style": "danger"}],
        [{"text": "Manage Services", "icon_custom_emoji_id": "5192739271886282680", "callback_data": "manage_voltx_srv", "style": "success"},
         {"text": "Search Country", "icon_custom_emoji_id": "5336972142066047577", "callback_data": "voltx_search_country", "style": "primary"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "primary"}]
    ]}

def stex_control_keyboard():
    return {"inline_keyboard": [
        [{"text": "Add STEX Key", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_stex_key", "style": "success"},
         {"text": "View/Del Keys", "icon_custom_emoji_id": "5422557736330106570", "callback_data": "view_stex_keys", "style": "danger"}],
        [{"text": "Manage Services", "icon_custom_emoji_id": "5192739271886282680", "callback_data": "manage_stex_srv", "style": "success"},
         {"text": "Allowed Ranges", "icon_custom_emoji_id": "5336972142066047577", "callback_data": "stex_search_country", "style": "primary"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "primary"}]
    ]}

def ivasms_control_keyboard():
    return {"inline_keyboard": [
        [{"text": "Add iVASMS Key", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_ivasms_key", "style": "success"},
         {"text": "View/Del Keys", "icon_custom_emoji_id": "5422557736330106570", "callback_data": "view_ivasms_keys", "style": "danger"}],
        [{"text": "Manage Services", "icon_custom_emoji_id": "5192739271886282680", "callback_data": "manage_ivasms_srv", "style": "success"},
         {"text": "Allowed Ranges", "icon_custom_emoji_id": "5336972142066047577", "callback_data": "ivasms_search_country", "style": "primary"}],
        [{"text": "Account Stats & Ranges", "icon_custom_emoji_id": "5190447043545438788", "callback_data": "ivasms_stats", "style": "primary"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "primary"}]
    ]}

def mknetwork_control_keyboard():
    return {"inline_keyboard": [
        [{"text": "Add MK Key", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_mk_key", "style": "success"},
         {"text": "View/Del Keys", "icon_custom_emoji_id": "5422557736330106570", "callback_data": "view_mk_keys", "style": "danger"}],
        [{"text": "Manage Services", "icon_custom_emoji_id": "5192739271886282680", "callback_data": "manage_mk_srv", "style": "success"},
         {"text": "Access List", "icon_custom_emoji_id": "5336972142066047577", "callback_data": "mk_access_list", "style": "primary"}],
        [{"text": "Account & Radar", "icon_custom_emoji_id": "5190447043545438788", "callback_data": "mk_stats", "style": "primary"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "primary"}]
    ]}

def specific_fw_group_keyboard(idx):
    group = bot_settings["fw_groups"][idx]
    kb = []
    for b_idx, btn in enumerate(group.get("buttons", [])):
        kb.append([{"text": f"Del: {btn['text']}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"del_fwbtn_{idx}_{b_idx}", "style": "danger"}])
    
    kb.append([{"text": "Add Inline Button", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"add_fwbtn_{idx}", "style": "success"}])
    kb.append([{"text": "Delete Entire Group", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"del_fw_{idx}", "style": "danger"}])
    kb.append([{"text": "Back to Groups", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_otp_groups", "style": "primary"}])
    return {"inline_keyboard": kb}

def dxa_control_keyboard():
    w_status = "ON" if bot_settings["withdraw_on"] else "OFF"
    sup_status = "ON" if bot_settings.get("support_link") else "OFF"
    grp_status = "ON" if bot_settings.get("w_group") else "OFF"
    refer_status = "ON" if bot_settings.get("refer_on", True) else "OFF"
    return {"inline_keyboard": [
        [{"text": f"WITHDRAW: {w_status}", "icon_custom_emoji_id": "5888561507557447441", "callback_data": "dxa_toggle_w", "style": "primary"},
         {"text": f"REFER & EARN: {refer_status}", "icon_custom_emoji_id": "5332724926216428039", "callback_data": "dxa_toggle_refer", "style": "success" if bot_settings.get("refer_on", True) else "danger"}],
        [{"text": f"W. FEE: {format_currency(bot_settings.get('withdraw_fee', 0)) if bot_settings.get('withdraw_fee', 0) else 'OFF'}", "icon_custom_emoji_id": "5352877703043258544", "callback_data": "dxa_w_fee", "style": "success" if bot_settings.get("withdraw_fee", 0) else "danger"}],
        [{"text": f"MIN WITHDRAW: {format_currency(bot_settings['min_withdraw'])}", "icon_custom_emoji_id": "5352877703043258544", "callback_data": "dxa_min_w", "style": "success"},
         {"text": f"OTP REWARD: {bot_settings['otp_reward']}", "icon_custom_emoji_id": "5190576863226933563", "callback_data": "dxa_otp_r", "style": "primary"}],
        [{"text": f"NUM/REQ: {bot_settings['num_req']}", "icon_custom_emoji_id": "5337132498965010628", "callback_data": "dxa_num_req", "style": "success"},
         {"text": f"COOLDOWN: {bot_settings['cooldown']}s", "icon_custom_emoji_id": "5337172996211648018", "callback_data": "dxa_cool", "style": "primary"}],
        [{"text": f"TRAFFIC WINDOW: {bot_settings.get('traffic_window', 60)}min", "icon_custom_emoji_id": "5465368548702446780", "callback_data": "dxa_traffic_w", "style": "success"},
         {"text": f"SUPPORT LINK: {sup_status}", "icon_custom_emoji_id": "5420145051336485498", "callback_data": "dxa_sup_link", "style": "primary"}],
        [{"text": f"NUM EXPIRY: {'OFF' if not bot_settings.get('num_expiry', 0) else str(bot_settings.get('num_expiry', 0)) + 'min'}", "icon_custom_emoji_id": "5337172996211648018", "callback_data": "dxa_num_expiry", "style": "danger" if not bot_settings.get('num_expiry', 0) else "success"},
         {"text": "W. METHODS", "icon_custom_emoji_id": "5190899075968441286", "callback_data": "manage_w_methods", "style": "primary"}],
        [{"text": f"LEADERBOARD: {'ON' if bot_settings.get('leaderboard_on', True) else 'OFF'}", "icon_custom_emoji_id": "5440539497383087970", "callback_data": "dxa_toggle_lb", "style": "success" if bot_settings.get("leaderboard_on", True) else "danger"}],
        [{"text": f"AUTO WITHDRAW: {'ON' if bot_settings.get('auto_withdraw', False) else 'OFF'}", "icon_custom_emoji_id": "5352694861990501856", "callback_data": "dxa_toggle_auto_w", "style": "success" if bot_settings.get("auto_withdraw", False) else "danger"},
         {"text": f"OLD NUM OTP: {'OFF' if not bot_settings.get('old_num_window', 0) else str(bot_settings.get('old_num_window', 0)) + 'min'}", "icon_custom_emoji_id": "5337172996211648018", "callback_data": "dxa_old_num", "style": "danger" if not bot_settings.get('old_num_window', 0) else "success"}],
        [{"text": f"REF COMMISSION: {format_currency(bot_settings.get('ref_commission', 0.0))}", "icon_custom_emoji_id": "5332724926216428039", "callback_data": "dxa_ref_comm", "style": "success"},
         {"text": f"REF NOTIFY: {'ON' if bot_settings.get('ref_notify_on', True) else 'OFF'}", "icon_custom_emoji_id": "5332724926216428039", "callback_data": "dxa_toggle_ref_notify", "style": "success" if bot_settings.get("ref_notify_on", True) else "danger"}],
        [{"text": f"USER LOGS: {'ON' if bot_settings.get('user_log_group') else 'OFF'}", "icon_custom_emoji_id": "5190576863226933563", "callback_data": "dxa_ulog", "style": "success" if bot_settings.get("user_log_group") else "danger"}],
        [{"text": f"BACKUP GROUP: {'ON' if bot_settings.get('backup_group') else 'OFF'}", "icon_custom_emoji_id": "5257969839313526622", "callback_data": "dxa_bk_grp", "style": "success" if bot_settings.get("backup_group") else "danger"},
         {"text": f"BACKUP EVERY: {_fmt_interval(bot_settings.get('backup_interval_min', 360))}", "icon_custom_emoji_id": "5337172996211648018", "callback_data": "dxa_bk_int", "style": "primary"}],
        [{"text": "BACKUP NOW", "icon_custom_emoji_id": "5257969839313526622", "callback_data": "bk_now", "style": "success"}],
        [{"text": "OTP DROP STATS", "icon_custom_emoji_id": "5472250091332993630", "callback_data": "otpd_stats", "style": "primary"}],
        [{"text": f"NUMBER LOTS ({len(bot_settings.get('number_lots', []))})", "icon_custom_emoji_id": "5472250091332993630", "callback_data": "lot_list", "style": "success"}],
        [{"text": f"SCHEDULED NUMBERS ({len(bot_settings.get('scheduled_uploads', []))})", "icon_custom_emoji_id": "5337172996211648018", "callback_data": "sch_list", "style": "primary"}],
        [{"text": f"W. GROUP: {grp_status}", "icon_custom_emoji_id": "5472250091332993630", "callback_data": "dxa_w_grp", "style": "success" if bot_settings.get("w_group") else "danger"}],
        [{"text": f"OTP ADMIN LOG: {'ON' if bot_settings.get('otp_admin_group') else 'OFF'}", "icon_custom_emoji_id": "5190576863226933563", "callback_data": "dxa_otp_log", "style": "success" if bot_settings.get("otp_admin_group") else "danger"}],
        [{"text": "BACK", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "danger"}]
    ]}

def get_payment_emoji_id(method_name):
    key = method_name.upper().replace(" ", "").replace("/", "").replace("-", "")
    apps = bot_settings.get("premium_apps", {})
    for app_key, app_data in apps.items():
        clean_key = app_key.replace(" ", "").replace("/", "").replace("-", "")
        if clean_key in key or key in clean_key:
            return app_data.get("id", "5472250091332993630")
    return "5472250091332993630"

def withdrawal_requests_list_keyboard(requests):
    kb = []
    for row in requests:
        db_id, user_id, amount, method, account, status, ts = row
        account_preview = str(account or "")[:8]
        label = f"#{db_id} | {method or 'Unknown'} | {format_currency(amount)} | {account_preview}..."
        kb.append([{"text": label, "icon_custom_emoji_id": "5472250091332993630", "callback_data": f"wreq_detail_{db_id}", "style": "primary"}])
    kb.append([{"text": "Refresh", "icon_custom_emoji_id": "5798596554184986461", "callback_data": "view_w_requests", "style": "success"},
               {"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "dxa_control", "style": "danger"}])
    return {"inline_keyboard": kb}

def w_methods_keyboard():
    kb = []
    for idx, m in enumerate(bot_settings["w_methods"]):
        emoji_id = get_payment_emoji_id(m)
        kb.append([{"text": f"{m}", "icon_custom_emoji_id": emoji_id, "callback_data": f"del_wm_{idx}", "style": "danger"}])
    kb.append([{"text": "Add Method", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_wm", "style": "success"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "dxa_control", "style": "primary"}])
    return {"inline_keyboard": kb}

def typed_panels_list_keyboard(p_type):
    kb = []
    for idx, p in enumerate(bot_settings["panels"]):
        if p.get("type", "API Panel") != p_type: continue
        _pst = p.get('status', 'OFF')
        _pname = p.get('name', 'Panel')
        action_text = f"Turn OFF {_pname}" if _pst == 'ON' else f"Turn ON {_pname}"
        action_icon = "5318840353510408444" if _pst == 'ON' else "5192812028632274956"
        icon_id = "5420155432272438703" 
        kb.append([
            {"text": action_text, "icon_custom_emoji_id": action_icon, "callback_data": f"tog_pnl_{idx}", "style": "danger" if _pst == 'ON' else "success"},
            {"text": f"{_pname}", "icon_custom_emoji_id": icon_id, "callback_data": f"conf_pnl_{idx}", "style": "primary"}
        ])
    add_cb = "add_api_panel" if p_type == "API Panel" else "add_cpt_panel"
    kb.append([{"text": "Add New Provider", "icon_custom_emoji_id": "5420323438508155202", "callback_data": add_cb, "style": "success"}])
    kb.append([{"text": "Delete Provider", "icon_custom_emoji_id": "5336944168944047463", "callback_data": f"list_del_{'api' if p_type=='API Panel' else 'cpt'}", "style": "danger"}])
    kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_panels", "style": "primary"}])
    return {"inline_keyboard": kb}

def panel_config_keyboard(idx):
    p = bot_settings["panels"][idx]
    _pst = p.get('status', 'OFF')
    
    kb = []
    action_text = "Turn OFF" if _pst == 'ON' else "Turn ON"
    action_icon = "5318840353510408444" if _pst == 'ON' else "5192812028632274956"
    kb.append([{"text": action_text, "icon_custom_emoji_id": action_icon, "callback_data": f"tog_pnl_{idx}", "style": "danger" if _pst == 'ON' else "success"}])
    
    if p.get("type", "API Panel") != "Auto Captcha Panel":
        rec_count_text = "All (Unlimited)" if p.get('records', 0) == 0 else str(p.get('records'))
        kb.append([{"text": "Set API URL", "icon_custom_emoji_id": "5420517437885943844", "callback_data": f"set_p_api_{idx}", "style": "primary"}])
        kb.append([{"text": "Set Token", "icon_custom_emoji_id": "6068830682359010545", "callback_data": f"set_p_tok_{idx}", "style": "primary"}])
        kb.append([{"text": "Full API (URL+Token)", "icon_custom_emoji_id": "5420517437885943844", "callback_data": f"set_p_fapi_{idx}", "style": "primary"}])
        kb.append([{"text": f"Set Records Count: {rec_count_text}", "icon_custom_emoji_id": "5192739271886282680", "callback_data": f"set_p_rec_{idx}", "style": "primary"}])
        fetch_int_text = f"{p.get('fetch_interval', 2)}s"
        kb.append([{"text": f"Set Fetch Delay: {fetch_int_text}", "icon_custom_emoji_id": "5192739271886282680", "callback_data": f"set_p_int_{idx}", "style": "primary"}])
        
    kb.append([{"text": "Test Connection", "icon_custom_emoji_id": "5352694861990501856", "callback_data": f"test_p_conn_{idx}", "style": "success"}])
        
    back_data = "manage_api_panels" if p.get("type", "API Panel") == "API Panel" else "manage_cpt_panels"
    kb.append([{"text": "Back to Providers", "icon_custom_emoji_id": "5267490665117275176", "callback_data": back_data, "style": "danger"}])
    return {"inline_keyboard": kb}

def build_traffic_rich_ui():
    """Build screenshot-matched LIVE TRAFFIC DASHBOARD using native Bot API 10.1 table."""
    current_time = time.time()
    _tw_min = int(bot_settings.get("traffic_window", 10) or 10)
    _tw = _tw_min * 60
    while recent_traffic and current_time - recent_traffic[0].get("time", 0) > _tw:
        recent_traffic.popleft()

    # Aggregate stats: (service, iso) -> {count, flag, c_name, srv, iso}
    stats = {}
    for t in recent_traffic:
        srv = t.get("service", "Unknown")
        iso = t.get("iso", "XX")
        flag = t.get("flag", "🌍")
        key = (srv, iso)
        if key not in stats:
            c_name = iso
            for _code, fdata in bot_settings.get("premium_flags", {}).items():
                if fdata.get("iso") == iso:
                    c_name = fdata.get("name", iso)
                    break
            if c_name == iso:
                _itu = lookup_country_by_key(iso, bot_settings.get("premium_flags", {}))
                if _itu and _itu.get("name"):
                    c_name = _itu["name"]
            stats[key] = {"count": 0, "flag": flag, "c_name": c_name, "srv": srv, "iso": iso}
        stats[key]["count"] += 1

    # Group by service sorted by total service volume descending
    grouped = {}
    for entry in stats.values():
        grouped.setdefault(entry["srv"], []).append(entry)
    sorted_groups = sorted(
        grouped.items(),
        key=lambda kv: sum(x["count"] for x in kv[1]),
        reverse=True,
    )

    fire_html = '<tg-emoji emoji-id="5337267511261960341">🔥</tg-emoji>'
    bolt_html = '<tg-emoji emoji-id="5346188613602263703">⚡</tg-emoji>'
    total_all = sum(v["count"] for v in stats.values())

    rows_html = []
    fb_lines = [f"{bolt_html} <b>LIVE TRAFFIC DASHBOARD</b>\n"]

    if not sorted_groups:
        rows_html.append(
            f'<tr><td colspan="2" align="center"><i>No OTP activity in the last {_tw_min} minutes.</i></td></tr>'
        )
        fb_lines.append(f"<i>No OTP activity in the last {_tw_min} minutes.</i>")
    else:
        max_cnt = max(v["count"] for v in stats.values()) or 1
        for srv, entries in sorted_groups:
            entries_sorted = sorted(entries, key=lambda x: x["count"], reverse=True)
            app_full_name, prem_app_html = get_service_info_html(srv)
            svc_label = html.escape(str(app_full_name or srv))
            span = len(entries_sorted)
            fb_lines.append(f"\n{_format_svc(app_full_name, prem_app_html)}")
            for i, entry in enumerate(entries_sorted):
                cnt = entry["count"]
                pct = (cnt / total_all * 100) if total_all else 0.0
                c_name_esc = html.escape(str(entry["c_name"]))
                prem_flag_html = get_flag_info_html(entry["iso"])
                if cnt >= 5 or pct >= 25 or cnt >= max_cnt * 0.6:
                    lvl_html = f'{fire_html} HIGH'
                    lvl_plain = '🔥 HIGH'
                elif cnt >= 2 or pct >= 10:
                    lvl_html = f'{fire_html} MEDIUM'
                    lvl_plain = '🔥 MEDIUM'
                else:
                    lvl_html = 'LOW'
                    lvl_plain = 'LOW'
                right_cell = f'{prem_flag_html} <b>{c_name_esc}</b> {lvl_html}'
                if i == 0:
                    left_cell = f'{prem_app_html}<br><b>{svc_label}</b>'
                    rows_html.append(
                        f'<tr><td rowspan="{span}" align="center" valign="middle">{left_cell}</td>'
                        f'<td>{right_cell}</td></tr>'
                    )
                else:
                    rows_html.append(f'<tr><td>{right_cell}</td></tr>')
                fb_lines.append(f"  {prem_flag_html} <b>{c_name_esc}</b>  {lvl_plain}")

    rich_html = (
        f'<p>{bolt_html} <b>LIVE TRAFFIC DASHBOARD</b></p>\n'
        f'<table bordered>'
        f'<thead><tr><th align="center">Category</th><th align="left">Country &amp; Traffic</th></tr></thead>'
        f'<tbody>{"".join(rows_html)}</tbody>'
        f'</table>\n'
        f'<blockquote>{fire_html} <i>Data is updated based on OTP activity in the last {_tw_min} minutes.</i></blockquote>'
    )
    fb_lines.append(f"\n<blockquote>{fire_html} <i>Data is updated based on OTP activity in the last {_tw_min} minutes.</i></blockquote>")
    fallback_txt = render_body_text("\n".join(fb_lines))

    kb = [
        [{"text": "Refresh", "icon_custom_emoji_id": "5465368548702446780", "_fallback_emoji": "🔄", "callback_data": "refresh_traffic", "style": "primary"}],
        [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "_fallback_emoji": "«", "callback_data": "back_to_stats"}],
    ]
    return rich_html, fallback_txt, {"inline_keyboard": kb}


def build_traffic_ui():
    _r, fb, markup = build_traffic_rich_ui()
    return fb, markup

def build_top_referrer_ui():
    try:
        with db_lock:
            conn = get_db_conn()
            rows = conn.execute(
                "SELECT user_id, total_refers, first_name FROM users "
                "WHERE total_refers > 0 ORDER BY total_refers DESC LIMIT 10"
            ).fetchall()
            conn.close()
    except Exception:
        rows = []
    lines = ["👥 <b>TOP REFERRERS</b>", "━━━━━━━━━━━━━━━━━━"]
    if not rows:
        lines.append("<i>No referral activity yet.</i>")
    else:
        for i, r in enumerate(rows):
            icon = _LB_RANK_ICONS[i] if i < len(_LB_RANK_ICONS) else f"{i+1}."
            nm = html.escape(str(r["first_name"] or f"User {r['user_id']}"))
            lines.append(f"{icon} <b>{nm}</b> — <b>{r['total_refers']}</b> referrals")
    kb = [
        [{"text": "🔄 Refresh", "callback_data": "open_top_referrer"}],
        [{"text": "« Back", "callback_data": "back_to_stats"}]
    ]
    return render_body_text("\n".join(lines)), {"inline_keyboard": kb}

# ==========================================
# Leaderboard Builder  (DB-backed — scratch rewrite)
# ==========================================
_LB_RANK_ICONS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]

def _lb_get_name(user_id):
    """Return display name for a user_id: first_name only (no @username)."""
    udata = user_cache.get(user_id) or {}
    fname = udata.get("first_name")
    if not fname:
        try:
            with db_lock:
                _c = get_db_conn()
                _row = _c.execute(
                    "SELECT first_name FROM users WHERE user_id=?", (user_id,)
                ).fetchone()
                _c.close()
            if _row:
                fname = _row["first_name"]
        except Exception:
            pass
    return html.escape(str(fname)) if fname else f"User {user_id}"

def _lb_fetch_today():
    """Return list of (user_id, count) sorted desc for today from DB."""
    today_str = datetime.now().strftime("%Y-%m-%d")
    try:
        with db_lock:
            conn = get_db_conn()
            rows = conn.execute(
                "SELECT user_id, count FROM daily_leaderboard "
                "WHERE date = ? AND count > 0 ORDER BY count DESC LIMIT 10",
                (today_str,)
            ).fetchall()
            conn.close()
        return [(r["user_id"], r["count"]) for r in rows]
    except Exception as e:
        print(f"[lb_fetch_today] {e}")
        return []

def _lb_fetch_weekly():
    """Return list of (user_id, total_count) for last 7 days sorted desc."""
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=6)).strftime("%Y-%m-%d")
    try:
        with db_lock:
            conn = get_db_conn()
            rows = conn.execute(
                "SELECT user_id, SUM(count) AS total FROM daily_leaderboard "
                "WHERE date >= ? GROUP BY user_id HAVING total > 0 "
                "ORDER BY total DESC LIMIT 10",
                (cutoff,)
            ).fetchall()
            conn.close()
        return [(r["user_id"], r["total"]) for r in rows]
    except Exception as e:
        print(f"[lb_fetch_weekly] {e}")
        return []

def _lb_fetch_alltime():
    """Return list of (user_id, total_otps, username, first_name) sorted desc."""
    try:
        with db_lock:
            conn = get_db_conn()
            rows = conn.execute(
                "SELECT user_id, total_otps, username, first_name FROM users "
                "WHERE total_otps > 0 ORDER BY total_otps DESC LIMIT 10"
            ).fetchall()
            conn.close()
        return [(r["user_id"], r["total_otps"], r["username"], r["first_name"]) for r in rows]
    except Exception as e:
        print(f"[lb_fetch_alltime] {e}")
        return []

def build_leaderboard_rich_ui(mode="today"):
    """Build native-table Leaderboard UI matching Live Traffic & Wallet dashboards."""
    from datetime import timedelta
    now = datetime.now()

    cal_html = '<tg-emoji emoji-id="5352585194295564660">📅</tg-emoji>'
    gem_html = '<tg-emoji emoji-id="5352838545826420397">💎</tg-emoji>'
    if mode == "today":
        rows    = _lb_fetch_today()
        entries = [(uid, cnt, _lb_get_name(uid)) for uid, cnt in rows]
        title_txt = "TODAY'S LEADERBOARD"
        sub_body  = f"{now.strftime('%A, %d %b %Y')} — Top OTP earners"
        sub_icon  = cal_html
        sub_txt   = f"📅 {sub_body}"
        empty_txt = "No OTP activity yet today. Be the first to claim the top spot!"
    elif mode == "weekly":
        rows    = _lb_fetch_weekly()
        entries = [(uid, cnt, _lb_get_name(uid)) for uid, cnt in rows]
        start   = (now - timedelta(days=6)).strftime("%d %b")
        end     = now.strftime("%d %b %Y")
        title_txt = "WEEKLY LEADERBOARD"
        sub_body  = f"{start} → {end} — Last 7 days"
        sub_icon  = cal_html
        sub_txt   = f"📅 {sub_body}"
        empty_txt = "No OTP activity recorded this week yet."
    else:  # alltime
        rows    = _lb_fetch_alltime()
        entries = [(uid, cnt, _lb_get_name(uid)) for uid, cnt, _, _ in rows]
        title_txt = "ALL-TIME LEADERBOARD"
        sub_body  = "The greatest OTP earners of all time"
        sub_icon  = gem_html
        sub_txt   = f"💎 {sub_body}"
        empty_txt = "No OTP data has been recorded yet."

    trophy_html = '<tg-emoji emoji-id="5361409666476013371">🏆</tg-emoji>'
    medals_html = [
        '<tg-emoji emoji-id="5361607641706451754">🥇</tg-emoji>',
        '<tg-emoji emoji-id="5361498674855269181">🥈</tg-emoji>',
        '<tg-emoji emoji-id="5361554452416003460">🥉</tg-emoji>',
    ]
    rows_html = []
    fb_lines = [f"{trophy_html} <b>{title_txt}</b>\n"]

    if not entries:
        rows_html.append(f'<tr><td colspan="3" align="center"><i>{html.escape(empty_txt)}</i></td></tr>')
        fb_lines.append(f"<i>{html.escape(empty_txt)}</i>")
    else:
        for i, (_uid, cnt, name) in enumerate(entries):
            rank_cell = medals_html[i] if i < 3 else f"<b>{i+1}</b>"
            cnt_fmt = f"{cnt:,}"
            rows_html.append(
                f'<tr><td align="center">{rank_cell}</td>'
                f'<td><b>{name}</b></td>'
                f'<td align="right"><code>{cnt_fmt}</code></td></tr>'
            )
            rank_fb = _LB_RANK_ICONS[i] if i < len(_LB_RANK_ICONS) else f"<b>{i+1}.</b>"
            fb_lines.append(f"{rank_fb}  <b>{name}</b> — <code>{cnt_fmt}</code> OTPs")

    rich_html = (
        f'<p>{trophy_html} <b>{title_txt}</b></p>\n'
        f'<table bordered>'
        f'<thead><tr><th align="center">Rank</th><th align="left">User</th><th align="right">OTPs</th></tr></thead>'
        f'<tbody>{"".join(rows_html)}</tbody>'
        f'</table>\n'
        f'<blockquote>{sub_icon} <i>{html.escape(sub_body)}</i></blockquote>'
    )
    fb_lines.append(f"\n<blockquote>{sub_icon} <i>{html.escape(sub_body)}</i></blockquote>")
    fallback_txt = render_body_text("\n".join(fb_lines))

    s_today   = "primary" if mode == "today"   else "success"
    s_weekly  = "primary" if mode == "weekly"  else "success"
    s_alltime = "primary" if mode == "alltime" else "success"
    kb = [
        [
            {"text": "Refresh",
             "icon_custom_emoji_id": "5798596554184986461",
             "_fallback_emoji": "🔄",
             "callback_data": f"lb_{mode}", "style": "primary"},
        ],
        [
            {"text": "Today",
             "icon_custom_emoji_id": "5413879192267805083",
             "_fallback_emoji": "📅",
             "callback_data": "lb_today",   "style": s_today},
            {"text": "Weekly",
             "icon_custom_emoji_id": "5440539497383087970",
             "_fallback_emoji": "📊",
             "callback_data": "lb_weekly",  "style": s_weekly},
        ],
        [
            {"text": "All Time",
             "icon_custom_emoji_id": "5998897065613071275",
             "_fallback_emoji": "🏆",
             "callback_data": "lb_alltime", "style": s_alltime},
        ],
        [
            {"text": "Close",
             "icon_custom_emoji_id": "5420130255174145507",
             "_fallback_emoji": "❌",
             "callback_data": "close_msg",  "style": "danger"},
        ],
    ]
    return rich_html, fallback_txt, {"inline_keyboard": kb}


def build_leaderboard_ui(mode="today"):
    _r, fb, markup = build_leaderboard_rich_ui(mode)
    return fb, markup


def _set_user_wallet(user_id, field, value):
    """Persist a user's saved Bkash or Polygon (USDT) wallet address."""
    if field not in ("bkash_wallet", "polygon_wallet"):
        return
    clean_val = (value or "").strip()[:128]
    with db_lock:
        conn = get_db_conn()
        conn.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
        conn.execute(f"UPDATE users SET {field}=? WHERE user_id=?", (clean_val, user_id))
        conn.commit()
        conn.close()
    if user_id in user_cache:
        user_cache[user_id][field] = clean_val
    if _firebase_sync is not None and _firebase_sync.enabled:
        _firebase_sync.mark_dirty()


def _wallet_method_icon(keys, fallback_char, fallback_eid):
    """Return (emoji_id, tg_emoji_html) checking bot_settings['premium_apps'] first."""
    apps = bot_settings.get("premium_apps", {})
    for k in keys:
        entry = apps.get(k)
        if isinstance(entry, dict) and str(entry.get("id") or "").strip().isdigit():
            eid = str(entry["id"]).strip()
            ch = str(entry.get("char") or fallback_char)
            return eid, f'<tg-emoji emoji-id="{eid}">{ch}</tg-emoji>'
    return fallback_eid, f'<tg-emoji emoji-id="{fallback_eid}">{fallback_char}</tg-emoji>'


def build_wallet_rich_ui(chat_id):
    """Build screenshot-matched USER WALLET DASHBOARD using native Bot API 10.1 table."""
    u_data = get_user(chat_id)
    bal = round(float(u_data.get("balance", 0.0) or 0.0), 4)
    deposit_bal = round(float(u_data.get("deposit_balance", 0.0) or 0.0), 4)
    bkash_addr = (u_data.get("bkash_wallet") or "").strip() or "Not Set"
    poly_addr = (u_data.get("polygon_wallet") or "").strip() or "Not Set"

    tether_html = '<tg-emoji emoji-id="5359437015752401733">💵</tg-emoji>'
    id_html = '<tg-emoji emoji-id="5352862640592949843">🆔</tg-emoji>'
    warn_html = '<tg-emoji emoji-id="5336944168944047463">⚠️</tg-emoji>'
    card_html = '<tg-emoji emoji-id="5472250091332993630">💳</tg-emoji>'
    _bk_eid, bkash_html = _wallet_method_icon(("BKASH",), "🩷", "5472250091332993630")
    _pl_eid, poly_html = _wallet_method_icon(("POLYGON", "MATIC", "USDT"), "🟣", "5888561507557447441")

    bal_disp = html.escape(format_currency(bal))
    bkash_disp = html.escape(bkash_addr if len(bkash_addr) <= 22 else bkash_addr[:10] + "…" + bkash_addr[-6:])
    poly_disp = html.escape(poly_addr if len(poly_addr) <= 22 else poly_addr[:10] + "…" + poly_addr[-6:])

    dep_row = ""
    dep_fb = ""
    if deposit_bal > 0:
        dep_disp = html.escape(format_currency(deposit_bal))
        dep_row = f'<tr><td>{card_html} <b>Product Deposit</b></td><td align="right"><code>{dep_disp}</code></td></tr>'
        dep_fb = f"{card_html} <b>Product Deposit:</b> <code>{dep_disp}</code>\n"

    rich_html = (
        f'<p>{tether_html} <b>USER WALLET DASHBOARD</b></p>\n'
        f'<table bordered><tbody>'
        f'<tr><td>{id_html} <b>User ID</b></td><td align="right"><code>{chat_id}</code></td></tr>'
        f'<tr><td>{tether_html} <b>Available Balance</b></td><td align="right"><code>{bal_disp}</code></td></tr>'
        f'{dep_row}'
        f'<tr><td>{bkash_html} <b>Bkash</b></td><td align="right"><code>{bkash_disp}</code></td></tr>'
        f'<tr><td>{poly_html} <b>Polygon (USDT)</b></td><td align="right"><code>{poly_disp}</code></td></tr>'
        f'</tbody></table>\n'
        f'<blockquote>{warn_html} <i>Double-check your wallet! Wrong details = no refund.</i></blockquote>'
    )
    fallback_txt = render_body_text(
        f"{tether_html} <b>USER WALLET DASHBOARD</b>\n\n"
        f"{id_html} <b>User ID:</b> <code>{chat_id}</code>\n"
        f"{tether_html} <b>Available Balance:</b> <code>{bal_disp}</code>\n"
        f"{dep_fb}"
        f"{bkash_html} <b>Bkash:</b> <code>{bkash_disp}</code>\n"
        f"{poly_html} <b>Polygon (USDT):</b> <code>{poly_disp}</code>\n\n"
        f"<blockquote>{warn_html} <i>Double-check your wallet! Wrong details = no refund.</i></blockquote>"
    )
    kb = [
        [
            {"text": "REFER", "icon_custom_emoji_id": "5420517437885943844", "_fallback_emoji": "🔗", "callback_data": "wallet_refer", "style": "primary"},
            {"text": "SET WALLET", "icon_custom_emoji_id": "5420155432272438703", "_fallback_emoji": "⚙️", "callback_data": "set_wallet_menu", "style": "success"},
        ],
        [
            {"text": "WITHDRAW", "icon_custom_emoji_id": "5190899075968441286", "_fallback_emoji": "💳", "callback_data": "profile_withdraw", "style": "danger"},
        ],
    ]
    return rich_html, fallback_txt, {"inline_keyboard": kb}

# ==========================================
# /leaderboard  (Owner/Admin only — separate from the menu LEADERBOARD button)
# Lists EVERY user who received OTPs today, split across messages if needed.
# ==========================================
def _lb_cmd_fetch_all_today():
    """[(user_id, count, username, first_name)] for everyone with OTPs today, desc."""
    today_str = datetime.now().strftime("%Y-%m-%d")
    try:
        with db_lock:
            conn = get_db_conn()
            rows = conn.execute(
                "SELECT d.user_id AS uid, d.count AS cnt, u.username AS uname, u.first_name AS fname "
                "FROM daily_leaderboard d LEFT JOIN users u ON u.user_id = d.user_id "
                "WHERE d.date = ? AND d.count > 0 ORDER BY d.count DESC, d.user_id ASC",
                (today_str,)
            ).fetchall()
            conn.close()
        return [(r["uid"], r["cnt"], r["uname"], r["fname"]) for r in rows]
    except Exception as e:
        print(f"[lb_cmd] fetch failed: {e}")
        return []

def build_leaderboard_cmd_messages():
    """Return a list of HTML message texts (each < Telegram's 4096-char limit)."""
    now = datetime.now()
    hours_left = max(1, int((86400 - (now.hour * 3600 + now.minute * 60 + now.second) + 3599) // 3600))
    title = "🏆 <b>Daily OTP Leaderboard</b>\n━━━━━━━━━━━━━━━━━━━━━\n\n"
    footer = f"\n⏳ <i>{hours_left} ঘন্টা পর রিসেট হবে</i>"

    rows = _lb_cmd_fetch_all_today()
    if not rows:
        return [title + "<i>আজ এখনো কোনো OTP আসেনি।</i>" + footer]

    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for i, (uid, cnt, uname, fname) in enumerate(rows):
        label = f"@{uname}" if uname else (fname or f"User {uid}")
        label = html.escape(str(label))
        prefix = medals[i] if i < 3 else f"{i + 1}."
        lines.append(f"{prefix} {label} — <b>{cnt} OTP</b>")

    msgs, cur = [], title
    for ln in lines:
        if len(cur) + len(ln) + 1 > 3700:
            msgs.append(cur.rstrip())
            cur = ""
        cur += ln + "\n"
    msgs.append(cur.rstrip())
    msgs[-1] += "\n" + footer
    return msgs

# ==========================================
# Number Upload Finalizer (shared by wait_for_otp_price + skip_otp_price)
# ==========================================
# ==========================================
# Ask-before-broadcast for newly added numbers
# ==========================================
_pending_stock_broadcasts = {}   # token -> {"txt": str, "kb": dict}

def _run_stock_broadcast(txt, kb):
    """Send the 'New Stock Added' message to every known user (rate-limited)."""
    url = f"{BASE_URL}/sendMessage"

    def _bc_one(u_id):
        try:
            _get_session().post(url, json={"chat_id": u_id, "text": txt, "parse_mode": "HTML",
                                            "disable_web_page_preview": True, "reply_markup": kb}, timeout=10)
        except Exception:
            pass

    # 20 concurrent workers, 25/sec rate limit
    with ThreadPoolExecutor(max_workers=20) as ex:
        for i, u_id in enumerate(list(all_known_users)):
            ex.submit(_bc_one, u_id)
            if i % 25 == 24:
                time.sleep(1.0)

def _ask_stock_broadcast(chat_id, summary_html, broadcast_txt, broadcast_kb):
    """Tell the admin the numbers were added and ask whether to broadcast."""
    token = uuid.uuid4().hex[:10]
    _pending_stock_broadcasts[token] = {"txt": broadcast_txt, "kb": broadcast_kb}
    # keep memory bounded
    while len(_pending_stock_broadcasts) > 50:
        try:
            _pending_stock_broadcasts.pop(next(iter(_pending_stock_broadcasts)))
        except (StopIteration, RuntimeError):
            break
    send_message(chat_id, render_body_text(
        f"{summary_html}\n\n📢 <b>Broadcast this to all users?</b>\n"
        f"👥 Users: <b>{len(all_known_users)}</b>"
    ), reply_markup={"inline_keyboard": [[
        {"text": "Yes, Broadcast", "icon_custom_emoji_id": "5352694861990501856",
         "callback_data": f"sbc_yes_{token}", "style": "success"},
        {"text": "No, Skip", "icon_custom_emoji_id": "5420130255174145507",
         "callback_data": f"sbc_no_{token}", "style": "danger"}
    ]]})

# ==========================================
# Scheduled number upload (add numbers at a chosen time, BDT = UTC+6)
# ==========================================
_BDT_TZ = timezone(timedelta(hours=6))
_sched_pending = {}          # token -> {"kind": "new"|"upd", "td": dict}
_sched_lock = threading.Lock()

def _fmt_bdt(ts):
    return datetime.fromtimestamp(ts, _BDT_TZ).strftime("%d %b %Y, %I:%M %p") + " BDT"

def _parse_sched_time(text):
    """30m / 2h / 1d  |  18:30 / 6:30pm (next occurrence, BDT)  |  25/12 18:30. Returns epoch or None."""
    t = (text or "").strip().lower()
    now = time.time()
    m = re.fullmatch(r"(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)", t)
    if m:
        secs = int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2)[0]]
        return now + secs if secs > 0 else None
    cur = datetime.now(_BDT_TZ)
    m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*(am|pm)?", t)
    if m:
        h, mi, ap = int(m.group(1)), int(m.group(2)), m.group(3)
        if ap:
            if not 1 <= h <= 12: return None
            h = h % 12 + (12 if ap == "pm" else 0)
        if h > 23 or mi > 59: return None
        dt = cur.replace(hour=h, minute=mi, second=0, microsecond=0)
        if dt.timestamp() <= now: dt += timedelta(days=1)
        return dt.timestamp()
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})\s+(\d{1,2}):(\d{2})\s*(am|pm)?", t)
    if m:
        d, mo, h, mi, ap = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)), m.group(5)
        if ap:
            if not 1 <= h <= 12: return None
            h = h % 12 + (12 if ap == "pm" else 0)
        try:
            ts = datetime(cur.year, mo, d, h, mi, tzinfo=_BDT_TZ).timestamp()
        except ValueError:
            return None
        return ts if ts > now else None
    return None

def _sched_job_label(job):
    td = job.get("td", {})
    if job.get("kind") == "upd":
        svc, ctry = td.get("upd_service", "?"), td.get("upd_country", "?")
    else:
        svc = td.get("service", "?")
        cgroups = td.get("country_groups") or []
        if len(cgroups) > 1:
            top_names = ", ".join(g.get("name", g.get("key", "?")) for g in cgroups[:3])
            if len(cgroups) > 3:
                top_names += f" +{len(cgroups) - 3}"
            ctry = f"{len(cgroups)} Countries ({top_names})"
        else:
            ctry = td.get("auto_country_name") or td.get("auto_country_key") or "auto"
    return f"{html.escape(str(svc))} | {html.escape(str(ctry))} | {len(td.get('numbers', []))} nums"

def _sched_offer(chat_id, kind, td):
    """Ask the admin: add the uploaded numbers now, or schedule them."""
    token = uuid.uuid4().hex[:10]
    _sched_pending[token] = {"kind": kind, "td": dict(td)}
    while len(_sched_pending) > 30:
        try: _sched_pending.pop(next(iter(_sched_pending)))
        except (StopIteration, RuntimeError): break
    job = _sched_pending[token]
    send_message(chat_id, render_body_text(
        f"📥 <b>Numbers ready</b>\n{_sched_job_label(job)}\n\n"
        f"Add them now or schedule for later?"
    ), reply_markup={"inline_keyboard": [
        [{"text": "Add Now", "icon_custom_emoji_id": "5352694861990501856", "callback_data": f"sch_now_{token}", "style": "success"},
         {"text": "Schedule", "icon_custom_emoji_id": "5337172996211648018", "callback_data": f"sch_later_{token}", "style": "primary"}],
        [{"text": "Cancel", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"sch_cancel_{token}", "style": "danger"}]
    ]})

def _sched_list_view():
    jobs = sorted(bot_settings.get("scheduled_uploads", []), key=lambda j: j.get("run_at", 0))
    if not jobs:
        text = "⏰ <b>SCHEDULED NUMBERS</b>\n\n<i>Nothing scheduled.</i>"
    else:
        lines = [f"<b>{i}.</b> {_sched_job_label(j)}\n    🕒 {_fmt_bdt(j['run_at'])}" for i, j in enumerate(jobs, 1)]
        text = "⏰ <b>SCHEDULED NUMBERS</b>\n\n" + "\n".join(lines)
    kb = [[{"text": f"Cancel #{i}", "icon_custom_emoji_id": "5420130255174145507",
            "callback_data": f"sch_del_{j['id']}", "style": "danger"}] for i, j in enumerate(jobs, 1)]
    kb.append([{"text": "BACK", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "dxa_control", "style": "danger"}])
    return text, {"inline_keyboard": kb}

def _run_scheduled_job(job):
    admin_id = job["admin_id"]
    td = dict(job["td"])
    td["_sched_done"] = True
    try:
        send_message(admin_id, render_body_text(f"⏰ <b>Scheduled upload running…</b>\n{_sched_job_label(job)}"))
    except Exception:
        pass
    if job.get("kind") == "upd":
        _finalize_update_number_upload(admin_id, td_override=td)
    else:
        _finalize_number_upload(admin_id, td_override=td)

def scheduled_upload_worker():
    while True:
        due = []
        try:
            now = time.time()
            with _sched_lock:
                lst = bot_settings.get("scheduled_uploads", [])
                due = [j for j in lst if j.get("run_at", 0) <= now]
                if due:
                    bot_settings["scheduled_uploads"] = [j for j in lst if j not in due]
                    save_db()
            for j in due:
                try: _run_scheduled_job(j)
                except Exception as e: print(f"[sched-upload] job failed: {e}")
        except Exception as e:
            print(f"[sched-upload] worker error: {e}")
        try:
            _lots_tick()
        except Exception as e:
            print(f"[lots] tick error: {e}")
        try:
            _auto_backup_tick()
        except Exception as e:
            print(f"[BACKUP] tick error: {e}")
        time.sleep(10)

# ==========================================
# Number lots: every upload is its own lot with its own hide / show timers
#   hide_at : lot numbers are pulled out of stock (hidden) at this time
#   show_at : hidden lot numbers are put back into stock at this time
# ==========================================
def _nd(n):
    return str(n).replace("+", "").replace(" ", "").replace("-", "").strip()

def _fmt_left(ts):
    secs = int(ts - time.time())
    if secs <= 0:
        return "now"
    d, r = divmod(secs, 86400); h, r = divmod(r, 3600); m = r // 60
    parts = []
    if d: parts.append(f"{d}d")
    if h: parts.append(f"{h}h")
    if m or not parts: parts.append(f"{m}m")
    return " ".join(parts)

def _lots():
    return bot_settings.setdefault("number_lots", [])

def _lot_find(lot_id):
    for l in _lots():
        if l.get("id") == lot_id:
            return l
    return None

def _stock_digits():
    out = set()
    with number_batches_lock:
        for b in number_batches.values():
            for n in b.get("numbers", []):
                out.add(_nd(n.get("num", "")))
    return out

def _lot_counts(lot, stock=None):
    if stock is None:
        stock = _stock_digits()
    mem = lot.get("members", [])
    return len(mem), sum(1 for d in mem if d in stock), len(lot.get("hidden", []))

def _lot_register(admin_id, service, country, nums, filename):
    """Record one upload as its own lot (called right after numbers are added)."""
    try:
        with _sched_lock:
            lots = _lots()
            lots.append({
                "id": uuid.uuid4().hex[:8], "service": service, "country": country,
                "filename": filename, "added_at": time.time(), "admin_id": admin_id,
                "members": [_nd(n) for n in nums], "state": "visible",
                "hide_at": None, "show_at": None, "hidden": []
            })
            if len(lots) > 60:   # drop old lots that have nothing left in stock or hidden
                stock = _stock_digits()
                newest = lots[-1]
                bot_settings["number_lots"] = [l for l in lots if l is newest or l.get("hidden") or _lot_counts(l, stock)[1] > 0]
            save_db()
    except Exception as e:
        print(f"[lots] register failed: {e}")

def _lot_hide(lot):
    members = set(lot.get("members", []))
    moved, touched = [], set()
    with number_batches_lock:
        for b_id, b in number_batches.items():
            keep = []
            for e in b.get("numbers", []):
                if _nd(e.get("num", "")) in members:
                    moved.append({"batch": b_id, "entry": e}); touched.add(b_id)
                else:
                    keep.append(e)
            if len(keep) != len(b.get("numbers", [])):
                b["numbers"] = keep
    lot.setdefault("hidden", []).extend(moved)
    lot["state"] = "hidden"
    for b_id in touched:
        _fs_sync_batch(b_id)
    return len(moved)

def _lot_show(lot):
    present = _stock_digits()
    added, touched = 0, set()
    with number_batches_lock:
        for it in lot.get("hidden", []):
            e = it.get("entry", {})
            d = _nd(e.get("num", ""))
            if not d or d in present:
                continue
            b_id = it.get("batch") or _fs_batch_id(lot["service"], lot["country"])
            if b_id not in number_batches:
                number_batches[b_id] = {"filename": lot.get("filename", ""), "service": lot["service"],
                                        "country": lot["country"], "numbers": []}
            number_batches[b_id]["numbers"].append(e)
            present.add(d); touched.add(b_id); added += 1
    lot["hidden"] = []
    lot["state"] = "visible"
    for b_id in touched:
        _fs_sync_batch(b_id)
    return added

def _lot_purge(lot):
    members = set(lot.get("members", []))
    touched = set()
    with number_batches_lock:
        for b_id, b in number_batches.items():
            keep = [e for e in b.get("numbers", []) if _nd(e.get("num", "")) not in members]
            if len(keep) != len(b.get("numbers", [])):
                b["numbers"] = keep; touched.add(b_id)
    for b_id in touched:
        _fs_sync_batch(b_id)
    lot["hidden"] = []

def _lot_label(lot):
    return f"{html.escape(str(lot.get('service', '?')))} | {html.escape(str(lot.get('country', '?')))}"

def _lot_timer_lines(lot):
    out = []
    if lot.get("hide_at"):
        out.append(f"⏳ Hides: {_fmt_bdt(lot['hide_at'])} (in {_fmt_left(lot['hide_at'])})")
    if lot.get("show_at"):
        out.append(f"👁 Shows: {_fmt_bdt(lot['show_at'])} (in {_fmt_left(lot['show_at'])})")
    return out

def _lot_list_view():
    lots = sorted(_lots(), key=lambda l: l.get("added_at", 0), reverse=True)[:15]
    if not lots:
        text = "📦 <b>NUMBER LOTS</b>\n\n<i>No lots yet. Every number upload becomes its own lot.</i>"
        kb = []
    else:
        stock = _stock_digits()
        lines, kb = [], []
        for i, l in enumerate(lots, 1):
            tot, ins, hid = _lot_counts(l, stock)
            icon = "🔴" if l.get("state") == "hidden" else "🟢"
            line = f"<b>{i}.</b> {icon} {_lot_label(l)}\n    📦 in stock {ins}/{tot}" + (f" · hidden {hid}" if hid else "")
            for t in _lot_timer_lines(l):
                line += f"\n    {t}"
            lines.append(line)
            kb.append([{"text": f"{icon} #{i} {l.get('service','?')} | {l.get('country','?')} ({ins})"[:60],
                        "callback_data": f"lot_view_{l['id']}", "style": "primary"}])
        text = "📦 <b>NUMBER LOTS</b> (latest 15)\n\n" + "\n".join(lines)
    kb.append([{"text": "BACK", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "dxa_control", "style": "danger"}])
    return text, {"inline_keyboard": kb}

def _lot_view(lot):
    tot, ins, hid = _lot_counts(lot)
    hidden = lot.get("state") == "hidden"
    lines = [
        f"📦 <b>LOT</b> · {_lot_label(lot)}",
        f"🗓 Added: {_fmt_bdt(lot.get('added_at', time.time()))}",
        f"🔢 Total: <b>{tot}</b> · In stock: <b>{ins}</b> · Hidden: <b>{hid}</b>",
        f"State: {'🔴 <b>Hidden</b>' if hidden else '🟢 <b>Visible</b>'}",
    ] + _lot_timer_lines(lot)
    lid = lot["id"]
    kb = [
        [{"text": "HIDE AFTER", "icon_custom_emoji_id": "5337172996211648018", "callback_data": f"lot_sethide_{lid}", "style": "primary"},
         {"text": "SHOW AT", "icon_custom_emoji_id": "5337172996211648018", "callback_data": f"lot_setshow_{lid}", "style": "primary"}],
        [({"text": "SHOW NOW", "callback_data": f"lot_shownow_{lid}", "style": "success"} if hidden
          else {"text": "HIDE NOW", "callback_data": f"lot_hidenow_{lid}", "style": "danger"})],
        [{"text": "CLEAR TIMERS", "callback_data": f"lot_clear_{lid}", "style": "primary"},
         {"text": "DELETE", "callback_data": f"lot_delask_{lid}", "style": "danger"}],
        [{"text": "BACK", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "lot_list", "style": "danger"}],
    ]
    return "\n".join(lines), {"inline_keyboard": kb}

def _lots_tick():
    now = time.time()
    events = []
    with _sched_lock:
        for lot in _lots():
            if lot.get("state") != "hidden" and lot.get("hide_at") and lot["hide_at"] <= now:
                n = _lot_hide(lot); lot["hide_at"] = None; events.append((lot, "hidden", n))
            elif lot.get("state") == "hidden" and lot.get("show_at") and lot["show_at"] <= now:
                n = _lot_show(lot); lot["show_at"] = None; events.append((lot, "visible", n))
        if events:
            save_db()
    for lot, what, n in events:
        try:
            icon = "🔴 hidden" if what == "hidden" else "🟢 visible again"
            send_message(lot.get("admin_id") or OWNER_ID, render_body_text(
                f"📦 <b>Lot {icon}</b>\n{_lot_label(lot)}\nNumbers moved: <b>{n}</b>"))
        except Exception:
            pass

def _otpd_view():
    on = bot_settings.get("skip_zero_payout", True)
    lines = ["📉 <b>OTP DROP STATS</b> (since restart)", "",
             f"⏭ Zero-payout rows skipped: <b>{_otp_drop_stats['zero_payout']}</b>  (skip is <b>{'ON' if on else 'OFF'}</b>)",
             f"🔁 Repeated identical OTPs delivered: <b>{_otp_drop_stats['repeat_delivered']}</b>",
             f"👻 OTPs with no owner: <b>{_otp_drop_stats['no_owner']}</b>"]
    if _otp_drop_recent:
        lines += ["", "<b>Last zero-payout skips:</b>"]
        for t, pn, n, o in list(_otp_drop_recent)[::-1]:
            lines.append(f"• {html.escape(str(pn))} | <code>+{n}</code> | <code>{o}</code> · {_fmt_bdt(t)}")
    lines += ["", "<i>Zero-payout = panel's \"My Payout\" is 0 for that SMS. Turn skip OFF to deliver those OTPs too.</i>"]
    kb = {"inline_keyboard": [
        [{"text": f"ZERO-PAYOUT SKIP: {'ON' if on else 'OFF'}", "callback_data": "otpd_zero_toggle", "style": "danger" if on else "success"}],
        [{"text": "REFRESH", "callback_data": "otpd_stats", "style": "primary"}],
        [{"text": "BACK", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "dxa_control", "style": "danger"}]]}
    return "\n".join(lines), kb

# ==========================================
# AUTO BACKUP -> backup group (group + interval are set from DEV CONTROL)
# ==========================================
_backup_running = threading.Event()
_backup_fail_notice = [0.0]

def _parse_interval_minutes(text):
    """'6h' / '30m' / '1d' / plain number (= hours) / off / 0  ->  minutes (0 = off, min 10)."""
    t = str(text).strip().lower()
    if t in ("0", "off", "none", "stop"):
        return 0
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(m|min|mins|minutes?|h|hr|hrs|hours?|d|days?)?", t)
    if not m:
        raise ValueError("bad interval")
    n = float(m.group(1)); u = (m.group(2) or "h")[0]
    mins = int(round(n * {"m": 1, "h": 60, "d": 1440}[u]))
    if mins < 10 or mins > 43200:
        raise ValueError("interval must be between 10 minutes and 30 days")
    return mins

def _fmt_interval(mins):
    try: mins = int(mins)
    except Exception: return "OFF"
    if mins <= 0: return "OFF"
    d, r = divmod(mins, 1440); h, m = divmod(r, 60)
    return " ".join(x for x in ((f"{d}d" if d else ""), (f"{h}h" if h else ""), (f"{m}m" if m else "")) if x)

def _send_backup_to_group(grp, reason="AUTO"):
    """Build a Full Backup (no numbers) and upload it to the backup group (split if > 19 MB)."""
    parts = _fbk_pack(build_full_backup_bytes(), datetime.now().strftime("%Y%m%d_%H%M%S"))
    n = len(parts)
    total_kb = sum(len(b) for _, b in parts) // 1024
    for i, (fn, b) in enumerate(parts, 1):
        if i == 1:
            cap = (f"🗄 <b>{reason} BACKUP</b>\n🕒 {_fmt_bdt(time.time())}\n📦 {total_kb} KB"
                   + (f" · {n} parts (send ALL when restoring)" if n > 1 else "")
                   + "\n🔢 No numbers inside · ⚠️ contains panel logins")
        else:
            cap = f"Part {i}/{n}"
        r = requests.post(f"{BASE_URL}/sendDocument",
                          data={"chat_id": grp, "caption": cap, "parse_mode": "HTML"},
                          files={"document": (fn, b)}, timeout=300).json()
        if not r.get("ok"):
            raise ValueError(str(r.get("description") or r)[:200])
    return n, total_kb

def _auto_backup_job(grp, reason="AUTO", notify_chat=None):
    try:
        n, kb = _send_backup_to_group(grp, reason)
        bot_settings["backup_last_ts"] = time.time()
        save_db()
        if notify_chat:
            send_message(notify_chat, render_body_text(f"{PEM['ok']} <b>Backup sent to the backup group</b>\n📦 {kb} KB · {n} file(s)\n🕒 {_fmt_bdt(time.time())}"))
    except Exception as e:
        print(f"[BACKUP] {reason} backup failed: {e}")
        mins = int(bot_settings.get("backup_interval_min", 360) or 360)
        bot_settings["backup_last_ts"] = time.time() - mins * 60 + 300      # retry in ~5 minutes
        err = f"{PEM['no']} <b>Backup failed</b>: {html.escape(str(e))}\nMake sure the bot is in the backup group and can send files."
        try:
            if notify_chat:
                send_message(notify_chat, render_body_text(err))
            elif time.time() - _backup_fail_notice[0] > 3600:        # tell the owner at most once an hour
                _backup_fail_notice[0] = time.time()
                send_message(OWNER_ID, render_body_text(err))
        except Exception:
            pass
    finally:
        _backup_running.clear()

def _auto_backup_tick():
    grp = bot_settings.get("backup_group")
    mins = bot_settings.get("backup_interval_min", 360)
    if not grp or not mins or _backup_running.is_set():
        return
    if time.time() - float(bot_settings.get("backup_last_ts", 0) or 0) < int(mins) * 60:
        return
    _backup_running.set()
    threading.Thread(target=_auto_backup_job, args=(grp,), daemon=True, name="auto-backup").start()

# ==========================================
# USER LOGS: every message a user sends to the bot is copied to the user-log group
#   (admins' own messages and the 2FA-secret step are never forwarded)
# ==========================================
import queue as _queue
_ULOG_SKIP_STATES = ("wait_for_2fa_key",)
_ulog_queue = _queue.Queue(maxsize=400)
_ulog_dropped = [0]

def _ulog_capture(chat_id, msg):
    """Called for every private message; cheap — only queues the message."""
    if not bot_settings.get("user_log_group"):
        return
    try:
        if is_admin(chat_id):
            return
        if chat_id in user_states and user_states[chat_id] in _ULOG_SKIP_STATES:
            return
        _ulog_queue.put_nowait((chat_id, msg))
    except _queue.Full:
        _ulog_dropped[0] += 1
    except Exception:
        pass

def _ulog_post(method, payload):
    for _ in range(2):
        r = _get_session().post(f"{BASE_URL}/{method}", json=payload, timeout=30).json()
        if r.get("ok"):
            return r
        if r.get("error_code") == 429:
            time.sleep(min(int((r.get("parameters") or {}).get("retry_after", 5)), 60) + 1)
            continue
        raise ValueError(str(r.get("description") or r)[:150])
    raise ValueError("rate limited")

def _ulog_send(grp, uid, msg):
    fr = msg.get("from", {}) or {}
    name = html.escape(((fr.get("first_name") or "") + " " + (fr.get("last_name") or "")).strip() or str(uid))
    un = f" @{html.escape(fr['username'])}" if fr.get("username") else ""
    head = f"📩 <b>USER MESSAGE</b>\n👤 <a href='tg://user?id={uid}'>{name}</a>{un} (<code>{uid}</code>)\n"
    when = f"\n🕒 {_fmt_bdt(time.time())}"
    kb = {"inline_keyboard": [[{"text": "USER INFO", "callback_data": f"ouinfo_{uid}", "style": "primary"}]]}
    if msg.get("text") is not None:
        _ulog_post("sendMessage", {"chat_id": grp, "parse_mode": "HTML", "reply_markup": kb,
                                   "text": head + "💬 " + html.escape(msg["text"])[:3000] + when})
        return
    kind = next((k for k in ("photo", "sticker", "document", "voice", "video", "video_note", "audio",
                             "animation", "contact", "location", "poll") if k in msg), "message")
    cap = msg.get("caption")
    sent = _ulog_post("sendMessage", {"chat_id": grp, "parse_mode": "HTML", "reply_markup": kb,
                      "text": head + f"📎 <b>{kind.upper()}</b>" + (f"\n💬 {html.escape(cap)[:900]}" if cap else "") + when})
    try:
        _ulog_post("copyMessage", {"chat_id": grp, "from_chat_id": uid, "message_id": msg["message_id"],
                                   "reply_to_message_id": sent["result"]["message_id"],
                                   "allow_sending_without_reply": True})
    except Exception as e:
        print(f"[USER-LOG] copy failed: {e}")

def user_log_worker():
    while True:
        uid, msg = _ulog_queue.get()
        grp = bot_settings.get("user_log_group")
        if grp:
            try:
                _ulog_send(grp, uid, msg)
            except Exception as e:
                print(f"[USER-LOG] send failed: {e}")
            if _ulog_dropped[0] and _ulog_queue.empty():
                n, _ulog_dropped[0] = _ulog_dropped[0], 0
                try:
                    _ulog_post("sendMessage", {"chat_id": grp, "parse_mode": "HTML",
                               "text": f"⚠️ {n} user message(s) were skipped (too many at once)."})
                except Exception:
                    pass
            time.sleep(3.2)        # stay under Telegram's ~20 messages/minute limit for one group

def _finalize_number_upload(chat_id, td_override=None):
    global total_uploaded_stats
    try:
        td = td_override if td_override is not None else temp_data.get(chat_id)
        if not td:
            send_message(chat_id, render_body_text("❌ Session expired. Please upload the file again."))
            return
        if td_override is None and not td.get("_sched_done"):
            _sched_offer(chat_id, "new", td)
            return
        service = td.get("service", "UNKNOWN")
        raw_numbers = td.get("numbers", [])
        filename = td.get("filename", "")
        country_groups = td.get("country_groups") or []
        flags_db_up = bot_settings.get("premium_flags", {})

        # ── Multi-country file: split & save each country into its own batch ──
        if len(country_groups) > 1:
            added_batches = []
            total_added = 0
            for grp in country_groups:
                c_key = grp.get("key") or "UNKNOWN"
                c_nums = []
                for num in grp.get("numbers", []):
                    num = str(num).strip()
                    if num:
                        if not num.startswith("+"):
                            num = "+" + num
                        c_nums.append(num)
                if not c_nums:
                    continue
                c_name, c_flag_html = _flag_display(c_key)
                if c_name == c_key and grp.get("name"):
                    c_name = grp["name"]
                if c_flag_html == "🏳️" and grp.get("flag_html"):
                    c_flag_html = grp["flag_html"]

                batch_id = _fs_batch_id(service, c_key)
                with number_batches_lock:
                    if batch_id in number_batches:
                        number_batches[batch_id]["numbers"].extend({"num": n, "shares": 0, "used_by": []} for n in c_nums)
                        number_batches[batch_id]["filename"] = filename
                    else:
                        number_batches[batch_id] = {
                            "filename": filename, "service": service, "country": c_key,
                            "numbers": [{"num": n, "shares": 0, "used_by": []} for n in c_nums]
                        }
                    total_uploaded_stats += len(c_nums)
                _fs_sync_batch(batch_id)
                _lot_register(chat_id, service, c_key, c_nums, filename)
                total_added += len(c_nums)
                added_batches.append((c_key, c_name, c_flag_html, len(c_nums)))

            if not total_added:
                send_message(chat_id, render_body_text("❌ No valid numbers found in the file. Please upload again."))
                return

            save_db()
            app_full_name, prem_app_html = get_service_info_html(service)
            primary_key = added_batches[0][0]
            otp_price = _get_batch_price(service, primary_key)

            breakdown_lines = [
                f"  • {fl} <b>{html.escape(str(cn))}</b> — <code>{cnt}</code>"
                for _, cn, fl, cnt in added_batches[:15]
            ]
            if len(added_batches) > 15:
                breakdown_lines.append(f"  • <i>...and {len(added_batches) - 15} more countries</i>")

            admin_summary = (
                f"{PEM['ok']} <b>{total_added} numbers added across {len(added_batches)} countries!</b>\n"
                f"📦 Service: <b>{service}</b>\n"
                f"💰 OTP Price: <b>{format_currency(otp_price)}</b>\n\n"
                f"🌍 <b>Countries Detected:</b>\n" + "\n".join(breakdown_lines)
            )

            new_tag_html  = '<tg-emoji emoji-id="6271473763439612077">🆕</tg-emoji>'
            up_arrow_html = '<tg-emoji emoji-id="5118734498590098251">⬆️</tg-emoji>'
            total_html    = '<tg-emoji emoji-id="5444856076954520455">🧾</tg-emoji>'
            card_html     = '<tg-emoji emoji-id="5445353829304387411">💳</tg-emoji>'
            price_line = f"\n{card_html} OTP Rate: <b>{format_currency(otp_price)}</b>" if float(otp_price) > 0 else f"\n{card_html} OTP Rate: <b>No reward</b>"
            top_flags = " ".join(fl for _, _, fl, _ in added_batches[:6])
            broadcast_txt = render_body_text(
                f"{new_tag_html} <b>New Stock Added</b> {up_arrow_html}\n\n"
                f"{top_flags} | {_format_svc(app_full_name, prem_app_html)}\n"
                f"{total_html} TOTALL : <b>{total_added}</b> Numbers ({len(added_batches)} Countries){price_line}"
            )
            broadcast_kb = {"inline_keyboard": [[{
                "text": "  Get Number", "icon_custom_emoji_id": "5460907099884104609",
                "callback_data": f"ntf_get_{service}||{primary_key}", "style": "success"
            }]]}

            if bot_settings.get("numbers_broadcast_on", True):
                _ask_stock_broadcast(chat_id, admin_summary, broadcast_txt, broadcast_kb)
            else:
                send_message(chat_id, render_body_text(
                    admin_summary + "\n\n🔕 Numbers Broadcast is OFF — no notification sent to users."
                ))
            return

        # ── Single-country upload ──
        clean_nums = []
        for num in raw_numbers:
            num = str(num).strip()
            if num:
                if not num.startswith("+"): num = "+" + num
                clean_nums.append(num)

        if not clean_nums:
            send_message(chat_id, render_body_text("❌ No valid numbers found in the file. Please upload again."))
            return

        prem_flag_html = f"{PEM['world']} "

        # Use country pre-detected during upload/service entry (may include suffix), else accurate majority detection
        if td.get("auto_country_key"):
            auto_country_key = td["auto_country_key"]
            auto_country_name, prem_flag_html = _flag_display(auto_country_key)
            if auto_country_name == auto_country_key and td.get("auto_country_name"):
                auto_country_name = td["auto_country_name"]
        else:
            auto_country_key = "UNKNOWN"
            auto_country_name = "Unknown"
            votes = Counter()
            info_by_key = {}
            for n in clean_nums[:200]:
                det = detect_country_from_number(n, flags_db_up)
                if det:
                    votes[det["key"]] += 1
                    info_by_key[det["key"]] = det
            if votes:
                best_k = votes.most_common(1)[0][0]
                best_info = info_by_key[best_k]
                auto_country_key = best_k
                auto_country_name = best_info["name"]
                prem_flag_html = best_info["flag_html"]

        batch_id = _fs_batch_id(service, auto_country_key)
        with number_batches_lock:
            if batch_id in number_batches:
                number_batches[batch_id]["numbers"].extend({"num": n, "shares": 0, "used_by": []} for n in clean_nums)
                number_batches[batch_id]["filename"] = filename
            else:
                number_batches[batch_id] = {
                    "filename": filename, "service": service, "country": auto_country_key,
                    "numbers": [{"num": n, "shares": 0, "used_by": []} for n in clean_nums]
                }
            total_uploaded_stats += len(clean_nums)
        save_db()
        _fs_sync_batch(batch_id)
        _lot_register(chat_id, service, auto_country_key, clean_nums, filename)

        app_full_name, prem_app_html = get_service_info_html(service)
        otp_price = _get_batch_price(service, auto_country_key)

        new_tag_html  = '<tg-emoji emoji-id="6271473763439612077">🆕</tg-emoji>'
        up_arrow_html = '<tg-emoji emoji-id="5118734498590098251">⬆️</tg-emoji>'
        total_html    = '<tg-emoji emoji-id="5444856076954520455">🧾</tg-emoji>'
        card_html     = '<tg-emoji emoji-id="5445353829304387411">💳</tg-emoji>'
        price_line = f"\n{card_html} OTP Rate: <b>{format_currency(otp_price)}</b>" if float(otp_price) > 0 else f"\n{card_html} OTP Rate: <b>No reward</b>"
        broadcast_txt = render_body_text(
            f"{new_tag_html} <b>New Stock Added</b> {up_arrow_html}\n\n"
            f"{prem_flag_html} | {_format_svc(app_full_name, prem_app_html)}\n"
            f"{total_html} TOTALL : <b>{len(clean_nums)}</b> Numbers{price_line}"
        )
        broadcast_kb = {"inline_keyboard": [[{
            "text": "  Get Number", "icon_custom_emoji_id": "5460907099884104609",
            "callback_data": f"ntf_get_{service}||{auto_country_key}", "style": "success"
        }]]}

        num_bc_on = bot_settings.get("numbers_broadcast_on", True)
        if num_bc_on:
            _ask_stock_broadcast(chat_id,
                f"{PEM['ok']} <b>{len(clean_nums)} numbers added!</b>\n"
                f"📍 Country: {prem_flag_html} <b>{auto_country_name}</b>\n"
                f"📦 Service: <b>{service}</b>\n"
                f"💰 OTP Price: <b>{format_currency(otp_price)}</b>",
                broadcast_txt, broadcast_kb)
        else:
            send_message(chat_id, render_body_text(
                f"{PEM['ok']} <b>{len(clean_nums)} numbers added!</b>\n"
                f"📍 Country: {prem_flag_html} <b>{auto_country_name}</b>\n"
                f"📦 Service: <b>{service}</b>\n"
                f"💰 OTP Price: <b>{format_currency(otp_price)}</b>\n\n"
                f"🔕 Numbers Broadcast is OFF — no notification sent to users."
            ))

    except Exception as e:
        try:
            send_message(chat_id, render_body_text(f"❌ <b>Upload Error:</b> <code>{e}</code>\nPlease try again."))
        except: pass
    finally:
        if td_override is None:
            if chat_id in user_states: del user_states[chat_id]
            if chat_id in temp_data: del temp_data[chat_id]

# ==========================================
# Update Number Flow Helpers (admin: service -> country -> upload -> price)
# ==========================================
def _all_stocked_numbers_set():
    """Set of all normalized (digits-only) numbers currently in stock across every batch."""
    existing = set()
    for b in number_batches.values():
        for n in b.get("numbers", []):
            existing.add(str(n.get("num", "")).replace("+", "").replace(" ", "").replace("-", "").strip())
    for _lot in bot_settings.get("number_lots", []):
        for _h in _lot.get("hidden", []):
            existing.add(str(_h.get("entry", {}).get("num", "")).replace("+", "").replace(" ", "").replace("-", "").strip())
    return existing

def _flag_display(code):
    """Return (display_name, flag_html) for a country/phone-code key.
    Handles suffixed keys like '966 1', 'CA 1', '243 2' and falls back to the
    complete ITU-T E.164 country database for countries not in premium_flags.
    """
    flags_db = bot_settings.get("premium_flags", {})

    # Split off numeric suffix if present (e.g. "966 1" → base="966", suffix=" 1")
    parts = str(code or "").rsplit(" ", 1)
    if len(parts) == 2 and parts[1].isdigit():
        base_code, suffix = parts[0], f" {parts[1]}"
    else:
        base_code, suffix = str(code or ""), ""

    for fc, fd in flags_db.items():
        iso = fd.get("iso", "").upper()
        name = fd.get("name", "").upper()
        # Try exact match on full code first, then on base_code
        if fc == code or _country_code_matches(code, iso, name) or \
           (suffix and (fc == base_code or _country_code_matches(base_code, iso, name))):
            fchar = fd.get("char", "🏳️")
            feid = fd.get("id")
            fhtml = f'<tg-emoji emoji-id="{feid}">{fchar}</tg-emoji>' if feid else fchar
            return fd.get("name", code) + suffix, fhtml

    # Complete ITU-T E.164 fallback (Canada, Kazakhstan, DR Congo, Bosnia, Kosovo, etc.)
    itu_info = lookup_country_by_key(str(code or ""), flags_db)
    if itu_info:
        return itu_info["name"], itu_info["flag_html"]

    return str(code or "Unknown"), "🏳️"

def _num_display(num, country, cc_on):
    """Return display string for a number with or without country code prefix."""
    clean = re.sub(r'[^\d]', '', str(num))
    if cc_on:
        return f"+{clean}"

    flags_db = bot_settings.get("premium_flags", {})

    # ── S1: resolve true dial code from country key (handles 'CA'->'1', '77'->'7', '966 1'->'966') ──
    c_info = lookup_country_by_key(str(country or ""), flags_db) if country else None
    cc = (c_info.get("dial") if c_info else "") or (re.sub(r'[^\d]', '', str(country).split()[0]) if country else "")
    if cc and clean.startswith(cc):
        return clean[len(cc):]

    # ── S2: accurate ITU-T + premium_flags prefix lookup ───────────────────────
    det = detect_country_from_number(clean, flags_db)
    if det and det.get("dial") and clean.startswith(det["dial"]):
        return clean[len(det["dial"]):]

    # ── S3: range-ID fallback ─────────────────────────────────────────────────
    for cfg_key in ("voltx_services", "stex_services", "ivasms_services", "mknetwork_services"):
        for srv_countries in bot_settings.get(cfg_key, {}).values():
            for rng in srv_countries.get(country, []):
                trial = re.sub(r'[^\d]', '', str(rng))[:3]
                if trial and clean.startswith(trial):
                    return clean[len(trial):]

    return clean

def _user_cc_on(uid):
    """True if this user wants country codes shown (default). Persists across number changes."""
    # Country code is never shown or copied now (no Add CC / Remove CC button).
    return False

def _set_user_cc(uid, on):
    lst = bot_settings.setdefault("cc_off_users", [])
    key = str(uid)
    if on and key in lst:
        lst.remove(key)
    elif not on and key not in lst:
        lst.append(key)
    save_db()

def _cc_button_row(cc_on):
    if cc_on:
        return [{"text": "Remove CC", "icon_custom_emoji_id": "5422557736330106570", "callback_data": "toggle_cc", "style": "danger"}]
    return [{"text": "Add CC", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "toggle_cc", "style": "success"}]

def _resolve_otp_group_url() -> str:
    """Return a valid OTP Group URL if configured (ignoring default placeholder)."""
    lnk = (bot_settings.get("otp_link") or "").strip()
    if lnk.lower().rstrip("/") in ("", "https://t.me/your_otp_group", "http://t.me/your_otp_group", "@your_otp_group"):
        return ""
    if lnk.startswith(("https://", "http://", "tg://")):
        return lnk
    if lnk.startswith("@") and len(lnk) > 1:
        return f"https://t.me/{lnk[1:].strip('/')}"
    return ""


def _build_num_card_kb(nums, service, country, emoji_id_srv, cc_on):
    """Build screenshot-matched inline keyboard for the allocated number card."""
    kb = []
    for num in nums:
        clean_num = re.sub(r'[^\d]', '', str(num))
        display_num = f"+{clean_num}" if clean_num else str(num)
        flag_char, _iso, flag_eid = get_flag_info_from_num(display_num)
        if flag_eid:
            kb.append([{
                "text": display_num,
                "icon_custom_emoji_id": str(flag_eid),
                "_fallback_emoji": flag_char,
                "copy_text": {"text": display_num},
                "style": "success",
            }])
        else:
            kb.append([{
                "text": f"{flag_char} {display_num}",
                "copy_text": {"text": display_num},
                "style": "success",
            }])
    c_btns = bot_settings["custom_messages"].get("get_number", {}).get("buttons", [])
    for c_b in c_btns:
        b_copy = c_b.copy()
        kb.append([b_copy])

    otp_url = _resolve_otp_group_url()
    view_otp_btn = (
        {
            "text": "VIEW OTP",
            "icon_custom_emoji_id": "5303416490295304868",
            "_fallback_emoji": "📩",
            "url": otp_url,
            "style": "primary",
        }
        if otp_url
        else {
            "text": "VIEW OTP",
            "icon_custom_emoji_id": "5303416490295304868",
            "_fallback_emoji": "📩",
            "callback_data": "no_otp_link",
            "style": "primary",
        }
    )
    kb.append([
        {
            "text": "COUNTRY",
            "icon_custom_emoji_id": "5334590977837403844",
            "_fallback_emoji": "🌐",
            "callback_data": f"g_c_{service}",
            "style": "primary",
        },
        view_otp_btn,
    ])
    kb.append([{
        "text": "CHANGE NUMBER",
        "icon_custom_emoji_id": "5465368548702446780",
        "_fallback_emoji": "🔄",
        "callback_data": f"c_n_{service}_{country}",
        "style": "danger",
    }])
    return kb


def _build_number_assigned_text(nums, service, country, otp_price=None):
    """Build screenshot-matched minimal Allocated Number header."""
    country_name_disp, hdr_flag_html = _flag_display(country)
    first_num = str(nums[0]) if nums else ""
    _, iso = get_flag_and_code(first_num)
    iso_part = f" ({iso})" if iso and iso != "XX" else ""
    verified_html = '<tg-emoji emoji-id="5352694861990501856">✅</tg-emoji>'
    clock_html = '<tg-emoji emoji-id="5336983442125001376">🕓</tg-emoji>'
    body = (
        f"{hdr_flag_html} {html.escape(str(country_name_disp))}{iso_part} <b>Allocated</b> {verified_html}\n\n"
        f"{clock_html} <b>Waiting for OTP........</b>"
    )
    return render_body_text(body)

def _finalize_update_number_upload(chat_id, td_override=None):
    global total_uploaded_stats
    try:
        td = td_override if td_override is not None else temp_data.get(chat_id)
        if not td:
            send_message(chat_id, render_body_text("❌ Session expired. Please start again."))
            return
        if td_override is None and not td.get("_sched_done"):
            _sched_offer(chat_id, "upd", td)
            return
        service = td.get("upd_service", "UNKNOWN")
        country = td.get("upd_country", "UNKNOWN")
        raw_numbers = td.get("numbers", [])
        filename = td.get("filename", "")

        existing = _all_stocked_numbers_set()
        clean_nums = []
        seen_in_file = set()
        duplicate_count = 0
        for num in raw_numbers:
            num = str(num).strip()
            if not num:
                continue
            digits = num.replace("+", "").replace(" ", "").replace("-", "").strip()
            if not digits:
                continue
            if digits in existing or digits in seen_in_file:
                duplicate_count += 1
                continue
            seen_in_file.add(digits)
            if not num.startswith("+"):
                num = "+" + digits
            clean_nums.append(num)

        country_name, flag_html = _flag_display(country)

        if not clean_nums:
            send_message(chat_id, render_body_text(
                f"{PEM['no']} <b>No new numbers added.</b>\n"
                f"All {duplicate_count} number(s) in this file were duplicates or already in stock."
            ))
            return

        batch_id = _fs_batch_id(service, country)
        with number_batches_lock:
            if batch_id in number_batches:
                number_batches[batch_id]["numbers"].extend({"num": n, "shares": 0, "used_by": []} for n in clean_nums)
                number_batches[batch_id]["filename"] = filename
            else:
                number_batches[batch_id] = {
                    "filename": filename, "service": service, "country": country,
                    "numbers": [{"num": n, "shares": 0, "used_by": []} for n in clean_nums]
                }
            total_uploaded_stats += len(clean_nums)
        save_db()
        _fs_sync_batch(batch_id)
        _lot_register(chat_id, service, country, clean_nums, filename)

        otp_price = _get_batch_price(service, country)
        dup_line = f"\n{PEM['warn']} Duplicates skipped: <b>{duplicate_count}</b>" if duplicate_count else ""

        upd_summary = (
            f"{PEM['ok']} <b>Numbers Updated!</b>\n"
            f"📦 Service: <b>{service}</b>\n"
            f"{flag_html} Country: <b>{country_name}</b>\n"
            f"➕ New numbers added: <b>{len(clean_nums)}</b>{dup_line}\n"
            f"💰 OTP Price: <b>{format_currency(otp_price)}</b>"
        )
        if bot_settings.get("numbers_broadcast_on", True):
            app_full_name, prem_app_html = get_service_info_html(service)
            new_tag_html  = '<tg-emoji emoji-id="6271473763439612077">🆕</tg-emoji>'
            up_arrow_html = '<tg-emoji emoji-id="5118734498590098251">⬆️</tg-emoji>'
            total_html    = '<tg-emoji emoji-id="5444856076954520455">🧾</tg-emoji>'
            card_html     = '<tg-emoji emoji-id="5445353829304387411">💳</tg-emoji>'
            price_line = f"\n{card_html} OTP Rate: <b>{format_currency(otp_price)}</b>" if float(otp_price) > 0 else f"\n{card_html} OTP Rate: <b>No reward</b>"
            upd_bc_txt = render_body_text(
                f"{new_tag_html} <b>New Stock Added</b> {up_arrow_html}\n\n"
                f"{flag_html} | {_format_svc(app_full_name, prem_app_html)}\n"
                f"{total_html} TOTALL : <b>{len(clean_nums)}</b> Numbers{price_line}"
            )
            upd_bc_kb = {"inline_keyboard": [[{
                "text": "  Get Number", "icon_custom_emoji_id": "5460907099884104609",
                "callback_data": f"ntf_get_{service}||{country}", "style": "success"
            }]]}
            _ask_stock_broadcast(chat_id, upd_summary, upd_bc_txt, upd_bc_kb)
        else:
            send_message(chat_id, render_body_text(upd_summary),
                reply_markup={"inline_keyboard": [[{"text": "Back to Admin", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]]})
    except Exception as e:
        try:
            send_message(chat_id, render_body_text(f"❌ <b>Update Error:</b> <code>{e}</code>\nPlease try again."))
        except: pass
    finally:
        if td_override is None:
            if chat_id in user_states: del user_states[chat_id]
            if chat_id in temp_data: del temp_data[chat_id]

# ==========================================
# Message Handler
# ==========================================
def handle_message(msg):
    try:
        _handle_message_inner(msg)
    except Exception as _hm_exc:
        try:
            cid = msg.get("chat", {}).get("id", "?")
            print(f"[handle_message ERROR] chat={cid} | {type(_hm_exc).__name__}: {_hm_exc}", flush=True)
            traceback.print_exc()
        except Exception:
            pass

def _handle_message_inner(msg):
    global total_uploaded_stats
    chat_id = msg["chat"]["id"]
    chat_type = msg["chat"].get("type", "private")
    
    if chat_type != "private":
        return
        
    text = msg.get("text", "")
    _from = msg.get("from", {})
    register_user_local(chat_id, username=_from.get("username"), first_name=_from.get("first_name"))
    _ulog_capture(chat_id, msg)

    if is_user_banned(chat_id):
        send_message(chat_id, render_body_text("🚫 <b>You are banned from using this bot!</b>\nIf you think this is a mistake, please contact support."))
        return

    if bot_settings.get("maintenance_mode") and not is_admin(chat_id):
        send_message(chat_id, render_body_text(f"{PEM['warn']} <b>Bot is under maintenance!</b>\nPlease check back later. Sorry for the inconvenience."))
        return

    # /leaderboard — Owner/Admin only. Normal users get no reply at all.
    if text.split("@")[0].strip().lower() == "/leaderboard":
        if is_admin(chat_id):
            for _part in build_leaderboard_cmd_messages():
                send_message(chat_id, _part)
        return

    # --- REFERRAL FIX: Save inviter BEFORE Force Join ---
    if text.startswith("/start"):
        parts = text.split()
        if len(parts) > 1:
            param = parts[1]
            # Support ?start=ref123, ?start=ref_123, and legacy ?start=123
            if param.startswith("ref_"):
                inviter_str = param[4:]
            elif param.startswith("ref") and param[3:].isdigit():
                inviter_str = param[3:]
            else:
                inviter_str = param
            if inviter_str.isdigit() and bot_settings.get("refer_on", True):
                inviter = int(inviter_str)
                if inviter != chat_id:
                    u = get_user(chat_id)
                    if not u.get("referred_by"):
                        with db_lock:
                            conn = get_db_conn()
                            conn.execute("UPDATE users SET referred_by=?, ref_paid=0 WHERE user_id=?", (inviter, chat_id))
                            conn.commit()
                            conn.close()
                        if chat_id in user_cache: user_cache[chat_id]["referred_by"] = inviter
                        
    if not check_force_join(chat_id):
        send_force_join_msg(chat_id)
        return
        
    MAIN_MENU_CMDS = [
        "📞 Get Number", "➡️ Get Number", "Get Number", "GET NUMBER",
        "📁 BULK NUMBER", "💎 Bulk Number", "Bulk Number", "BULK NUMBER",
        "📊 Live Traffic", "Live Traffic", "TRAFFIC",
        "🛡 2FA Auth", "2FA Auth", "🧪 2FA", "2FA",
        "💰 Balance", "Balance", "PROFILE",
        "💸 Withdraw", "Withdraw", "WITHDRAWAL",
        "👍 Support", "🚨 Support", "Support", "SUPPORT",
        "🏆 Leaderboard", "Leaderboard", "LEADERBOARD",
        "📊 Stats", "Stats", "Refer",
        "⚙️ Admin Panel", "Admin Panel", "/methods", "/bulk",
    ]
    
    is_main_cmd = False
    if text in MAIN_MENU_CMDS or text.startswith("/start") or text.split("@")[0].strip().lower() in ("/methods", "/bulk") or text.strip().upper() in ("BULK NUMBER", "📁 BULK NUMBER", "💎 BULK NUMBER"):
        if chat_id in user_states: del user_states[chat_id]
        if chat_id in temp_data: del temp_data[chat_id]
        is_main_cmd = True
    
    if chat_id in user_states and not is_main_cmd:
        state = user_states[chat_id]

        # [admin-tools] text states (user search, broadcast message, schedule time, DM)
        if isinstance(state, str) and state.startswith("at_"):
            if is_admin(chat_id) and _at_handle_state(chat_id, state, text, msg):
                return

        # ── Direct Support Chat: user -> admins ──────────────────────────────
        if state == "wait_for_support_msg":
            _sup_forward_user_msg_to_admins(chat_id, msg, _from)
            return

        # ── Direct Support Reply: admin -> user ──────────────────────────────
        if state == "wait_for_sup_admin_reply" and is_admin(chat_id):
            _sup_td = temp_data.get(chat_id, {})
            _target_uid = _sup_td.get("sup_target_uid")
            if _target_uid:
                _sup_send_admin_reply_to_user(chat_id, _target_uid, msg)
            user_states.pop(chat_id, None)
            temp_data.pop(chat_id, None)
            return

        # ── Save user Bkash / Polygon (USDT) wallet address ──────────────────
        if state == "wait_for_set_wallet" and text:
            _w_field = (temp_data.get(chat_id) or {}).get("wallet_field", "")
            _w_label = (temp_data.get(chat_id) or {}).get("wallet_label", "Wallet")
            _val = text.strip()
            if len(_val) < 4:
                send_message(chat_id, render_body_text(f"{PEM['warn']} Please enter a valid <b>{html.escape(_w_label)}</b> address/number:"), reply_markup=get_cancel_kb())
                return
            _set_user_wallet(chat_id, _w_field, _val)
            user_states.pop(chat_id, None)
            temp_data.pop(chat_id, None)
            send_message(chat_id, render_body_text(f"{PEM['ok']} <b>{html.escape(_w_label)}</b> saved: <code>{html.escape(_val)}</code>"))
            _w_rich, _w_fb, _w_kb = build_wallet_rich_ui(chat_id)
            send_rich_message(chat_id, _w_rich, _w_fb, reply_markup=_w_kb)
            return

        # 🌟 Auto Captcha Panel Setup Flow 
        if state == "wait_for_cpanel_url" and text:
            temp_data[chat_id]["p_data"]["login_url"] = text.strip()
            user_states[chat_id] = "wait_for_cpanel_user"
            send_message(chat_id, render_body_text("2️⃣ <b>Username</b>\n➡️ Enter panel username:"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_user" and text:
            temp_data[chat_id]["p_data"]["username"] = text.strip()
            user_states[chat_id] = "wait_for_cpanel_pass"
            send_message(chat_id, render_body_text("3️⃣ <b>Password</b>\n➡️ Enter panel password:"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_pass" and text:
            temp_data[chat_id]["p_data"]["password"] = text.strip()
            user_states[chat_id] = "wait_for_cpanel_msg_link"
            send_message(chat_id, render_body_text("4️⃣ <b>Message Link</b>\n➡️ Enter the SMS/OTP data link (JSON):"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_msg_link" and text:
            temp_data[chat_id]["p_data"]["msg_link"] = text.strip()
            user_states[chat_id] = "wait_for_cpanel_num_col_name"
            send_message(chat_id, render_body_text("5️⃣ <b>Number Column Name</b>\n➡️ Number column name in data? (e.g.: number, phone):"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_num_col_name" and text:
            temp_data[chat_id]["p_data"]["num_col_name"] = text.strip()
            user_states[chat_id] = "wait_for_cpanel_num_col_idx"
            send_message(chat_id, render_body_text("6️⃣ <b>Number Column Serial</b>\n➡️ Number column serial? (e.g.: 3, 5):"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_num_col_idx" and text:
            if text.isdigit():
                temp_data[chat_id]["p_data"]["num_col_idx"] = int(text)
                user_states[chat_id] = "wait_for_cpanel_msg_col_name"
                send_message(chat_id, render_body_text("7️⃣ <b>Message Column Name</b>\n➡️ Message/OTP column name? (e.g.: message, sms):"), reply_markup=get_cancel_kb())
            else:
                 send_message(chat_id, render_body_text("❌ Please enter a valid number serial!"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_msg_col_name" and text:
            temp_data[chat_id]["p_data"]["msg_col_name"] = text.strip()
            user_states[chat_id] = "wait_for_cpanel_msg_col_idx"
            send_message(chat_id, render_body_text("8️⃣ <b>Message Column Serial</b>\n➡️ Message column serial? (e.g.: 5, 7):"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_cpanel_msg_col_idx" and text:
            if text.isdigit():
                temp_data[chat_id]["p_data"]["msg_col_idx"] = int(text)
                temp_data[chat_id]["p_data"]["login_status"] = "⏳ Pending Auto-Login..."
                
                # Save the panel configuration
                bot_settings["panels"].append(temp_data[chat_id]["p_data"])
                save_db()
                
                send_message(chat_id, render_body_text(f"{PEM['ok']} <b>Auto Captcha Panel Added Successfully!</b>\n          ।"), reply_markup=main_menu(chat_id))
                
                msg_id = temp_data[chat_id]["msg_id"]
                handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "manage_cpt_panels", "id": "internal"})
                
                del user_states[chat_id]
                del temp_data[chat_id]
            else:
                 send_message(chat_id, render_body_text("❌ Please enter a valid number serial!"), reply_markup=get_cancel_kb())
            return

        elif state == "wait_for_low_stock_limit" and text:
            val = text.strip()
            if not val.isdigit():
                send_message(chat_id, render_body_text("❌ Please send a valid number (e.g. 50)."), reply_markup=get_cancel_kb())
                return
            bot_settings["low_stock_threshold"] = int(val)
            _low_stock_alerted.clear()
            save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(build_low_stock_text()), reply_markup=low_stock_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        # --- User Management Flows ---
        elif state == "wait_for_um_bal_uid" and text:
            target_uid_str = text.strip()
            if not target_uid_str.isdigit():
                send_message(chat_id, render_body_text("❌ Invalid ID! Please send a numeric User ID."), reply_markup=get_cancel_kb())
                return
            target_uid = int(target_uid_str)
            doc_data = get_user(target_uid)
            if not doc_data:
                send_message(chat_id, render_body_text("❌ User not found in database!"), reply_markup=get_cancel_kb())
                return
            current_bal = doc_data.get('balance', 0.0)
            temp_data[chat_id]["target_uid"] = target_uid
            user_states[chat_id] = "wait_for_um_bal_amt"
            send_message(chat_id, render_body_text(f"✅ User found!\n💰 Current Balance: {format_bdt(current_bal)} \n\n📝 Send the amount in BDT to ADD (e.g. 50) or REMOVE (e.g. -50):"), reply_markup=get_cancel_kb())
            return

        elif state == "wait_for_um_bal_amt" and text:
            try:
                amt_bdt = float(text.strip())
                amt = bdt_to_internal(amt_bdt)
                target_uid = temp_data[chat_id]["target_uid"]
                update_balance(target_uid, amt)
                send_message(chat_id, render_body_text(f"{PEM['ok']} Balance updated successfully for {target_uid}!"), reply_markup=main_menu(chat_id))
                send_message(target_uid, render_body_text(f"🔔 Your balance has been adjusted by <b>{amt_bdt:.2f} BDT</b> by an Admin."))
                del user_states[chat_id]
                del temp_data[chat_id]
            except ValueError:
                send_message(chat_id, render_body_text("❌ Invalid amount! Please send a number."), reply_markup=get_cancel_kb())
            return

        elif state == "wait_for_um_ban_uid" and text:
            target_uid_str = text.strip()
            if not target_uid_str.isdigit():
                send_message(chat_id, render_body_text("❌ Invalid ID!"), reply_markup=get_cancel_kb())
                return
            target_uid = int(target_uid_str)
            u_data = get_user(target_uid)
            current_status = u_data.get("banned", False)
            new_status = not current_status
            with db_lock:
                conn = get_db_conn()
                conn.execute("UPDATE users SET banned=? WHERE user_id=?", (1 if new_status else 0, target_uid))
                conn.commit()
                conn.close()
            if target_uid in user_cache: user_cache[target_uid]["banned"] = new_status
            user_banned_cache[target_uid] = {'banned': new_status, 'time': time.time()}
            status_text = "BANNED 🚫" if new_status else "UNBANNED ✅"
            send_message(chat_id, render_body_text(f"✅ User {target_uid} has been {status_text}!"), reply_markup=main_menu(chat_id))
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_um_edit_bal" and text:
            t_uid = temp_data[chat_id].get("target_uid")
            raw = text.strip()
            try:
                if raw.startswith("+") or raw.startswith("-"):
                    delta = bdt_to_internal(float(raw))
                    update_balance(t_uid, delta)
                else:
                    new_bal = bdt_to_internal(float(raw))
                    with db_lock:
                        conn = get_db_conn()
                        conn.execute("UPDATE users SET balance=? WHERE user_id=?", (new_bal, t_uid))
                        conn.commit()
                        conn.close()
                    if t_uid in user_cache: user_cache[t_uid]["balance"] = new_bal
                if t_uid in user_cache: user_cache.pop(t_uid, None)
                u_new = get_user(t_uid)
                del user_states[chat_id]
                del temp_data[chat_id]
                send_message(chat_id, render_body_text(
                    f"✅ <b>Balance Updated!</b>\n\n"
                    f"🆔 User: <code>{t_uid}</code>\n"
                    f"💰 New Balance: <b>{format_bdt(u_new.get('balance', 0.0))}</b>"
                ), reply_markup={"inline_keyboard": [[{"text": "◀ Back to User", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"um_view_user_{t_uid}", "style": "success"}]]})
            except:
                send_message(chat_id, render_body_text(
                    "❌ Invalid amount!\n\nSend a number like <code>10.5</code>, <code>+5</code>, or <code>-3</code>:"
                ), reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"um_view_user_{t_uid}", "style": "danger"}]]})
            return

        elif state == "wait_for_um_prof_uid" and text:
            target_uid_str = text.strip()
            if not target_uid_str.isdigit():
                send_message(chat_id, render_body_text("❌ Invalid ID!"), reply_markup=get_cancel_kb())
                return
            target_uid = int(target_uid_str)
            data = get_user(target_uid)
            if not data:
                send_message(chat_id, render_body_text("❌ User not found in database!"), reply_markup=get_cancel_kb())
                return
            is_verified = True if data.get('total_otps', 0) > 0 else data.get('verified', False)
            prof_text = f"""➖➖➖➖➖➖➖➖
👤 <b>USER PROFILE</b>
➖➖➖➖➖➖➖➖
🆔 ID: <code>{target_uid}</code>
💰 Balance: {format_bdt(data.get('balance', 0.0))}
🤝 Total Refers: {data.get('total_refers', 0)}
🔐 Total OTPs: {data.get('total_otps', 0)}
✅ Verified: {is_verified}
🚫 Banned: {data.get('banned', False)}
➖➖➖➖➖➖➖➖"""
            kb = {"inline_keyboard": [[{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "user_management", "style": "primary"}]]}
            send_message(chat_id, render_body_text(prof_text), reply_markup=kb)
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        # --- Database Upload Flow ---
        elif state == "wait_for_full_restore" and "document" in msg:
            if not is_admin(chat_id):
                send_message(chat_id, render_body_text(f"{PEM['no']} This action is restricted to admins only."))
                user_states.pop(chat_id, None); temp_data.pop(chat_id, None)
                return
            doc = msg["document"]
            fname_doc = (doc.get("file_name") or "").lower()
            _pm = re.search(r"\.part(\d+)of(\d+)$", fname_doc)
            if not (_pm or fname_doc.endswith(".db") or fname_doc.endswith(".db.gz")):
                send_message(chat_id, render_body_text(f"{PEM['no']} Please upload a <b>.db</b>, <b>.db.gz</b> or <b>.partNofM</b> backup file."), reply_markup=get_cancel_kb())
                return
            try:
                raw = _tg_download(doc["file_id"])
                os.makedirs("data", exist_ok=True)
                if _pm:
                    _pn, _pt = int(_pm.group(1)), int(_pm.group(2))
                    _td = temp_data.setdefault(chat_id, {})
                    if _td.get("parts_total") not in (None, _pt):
                        _fbk_clear_parts(); _td.pop("parts", None)     # parts of a different backup -> start over
                    _td["parts_total"] = _pt
                    os.makedirs(_FBK_DIR, exist_ok=True)
                    with open(os.path.join(_FBK_DIR, f"p{_pn}"), "wb") as _pf:
                        _pf.write(raw)
                    _td.setdefault("parts", set()).add(_pn)
                    if len(_td["parts"]) < _pt:
                        missing = sorted(set(range(1, _pt + 1)) - _td["parts"])
                        send_message(chat_id, render_body_text(f"📚 Part {_pn}/{_pt} received. Still missing: {', '.join(map(str, missing))}"), reply_markup=get_cancel_kb())
                        return
                    raw = _fbk_join_gunzip([os.path.join(_FBK_DIR, f"p{i}") for i in range(1, _pt + 1)])
                    _fbk_clear_parts()
                elif fname_doc.endswith(".gz"):
                    import gzip as _gzip
                    raw = _gzip.decompress(raw)
                _tmp_path = os.path.join("data", "_full_restore_tmp.db")
                with open(_tmp_path, "wb") as _tf:
                    _tf.write(raw)
                del raw
                _fbk_preview(chat_id, _tmp_path)
            except Exception as e:
                send_message(chat_id, render_body_text(f"{PEM['no']} Not a valid backup: {html.escape(str(e))}"), reply_markup=database_management_keyboard())
                _fbk_clear_parts()
                user_states.pop(chat_id, None); temp_data.pop(chat_id, None)
            return

        elif state == "wait_for_db_upload" and "document" in msg:
            if not is_admin(chat_id):
                send_message(chat_id, render_body_text(f"{PEM['no']} This action is restricted to admins only."))
                if chat_id in user_states: del user_states[chat_id]
                if chat_id in temp_data: del temp_data[chat_id]
                return
            doc = msg["document"]
            fname_doc = doc.get("file_name", "")
            if not fname_doc.endswith(".db"):
                send_message(chat_id, render_body_text(f"{PEM['no']} Please upload a valid <b>.db</b> file."), reply_markup=get_cancel_kb())
                return
            file_id = doc["file_id"]
            fi_resp = requests.get(f"{BASE_URL}/getFile?file_id={file_id}").json()
            if not fi_resp.get("ok") or "result" not in fi_resp:
                send_message(chat_id, render_body_text(f"{PEM['no']} Failed to fetch the file from Telegram."), reply_markup=database_management_keyboard())
                if chat_id in user_states: del user_states[chat_id]
                if chat_id in temp_data: del temp_data[chat_id]
                return
            file_path_tg = fi_resp["result"]["file_path"]
            db_bytes = requests.get(f"{FILE_URL}{file_path_tg}").content
            import shutil as _shutil
            backup_path = DB_PATH + ".backup"
            # ── Foreign (key-value "docs") backup → convert & merge instead of replace ──
            _tmp_imp = os.path.join("data", "_import_tmp.db")
            try:
                with open(_tmp_imp, "wb") as _tf:
                    _tf.write(db_bytes)
                _is_docs = is_docs_backup(_tmp_imp)
            except Exception:
                _is_docs = False
            _is_native = (not _is_docs) and is_native_users_db(_tmp_imp)
            if _is_docs or _is_native:
                try:
                    if _is_docs:
                        _st = import_docs_backup(_tmp_imp)
                        _title = "Backup Imported!"
                    else:
                        _st = import_native_db(_tmp_imp)
                        _title = "Database Imported!"
                    refresh_after_user_import()
                    threading.Thread(target=sync_users_list, daemon=True).start()
                    send_message(chat_id, render_body_text(
                        f"{PEM['ok']} <b>{_title}</b>\n\n"
                        f"👤 Users: <b>{_st['users']}</b>\n"
                        f"💰 Total balance: <b>{_st['balance']:.2f} BDT</b>\n"
                        f"🏧 Withdrawals: <b>{_st['withdrawals']}</b>\n"
                        f"📊 Leaderboard rows: <b>{_st['leaderboard']}</b>\n\n"
                        f"🔒 Numbers, panel API data and admin settings were <b>not</b> changed.\n"
                        f"Your previous database was saved as a backup."
                    ), reply_markup=database_management_keyboard())
                except Exception as e:
                    send_message(chat_id, render_body_text(f"{PEM['no']} Import failed: {e}"), reply_markup=database_management_keyboard())
                finally:
                    try: os.remove(_tmp_imp)
                    except Exception: pass
                    if chat_id in user_states: del user_states[chat_id]
                    if chat_id in temp_data: del temp_data[chat_id]
                return
            try: os.remove(_tmp_imp)
            except Exception: pass
            send_message(chat_id, render_body_text(f"{PEM['no']} This file is not a valid bot database (no users table found)."), reply_markup=database_management_keyboard())
            if chat_id in user_states: del user_states[chat_id]
            if chat_id in temp_data: del temp_data[chat_id]
            return

        elif state == "wait_for_test_service" and text:
            temp_data[chat_id]["service"] = text.strip()
            user_states[chat_id] = "wait_for_test_number"
            send_message(chat_id, render_body_text("📝 Send the Number (e.g. +8801712345678):"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_test_number" and text:
            temp_data[chat_id]["number"] = text.strip()
            user_states[chat_id] = "wait_for_test_otp"
            send_message(chat_id, render_body_text("📝 Send the OTP (e.g. 556677):"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_test_otp" and text:
            temp_data[chat_id]["otp"] = text.strip()
            user_states[chat_id] = "wait_for_test_lang"
            send_message(chat_id, render_body_text("📝 Send the Language (e.g. EN, AR):"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_test_lang" and text:
            lang_code = text.strip().upper()
            if not lang_code.startswith("#"):
                lang_code = "#" + lang_code
            lang_full = _LANG_FULL_NAMES.get(lang_code, text.strip() or "English")
                
            srv = temp_data[chat_id]["service"]
            num = temp_data[chat_id]["number"]
            otp = temp_data[chat_id]["otp"]
            
            display_num = f"+{num}" if not str(num).startswith("+") else str(num)
            char, iso = get_flag_and_code(num)
            app_full_name, prem_app_html = get_service_info_html(srv)
            sample_sms = f"{otp} is your {app_full_name} confirmation code"
            
            msg_text = _build_otp_group_msg(display_num, otp, sample_sms, app_full_name, prem_app_html, iso)
            
            for fw in bot_settings["fw_groups"]:
                kb = build_otp_fw_kb(otp, fw, msg_text=sample_sms, lang_override=lang_full)
                send_message(fw["chat_id"], msg_text, reply_markup={"inline_keyboard": kb})
                
            send_message(chat_id, render_body_text(f"{PEM['ok']} Test message formatted and sent to all Forward Groups!"), reply_markup=main_menu(chat_id))
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_emoji_extract":
            entities = msg.get("entities", [])
            custom_emoji_id = None
            emoji_text = ""
            for ent in entities:
                if ent.get("type") == "custom_emoji":
                    custom_emoji_id = ent.get("custom_emoji_id")
                    offset = ent.get("offset", 0)
                    length = ent.get("length", 0)
                    b_text = msg.get("text", "").encode('utf-16-le')
                    emoji_text = b_text[offset*2:(offset+length)*2].decode('utf-16-le')
                    break
            
            if custom_emoji_id:
                temp_data[chat_id] = {"id": custom_emoji_id, "char": emoji_text}
                user_states[chat_id] = "wait_for_emoji_details"
                send_message(chat_id, render_body_text(f"{PEM['ok']} Emoji ID  : <code>{custom_emoji_id}</code>\n\n📌         ।\n\n<b>:</b>\n`FLAG | 880 | BD | Bangladesh`\n\n`APP | WhatsApp`"), reply_markup=get_cancel_kb())
            else:
                send_message(chat_id, render_body_text(f"{PEM['no']}  Premium Emoji  !   Custom Emoji  ।"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_emoji_details" and text:
            parts = [p.strip() for p in text.split("|")]
            mode = parts[0].upper()
            eid = temp_data[chat_id]["id"]
            char = temp_data[chat_id]["char"]
            
            if mode == "FLAG" and len(parts) == 4:
                code, iso, name = parts[1], parts[2], parts[3]
                bot_settings["premium_flags"][code] = {"char": char, "iso": iso.upper(), "name": name, "id": eid}
                save_db()
                send_message(chat_id, render_body_text(f"{PEM['ok']} Flag Emoji  !\nCode: {code} | Name: {name}"), reply_markup=emoji_settings_keyboard())
            elif mode == "APP" and len(parts) == 2:
                name = parts[1]
                bot_settings["premium_apps"][name.upper()] = {"char": char, "id": eid, "name": name.title()}
                save_db()
                send_message(chat_id, render_body_text(f"{PEM['ok']} App Emoji  !\nName: {name}"), reply_markup=emoji_settings_keyboard())
            else:
                send_message(chat_id, render_body_text(f"{PEM['no']}  !\n\n :\n`FLAG | 880 | BD | Bangladesh`\n`APP | WhatsApp`"))
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state in ["wait_for_flag_txt", "wait_for_app_txt"] and "document" in msg:
            doc = msg["document"]
            if not doc["file_name"].endswith(".txt"):
                send_message(chat_id, render_body_text(f"{PEM['no']} Please upload a .txt file only."))
                return
            file_id = doc["file_id"]
            file_info = requests.get(f"{BASE_URL}/getFile?file_id={file_id}").json()
            file_path = file_info["result"]["file_path"]
            content = requests.get(f"{FILE_URL}{file_path}").text
            
            mode = "flags" if state == "wait_for_flag_txt" else "apps"
            count = 0
            
            if mode == "flags":
                for line in content.splitlines():
                    json_match = re.search(r'(\{.*\})', line)
                    if json_match:
                        try:
                            data = json.loads(json_match.group(1))
                            char = data.get("emoji")
                            eid = data.get("id")
                            
                            prefix_str = line[:json_match.start()].strip()
                            code_match = re.search(r'\((\d+)\)', prefix_str)
                            iso_match = re.search(r'\(([A-Za-z]+)\)', prefix_str)
                            
                            if code_match and iso_match and char and eid:
                                code = code_match.group(1)
                                iso = iso_match.group(1).upper()
                                name = prefix_str.replace(f"({code})", "").replace(f"({iso_match.group(1)})", "").replace(char, "").strip()
                                bot_settings["premium_flags"][code] = {"char": char, "iso": iso, "name": name, "id": eid}
                                count += 1
                        except: pass
            else:
                for line in content.splitlines():
                    json_match = re.search(r'(\{.*\})', line)
                    if json_match:
                        try:
                            data = json.loads(json_match.group(1))
                            char = data.get("emoji")
                            eid = data.get("id")
                            
                            name_part = line[:json_match.start()].strip()
                            name = name_part.replace(char, '').strip() if char else name_part
                            
                            if char and eid and name:
                                bot_settings["premium_apps"][name.upper()] = {"char": char, "id": eid, "name": name}
                                count += 1
                        except: pass
            
            save_db()
            send_message(chat_id, render_body_text(f"{PEM['ok']} Successfully loaded {count} Emojis!"), reply_markup=emoji_settings_keyboard())
            del user_states[chat_id]
            return

        elif state == "wait_for_broadcast":
            msg_id = msg["message_id"]
            send_message(chat_id, render_body_text(f"{PEM['ok']} Broadcast started..."))
            threading.Thread(target=broadcast_copymessage, args=(chat_id, msg_id)).start()
            del user_states[chat_id]
            return

        elif state == "wait_for_txt" and "document" in msg:
            doc = msg["document"]
            fname = doc.get("file_name") or "numbers.txt"
            ok_ext, bad_ext = is_supported_upload_filename(fname)
            if not ok_ext:
                send_message(chat_id, render_body_text(
                    f"{PEM['no']} Unsupported file type (<code>{html.escape(bad_ext)}</code>).\n\n"
                    f"✅ Supported formats:\n"
                    f"<code>.txt, .csv, .xlsx, .xls, .tsv, .json, .ods, .docx, .xml, .html, .vcf, .zip</code>"
                ))
                return
            try:
                file_id = doc["file_id"]
                _sess = _get_session()
                file_info = _sess.get(f"{BASE_URL}/getFile?file_id={file_id}", timeout=30).json()
                file_path = file_info["result"]["file_path"]
                file_bytes = _sess.get(f"{FILE_URL}{file_path}", timeout=60).content
                parsed = extract_numbers_from_upload(fname, file_bytes, bot_settings.get("premium_flags", {}))
            except Exception as _pe:
                send_message(chat_id, render_body_text(f"{PEM['no']} Could not read file: <code>{html.escape(str(_pe))}</code>"))
                return

            extracted_nums = parsed["numbers"]
            c_groups = parsed["country_groups"]
            if not extracted_nums:
                send_message(chat_id, render_body_text(
                    f"{PEM['no']} <b>No valid phone numbers found</b> in <code>{html.escape(fname)}</code>.\n"
                    f"Make sure the file contains international numbers with country code (e.g. <code>+393204228143</code> or <code>447781518228</code>)."
                ))
                return

            temp_data[chat_id] = {
                "numbers": extracted_nums,
                "filename": fname,
                "country_groups": c_groups,
                "upload_meta": {
                    "format": parsed["format"],
                    "dups_in_file": parsed["dups_in_file"],
                    "skipped_non_numbers": parsed["skipped_non_numbers"],
                },
            }
            user_states[chat_id] = "wait_for_service"

            # Build crisp extraction & country detection preview
            extra_stats = []
            if parsed["dups_in_file"]:
                extra_stats.append(f"{parsed['dups_in_file']} duplicate(s) removed")
            if parsed["skipped_non_numbers"]:
                extra_stats.append(f"{parsed['skipped_non_numbers']} non-number row(s) ignored")
            stats_line = f"\n🧹 Cleaned: <i>{', '.join(extra_stats)}</i>" if extra_stats else ""

            if len(c_groups) == 1:
                g0 = c_groups[0]
                dial_txt = f" (+{g0['dial']})" if g0.get("dial") else ""
                country_preview = f"\n🌍 Country: {g0['flag_html']} <b>{html.escape(g0['name'])}</b>{dial_txt}"
            else:
                lines_c = [
                    f"  • {g['flag_html']} <b>{html.escape(g['name'])}</b>"
                    + (f" (+{g['dial']})" if g.get("dial") else "")
                    + f" — <code>{len(g['numbers'])}</code>"
                    for g in c_groups[:10]
                ]
                if len(c_groups) > 10:
                    lines_c.append(f"  • <i>...and {len(c_groups) - 10} more countries</i>")
                country_preview = (
                    f"\n🌍 <b>{len(c_groups)} Countries Auto-Detected</b> (will be grouped automatically):\n"
                    + "\n".join(lines_c)
                )

            send_message(chat_id, render_body_text(
                f"{PEM['ok']} <b>File Parsed ({parsed['format']})</b>\n"
                f"📱 Valid Numbers: <b>{len(extracted_nums)}</b>"
                f"{stats_line}{country_preview}\n\n"
                f"📌 Enter the service name (e.g., WHATSAPP):"
            ), reply_markup=get_cancel_kb())
            return

        elif state == "wait_for_service" and text:
            service = text.upper()
            temp_data[chat_id]["service"] = service

            c_groups = temp_data[chat_id].get("country_groups") or []
            if len(c_groups) > 1:
                # Multi-country upload: set primary key for default price reference, keep all groups
                primary_g = c_groups[0]
                temp_data[chat_id]["auto_country_key"] = primary_g["key"]
                temp_data[chat_id]["auto_country_name"] = primary_g["name"]
                user_states[chat_id] = "wait_for_otp_price"
                default_rate = _get_batch_price(service, primary_g["key"])
                price_kb = {"inline_keyboard": [
                    [{"text": f"⏭ Skip (Default: {format_currency(default_rate)})", "callback_data": "skip_otp_price", "style": "success"}],
                    [{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "cancel_state", "style": "danger"}]
                ]}
                send_message(chat_id, render_body_text(
                    f"💰 <b>OTP Price for {service}</b> ({len(c_groups)} Countries)\n\n"
                    f"Enter OTP reward per code for all {len(c_groups)} countries (e.g. <code>0.5</code>)\n"
                    f"Enter <code>0</code> for no reward\n"
                    f"Or tap <b>Skip</b> to use default rate (<b>{format_currency(default_rate)}</b>)"
                ), reply_markup=price_kb)
                return

            # Single-country upload: use accurately detected country group (or majority vote fallback)
            if len(c_groups) == 1:
                auto_country_key = c_groups[0]["key"]
                auto_country_name = c_groups[0]["name"]
            else:
                raw_nums = temp_data[chat_id].get("numbers", [])
                flags_db_up = bot_settings.get("premium_flags", {})
                votes = Counter()
                info_by_key = {}
                for line in raw_nums[:200]:
                    det = detect_country_from_number(line, flags_db_up)
                    if det:
                        votes[det["key"]] += 1
                        info_by_key[det["key"]] = det
                if votes:
                    auto_country_key = votes.most_common(1)[0][0]
                    auto_country_name = info_by_key[auto_country_key]["name"]
                else:
                    auto_country_key = "UNKNOWN"
                    auto_country_name = "Unknown"
            temp_data[chat_id]["auto_country_key"] = auto_country_key
            temp_data[chat_id]["auto_country_name"] = auto_country_name

            # If same service+country batch already exists, offer suffix option
            existing_bid = _fs_batch_id(service, auto_country_key)
            if existing_bid in number_batches:
                existing_count = len(number_batches[existing_bid].get("numbers", []))
                user_states[chat_id] = "wait_for_country_suffix"
                suffix_kb = {"inline_keyboard": [
                    [{"text": "⏭ Merge (no suffix)", "callback_data": "skip_country_suffix", "style": "success"}],
                    [{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "cancel_state", "style": "danger"}]
                ]}
                send_message(chat_id, render_body_text(
                    f"⚠️ <b>{service} | {auto_country_name}</b> already has <b>{existing_count}</b> numbers in stock!\n\n"
                    f"Enter a suffix to create a <b>separate batch</b> (e.g. <code>1</code>, <code>2</code>, <code>3</code>)\n"
                    f"Users will see: <b>{auto_country_name} 1</b>\n\n"
                    f"Or tap <b>Merge</b> to add to the existing batch."
                ), reply_markup=suffix_kb)
                return

            # No existing batch — go straight to OTP price
            user_states[chat_id] = "wait_for_otp_price"
            default_rate = _get_batch_price(service, auto_country_key)
            price_kb = {"inline_keyboard": [
                [{"text": f"⏭ Skip (Default: {format_currency(default_rate)})", "callback_data": "skip_otp_price", "style": "success"}],
                [{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "cancel_state", "style": "danger"}]
            ]}
            send_message(chat_id, render_body_text(
                f"💰 <b>OTP Price for {service}</b>\n\n"
                f"Enter OTP reward per code for this service (e.g. <code>0.5</code>)\n"
                f"Enter <code>0</code> for no reward\n"
                f"Or tap <b>Skip</b> to use default rate (<b>{format_currency(default_rate)}</b>)"
            ), reply_markup=price_kb)
            return

        elif state == "wait_for_country_suffix" and text:
            suffix = text.strip()
            td = temp_data.get(chat_id, {})
            base_key = td.get("auto_country_key", "UNKNOWN")
            base_name = td.get("auto_country_name", "Unknown")
            service = td.get("service", "")
            # Reject suffix if that new batch already exists too
            new_country_key = f"{base_key} {suffix}"
            if _fs_batch_id(service, new_country_key) in number_batches:
                existing_c = len(number_batches[_fs_batch_id(service, new_country_key)].get("numbers", []))
                suffix_kb_r = {"inline_keyboard": [
                    [{"text": "⏭ Merge (no suffix)", "callback_data": "skip_country_suffix", "style": "success"}],
                    [{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "cancel_state", "style": "danger"}]
                ]}
                send_message(chat_id, render_body_text(
                    f"❌ <b>{service} | {base_name} {suffix}</b> already has <b>{existing_c}</b> numbers!\n\n"
                    f"Suffix <b>{suffix}</b> is taken. Enter a <b>different suffix</b> (e.g. <code>2</code>, <code>3</code>):\n\n"
                    f"Or tap <b>Merge</b> to add to the original batch."
                ), reply_markup=suffix_kb_r)
                return
            temp_data[chat_id]["auto_country_key"] = new_country_key
            temp_data[chat_id]["auto_country_name"] = f"{base_name} {suffix}"
            user_states[chat_id] = "wait_for_otp_price"
            default_rate = _get_batch_price(service, new_country_key)
            price_kb = {"inline_keyboard": [
                [{"text": f"⏭ Skip (Default: {format_currency(default_rate)})", "callback_data": "skip_otp_price", "style": "success"}],
                [{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "cancel_state", "style": "danger"}]
            ]}
            send_message(chat_id, render_body_text(
                f"✅ Suffix set! Users will see: <b>{base_name} {suffix}</b>\n\n"
                f"💰 <b>OTP Price for {service}</b>\n\n"
                f"Enter OTP reward per code (e.g. <code>0.5</code>)\n"
                f"Or tap <b>Skip</b> to use default rate (<b>{format_currency(default_rate)}</b>)"
            ), reply_markup=price_kb)
            return

        elif state == "wait_for_otp_price":
            if not text: return
            try:
                otp_price = float(text.strip())
                if otp_price < 0: raise ValueError
            except (ValueError, AttributeError):
                send_message(chat_id, render_body_text("❌ Enter a valid number (e.g. <code>0.5</code> or <code>0</code>)"), reply_markup=get_cancel_kb())
                return
            service     = temp_data[chat_id].get("service", "")
            country_key = temp_data[chat_id].get("auto_country_key", "")
            c_groups    = temp_data[chat_id].get("country_groups") or []
            parsed_price = parse_currency_input(otp_price)
            # Save per-batch so Venezuela 1 / Venezuela 2 and multi-country batches keep independent rates
            if len(c_groups) > 1:
                svc_map = bot_settings.setdefault("service_country_prices", {}).setdefault(service, {})
                for grp in c_groups:
                    if grp.get("key"):
                        svc_map[grp["key"]] = parsed_price
            elif country_key:
                bot_settings.setdefault("service_country_prices", {}).setdefault(service, {})[country_key] = parsed_price
            else:
                bot_settings.setdefault("service_otp_prices", {})[service] = parsed_price
            save_db()
            _finalize_number_upload(chat_id)
            return

        elif state == "wait_for_upd_txt" and "document" in msg:
            doc = msg["document"]
            fname = doc.get("file_name") or "numbers.txt"
            ok_ext, bad_ext = is_supported_upload_filename(fname)
            if not ok_ext:
                send_message(chat_id, render_body_text(
                    f"{PEM['no']} Unsupported file type (<code>{html.escape(bad_ext)}</code>).\n\n"
                    f"✅ Supported formats:\n"
                    f"<code>.txt, .csv, .xlsx, .xls, .tsv, .json, .ods, .docx, .xml, .html, .vcf, .zip</code>"
                ))
                return
            try:
                file_id = doc["file_id"]
                _sess = _get_session()
                file_info = _sess.get(f"{BASE_URL}/getFile?file_id={file_id}", timeout=30).json()
                file_path = file_info["result"]["file_path"]
                file_bytes = _sess.get(f"{FILE_URL}{file_path}", timeout=60).content
                parsed = extract_numbers_from_upload(fname, file_bytes, bot_settings.get("premium_flags", {}))
            except Exception as _pe:
                send_message(chat_id, render_body_text(f"{PEM['no']} Could not read file: <code>{html.escape(str(_pe))}</code>"))
                return

            extracted_nums = parsed["numbers"]
            if not extracted_nums:
                send_message(chat_id, render_body_text(
                    f"{PEM['no']} <b>No valid phone numbers found</b> in <code>{html.escape(fname)}</code>.\n"
                    f"Make sure the file contains international numbers with country code."
                ))
                return

            td = temp_data.get(chat_id, {})
            td["numbers"] = extracted_nums
            td["filename"] = fname
            temp_data[chat_id] = td
            service = td.get("upd_service", "")
            country = td.get("upd_country", "")
            default_rate = _get_batch_price(service, country)

            c_groups = parsed["country_groups"]
            det_note = ""
            if c_groups:
                top_g = c_groups[0]
                det_note = f"\n🌍 Detected: {top_g['flag_html']} <b>{html.escape(top_g['name'])}</b> ({len(top_g['numbers'])})"
                if len(c_groups) > 1:
                    det_note += f" <i>+ {len(c_groups) - 1} other country(ies)</i>"

            # Check if batch already exists — offer suffix option
            existing_bid = _fs_batch_id(service, country)
            if existing_bid in number_batches:
                existing_count = len(number_batches[existing_bid].get("numbers", []))
                country_name, _ = _flag_display(country)
                user_states[chat_id] = "wait_for_upd_country_suffix"
                suffix_kb = {"inline_keyboard": [
                    [{"text": "⏭ Merge (no suffix)", "callback_data": "skip_upd_country_suffix", "style": "success"}],
                    [{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "cancel_state", "style": "danger"}]
                ]}
                send_message(chat_id, render_body_text(
                    f"✅ <b>File Parsed ({parsed['format']})</b> — <b>{len(extracted_nums)}</b> valid numbers!{det_note}\n\n"
                    f"⚠️ <b>{service} | {country_name}</b> already has <b>{existing_count}</b> numbers in stock!\n\n"
                    f"Enter a suffix to create a <b>separate batch</b> (e.g. <code>1</code>, <code>2</code>, <code>3</code>)\n"
                    f"Users will see: <b>{country_name} 1</b>\n\n"
                    f"Or tap <b>Merge</b> to add to the existing batch."
                ), reply_markup=suffix_kb)
                return

            user_states[chat_id] = "wait_for_upd_price"
            price_kb = {"inline_keyboard": [
                [{"text": f"⏭ Skip (Default: {format_currency(default_rate)})", "callback_data": "skip_upd_price", "style": "success"}],
                [{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "cancel_state", "style": "danger"}]
            ]}
            send_message(chat_id, render_body_text(
                f"{PEM['ok']} <b>File Parsed ({parsed['format']})</b> — <b>{len(extracted_nums)}</b> valid numbers!{det_note}\n\n"
                f"💰 <b>OTP Price for {service}</b>\n\n"
                f"Enter OTP reward per code for this batch (e.g. <code>0.5</code>)\n"
                f"Enter <code>0</code> for no reward\n"
                f"Or tap <b>Skip</b> to use current rate (<b>{format_currency(default_rate)}</b>)"
            ), reply_markup=price_kb)
            return

        elif state == "wait_for_upd_country_suffix" and text:
            suffix = text.strip()
            td = temp_data.get(chat_id, {})
            base_country = td.get("upd_country", "UNKNOWN")
            base_name, _ = _flag_display(base_country)
            service = td.get("upd_service", "")
            # Reject suffix if that new batch already exists too
            new_country_key = f"{base_country} {suffix}"
            if _fs_batch_id(service, new_country_key) in number_batches:
                existing_c = len(number_batches[_fs_batch_id(service, new_country_key)].get("numbers", []))
                suffix_kb_r = {"inline_keyboard": [
                    [{"text": "⏭ Merge (no suffix)", "callback_data": "skip_upd_country_suffix", "style": "success"}],
                    [{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "cancel_state", "style": "danger"}]
                ]}
                send_message(chat_id, render_body_text(
                    f"❌ <b>{service} | {base_name} {suffix}</b> already has <b>{existing_c}</b> numbers!\n\n"
                    f"Suffix <b>{suffix}</b> is taken. Enter a <b>different suffix</b> (e.g. <code>2</code>, <code>3</code>):\n\n"
                    f"Or tap <b>Merge</b> to add to the original batch."
                ), reply_markup=suffix_kb_r)
                return
            temp_data[chat_id]["upd_country"] = new_country_key
            user_states[chat_id] = "wait_for_upd_price"
            default_rate = _get_batch_price(service, new_country_key)
            price_kb = {"inline_keyboard": [
                [{"text": f"⏭ Skip (Default: {format_currency(default_rate)})", "callback_data": "skip_upd_price", "style": "success"}],
                [{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "cancel_state", "style": "danger"}]
            ]}
            send_message(chat_id, render_body_text(
                f"✅ Suffix set! Users will see: <b>{base_name} {suffix}</b>\n\n"
                f"💰 <b>OTP Price for {service}</b>\n\n"
                f"Enter OTP reward per code (e.g. <code>0.5</code>)\n"
                f"Or tap <b>Skip</b> to use current rate (<b>{format_currency(default_rate)}</b>)"
            ), reply_markup=price_kb)
            return

        elif state == "wait_for_upd_price":
            if not text: return
            try:
                otp_price = float(text.strip())
                if otp_price < 0: raise ValueError
            except (ValueError, AttributeError):
                send_message(chat_id, render_body_text("❌ Enter a valid number (e.g. <code>0.5</code> or <code>0</code>)"), reply_markup=get_cancel_kb())
                return
            service      = temp_data[chat_id].get("upd_service", "")
            country_key2 = temp_data[chat_id].get("upd_country", "")
            parsed_price2 = parse_currency_input(otp_price)
            if country_key2:
                bot_settings.setdefault("service_country_prices", {}).setdefault(service, {})[country_key2] = parsed_price2
            else:
                bot_settings.setdefault("service_otp_prices", {})[service] = parsed_price2
            save_db()
            _finalize_update_number_upload(chat_id)
            return

        elif state == "wait_for_mr_rate":
            if not text: return
            try:
                new_rate = float(text.strip())
                if new_rate < 0: raise ValueError
            except (ValueError, AttributeError):
                send_message(chat_id, render_body_text("❌ Enter a valid number (e.g. <code>0.5</code> or <code>0</code>)"), reply_markup=get_cancel_kb())
                return
            td = temp_data.get(chat_id, {})
            service = td.get("mr_service", "")
            country = td.get("mr_country", "")
            orig_msg_id = td.get("mr_msg_id")
            bot_settings.setdefault("service_country_prices", {}).setdefault(service, {})[country] = parse_currency_input(new_rate)
            save_db()
            del user_states[chat_id]
            del temp_data[chat_id]
            country_name, flag_html = _flag_display(country)
            delete_message(chat_id, msg["message_id"])
            if orig_msg_id:
                edit_message(chat_id, orig_msg_id, render_body_text(
                    f"✅ <b>Rate Updated!</b>\n━━━━━━━━━━━━━━━━━━\n"
                    f"Service: <b>{service}</b>\n"
                    f"Country: {flag_html} <b>{country_name}</b>\n"
                    f"New Rate: <b>{format_currency(parse_currency_input(new_rate))}</b>"
                ), reply_markup={"inline_keyboard": [
                    [{"text": "« Back to Countries", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"mr_svc_{service}", "style": "danger"}]
                ]})
            return

        elif state == "wait_for_add_voltx_key" and text:
            bot_settings["voltx_keys"].append(text.strip())
            save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(f"✅ Voltx API Key Added! Total Keys: {len(bot_settings.get('voltx_keys', []))}"), reply_markup=voltx_control_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_add_stex_key" and text:
            bot_settings["stex_keys"].append(text.strip())
            save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(f"✅ STEX API Key Added! Total Keys: {len(bot_settings.get('stex_keys', []))}"), reply_markup=stex_control_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_add_ssc" and text:
            code = text.strip().replace("+", "")
            if "stex_search_countries" not in bot_settings: bot_settings["stex_search_countries"] = []
            bot_settings["stex_search_countries"].append(code)
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": "stex_search_country", "id": "internal"})
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_stx_srv_name" and text:
            srv = text.strip().upper()
            if "stex_services" not in bot_settings: bot_settings["stex_services"] = {}
            if srv not in bot_settings["stex_services"]: bot_settings["stex_services"][srv] = {}
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": "manage_stex_srv", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_stx_cnt_name" and text:
            cnt = text.strip()
            srv = temp_data[chat_id]["srv"]
            if cnt not in bot_settings["stex_services"][srv]: bot_settings["stex_services"][srv][cnt] = []
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": f"stx_srv_{srv}", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_stx_addr" and text:
            srv, cnt = temp_data[chat_id]["srv"], temp_data[chat_id]["cnt"]
            new_range = text.strip().replace("+", "")
            if new_range not in bot_settings["stex_services"][srv][cnt]:
                bot_settings["stex_services"][srv][cnt].append(new_range)
                if "stex_search_countries" not in bot_settings:
                    bot_settings["stex_search_countries"] = []
                if new_range not in bot_settings["stex_search_countries"]:
                    bot_settings["stex_search_countries"].append(new_range)
                save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": f"stx_cnt_{srv}_{cnt}", "id": "internal"})
            del user_states[chat_id]
            return


        elif state == "wait_for_add_vsc" and text:
            code = text.strip().replace("+", "")
            if "voltx_search_countries" not in bot_settings: bot_settings["voltx_search_countries"] = []
            bot_settings["voltx_search_countries"].append(code)
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": "voltx_search_country", "id": "internal"})
            del user_states[chat_id]
            del temp_data[chat_id]
            return




        elif state == "wait_vx_srv_name" and text:
            srv = text.strip().upper()
            if "voltx_services" not in bot_settings: bot_settings["voltx_services"] = {}
            if srv not in bot_settings["voltx_services"]: bot_settings["voltx_services"][srv] = {}
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": "manage_voltx_srv", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_vx_cnt_name" and text:
            cnt = text.strip()
            srv = temp_data[chat_id]["srv"]
            if cnt not in bot_settings["voltx_services"][srv]: bot_settings["voltx_services"][srv][cnt] = []
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": f"vx_srv_{srv}", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_vx_addr" and text:
            srv, cnt = temp_data[chat_id]["srv"], temp_data[chat_id]["cnt"]
            new_range = text.strip().replace("+", "")
            
            if new_range not in bot_settings["voltx_services"][srv][cnt]:
                bot_settings["voltx_services"][srv][cnt].append(new_range)
                
                if "voltx_search_countries" not in bot_settings:
                    bot_settings["voltx_search_countries"] = []
                if new_range not in bot_settings["voltx_search_countries"]:
                    bot_settings["voltx_search_countries"].append(new_range)
                    
                save_db()
                
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": f"vx_cnt_{srv}_{cnt}", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_for_add_ivasms_key" and text:
            key_val = text.strip()
            bot_settings.setdefault("ivasms_keys", [])
            if key_val not in bot_settings["ivasms_keys"]:
                bot_settings["ivasms_keys"].append(key_val)
            _ivasms_backoff_until.pop(key_val, None)
            save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(f"✅ iVASMS API Key Added! Total Keys: {len(bot_settings.get('ivasms_keys', []))}"), reply_markup=ivasms_control_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_add_isc" and text:
            code = text.strip()
            if "ivasms_search_countries" not in bot_settings: bot_settings["ivasms_search_countries"] = []
            if code and code not in bot_settings["ivasms_search_countries"]:
                bot_settings["ivasms_search_countries"].append(code)
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": "ivasms_search_country", "id": "internal"})
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_ivs_srv_name" and text:
            srv = text.strip().upper()
            if "ivasms_services" not in bot_settings: bot_settings["ivasms_services"] = {}
            if srv not in bot_settings["ivasms_services"]: bot_settings["ivasms_services"][srv] = {}
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": "manage_ivasms_srv", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_ivs_cnt_name" and text:
            cnt = text.strip()
            srv = temp_data[chat_id]["srv"]
            if cnt not in bot_settings["ivasms_services"][srv]: bot_settings["ivasms_services"][srv][cnt] = []
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": f"ivs_srv_{srv}", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_ivs_addr" and text:
            srv, cnt = temp_data[chat_id]["srv"], temp_data[chat_id]["cnt"]
            new_range = text.strip()
            if new_range and new_range not in bot_settings["ivasms_services"][srv][cnt]:
                bot_settings["ivasms_services"][srv][cnt].append(new_range)
                if "ivasms_search_countries" not in bot_settings:
                    bot_settings["ivasms_search_countries"] = []
                if new_range not in bot_settings["ivasms_search_countries"]:
                    bot_settings["ivasms_search_countries"].append(new_range)
                save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": f"ivs_cnt_||{srv}||{cnt}", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_for_add_mk_key" and text:
            key_val = text.strip()
            bot_settings.setdefault("mknetwork_keys", [])
            if key_val and key_val not in bot_settings["mknetwork_keys"]:
                bot_settings["mknetwork_keys"].append(key_val)
            _mknetwork_backoff_until.pop(key_val, None)
            save_db()
            delete_message(chat_id, msg.get("message_id"))
            check_note = ""
            try:
                st_c, who_r = _mknetwork_api_request(key_val, "GET", "whoami", timeout=10)
                if st_c == 200 and (who_r.get("meta") or {}).get("status") == "success":
                    d_who = who_r.get("data") or {}
                    acc_name = d_who.get("username") or d_who.get("name") or d_who.get("email") or "Verified"
                    rl = d_who.get("rate_limit") or ""
                    check_note = f"\n🟢 Verified: <b>{html.escape(str(acc_name))}</b>" + (f" | Rate Limit: <code>{html.escape(str(rl))}</code>" if rl else "")
                else:
                    check_note = f"\n⚠️ Whoami check returned HTTP {st_c}: {html.escape(str(who_r.get('message') or 'check key'))}"
            except Exception as _mk_e:
                check_note = f"\n⚠️ Key saved (live check skipped: {html.escape(str(_mk_e)[:60])})"
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(f"✅ <b>MK Network API Key Added!</b>\nTotal Keys: <b>{len(bot_settings.get('mknetwork_keys', []))}</b>{check_note}"), reply_markup=mknetwork_control_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_mk_srv_name" and text:
            srv = text.strip().upper()
            bot_settings.setdefault("mknetwork_services", {})
            if srv and srv not in bot_settings["mknetwork_services"]:
                bot_settings["mknetwork_services"][srv] = {}
            save_db()
            delete_message(chat_id, msg.get("message_id"))
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": "manage_mk_srv", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_mk_cnt_name" and text:
            cnt = text.strip()
            srv = temp_data[chat_id]["srv"]
            bot_settings.setdefault("mknetwork_services", {}).setdefault(srv, {})
            if cnt and cnt not in bot_settings["mknetwork_services"][srv]:
                bot_settings["mknetwork_services"][srv][cnt] = []
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": f"mk_srv_{srv}", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_mk_addr" and text:
            srv, cnt = temp_data[chat_id]["srv"], temp_data[chat_id]["cnt"]
            raw_ranges = [r.strip() for r in re.split(r"[\n,]+", text) if r.strip()]
            bot_settings.setdefault("mknetwork_services", {}).setdefault(srv, {}).setdefault(cnt, [])
            bot_settings.setdefault("mknetwork_search_countries", [])
            for new_range in raw_ranges:
                if new_range not in bot_settings["mknetwork_services"][srv][cnt]:
                    bot_settings["mknetwork_services"][srv][cnt].append(new_range)
                if new_range not in bot_settings["mknetwork_search_countries"]:
                    bot_settings["mknetwork_search_countries"].append(new_range)
            save_db()
            delete_message(chat_id, msg["message_id"])
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": temp_data[chat_id]["msg_id"]}, "data": f"mk_cnt_||{srv}||{cnt}", "id": "internal"})
            del user_states[chat_id]
            return

        elif state == "wait_mk_access_query" and text:
            q_str = text.strip()
            m_id_edit = temp_data[chat_id]["msg_id"]
            delete_message(chat_id, msg["message_id"])
            del user_states[chat_id]
            del temp_data[chat_id]
            keys = bot_settings.get("mknetwork_keys", [])
            if not keys:
                edit_message(chat_id, m_id_edit, render_body_text("❌ No MK Network API Keys configured!"), reply_markup=mknetwork_control_keyboard())
                return
            lines = [f"🌍 <b>MK NETWORK ACCESS LIST</b> (Query: <code>{html.escape(q_str)}</code>)", "━━━━━━━━━━━━━━━━━━"]
            try:
                st_c, al_res = _mknetwork_api_request(keys[0], "GET", "access_list", params={"q": q_str, "limit": 25}, timeout=15)
                if st_c == 200:
                    al_data = al_res.get("data")
                    items = al_data if isinstance(al_data, list) else (
                        (al_data or {}).get("ranges")
                        or (al_data or {}).get("items")
                        or (al_data or {}).get("access_list")
                        or (al_data or {}).get("results")
                        or []
                    )
                    if items:
                        for it in items[:25]:
                            if isinstance(it, dict):
                                c_nm = it.get("country") or it.get("country_name") or "?"
                                op_nm = it.get("operator") or ""
                                rng = it.get("range") or it.get("prefix") or it.get("rid") or "?"
                                hlth = it.get("health")
                                extra = f" | {op_nm}" if op_nm else ""
                                extra += f" | {hlth}" if hlth is not None else ""
                                lines.append(f"• <b>{html.escape(str(c_nm))}</b>{html.escape(extra)}: <code>{html.escape(str(rng))}</code>")
                            else:
                                lines.append(f"• <code>{html.escape(str(it))}</code>")
                    else:
                        lines.append("<i>No matching ranges found.</i>")
                else:
                    lines.append(f"⚠️ HTTP {st_c}: <code>{html.escape(str(al_res.get('message') or 'error'))}</code>")
            except Exception as _ex:
                lines.append(f"❌ Error: <code>{html.escape(str(_ex))}</code>")
            edit_message(chat_id, m_id_edit, render_body_text("\n".join(lines)), reply_markup={"inline_keyboard": [
                [{"text": "🔍 Search Again", "callback_data": "mk_search_access", "style": "primary"},
                 {"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "mknetwork_control", "style": "danger"}]
            ]})
            return

        elif state == "wait_for_add_wm" and text:
            bot_settings["w_methods"].append(text.strip())
            save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text("💳 <b>WITHDRAWAL METHODS</b>\n\nManage your withdrawal methods below:"), reply_markup=w_methods_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_add_fj" and text:
            bot_settings["fj_channels"].append(parse_chat_id(text))
            save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text("🔗 <b>FORCE JOIN SYSTEM</b>\nManage channels below:\n<i>(Note: For private links, use numeric IDs like -100...)</i>"), reply_markup=fj_settings_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return
            
        elif state == "wait_for_add_adm" and text:
            if text.isdigit():
                bot_settings["admins"].append(int(text))
                save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text("👥 <b>ADMIN MANAGEMENT</b>\nManage your bot admins below:"), reply_markup=admin_settings_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_add_fw_id" and text:
            parsed_cid = parse_chat_id(text.strip())
            group_name = _get_chat_title(parsed_cid)
            bot_settings["fw_groups"].append({"chat_id": parsed_cid, "name": group_name, "buttons": []})
            save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text("🛡 <b>OTP GROUP MANAGEMENT</b>\nManage settings below:"), reply_markup=otp_groups_list_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return
            
        elif state == "wait_for_add_fw_btn" and text:
            fw_idx = temp_data[chat_id]["fw_idx"]
            if "-" in text:
                parts = text.split("-", 1)
                btn_text = parts[0].strip()
                btn_url = parts[1].strip()
                
                emoji_id = None
                emoji_char = ""
                for ent in msg.get("entities", []):
                    if ent.get("type") == "custom_emoji":
                        emoji_id = ent.get("custom_emoji_id")
                        offset = ent.get("offset", 0)
                        length = ent.get("length", 0)
                        b_text = text.encode('utf-16-le')
                        emoji_char = b_text[offset*2:(offset+length)*2].decode('utf-16-le')
                        break
                
                if emoji_char:
                    btn_text = btn_text.replace(emoji_char, "").strip()
                    
                btn_data = {"text": btn_text, "url": btn_url}
                if emoji_id:
                    btn_data["icon_custom_emoji_id"] = emoji_id
                    
                bot_settings["fw_groups"][fw_idx]["buttons"].append(btn_data)
                save_db()
            delete_message(chat_id, msg["message_id"])
            fw_grp = bot_settings['fw_groups'][fw_idx]
            fw_grp_lbl = fw_grp.get("name") or fw_grp['chat_id']
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(f"🛡 <b>Manage Group:</b> {fw_grp_lbl}"), reply_markup=specific_fw_group_keyboard(fw_idx))
            del user_states[chat_id]
            del temp_data[chat_id]
            return
            
        elif state == "wait_for_otp_link" and text:
            bot_settings["otp_link"] = text.strip()
            save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text("🛡 <b>OTP GROUP MANAGEMENT</b>\nManage settings below:"), reply_markup=otp_groups_list_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_fw_channel_link" and text:
            bot_settings["fw_channel_link"] = text.strip()
            save_db()
            delete_message(chat_id, msg["message_id"])
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text("🛡 <b>OTP GROUP MANAGEMENT</b>\nManage settings below:"), reply_markup=otp_groups_list_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_panel_name" and text:
            p_name = text.strip()
            t_key = temp_data[chat_id].get("add_type", "api")
            msg_id = temp_data[chat_id]["msg_id"]
            delete_message(chat_id, msg["message_id"])
            
            if t_key == "logc":
                user_states[chat_id] = "wait_for_cpanel_url"
                temp_data[chat_id] = {"msg_id": msg_id, "p_data": {
                    "name": p_name, "type": "Auto Captcha Panel", "status": "ON", "records": 0, "login_status": "⏳ Pending First Login"
                }}
                edit_message(chat_id, msg_id, render_body_text("1️⃣ <b>Login URL</b>\n➡️ Panel  Login Link :"), reply_markup=get_cancel_kb())
                return
            else:
                bot_settings["panels"].append({
                    "name": p_name, "type": "API Panel", "status": "OFF", "api_url": "", "token": "", "records": 0
                })
                save_db()
                handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "manage_api_panels", "id": "internal"})
                if chat_id in user_states: del user_states[chat_id]
                if chat_id in temp_data: del temp_data[chat_id]
                return

        elif state == "wait_for_p_api" and text:
            idx = temp_data[chat_id]["p_idx"]
            p = bot_settings["panels"][idx]
            had_url = bool((p.get("api_url") or "").strip())
            p["api_url"] = text.strip()
            # Auto-start monitoring the first time both URL and Token are configured
            if not had_url and p.get("token", "").strip() and p.get("status") != "ON":
                p["status"] = "ON"
            _tok_c = str(p.get("token") or "").strip()
            if _tok_c:
                _nexor_backoff_until.pop(_tok_c, None)
            save_db()
            delete_message(chat_id, msg["message_id"])
            ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>API URL:</b> <code>{p.get('api_url', 'None')}</code>\n<b>Token:</b> <code>{p.get('token', 'None')}</code>"
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_p_tok" and text:
            idx = temp_data[chat_id]["p_idx"]
            p = bot_settings["panels"][idx]
            had_tok = bool((p.get("token") or "").strip())
            new_tok = text.strip()
            p["token"] = new_tok
            # Auto-start monitoring the first time both URL and Token are configured
            if not had_tok and (p.get("api_url", "").strip() or p.get("full_api_url", "").strip()) and p.get("status") != "ON":
                p["status"] = "ON"
            _nexor_backoff_until.pop(new_tok, None)
            save_db()
            delete_message(chat_id, msg["message_id"])
            ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>API URL:</b> <code>{p.get('api_url', 'None')}</code>\n<b>Token:</b> <code>{p.get('token', 'None')}</code>"
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_p_fapi" and text:
            idx = temp_data[chat_id]["p_idx"]
            p = bot_settings["panels"][idx]
            had_fapi = bool((p.get("full_api_url") or "").strip())
            p["full_api_url"] = text.strip()
            if not had_fapi and p.get("status") != "ON":
                p["status"] = "ON"
            _tok_c = str(p.get("token") or "").strip()
            if _tok_c:
                _nexor_backoff_until.pop(_tok_c, None)
            save_db()
            delete_message(chat_id, msg["message_id"])
            ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>API URL:</b> <code>{p.get('api_url', 'None')}</code>\n<b>Full API URL:</b> <code>{p.get('full_api_url', 'None')}</code>"
            edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_p_rec" and text:
            if text.isdigit():
                idx = temp_data[chat_id]["p_idx"]
                bot_settings["panels"][idx]["records"] = int(text)
                save_db()
                delete_message(chat_id, msg["message_id"])
                p = bot_settings["panels"][idx]
                
                ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>API URL:</b> <code>{p.get('api_url', 'None')}</code>\n<b>Token:</b> <code>{p.get('token', 'None')}</code>"
                edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            else:
                send_message(chat_id, render_body_text("❌ Please enter a valid number! Try again."), reply_markup=get_cancel_kb())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state in ("wait_for_lot_hide", "wait_for_lot_show") and text:
            if not is_admin(chat_id):
                return
            _td = temp_data.get(chat_id, {})
            _lot = _lot_find(_td.get("lot_id", ""))
            if not _lot:
                user_states.pop(chat_id, None); temp_data.pop(chat_id, None)
                send_message(chat_id, render_body_text("❌ Lot not found."))
                return
            _cancel = {"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"lot_view_{_lot['id']}", "style": "danger"}]]}
            _ts = _parse_sched_time(text)
            if _ts is None:
                send_message(chat_id, render_body_text("❌ Invalid time. Use <code>30m</code>, <code>6h</code>, <code>1d</code>, <code>18:30</code> or <code>25/12 18:30</code> (BDT). Try again:"), reply_markup=_cancel)
                return
            _err = None
            if state == "wait_for_lot_hide":
                if _lot.get("show_at") and _ts >= _lot["show_at"]:
                    _err = "Hide time must be before the show time."
            elif _lot.get("state") != "hidden":
                if not _lot.get("hide_at"):
                    _err = "Set HIDE AFTER first, then the show time."
                elif _ts <= _lot["hide_at"]:
                    _err = "Show time must be after the hide time."
            if _err:
                send_message(chat_id, render_body_text(f"❌ {_err} Try again:"), reply_markup=_cancel)
                return
            with _sched_lock:
                _lot["hide_at" if state == "wait_for_lot_hide" else "show_at"] = _ts
                save_db()
            _mid = _td.get("msg_id")
            user_states.pop(chat_id, None); temp_data.pop(chat_id, None)
            try: delete_message(chat_id, msg["message_id"])
            except Exception: pass
            _t, _k = _lot_view(_lot)
            if _mid: edit_message(chat_id, _mid, render_body_text(_t), reply_markup=_k)
            else: send_message(chat_id, render_body_text(_t), reply_markup=_k)
            return

        elif state == "wait_for_sched_time" and text:
            if not is_admin(chat_id):
                return
            _tok = temp_data.get(chat_id, {}).get("sched_token")
            _p = _sched_pending.get(_tok)
            if not _p:
                send_message(chat_id, render_body_text("❌ Session expired. Please upload the file again."))
                user_states.pop(chat_id, None); temp_data.pop(chat_id, None)
                return
            _run_at = _parse_sched_time(text)
            if _run_at is None:
                send_message(chat_id, render_body_text("❌ Invalid time. Use <code>30m</code>, <code>2h</code>, <code>18:30</code> or <code>25/12 18:30</code> (BDT). Try again:"), reply_markup=get_cancel_kb())
                return
            _sched_pending.pop(_tok, None)
            _job = {"id": uuid.uuid4().hex[:8], "run_at": _run_at, "kind": _p["kind"],
                    "td": _p["td"], "admin_id": chat_id, "created": time.time()}
            with _sched_lock:
                bot_settings.setdefault("scheduled_uploads", []).append(_job)
                save_db()
            user_states.pop(chat_id, None); temp_data.pop(chat_id, None)
            send_message(chat_id, render_body_text(
                f"{PEM['ok']} <b>Scheduled!</b>\n{_sched_job_label(_job)}\n🕒 {_fmt_bdt(_run_at)}\n\n"
                f"Manage it from DEV Control → Scheduled Numbers."))
            return

        elif state == "wait_for_p_int" and text:
            if text.isdigit() and 1 <= int(text) <= 30:
                idx = temp_data[chat_id]["p_idx"]
                bot_settings["panels"][idx]["fetch_interval"] = int(text)
                save_db()
                delete_message(chat_id, msg["message_id"])
                p = bot_settings["panels"][idx]
                ui_text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>API URL:</b> <code>{p.get('api_url', 'None')}</code>\n<b>Token:</b> <code>{p.get('token', 'None')}</code>\n<b>Fetch Delay:</b> {p.get('fetch_interval', 2)}s"
                edit_message(chat_id, temp_data[chat_id]["msg_id"], render_body_text(ui_text), reply_markup=panel_config_keyboard(idx))
            else:
                send_message(chat_id, render_body_text("❌ Please enter a number between 1 and 30 (seconds)! Try again."), reply_markup=get_cancel_kb())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "set_dxa":
            msg_id = temp_data[chat_id]["msg_id"]
            key = temp_data[chat_id]["key"]
            try:
                if key == "withdraw_fee":
                    _f = parse_currency_input(float(text))
                    if _f < 0 or (_f > 0 and _f >= bot_settings.get("min_withdraw", 0)):
                        raise ValueError("fee must be below the minimum withdrawal")
                    bot_settings[key] = _f
                elif key in ("min_withdraw", "ref_commission"): bot_settings[key] = parse_currency_input(float(text))
                elif key in ["otp_reward", "refer_reward"]: bot_settings[key] = float(text)
                elif key in ["cooldown", "num_req", "num_share", "traffic_window", "num_expiry", "old_num_window"]: bot_settings[key] = int(text)
                elif key == "backup_interval_min":
                    bot_settings[key] = _parse_interval_minutes(text)
                elif key in ("w_group", "otp_admin_group", "backup_group", "user_log_group"):
                    _v = text.strip()
                    bot_settings[key] = "" if _v.lower() in ("0", "off", "none", "remove") else _v
                else: bot_settings[key] = text
                save_db()
                delete_message(chat_id, msg["message_id"])
                edit_message(chat_id, msg_id, render_body_text("🕹 <b>DEV CONTROL PANEL</b>"), reply_markup=dxa_control_keyboard())
            except:
                delete_message(chat_id, msg["message_id"])
                edit_message(chat_id, msg_id, render_body_text("🕹 <b>DEV CONTROL PANEL</b>\n\n❌ Invalid value!"), reply_markup=dxa_control_keyboard())
            del user_states[chat_id]
            del temp_data[chat_id]
            return

        elif state == "wait_for_withdraw_amount" and text:
            msg_id_to_edit = temp_data[chat_id].get("msg_id")
            try:
                # The user types the amount in the displayed currency (e.g. 400 BDT);
                # convert to the internal USDT base unit used for balances.
                _typed = float(text.strip())
                bal = temp_data[chat_id]["balance"]
                min_w = temp_data[chat_id].get("min_w", bot_settings['min_withdraw'])
                _rate = _bdt_rate()
                amount = parse_currency_input(_typed)
                # Balance is shown rounded to 2 decimals; typing the shown full
                # balance must not fail because of rounding.
                if _typed <= round(bal * _rate, 2) + 0.005:
                    amount = min(amount, bal)

                if amount < min_w - 1e-9:
                    if msg_id_to_edit: edit_message(chat_id, msg_id_to_edit, render_body_text(f"❌ Minimum withdrawal is {format_currency(min_w)}!\n💰 Balance: {format_currency(bal)} \n\n📝 Enter again:"), reply_markup=get_cancel_kb())
                    return
                if amount > bal:
                    if msg_id_to_edit: edit_message(chat_id, msg_id_to_edit, render_body_text(f"❌ You don't have enough balance!\n💰 Balance: {format_currency(bal)} \n\n📝 Enter again:"), reply_markup=get_cancel_kb())
                    return
                    
                temp_data[chat_id]["amount"] = amount
                user_states[chat_id] = "wait_for_withdraw_number"
                if msg_id_to_edit:
                    chosen_method = temp_data[chat_id]['method']
                    addr_prompt = f"✅ Amount: {format_currency(amount)} \n\n📱 Now send your <b>{chosen_method}</b> account number:"
                    edit_message(chat_id, msg_id_to_edit, render_body_text(addr_prompt), reply_markup=get_cancel_kb())
            except ValueError:
                if msg_id_to_edit: edit_message(chat_id, msg_id_to_edit, render_body_text("❌ Invalid amount!\n\n📝 Please send a valid number:"), reply_markup=get_cancel_kb())
            return
            
        elif state == "wait_for_bulk_count" and text:
            _td = temp_data.get(chat_id, {})
            _cnt_h = _td.get("cnt_h", "")
            _mid = _td.get("msg_id")
            _service, _country = _resolve_bulk_country(_cnt_h)
            try:
                delete_message(chat_id, msg.get("message_id"))
            except Exception:
                pass
            if not (_service and _country):
                user_states.pop(chat_id, None)
                temp_data.pop(chat_id, None)
                send_message(chat_id, render_body_text("❌ Session expired. Please select BULK NUMBER again."))
                return
            min_q, max_q = _bulk_get_limits(chat_id)
            if not text.strip().isdigit():
                send_message(chat_id, render_body_text(f"❌ Please enter a valid number between <b>{min_q}</b> and <b>{max_q}</b>:"), reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": f"bulk_cnt_{_cnt_h}", "style": "danger"}]]})
                return
            qty = int(text.strip())
            if qty < min_q or qty > max_q:
                send_message(chat_id, render_body_text(f"❌ Quantity must be between <b>{min_q}</b> and <b>{max_q}</b>. Try again:"), reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": f"bulk_cnt_{_cnt_h}", "style": "danger"}]]})
                return
            user_states.pop(chat_id, None)
            temp_data.pop(chat_id, None)
            _execute_bulk_generation(chat_id, _service, _country, qty, msg_id_to_delete=_mid)
            return

        elif state in ("wait_for_bulk_min", "wait_for_bulk_max", "wait_for_bulk_window", "wait_for_bulk_user_limit", "wait_for_bulk_admin_name") and text:
            if not is_admin(chat_id):
                return
            _mid = temp_data.get(chat_id, {}).get("msg_id")
            try:
                delete_message(chat_id, msg.get("message_id"))
            except Exception:
                pass
            val = text.strip()
            if state == "wait_for_bulk_min" and val.isdigit() and int(val) >= 1:
                bot_settings["bulk_min"] = int(val)
            elif state == "wait_for_bulk_max" and val.isdigit() and int(val) >= 1:
                bot_settings["bulk_max"] = int(val)
            elif state == "wait_for_bulk_window" and val.isdigit() and int(val) >= 1:
                bot_settings["bulk_active_minutes"] = int(val)
            elif state == "wait_for_bulk_user_limit":
                parts_ul = val.split()
                if len(parts_ul) >= 2 and parts_ul[0].isdigit() and parts_ul[1].isdigit():
                    u_key, u_lim = parts_ul[0], int(parts_ul[1])
                    limits = bot_settings.setdefault("bulk_user_limits", {})
                    if u_lim <= 0:
                        limits.pop(u_key, None)
                    else:
                        limits[u_key] = u_lim
            elif state == "wait_for_bulk_admin_name":
                bot_settings["bulk_admin_contact"] = "" if val.lower() in ("auto", "default", "0", "reset") else val
            save_db()
            user_states.pop(chat_id, None)
            temp_data.pop(chat_id, None)
            b_txt, b_kb = _build_bulk_admin_ui()
            if _mid:
                edit_message(chat_id, _mid, b_txt, reply_markup=b_kb)
            else:
                send_message(chat_id, b_txt, reply_markup=b_kb)
            return

        elif state == "wait_for_2fa_key" and text:
            msg_id_to_edit = temp_data.get(chat_id, {}).get("msg_id")
            delete_message(chat_id, msg.get("message_id"))

            if not msg_id_to_edit:
                send_message(chat_id, render_body_text("❌ Error: Message not found. Try again."))
                del user_states[chat_id]
                return

            try:
                raw_input = text.strip()
                if "|" in raw_input:
                    lbl_part, sec_part = raw_input.split("|", 1)
                    label = lbl_part.strip()[:40] or "2FA Key"
                    secret = sec_part.strip().replace(" ", "").upper()
                else:
                    label = "2FA Key"
                    secret = raw_input.replace(" ", "").upper()
                totp = pyotp.TOTP(secret)
                code = totp.now()
                remaining_time = 30 - (int(time.time()) % 30)

                try:
                    with db_lock:
                        _c2 = get_db_conn()
                        _exists = _c2.execute(
                            "SELECT id FROM user_2fa_secrets WHERE user_id=? AND secret=?",
                            (chat_id, secret)
                        ).fetchone()
                        if not _exists:
                            _c2.execute(
                                "INSERT INTO user_2fa_secrets (user_id, label, secret, created_at) VALUES (?,?,?,?)",
                                (chat_id, label, secret, time.time())
                            )
                            _c2.commit()
                        _c2.close()
                except Exception:
                    pass

                success_txt = (
                    f"🔐 <b>2FA Code ({html.escape(label)})</b>\n\n"
                    f"🔑 <b>Code:</b> <code>{code}</code>\n"
                    f"⏳ <b>Expires in:</b> {remaining_time}s"
                )
                kb = [
                    [{"text": f"📋 Copy {code}", "copy_text": {"text": code}}],
                    [{"text": "🔄 Refresh", "callback_data": f"ref_2fa_{secret}"},
                     {"text": "➕ Add 2FA", "callback_data": "gen_2fa"}],
                    [{"text": "❌ Close", "callback_data": "close_msg", "style": "danger"}]
                ]
                edit_message(chat_id, msg_id_to_edit, render_body_text(success_txt), reply_markup={"inline_keyboard": kb})
                del user_states[chat_id]
                if chat_id in temp_data: del temp_data[chat_id]
            except Exception:
                error_txt = "🔑 <b>Add 2FA Secret</b>\n\nSend your 2FA secret key (or <code>Name | SECRET</code>):\n\n❌ <i>Invalid Secret Key! Try again.</i>"
                cancel_kb = {"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": "cancel_2fa", "style": "danger"}]]}
                edit_message(chat_id, msg_id_to_edit, render_body_text(error_txt), reply_markup=cancel_kb)
            return

        elif state == "wait_for_withdraw_number":
            msg_id_to_edit = temp_data[chat_id].get("msg_id")

            method = temp_data[chat_id]["method"]
            amount = temp_data[chat_id]["amount"]
            number = text.strip()

            req_id = f"W_{str(uuid.uuid4())[:6].upper()}"

            first_name = msg.get("from", {}).get("first_name", "User")
            last_name  = msg.get("from", {}).get("last_name", "")
            # html.escape prevents names with <, >, &, " from breaking Telegram
            # HTML in the admin withdrawal notification messages.
            full_name  = html.escape(f"{first_name} {last_name}".strip())

            auto_w    = bot_settings.get("auto_withdraw", False)
            db_status = "approved" if auto_w else "pending"
            fee       = _wd_fee_for(amount)

            # The withdrawal row is the source of truth.  Persist it before
            # notifying the admin so a restart cannot lose the request.
            try:
                update_balance(chat_id, -amount)
                with db_lock:
                    conn = get_db_conn()
                    cursor = conn.execute(
                        "INSERT INTO withdrawals "
                        "(user_id,amount,method,account,request_id,status,timestamp,fee) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (chat_id, amount, method, number, req_id, db_status, time.time(), fee)
                    )
                    conn.commit()
                    withdrawal_db_id = cursor.lastrowid
                    conn.close()
                pending_withdrawals[req_id] = {
                    "user_id": chat_id,
                    "amount": amount,
                    "method": method,
                    "number": number,
                    "full_name": full_name,
                    "db_id": withdrawal_db_id,
                    "fee": fee,
                }
            except Exception as db_error:
                # Never silently discard a withdrawal or keep the balance
                # deducted when SQLite cannot persist the request.
                try:
                    update_balance(chat_id, amount)
                except Exception:
                    pass
                pending_withdrawals.pop(req_id, None)
                user_states.pop(chat_id, None)
                temp_data.pop(chat_id, None)
                error_text = (
                    "❌ Could not save your withdrawal request.\n"
                    "Your balance was not changed. Please try again."
                )
                print(f"[withdrawal] persist error: {db_error}")
                if msg_id_to_edit:
                    edit_message(
                        chat_id,
                        msg_id_to_edit,
                        render_body_text(error_text),
                        reply_markup=kb if "kb" in locals() else None,
                    )
                else:
                    send_message(chat_id, render_body_text(error_text))
                return

            kb = {"inline_keyboard": [[{"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}]]}
            method_eid        = get_payment_emoji_id(method)
            method_emoji_html = f'<tg-emoji emoji-id="{method_eid}">💳</tg-emoji>'

            if auto_w:
                if pending_withdrawals.get(req_id):
                    del pending_withdrawals[req_id]
                if bot_settings.get("w_group"):
                    admin_msg  = f"🤖 <b>AUTO WITHDRAWAL APPROVED</b>\n\n👤 <b>USER:</b> <a href='tg://user?id={chat_id}'>{full_name}</a>\n💳 <b>AMOUNT:</b> {format_currency(amount)}\n🍏 <b>NUMBER:</b> <code>{number}</code>\n🏦 <b>METHOD:</b> {method}\n\n🧾 <b>REQ ID:</b> {req_id}\n✅ <b>AUTO-APPROVED</b>"
                    admin_msg = admin_msg.replace(f"💳 <b>AMOUNT:</b> {format_currency(amount)}", _wd_amount_lines(amount, fee, "AMOUNT"))
                    send_message(bot_settings["w_group"], render_body_text(admin_msg))
                success_text = f"{PEM['ok']} <b>Withdrawal Approved!</b>\n\n🧾 <b>Req ID:</b> {req_id}\n💰 <b>Amount:</b> {format_currency(amount)}\n{method_emoji_html} <b>Method:</b> {method}\n📱 <b>Number:</b> <code>{number}</code>\n\n⚡ <b>Auto-processed. Payment will be sent shortly.</b>"

            else:
                # Manual approval — send to admin group
                if bot_settings["w_group"]:
                    admin_msg = f"🎙 <b>NEW WITHDRAWAL REQUEST</b>\n\n👤 <b>USER:</b> <a href='tg://user?id={chat_id}'>{full_name}</a>\n💳 <b>WITHDRAWAL:</b> {format_currency(amount)}\n🍏 <b>NUMBER:</b> <code>{number}</code>\n🏦 <b>METHOD:</b> {method}\n\n🧾 <b>REQ ID:</b> {req_id}\n👨‍⚖️ <b>PROCESSED BY ADMIN</b>"
                    admin_msg = admin_msg.replace(f"💳 <b>WITHDRAWAL:</b> {format_currency(amount)}", _wd_amount_lines(amount, fee))
                    kb_admin  = {"inline_keyboard": [[{"text": "APPROVE", "icon_custom_emoji_id": "5352694861990501856", "callback_data": f"wapp_{req_id}", "style": "success"}, {"text": "REJECT", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"wrej_{req_id}", "style": "danger"}], [{"text": "USER INFO", "icon_custom_emoji_id": "5453957997418004470", "callback_data": f"wuinfo_{req_id}", "style": "primary"}]]}
                    send_message(bot_settings["w_group"], render_body_text(admin_msg), reply_markup=kb_admin)
                success_text = f"{PEM['ok']} Your withdrawal request has been submitted!\n\n🧾 <b>Req ID:</b> {req_id}\n💰 <b>Amount:</b> {format_currency(amount)}\n{method_emoji_html} <b>Method:</b> {method}\n📱 <b>Number:</b> <code>{number}</code>"
            
            if fee > 0:
                success_text = success_text.replace(
                    f"💰 <b>Amount:</b> {format_currency(amount)}",
                    f"💰 <b>Amount:</b> {format_currency(amount)}\n💸 <b>Fee:</b> {format_currency(fee)}\n✅ <b>You receive:</b> {format_currency(max(amount - fee, 0.0))}")
            if msg_id_to_edit:
                edit_message(chat_id, msg_id_to_edit, render_body_text(success_text), reply_markup=kb)
            else:
                send_message(chat_id, render_body_text(success_text), reply_markup=kb)
                
            del user_states[chat_id]
            del temp_data[chat_id]
            return

    # --- Regular Commands ---
    if text.startswith("/start"):
        get_user(chat_id)

        # --- PROCESS PENDING REFERRAL ---
        u_data = get_user(chat_id)
        if u_data.get("referred_by") and not u_data.get("ref_paid") and bot_settings.get("refer_on", True):
            inviter = u_data["referred_by"]
            add_referral(inviter, chat_id)
            with db_lock:
                conn = get_db_conn()
                conn.execute("UPDATE users SET ref_paid=1 WHERE user_id=?", (chat_id,))
                conn.commit()
                conn.close()
            if chat_id in user_cache: user_cache[chat_id]["ref_paid"] = 1

        c_msg = bot_settings["custom_messages"].get("start", {})
        raw_txt = c_msg.get("text", f"{PEM['hi']} Welcome!")
        # html.escape prevents names with HTML chars from breaking the Telegram
        # HTML parse mode if the start message template embeds {name} inside tags.
        _first_name = html.escape(_from.get("first_name") or _from.get("username") or "User")
        raw_txt = raw_txt.replace("{name}", _first_name).replace("{bot_name}", BOT_NAME).replace("{bot_username}", BOT_USERNAME)
        txt = render_body_text(raw_txt)
        kb = []
        for b in c_msg.get("buttons", []):
            b_copy = b.copy()
            if "style" not in b_copy: b_copy["style"] = "primary"
            kb.append([b_copy])
        if kb:
            send_message(chat_id, txt, reply_markup={"inline_keyboard": kb})
            send_message(chat_id, render_body_text(f"{PEM['gear']} Navigation Menu:"), reply_markup=main_menu(chat_id))
        else:
            send_message(chat_id, txt, reply_markup=main_menu(chat_id))
            
    elif text in ("TRAFFIC", "Live Traffic", "📊 Live Traffic"):
        rich_html, fb_txt, markup = build_traffic_rich_ui()
        send_rich_message(chat_id, rich_html, fb_txt, reply_markup=markup)

    elif text in ("Stats", "📊 Stats"):
        stats_txt = (
            f"📊 <b>Stats</b>\n"
            f"__________________________\n\n"
            f"📊 <b>Live Traffic Report</b> — <i>OTPs received in the last 10 minutes.</i>\n"
            f"🎉 <b>Leaderboard</b> — <i>today's top OTP receivers.</i>\n"
            f"👥 <b>Top Referrer</b> — <i>who invited the most people today.</i>\n\n"
            f"<i>Pick one below.</i>"
        )
        kb = {"inline_keyboard": [
            [{"text": "📊 Live Traffic Report", "callback_data": "open_traffic_report"}],
            [{"text": "🎉 Leaderboard", "callback_data": "open_leaderboard"}],
            [{"text": "👥 Top Referrer", "callback_data": "open_top_referrer"}]
        ]}
        send_message(chat_id, render_body_text(stats_txt), reply_markup=kb)

    elif text in ("2FA", "🧪 2FA", "2FA Auth", "🛡 2FA Auth"):
        with db_lock:
            _c2 = get_db_conn()
            rows_2fa = _c2.execute(
                "SELECT id, label, secret FROM user_2fa_secrets WHERE user_id=? ORDER BY id DESC",
                (chat_id,)
            ).fetchall()
            _c2.close()
        if not rows_2fa:
            send_message(
                chat_id,
                render_body_text("You have no 2FA secrets saved."),
                reply_markup={"inline_keyboard": [[{"text": "➕ Add 2FA", "callback_data": "gen_2fa"}]]}
            )
        else:
            rem = 30 - (int(time.time()) % 30)
            lines = [f"🔐 <b>Saved 2FA Codes</b> (⏳ {rem}s)\n"]
            kb = []
            for r in rows_2fa:
                try:
                    c_now = pyotp.TOTP(r["secret"]).now()
                except Exception:
                    c_now = "ERROR"
                lines.append(f"• <b>{html.escape(str(r['label'] or '2FA Key'))}:</b> <code>{c_now}</code>")
                kb.append([
                    {"text": f"📋 {r['label']}: {c_now}", "copy_text": {"text": c_now}},
                    {"text": "🗑", "callback_data": f"del_2fa_{r['id']}", "style": "danger"}
                ])
            kb.append([{"text": "🔄 Refresh", "callback_data": "refresh_all_2fa"},
                       {"text": "➕ Add 2FA", "callback_data": "gen_2fa"}])
            send_message(chat_id, render_body_text("\n".join(lines)), reply_markup={"inline_keyboard": kb})

    elif text == "Refer" and bot_settings.get("refer_on", True):
        ref_link = f"https://t.me/{BOT_USERNAME}?start=ref{chat_id}"
        refs = get_user(chat_id).get("total_refers", 0)

        txt = (
            f"🔗 <b>Your referral link</b>\n"
            f"<code>{ref_link}</code>\n\n"
            f"• Referrals: <b>{refs}</b>\n"
            f"• Commission: <b>{format_currency(bot_settings.get('ref_commission', 0.0))}</b> / OTP"
        )

        kb = [
            [{"text": "🚀 Copy Refer Link", "copy_text": {"text": ref_link}}],
            [{"text": "❌ Close", "callback_data": "close_msg", "style": "danger"}]
        ]
        send_message(chat_id, render_body_text(txt), reply_markup={"inline_keyboard": kb})

    elif text in ("Withdraw", "WITHDRAWAL", "💸 Withdraw") or text.split("@")[0].strip().lower() == "/methods":
        if not bot_settings["withdraw_on"]:
            send_message(chat_id, render_body_text(f"{PEM['no']} Withdrawals are currently disabled."))
            return
        
        u_data = get_user(chat_id)
        bal = u_data.get('balance', 0.0)
        min_w = bot_settings['min_withdraw']
        txt = render_body_text(
            f"💸 <b>Withdrawal</b>\n\n"
            f"💰 <b>Balance:</b> {format_currency(bal)}\n\n"
            f"Select a method below. Each method may have its own minimum:"
        )
        
        kb = []
        for m in bot_settings["w_methods"]:
            m_str = m.strip()
            m_name = m_str.split(":", 1)[0].strip() if ":" in m_str else m_str
            try:
                m_min = parse_currency_input(m_str.split(":", 1)[1].strip()) if ":" in m_str else min_w
            except Exception:
                m_min = min_w
            emoji_id = get_payment_emoji_id(m_name)
            kb.append([{"text": f"{m_name} min {format_currency(m_min)}", "icon_custom_emoji_id": emoji_id, "callback_data": f"sel_wm_{m_name}"}])
        
        kb.append([{"text": "❌ Cancel", "callback_data": "close_msg", "style": "danger"}])
        send_message(chat_id, txt, reply_markup={"inline_keyboard": kb})

    elif text in ("Balance", "PROFILE", "💰 Balance"):
        rich_html, fb_txt, markup = build_wallet_rich_ui(chat_id)
        send_rich_message(chat_id, rich_html, fb_txt, reply_markup=markup)

    elif text in ("LEADERBOARD", "Leaderboard", "🏆 Leaderboard"):
        rich_html, fb_txt, markup = build_leaderboard_rich_ui("today")
        send_rich_message(chat_id, rich_html, fb_txt, reply_markup=markup)

    elif text in ("Admin Panel", "⚙️ Admin Panel") and is_admin(chat_id):
        send_message(chat_id, get_admin_text(), reply_markup=admin_panel_keyboard())

    elif text in ("Get Number", "GET NUMBER", "📞 Get Number", "➡️ Get Number"):
        local_srvs = set([b["service"] for b in number_batches.values() if b["numbers"]])
        voltx_srvs  = set(bot_settings.get("voltx_services", {}).keys())
        stex_srvs   = set(bot_settings.get("stex_services",  {}).keys())
        ivasms_srvs = set(bot_settings.get("ivasms_services", {}).keys())
        mk_srvs     = set(bot_settings.get("mknetwork_services", {}).keys())
        all_services = local_srvs.union(voltx_srvs).union(stex_srvs).union(ivasms_srvs).union(mk_srvs)
        # Hide services where every country is locked
        all_services = {s for s in all_services if _service_visible_to_users(s)}

        if not all_services:
            send_message(chat_id, render_body_text(f"{PEM['no']} No numbers or services available!"))
        else:
            txt = render_body_text("⚙️ Select a service below:")
            kb = []
            for s in sorted(all_services):
                s_stock = sum(len(b["numbers"]) for b in number_batches.values() if b.get("service") == s and b.get("numbers"))
                s_disp = _svc_display_name(s)
                lbl = f"{s_disp} ({s_stock:,})" if s_stock > 0 else s_disp
                kb.append([_svc_btn(s, f"g_s_{s}", "primary", label_override=lbl)])
            send_message(chat_id, txt, reply_markup={"inline_keyboard": kb})

    elif text in ("Support", "SUPPORT", "🚨 Support", "👍 Support"):
        _send_support_card(chat_id)
        user_states[chat_id] = "wait_for_support_msg"

    elif text.strip().upper() in ("BULK NUMBER", "📁 BULK NUMBER", "💎 BULK NUMBER") or text.split("@")[0].strip().lower() == "/bulk":
        if not bot_settings.get("bulk_enabled", True):
            send_message(chat_id, render_body_text("🚫 <b>Bulk Number system is currently disabled by admin.</b>"))
        else:
            b_txt, b_kb = _build_bulk_service_ui()
            send_message(chat_id, b_txt, reply_markup=b_kb)

    # Native Telegram swipe-reply from an admin to a forwarded support ticket
    elif is_admin(chat_id) and isinstance(msg.get("reply_to_message"), dict):
        _rep_mid = msg["reply_to_message"].get("message_id")
        with _support_ticket_lock:
            _rep_uid = _support_ticket_map.get((chat_id, _rep_mid))
        if _rep_uid:
            _sup_send_admin_reply_to_user(chat_id, _rep_uid, msg)


def _resolve_support_url() -> str:
    """Return a valid Telegram URL to message the Owner / Support admin directly."""
    sup = (bot_settings.get("support_link", "") or "").strip()
    if sup.lower().rstrip("/") in ("", "https://t.me/your_support", "http://t.me/your_support", "@your_support"):
        return f"tg://user?id={OWNER_ID}"
    if sup.startswith(("https://", "http://", "tg://")):
        return sup
    if sup.startswith("@") and len(sup) > 1:
        return f"https://t.me/{sup[1:].strip('/')}"
    if sup and " " not in sup and "." not in sup:
        return f"https://t.me/{sup.strip('/')}"
    return f"tg://user?id={OWNER_ID}"


def _build_support_card_payload():
    """Build the screenshot-matched Support message & OWNERS button (without EM)."""
    sup_url = _resolve_support_url()
    badge_html = '<tg-emoji emoji-id="5352694861990501856">✅</tg-emoji>'
    phone_html = '<tg-emoji emoji-id="5334998226636390258">📞</tg-emoji>'
    txt = render_body_text(
        f"{badge_html} <b>OWNERS</b>\n\n"
        f"{phone_html} For any support. please\n"
        f"message us now. Thank you!\n\n"
        f"⬇️ Always Active 👽"
    )
    kb = {
        "inline_keyboard": [[
            {
                "text": "OWNERS",
                "icon_custom_emoji_id": "5336983442125001376",
                "_fallback_emoji": "🕓",
                "url": sup_url,
                "style": "primary",
            }
        ]]
    }
    return txt, kb


def _send_support_card(chat_id):
    txt, kb = _build_support_card_payload()
    send_message(chat_id, txt, reply_markup=kb)


def _sup_admin_ids():
    ids = []
    for raw in [OWNER_ID] + list(bot_settings.get("admins", [])):
        try:
            aid = int(raw)
            if aid not in ids:
                ids.append(aid)
        except Exception:
            pass
    return ids


def _sup_forward_user_msg_to_admins(user_id, msg, sender_info):
    """Forward a user's in-bot support message (text or media) directly to all admins."""
    fname = html.escape(str((sender_info or {}).get("first_name") or "User"))
    uname = str((sender_info or {}).get("username") or "").strip()
    uname_part = f" (@{html.escape(uname)})" if uname else ""
    msg_text = (msg.get("text") or msg.get("caption") or "").strip()
    has_media = any(k in msg for k in ("photo", "document", "video", "voice", "audio", "sticker", "animation"))

    header = (
        f"📩 <b>New Support Message</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>User:</b> {fname}{uname_part}\n"
        f"🆔 <b>ID:</b> <code>{user_id}</code>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
    )
    body = html.escape(msg_text) if msg_text else "<i>(Media message attached below)</i>"
    reply_kb = {
        "inline_keyboard": [[
            {
                "text": "Reply",
                "icon_custom_emoji_id": "5337302974806922068",
                "callback_data": f"sup_reply_{user_id}",
                "style": "primary",
            }
        ]]
    }

    sent_any = False
    for aid in _sup_admin_ids():
        try:
            r = send_message(aid, render_body_text(header + body), reply_markup=reply_kb)
            if isinstance(r, dict) and r.get("ok"):
                sent_any = True
                mid = (r.get("result") or {}).get("message_id")
                if mid:
                    with _support_ticket_lock:
                        _support_ticket_map[(aid, mid)] = user_id
                        if len(_support_ticket_map) > 500:
                            _support_ticket_map.pop(next(iter(_support_ticket_map)))
            if has_media:
                cr = api_call("copyMessage", {"chat_id": aid, "from_chat_id": user_id, "message_id": msg["message_id"]})
                if isinstance(cr, dict) and cr.get("ok"):
                    sent_any = True
                    cmid = (cr.get("result") or {}).get("message_id")
                    if cmid:
                        with _support_ticket_lock:
                            _support_ticket_map[(aid, cmid)] = user_id
        except Exception:
            pass

    if sent_any:
        send_message(
            user_id,
            render_body_text(
                f"{PEM['ok']} <b>Message sent to Support!</b>\n"
                f"Our admin will reply to you here shortly."
            ),
        )
    else:
        send_message(user_id, render_body_text(f"{PEM['warn']} Could not deliver your message right now. Please tap <b>OWNERS</b> above."))


def _sup_send_admin_reply_to_user(admin_id, target_uid, msg):
    """Send an admin's support reply (text or media) directly back to the user."""
    rep_text = (msg.get("text") or msg.get("caption") or "").strip()
    has_media = any(k in msg for k in ("photo", "document", "video", "voice", "audio", "sticker", "animation"))
    sup_url = _resolve_support_url()
    user_kb = {
        "inline_keyboard": [
            [
                {"text": "Reply Back", "icon_custom_emoji_id": "5337302974806922068", "callback_data": "sup_user_reply", "style": "success"},
                {"text": "OWNERS", "icon_custom_emoji_id": "5336983442125001376", "url": sup_url, "style": "primary"},
            ]
        ]
    }
    try:
        if has_media:
            api_call("copyMessage", {"chat_id": target_uid, "from_chat_id": admin_id, "message_id": msg["message_id"]})
            ok_r = send_message(
                target_uid,
                render_body_text(f"{PEM['msg']} <b>Support Admin Reply</b>" + (f"\n\n{html.escape(rep_text)}" if rep_text else "")),
                reply_markup=user_kb,
            )
        else:
            ok_r = send_message(
                target_uid,
                render_body_text(f"{PEM['msg']} <b>Support Admin Reply</b>\n━━━━━━━━━━━━━━━━━━\n{html.escape(rep_text)}"),
                reply_markup=user_kb,
            )
        if isinstance(ok_r, dict) and ok_r.get("ok"):
            send_message(admin_id, render_body_text(f"{PEM['ok']} <b>Reply sent</b> to user <code>{target_uid}</code>!"))
        else:
            send_message(admin_id, render_body_text(f"{PEM['no']} Could not deliver reply to <code>{target_uid}</code> (user may have blocked the bot)."))
    except Exception as _se:
        send_message(admin_id, render_body_text(f"{PEM['no']} Failed to send reply: <code>{html.escape(str(_se))}</code>"))

def expire_previous_number(chat_id, current_msg_id=None, return_to_stock=False):
    if chat_id in user_active_sessions:
        prev_data = user_active_sessions[chat_id]
        prev_msg_id = prev_data["msg_id"]
        nums = prev_data["nums"]

        # Return numbers back to stock if requested (auto-expiry only; skip API numbers)
        if return_to_stock and nums and not prev_data.get("api_source"):
            service = prev_data.get("service", "")
            country = prev_data.get("country", "")
            if service and country:
                try:
                    b_id = _fs_batch_id(service, country)
                    with number_batches_lock:
                        if b_id not in number_batches:
                            number_batches[b_id] = {"filename": "restocked_expired.txt", "service": service, "country": country, "numbers": []}
                        for num in nums:
                            number_batches[b_id]["numbers"].append({"num": num, "shares": 0, "used_by": []})
                    _fs_sync_batch(b_id)
                    print(f"[expiry] Returned {len(nums)} number(s) to stock for {service}/{country} (user {chat_id})")
                except Exception as ex:
                    print(f"[expiry] Stock return error: {ex}")

        if not return_to_stock:
            _record_released_numbers(chat_id, nums, prev_data.get("service"), prev_data.get("country"))

        save_db()

        # Only show "Number Expired" on a DIFFERENT old message — run Telegram edit async so Get Number never waits!
        if current_msg_id is None or prev_msg_id != current_msg_id:
            kb = [[{"text": "Number Expired ⏰", "icon_custom_emoji_id": "5336997731481193790", "callback_data": "ignore", "style": "danger"}]]
            def _edit_expired(cid=chat_id, mid=prev_msg_id, markup={"inline_keyboard": kb}):
                try:
                    edit_message(cid, mid, render_body_text("⏰ <b>Number Expired</b>"), reply_markup=markup)
                except Exception:
                    pass
            threading.Thread(target=_edit_expired, daemon=True).start()
        del user_active_sessions[chat_id]

def _evict_number_from_other_sessions(nums: list, new_owner_id: int):
    """
    Remove given numbers from every active session that does NOT belong to
    new_owner_id.  Called right before assigning numbers to a new user so the
    same number can never live in two sessions simultaneously.
    """
    clean_new = [
        str(n).replace("+", "").replace(" ", "").replace("-", "").strip()
        for n in nums
    ]
    to_edit = []
    for uid in list(user_active_sessions.keys()):
        if uid == new_owner_id:
            continue
        sess = user_active_sessions.get(uid)
        if not sess:
            continue
        remaining = []
        evicted   = False
        for sn in sess.get("nums", []):
            sn_clean = str(sn).replace("+", "").replace(" ", "").replace("-", "").strip()
            if any(_numbers_match(sn_clean, cn) for cn in clean_new):
                evicted = True          # drop this number
            else:
                remaining.append(sn)
        if evicted:
            if remaining:
                user_active_sessions[uid]["nums"] = remaining
            else:
                prev_mid = sess.get("msg_id")
                if prev_mid:
                    to_edit.append((uid, prev_mid))
                user_active_sessions.pop(uid, None)
    if to_edit:
        def _notify_evicted(items=to_edit):
            kb = {"inline_keyboard": [[
                {"text": "Number Expired ⏰",
                 "icon_custom_emoji_id": "5336997731481193790",
                 "callback_data": "ignore", "style": "danger"}
            ]]}
            for u, mid in items:
                try:
                    edit_message(u, mid, render_body_text("⏰ <b>Number Expired</b>"), reply_markup=kb)
                except Exception:
                    pass
        threading.Thread(target=_notify_evicted, daemon=True).start()

# ==========================================
# Callback Query Handler
# ==========================================
def _withdrawal_history_keyboard(page, total_pages):
    """Build a Telegram-safe premium history keyboard.

    Custom-emoji document IDs are intentionally not sent here. Telegram can
    reject an otherwise valid keyboard with DOCUMENT_INVALID when a custom
    emoji document is unavailable to this bot. Unicode icons provide the
    visual treatment while the supported button styles provide the colors.
    """
    nav = []
    if page > 0:
        nav.append({
            "text": "Prev",
            "callback_data": f"wh_page_{page - 1}",
            "style": "primary",
        })
    nav.append({
        "text": f"{page + 1}/{total_pages}",
        "callback_data": "wh_noop",
        "style": "primary",
    })
    if page < total_pages - 1:
        nav.append({
            "text": "Next",
            "callback_data": f"wh_page_{page + 1}",
            "style": "primary",
        })
    return {
        "inline_keyboard": [
            nav,
            [
                {
                    "text": "Refresh",
                    "callback_data": f"wh_page_{page}",
                    "style": "success",
                },
                {
                    "text": "Back",
                    "callback_data": "lb_main",
                    "style": "danger",
                },
            ],
        ]
    }


def _withdrawal_history_text(page):
    """Read and render one withdrawal-history page from SQLite.

    The query is deliberately bounded to ten rows.  The database lock is held
    only while SQLite is being read, never while formatting or calling
    Telegram.
    """
    page_size = 10
    max_records = 50
    with db_lock:
        conn = get_db_conn()
        try:
            total_row = conn.execute("SELECT COUNT(*) FROM withdrawals").fetchone()
            total = int(total_row[0]) if total_row else 0
            shown_total = min(total, max_records)
            total_pages = max(1, (shown_total + page_size - 1) // page_size)
            page = max(0, min(int(page), total_pages - 1))
            rows = conn.execute(
                """
                SELECT w.user_id, w.amount, w.status, u.username, u.first_name, COALESCE(w.fee, 0)
                FROM withdrawals AS w
                LEFT JOIN users AS u ON u.user_id = w.user_id
                ORDER BY w.timestamp DESC, w.id DESC
                LIMIT ? OFFSET ?
                """,
                (page_size, page * page_size),
            ).fetchall()
            status_rows = conn.execute(
                """
                SELECT LOWER(COALESCE(status, 'pending')), COUNT(*)
                FROM withdrawals
                GROUP BY LOWER(COALESCE(status, 'pending'))
                """
            ).fetchall()
        finally:
            conn.close()

    status_counts = {
        str(status).strip().lower(): int(count)
        for status, count in status_rows
    }
    approved_count = sum(
        status_counts.get(status, 0)
        for status in ("approved", "success", "paid")
    )
    rejected_count = sum(
        status_counts.get(status, 0)
        for status in ("rejected", "reject", "failed")
    )
    pending_count = max(0, total - approved_count - rejected_count)

    # These premium emoji IDs are already part of the bot's verified emoji
    # registry and are used elsewhere successfully.  Do not use arbitrary
    # uploaded document IDs here: Telegram may return DOCUMENT_INVALID.
    premium_header = PEM["admin"]
    premium_calendar = (
        f'<tg-emoji emoji-id="{GLOBAL_BODY_EMOJIS["📅"]}">📅</tg-emoji>'
    )
    premium_amount = PEM["money"]
    premium_approved = PEM["ok"]
    premium_pending = (
        f'<tg-emoji emoji-id="{GLOBAL_BODY_EMOJIS["⌛"]}">⌛</tg-emoji>'
    )
    premium_rejected = PEM["no"]

    lines = []
    for number, row in enumerate(rows, start=page * page_size + 1):
        user_id, amount, status, username, first_name, _fee = row
        if username:
            name = f"@{username}"
        elif first_name:
            name = str(first_name)
        else:
            name = f"User_{user_id}"

        normalized_status = str(status or "pending").strip().lower()
        status_icon = (
            premium_approved
            if normalized_status in {"approved", "success", "paid"}
            else premium_rejected
            if normalized_status in {"rejected", "reject", "failed"}
            else premium_pending
        )
        lines.append(
            f"<b>{number:02d}</b> "
            f"<a href=\"tg://user?id={html.escape(str(user_id))}\">"
            f"{html.escape(name)}</a> | "
            f"{premium_amount} "
            + (f"<b>{html.escape(format_currency(max(amount - _fee, 0.0)))}</b> "
               f"<i>(req {html.escape(format_currency(amount))})</i>"
               if _fee and _fee > 0 else
               f"<b>{html.escape(format_currency(amount))}</b>")
            + f" | {status_icon}"
        )

    body = "\n".join(lines) if lines else "<i>No withdrawal records found.</i>"
    return (
        f"{premium_header} <b>WITHDRAWAL HISTORY</b>\n"
        f"{premium_calendar} "
        f"<i>Page {page + 1}/{total_pages} · {shown_total} of {total} shown</i>\n"
        f"{premium_approved} {approved_count}  "
        f"{premium_pending} {pending_count}  "
        f"{premium_rejected} {rejected_count}\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{body}"
    ), page, total_pages


def _handle_withdrawal_history_callback(call):
    """Standalone callback handler for every wh_page_* button."""
    callback_id = call.get("id")
    message = call.get("message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    message_id = message.get("message_id")
    back_keyboard = {
        "inline_keyboard": [[{
            "text": "Back",
            "callback_data": "lb_main",
            "style": "danger",
        }]]
    }

    if chat_id is None or message_id is None:
        print("[withdrawal-history] malformed callback: missing chat/message id")
        return

    try:
        if not is_admin(chat_id):
            _edit_or_send(
                chat_id, message_id, "🚫 Admins only!",
                reply_markup=back_keyboard, parse_mode="HTML",
            )
            return

        raw_page = str(call.get("data", "")).removeprefix("wh_page_")
        try:
            requested_page = int(raw_page)
        except (TypeError, ValueError):
            requested_page = 0

        text, page, total_pages = _withdrawal_history_text(requested_page)
        keyboard = _withdrawal_history_keyboard(page, total_pages)
        # Keep pagination in the same message.  This is the expected Telegram
        # menu interaction: Next/Prev replaces only the current page.
        result = edit_message(
            chat_id,
            message_id,
            text,
            reply_markup=keyboard,
            parse_mode="HTML",
        )
        if not result.get("ok"):
            # A deleted/stale message cannot be edited.  Do not lose the
            # history page in that edge case.
            print(
                f"[withdrawal-history] edit failed, using fallback: "
                f"{result.get('description', 'unknown')}"
            )
            result = send_message(
                chat_id,
                text,
                reply_markup=keyboard,
                parse_mode="HTML",
            )
        if not result.get("ok"):
            print(
                f"[withdrawal-history] Telegram response failed: "
                f"{result.get('description', 'unknown')}"
            )
    except Exception as exc:
        print(f"[withdrawal-history] failed chat={chat_id}: {exc}")
        traceback.print_exc()
        result = send_message(
            chat_id,
            "⚠️ Withdrawal history could not be loaded. Please press Refresh.",
            reply_markup=back_keyboard,
            parse_mode="HTML",
        )
        if not result.get("ok"):
            print(
                f"[withdrawal-history] error response failed: "
                f"{result.get('description', 'unknown')}"
            )
    finally:
        # The common callback entry point acknowledges the callback immediately
        # before routing here.  This final answer is intentionally omitted to
        # avoid duplicate callback responses.
        pass


_FAST_ACK_EXACT = {
    "get_number", "bulk_home", "open_traffic_report", "open_leaderboard",
    "open_top_referrer", "system_settings", "back_to_admin", "num_mgmt",
    "view_stock", "database_management", "manage_panels", "open_settings",
    "manage_emojis", "user_management", "manage_admins", "manage_fj",
    "manage_otp_groups", "dxa_control", "voltx_control", "stex_control",
    "ivasms_control", "mknetwork_control", "close_msg", "cancel_state",
    "profile_withdraw", "refresh_all_2fa", "gen_2fa",
    "back_to_wallet", "wallet_refer", "set_wallet_menu",
    "set_wallet_bkash", "set_wallet_polygon",
}
_FAST_ACK_PREFIXES = ("g_s_", "bulk_svc_", "bulk_cnt_", "bulk_cust_")

def handle_callback(call):
    if call.get("id") == "internal":
        _handle_callback_inner(call)
        return
    _tl.cb_answered = False
    cid = call.get("id")
    cb_data = str(call.get("data") or "")
    # Immediately clear Telegram's loading spinner in background on warm keep-alive pool
    if cid and (cb_data in _FAST_ACK_EXACT or cb_data.startswith(_FAST_ACK_PREFIXES)):
        _tl.cb_answered = True
        _bg_tg_submit(api_call, "answerCallbackQuery", {"callback_query_id": cid}, 1, 4)
    try:
        _handle_callback_inner(call)
    finally:
        if not getattr(_tl, "cb_answered", False):
            if cid and cid != "internal":
                _bg_tg_submit(api_call, "answerCallbackQuery", {"callback_query_id": cid}, 1, 4)

def _handle_callback_inner(call):
    global total_assigned_stats, voltx_assigned_numbers, stex_assigned_numbers, ivasms_assigned_numbers, mknetwork_assigned_numbers

    chat_id = call["message"]["chat"]["id"]
    chat_type = call["message"]["chat"].get("type", "private")
    data = call.get("data", "")
    msg_id = call["message"]["message_id"]

    _from = call.get("from", {})
    if _from:
        register_user_local(chat_id, username=_from.get("username"), first_name=_from.get("first_name"))

    if call.get("id") != "internal" and _is_duplicate_callback(chat_id, data, msg_id):
        return

    # Withdrawal history has its own fail-safe path.  Route it after the
    # shared registration/debounce steps, but before force-join and the
    # generic menu logic so unrelated handlers cannot swallow this button.
    if data.startswith("wh_page_"):
        _handle_withdrawal_history_callback(call)
        return

    if chat_type != "private" and not (data.startswith("wapp_") or data.startswith("wrej_") or data.startswith("wuinfo_") or data.startswith("ouinfo_")):
        return

    if chat_type == "private":
        if is_user_banned(chat_id):
            answer_callback(call["id"], "🚫 You are banned from using this bot!", show_alert=True)
            return

        if bot_settings.get("maintenance_mode") and not is_admin(chat_id):
            answer_callback(call["id"], "🚧 Bot is under maintenance! Please check back later.", show_alert=True)
            return

        if not check_force_join(chat_id) and data != "check_fj":
            send_force_join_msg(chat_id)
            return

    # [admin-tools] all "at_*" callbacks are admin-only
    if data.startswith("at_"):
        if is_admin(chat_id):
            _at_handle_callback(call, chat_id, msg_id, data)
        return

    if data == "check_fj":
        # Always clear the FJ cache for this user before re-checking so a
        # fresh getChatMember API call is made. Without this, the cached
        # False result (120 s TTL) is returned even after the user joins,
        # causing "You haven't joined all channels yet!" no matter what.
        _fj_cache.pop(chat_id, None)
        if check_force_join(chat_id):
            delete_message(chat_id, msg_id)
            send_message(chat_id, render_body_text(f"{PEM['ok']} Thanks for joining! You can now use the bot."), reply_markup=main_menu(chat_id))
            
            # --- PROCESS PENDING REFERRAL ---
            u_data = get_user(chat_id)
            if u_data.get("referred_by") and not u_data.get("ref_paid") and bot_settings.get("refer_on", True):
                inviter = u_data["referred_by"]
                add_referral(inviter, chat_id)
                with db_lock:
                    conn = get_db_conn()
                    conn.execute("UPDATE users SET ref_paid=1 WHERE user_id=?", (chat_id,))
                    conn.commit()
                    conn.close()
                if chat_id in user_cache: user_cache[chat_id]["ref_paid"] = 1
        else:
            answer_callback(call["id"], "❌ You haven't joined all channels yet!", show_alert=True)
        return

    if data == "close_msg":
        delete_message(chat_id, msg_id)
        
    elif data == "cancel_state":
        if chat_id in user_states: del user_states[chat_id]
        if chat_id in temp_data: del temp_data[chat_id]
        delete_message(chat_id, msg_id)

    elif data == "skip_country_suffix":
        if chat_id not in temp_data:
            answer_callback(call["id"], "⚠️ Session expired. Please upload again.", show_alert=True)
            return
        # No suffix — merge with existing batch; proceed to OTP price
        service = temp_data[chat_id].get("service", "")
        _ck_merge = temp_data[chat_id].get("auto_country_key", "")
        user_states[chat_id] = "wait_for_otp_price"
        default_rate = _get_batch_price(service, _ck_merge)
        price_kb = {"inline_keyboard": [
            [{"text": f"⏭ Skip (Default: {format_currency(default_rate)})", "callback_data": "skip_otp_price", "style": "success"}],
            [{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "cancel_state", "style": "danger"}]
        ]}
        edit_message(chat_id, msg_id, render_body_text(
            f"💰 <b>OTP Price for {service}</b>\n\n"
            f"Enter OTP reward per code (e.g. <code>0.5</code>)\n"
            f"Or tap <b>Skip</b> to use default rate (<b>{format_currency(default_rate)}</b>)"
        ), reply_markup=price_kb)
        answer_callback(call["id"])

    elif data == "skip_upd_country_suffix":
        if chat_id not in temp_data:
            answer_callback(call["id"], "⚠️ Session expired. Please upload again.", show_alert=True)
            return
        # No suffix — merge with existing batch; proceed to OTP price
        service = temp_data[chat_id].get("upd_service", "")
        _ck_upd_merge = temp_data[chat_id].get("upd_country", "")
        user_states[chat_id] = "wait_for_upd_price"
        default_rate = _get_batch_price(service, _ck_upd_merge)
        price_kb = {"inline_keyboard": [
            [{"text": f"⏭ Skip (Default: {format_currency(default_rate)})", "callback_data": "skip_upd_price", "style": "success"}],
            [{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "cancel_state", "style": "danger"}]
        ]}
        edit_message(chat_id, msg_id, render_body_text(
            f"💰 <b>OTP Price for {service}</b>\n\n"
            f"Enter OTP reward per code (e.g. <code>0.5</code>)\n"
            f"Or tap <b>Skip</b> to use current rate (<b>{format_currency(default_rate)}</b>)"
        ), reply_markup=price_kb)
        answer_callback(call["id"])

    elif data == "bk_now":
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        _bgrp = bot_settings.get("backup_group")
        if not _bgrp:
            answer_callback(call["id"], "Set BACKUP GROUP first.", show_alert=True)
            return
        if _backup_running.is_set():
            answer_callback(call["id"], "A backup is already running…", show_alert=True)
            return
        _backup_running.set()
        answer_callback(call["id"], "⏳ Sending backup to the group…")
        threading.Thread(target=_auto_backup_job, args=(_bgrp, "MANUAL", chat_id), daemon=True, name="manual-backup").start()

    elif data in ("otpd_stats", "otpd_zero_toggle"):
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        if data == "otpd_zero_toggle":
            bot_settings["skip_zero_payout"] = not bot_settings.get("skip_zero_payout", True)
            save_db()
        _t, _k = _otpd_view()
        edit_message(chat_id, msg_id, render_body_text(_t), reply_markup=_k)

    elif data.startswith("lot_"):
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        user_states.pop(chat_id, None); temp_data.pop(chat_id, None)
        if data == "lot_list":
            _t, _k = _lot_list_view()
            edit_message(chat_id, msg_id, render_body_text(_t), reply_markup=_k)
            return
        _m = re.match(r"lot_(view|sethide|setshow|hidenow|shownow|clear|delask|delyes)_(\w+)$", data)
        _lot = _lot_find(_m.group(2)) if _m else None
        if not _lot:
            answer_callback(call["id"], "❌ Lot not found.", show_alert=True)
            _t, _k = _lot_list_view()
            edit_message(chat_id, msg_id, render_body_text(_t), reply_markup=_k)
            return
        _act = _m.group(1)
        _cancel = {"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"lot_view_{_lot['id']}", "style": "danger"}]]}
        _fmts = ("Send the time (BDT):\n• <code>30m</code> / <code>6h</code> / <code>1d</code> — after that much time from now\n"
                 "• <code>18:30</code> or <code>6:30pm</code> — next time it is that hour\n• <code>25/12 18:30</code> — exact date")
        if _act == "sethide":
            if _lot.get("state") == "hidden":
                answer_callback(call["id"], "Lot is already hidden. Use SHOW AT.", show_alert=True)
                return
            user_states[chat_id] = "wait_for_lot_hide"
            temp_data[chat_id] = {"lot_id": _lot["id"], "msg_id": msg_id}
            edit_message(chat_id, msg_id, render_body_text(f"⏳ <b>HIDE AFTER</b> · {_lot_label(_lot)}\n\nHow long should these numbers stay visible?\n{_fmts}"), reply_markup=_cancel)
        elif _act == "setshow":
            user_states[chat_id] = "wait_for_lot_show"
            temp_data[chat_id] = {"lot_id": _lot["id"], "msg_id": msg_id}
            edit_message(chat_id, msg_id, render_body_text(f"👁 <b>SHOW AT</b> · {_lot_label(_lot)}\n\nWhen should the hidden numbers become visible again?\n{_fmts}"), reply_markup=_cancel)
        elif _act == "delask":
            _tot, _ins, _hid = _lot_counts(_lot)
            edit_message(chat_id, msg_id, render_body_text(f"🗑 <b>Delete this lot?</b>\n{_lot_label(_lot)}\n\n{_ins} in stock + {_hid} hidden numbers will be removed."),
                reply_markup={"inline_keyboard": [[
                    {"text": "Yes, Delete", "callback_data": f"lot_delyes_{_lot['id']}", "style": "danger"},
                    {"text": "No", "callback_data": f"lot_view_{_lot['id']}", "style": "success"}]]})
        elif _act == "delyes":
            with _sched_lock:
                _lot_purge(_lot)
                bot_settings["number_lots"] = [l for l in _lots() if l.get("id") != _lot["id"]]
                save_db()
            answer_callback(call["id"], "✅ Lot deleted.", show_alert=True)
            _t, _k = _lot_list_view()
            edit_message(chat_id, msg_id, render_body_text(_t), reply_markup=_k)
        else:
            if _act == "hidenow":
                with _sched_lock:
                    _n = _lot_hide(_lot); _lot["hide_at"] = None; save_db()
                answer_callback(call["id"], f"🔴 Hidden {_n} numbers.", show_alert=True)
            elif _act == "shownow":
                with _sched_lock:
                    _n = _lot_show(_lot); _lot["show_at"] = None; save_db()
                answer_callback(call["id"], f"🟢 {_n} numbers visible again.", show_alert=True)
            elif _act == "clear":
                with _sched_lock:
                    _lot["hide_at"] = None; _lot["show_at"] = None; save_db()
                answer_callback(call["id"], "Timers cleared.", show_alert=True)
            _t, _k = _lot_view(_lot)
            edit_message(chat_id, msg_id, render_body_text(_t), reply_markup=_k)

    elif data.startswith(("sch_now_", "sch_later_", "sch_cancel_", "sch_del_")) or data == "sch_list":
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        if data == "sch_list":
            _t, _k = _sched_list_view()
            edit_message(chat_id, msg_id, render_body_text(_t), reply_markup=_k)
        elif data.startswith("sch_del_"):
            _jid = data.replace("sch_del_", "")
            with _sched_lock:
                _before = len(bot_settings.get("scheduled_uploads", []))
                bot_settings["scheduled_uploads"] = [j for j in bot_settings.get("scheduled_uploads", []) if j.get("id") != _jid]
                _removed = _before - len(bot_settings["scheduled_uploads"])
                save_db()
            answer_callback(call["id"], "✅ Schedule cancelled." if _removed else "Already gone.", show_alert=True)
            _t, _k = _sched_list_view()
            edit_message(chat_id, msg_id, render_body_text(_t), reply_markup=_k)
        elif data.startswith("sch_cancel_"):
            _sched_pending.pop(data.replace("sch_cancel_", ""), None)
            user_states.pop(chat_id, None); temp_data.pop(chat_id, None)
            edit_message(chat_id, msg_id, render_body_text("❌ Cancelled. Numbers were not added."))
        elif data.startswith("sch_now_"):
            _p = _sched_pending.pop(data.replace("sch_now_", ""), None)
            if not _p:
                answer_callback(call["id"], "⚠️ Session expired. Please upload again.", show_alert=True)
                return
            temp_data[chat_id] = dict(_p["td"], _sched_done=True)
            edit_message(chat_id, msg_id, render_body_text("⏳ Adding numbers…"))
            if _p["kind"] == "upd":
                _finalize_update_number_upload(chat_id)
            else:
                _finalize_number_upload(chat_id)
        else:  # sch_later_
            _tok = data.replace("sch_later_", "")
            if _tok not in _sched_pending:
                answer_callback(call["id"], "⚠️ Session expired. Please upload again.", show_alert=True)
                return
            user_states[chat_id] = "wait_for_sched_time"
            temp_data[chat_id] = {"sched_token": _tok, "msg_id": msg_id}
            edit_message(chat_id, msg_id, render_body_text(
                "⏰ <b>Schedule numbers</b>\n\nSend when to add them (BDT):\n"
                "• <code>30m</code> / <code>2h</code> / <code>1d</code> — after that much time\n"
                "• <code>18:30</code> or <code>6:30pm</code> — next time it is that hour\n"
                "• <code>25/12 18:30</code> — exact date"),
                reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"sch_cancel_{_tok}", "style": "danger"}]]})

    elif data == "skip_otp_price":
        if chat_id not in temp_data or "service" not in temp_data.get(chat_id, {}):
            answer_callback(call["id"], "⚠️ Session expired. Please upload again.", show_alert=True)
            return
        _finalize_number_upload(chat_id)

    elif data == "skip_upd_price":
        if chat_id not in temp_data or "upd_service" not in temp_data.get(chat_id, {}):
            answer_callback(call["id"], "⚠️ Session expired. Please upload again.", show_alert=True)
            return
        _finalize_update_number_upload(chat_id)

    elif data == "cancel_2fa":
        if chat_id in user_states: del user_states[chat_id]
        if chat_id in temp_data: del temp_data[chat_id]
        answer_callback(call["id"])
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "refresh_all_2fa", "id": "internal", "from": call.get("from", {"id": chat_id})})

    elif data == "gen_2fa":
        user_states[chat_id] = "wait_for_2fa_key"
        temp_data[chat_id] = {"msg_id": msg_id}
        txt = "🔑 <b>Add 2FA Secret</b>\n\nSend your 2FA secret key (or <code>Name | SECRET</code>):"
        kb = {"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": "cancel_2fa", "style": "danger"}]]}
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup=kb)
        answer_callback(call["id"])

    elif data == "refresh_all_2fa":
        with db_lock:
            _c2 = get_db_conn()
            rows_2fa = _c2.execute(
                "SELECT id, label, secret FROM user_2fa_secrets WHERE user_id=? ORDER BY id DESC",
                (chat_id,)
            ).fetchall()
            _c2.close()
        if not rows_2fa:
            edit_message(chat_id, msg_id, render_body_text("You have no 2FA secrets saved."), reply_markup={"inline_keyboard": [[{"text": "➕ Add 2FA", "callback_data": "gen_2fa"}]]})
        else:
            rem = 30 - (int(time.time()) % 30)
            lines = [f"🔐 <b>Saved 2FA Codes</b> (⏳ {rem}s)\n"]
            kb = []
            for r in rows_2fa:
                try:
                    c_now = pyotp.TOTP(r["secret"]).now()
                except Exception:
                    c_now = "ERROR"
                lines.append(f"• <b>{html.escape(str(r['label'] or '2FA Key'))}:</b> <code>{c_now}</code>")
                kb.append([
                    {"text": f"📋 {r['label']}: {c_now}", "copy_text": {"text": c_now}},
                    {"text": "🗑", "callback_data": f"del_2fa_{r['id']}", "style": "danger"}
                ])
            kb.append([{"text": "🔄 Refresh", "callback_data": "refresh_all_2fa"},
                       {"text": "➕ Add 2FA", "callback_data": "gen_2fa"}])
            edit_message(chat_id, msg_id, render_body_text("\n".join(lines)), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"], "Refreshed!")

    elif data.startswith("del_2fa_"):
        try:
            sid = int(data[len("del_2fa_"):])
            with db_lock:
                _c2 = get_db_conn()
                _c2.execute("DELETE FROM user_2fa_secrets WHERE id=? AND user_id=?", (sid, chat_id))
                _c2.commit()
                _c2.close()
        except Exception:
            pass
        answer_callback(call["id"], "Deleted!")
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "refresh_all_2fa", "id": "internal", "from": call.get("from", {"id": chat_id})})

    elif data.startswith("ref_2fa_"):
        secret = data.replace("ref_2fa_", "")
        try:
            totp = pyotp.TOTP(secret)
            code = totp.now()
            remaining_time = 30 - (int(time.time()) % 30)
            success_txt = (
                f"🔐 <b>2FA Code</b>\n\n"
                f"🔑 <b>Code:</b> <code>{code}</code>\n"
                f"⏳ <b>Expires in:</b> {remaining_time}s"
            )
            kb = [
                [{"text": f"📋 Copy {code}", "copy_text": {"text": code}}],
                [{"text": "🔄 Refresh", "callback_data": f"ref_2fa_{secret}"},
                 {"text": "➕ Add 2FA", "callback_data": "gen_2fa"}],
                [{"text": "❌ Close", "callback_data": "close_msg", "style": "danger"}]
            ]
            edit_message(chat_id, msg_id, render_body_text(success_txt), reply_markup={"inline_keyboard": kb})
        except:
            answer_callback(call["id"], "❌ Error refreshing code!", show_alert=True)

    elif data == "deposit_info":
        sup_link = (bot_settings.get("support_link", "") or "").strip()
        if sup_link.startswith("https://t.me/") and not sup_link.startswith("https://t.me/+"):
            sup_handle = "@" + sup_link.split("https://t.me/", 1)[1].strip("/")
        else:
            sup_handle = sup_link or "Support"
        answer_callback(call["id"], f"Contact {sup_handle} to deposit Product Balance.", show_alert=True)

    elif data == "sup_user_reply":
        user_states[chat_id] = "wait_for_support_msg"
        answer_callback(call["id"])
        send_message(
            chat_id,
            render_body_text(f"{PEM['msg']} Type and send your message below — it will go straight to our Support Admin:"),
            reply_markup=get_cancel_kb(),
        )

    elif data.startswith("sup_reply_"):
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        try:
            target_uid = int(data[len("sup_reply_"):])
        except ValueError:
            answer_callback(call["id"], "❌ Invalid user ID.", show_alert=True)
            return
        user_states[chat_id] = "wait_for_sup_admin_reply"
        temp_data[chat_id] = {"sup_target_uid": target_uid, "sup_msg_id": msg_id}
        answer_callback(call["id"])
        send_message(
            chat_id,
            render_body_text(
                f"{PEM['msg']} <b>Reply to User</b> <code>{target_uid}</code>\n\n"
                f"Send your reply message now (text, photo, or file):"
            ),
            reply_markup=get_cancel_kb(),
        )

    elif data == "open_traffic_report":
        rich_html, fb_txt, markup = build_traffic_rich_ui()
        edit_rich_message(chat_id, msg_id, rich_html, fb_txt, reply_markup=markup)
        answer_callback(call["id"])

    elif data == "open_leaderboard":
        rich_html, fb_txt, markup = build_leaderboard_rich_ui("today")
        edit_rich_message(chat_id, msg_id, rich_html, fb_txt, reply_markup=markup)
        answer_callback(call["id"])

    elif data == "back_to_wallet":
        rich_html, fb_txt, markup = build_wallet_rich_ui(chat_id)
        edit_rich_message(chat_id, msg_id, rich_html, fb_txt, reply_markup=markup)
        answer_callback(call["id"])

    elif data == "wallet_refer":
        u_data = get_user(chat_id)
        ref_link = f"https://t.me/{BOT_USERNAME}?start=ref{chat_id}"
        refs = int(u_data.get("total_refers", 0) or 0)
        ref_comm = float(u_data.get("ref_commission_earned", 0.0) or 0.0)
        ref_bonus = float(u_data.get("ref_bonus_earned", 0.0) or 0.0)
        comm_rate = float(bot_settings.get("ref_commission", 0.0) or 0.0)
        grp_html = '<tg-emoji emoji-id="5841494459904168607">👥</tg-emoji>'
        dol_html = '<tg-emoji emoji-id="5359437015752401733">💵</tg-emoji>'
        bag_html = '<tg-emoji emoji-id="5190576863226933563">💰</tg-emoji>'
        gft_html = '<tg-emoji emoji-id="5332724926216428039">🎁</tg-emoji>'
        lnk_html = '<tg-emoji emoji-id="5420517437885943844">🔗</tg-emoji>'
        rich_html = (
            f'<p>{PEM["link"]} <b>REFERRAL DASHBOARD</b></p>\n'
            f'<table bordered><tbody>'
            f'<tr><td>{grp_html} <b>Total Referrals</b></td><td align="right"><code>{refs}</code></td></tr>'
            f'<tr><td>{dol_html} <b>Commission / OTP</b></td><td align="right"><code>{html.escape(format_currency(comm_rate))}</code></td></tr>'
            f'<tr><td>{bag_html} <b>Commission Earned</b></td><td align="right"><code>{html.escape(format_currency(ref_comm))}</code></td></tr>'
            f'<tr><td>{gft_html} <b>Bonuses Earned</b></td><td align="right"><code>{html.escape(format_currency(ref_bonus))}</code></td></tr>'
            f'</tbody></table>\n'
            f'<blockquote>{lnk_html} <code>{html.escape(ref_link)}</code></blockquote>'
        )
        fb_txt = render_body_text(
            f"{PEM['link']} <b>REFERRAL DASHBOARD</b>\n\n"
            f"{grp_html} Total Referrals: <b>{refs}</b>\n"
            f"{dol_html} Commission / OTP: <b>{format_currency(comm_rate)}</b>\n"
            f"{bag_html} Commission Earned: <b>{format_currency(ref_comm)}</b>\n"
            f"{gft_html} Bonuses Earned: <b>{format_currency(ref_bonus)}</b>\n\n"
            f"{lnk_html} <code>{ref_link}</code>"
        )
        kb = {"inline_keyboard": [
            [{"text": "Copy Refer Link", "icon_custom_emoji_id": "5420517437885943844", "_fallback_emoji": "🚀", "copy_text": {"text": ref_link}, "style": "success"}],
            [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "_fallback_emoji": "«", "callback_data": "back_to_wallet", "style": "primary"}],
        ]}
        edit_rich_message(chat_id, msg_id, rich_html, fb_txt, reply_markup=kb)
        answer_callback(call["id"])

    elif data == "set_wallet_menu":
        u_data = get_user(chat_id)
        bk = (u_data.get("bkash_wallet") or "").strip() or "Not Set"
        pl = (u_data.get("polygon_wallet") or "").strip() or "Not Set"
        bk_eid, bk_html = _wallet_method_icon(("BKASH",), "🩷", "5472250091332993630")
        pl_eid, pl_html = _wallet_method_icon(("POLYGON", "MATIC", "USDT"), "🟣", "5888561507557447441")
        kb = {"inline_keyboard": [
            [
                {"text": "Set Bkash", "icon_custom_emoji_id": bk_eid, "_fallback_emoji": "🩷", "callback_data": "set_wallet_bkash", "style": "success"},
                {"text": "Set Polygon (USDT)", "icon_custom_emoji_id": pl_eid, "_fallback_emoji": "🟣", "callback_data": "set_wallet_polygon", "style": "primary"},
            ],
            [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "_fallback_emoji": "«", "callback_data": "back_to_wallet", "style": "danger"}],
        ]}
        txt = render_body_text(
            f"⚙️ <b>SET WALLET</b>\n\n"
            f"{bk_html} <b>Bkash:</b> <code>{html.escape(bk)}</code>\n"
            f"{pl_html} <b>Polygon (USDT):</b> <code>{html.escape(pl)}</code>\n\n"
            f"<i>Select a wallet below to update it:</i>"
        )
        edit_message(chat_id, msg_id, txt, reply_markup=kb)
        answer_callback(call["id"])

    elif data in ("set_wallet_bkash", "set_wallet_polygon"):
        if data == "set_wallet_bkash":
            _wf, _wl, _ex = "bkash_wallet", "Bkash", "01XXXXXXXXX"
        else:
            _wf, _wl, _ex = "polygon_wallet", "Polygon (USDT)", "0x..."
        user_states[chat_id] = "wait_for_set_wallet"
        temp_data[chat_id] = {"wallet_field": _wf, "wallet_label": _wl}
        edit_message(
            chat_id, msg_id,
            render_body_text(f"⚙️ <b>Enter your {_wl} wallet</b>\n\nExample: <code>{_ex}</code>\n\n<i>Double-check before sending!</i>"),
            reply_markup=get_cancel_kb(),
        )
        answer_callback(call["id"])

    elif data == "no_otp_link":
        answer_callback(call["id"], "OTP Group link is not configured yet.", show_alert=True)

    elif data == "open_top_referrer":
        txt, markup = build_top_referrer_ui()
        edit_message(chat_id, msg_id, txt, reply_markup=markup)
        answer_callback(call["id"])

    elif data == "back_to_stats":
        stats_txt = (
            f"📊 <b>Stats</b>\n"
            f"__________________________\n\n"
            f"📊 <b>Live Traffic Report</b> — <i>OTPs received in the last 10 minutes.</i>\n"
            f"🎉 <b>Leaderboard</b> — <i>today's top OTP receivers.</i>\n"
            f"👥 <b>Top Referrer</b> — <i>who invited the most people today.</i>\n\n"
            f"<i>Pick one below.</i>"
        )
        kb = {"inline_keyboard": [
            [{"text": "📊 Live Traffic Report", "callback_data": "open_traffic_report"}],
            [{"text": "🎉 Leaderboard", "callback_data": "open_leaderboard"}],
            [{"text": "👥 Top Referrer", "callback_data": "open_top_referrer"}]
        ]}
        edit_message(chat_id, msg_id, render_body_text(stats_txt), reply_markup=kb)
        answer_callback(call["id"])

    elif data == "cancel_dxa_edit":
        if chat_id in user_states: del user_states[chat_id]
        if chat_id in temp_data: del temp_data[chat_id]
        edit_message(chat_id, msg_id, render_body_text("🕹 <b>DEV CONTROL PANEL</b>"), reply_markup=dxa_control_keyboard())
        
    elif data == "dummy_alert":
        answer_callback(call["id"], "This feature will be added later!", show_alert=True)
        
    elif data == "refresh_traffic":
        rich_html, fb_txt, markup = build_traffic_rich_ui()
        edit_rich_message(chat_id, msg_id, rich_html, fb_txt, reply_markup=markup)
        answer_callback(call["id"], "✅ Traffic Refreshed!", show_alert=False)

    elif data in ("lb_today", "lb_weekly", "lb_alltime"):
        mode = "today" if data == "lb_today" else ("weekly" if data == "lb_weekly" else "alltime")
        rich_html, fb_txt, markup = build_leaderboard_rich_ui(mode)
        edit_rich_message(chat_id, msg_id, rich_html, fb_txt, reply_markup=markup)
        answer_callback(call["id"], "✅ Refreshed!", show_alert=False)

    elif data.startswith("exp_rng_"):
        # BUG FIX: use slice instead of .replace() — .replace() strips ALL
        # occurrences of the prefix inside the string, corrupting service names
        # that happen to contain "exp_rng_".
        srv_query = data[len("exp_rng_"):]
        
        country_stats = {}
        current_time = time.time()
        _tw_sec = bot_settings.get("traffic_window", 60) * 60
        for t in recent_traffic:
            if current_time - t.get("time", 0) <= _tw_sec:
                if t.get("service", "").startswith(srv_query):
                    iso = t.get("iso", "XX")
                    flag = t.get("flag", "🌍")
                    if iso not in country_stats:
                        country_stats[iso] = {"count": 0, "flag": flag}
                    country_stats[iso]["count"] += 1
        
        if not country_stats:
            answer_callback(call["id"], "❌ No recent traffic found for this service!", show_alert=True)
            return
            
        kb = []
        for iso, c_data in sorted(country_stats.items(), key=lambda x: x[1]["count"], reverse=True):
            count = c_data["count"]
            c_name = iso
            emoji_id = "5780471598922337683"
            for code, fdata in bot_settings.get("premium_flags", {}).items():
                if fdata.get("iso") == iso:
                    c_name = fdata.get("name", iso)
                    if "id" in fdata: emoji_id = fdata["id"]
                    break
            
            btn_text = f"{c_name} ({iso}) - {count} OTP"
            kb.append([{"text": btn_text, "icon_custom_emoji_id": emoji_id, "callback_data": f"exp_c_{srv_query}_{iso}", "style": "primary"}])
            
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "refresh_traffic", "style": "danger"}])
        
        app_full_name, prem_app_html = get_service_info_html(srv_query)
        edit_message(chat_id, msg_id, render_body_text(f"📊 <b>Explore Service: {_format_svc(app_full_name, prem_app_html)}</b>\n\nSelect a country to view available ranges:"), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data.startswith("exp_c_"):
        # BUG FIX: data.split("_") broke when service names contained underscores
        # (e.g. "MOBILE_LEGENDS") — parts[2] and parts[3] would hold the wrong
        # fragments. ISO codes are always 2 uppercase letters; split on the last
        # underscore so the service name is preserved in full.
        _exp_c_payload = data[len("exp_c_"):]
        _exp_c_sep = _exp_c_payload.rfind("_")
        if _exp_c_sep == -1:
            answer_callback(call["id"], "❌ Invalid request.", show_alert=True)
            return
        srv_query = _exp_c_payload[:_exp_c_sep]
        iso_query = _exp_c_payload[_exp_c_sep + 1:]
        
        nums = []
        current_time = time.time()
        _tw_sec2 = bot_settings.get("traffic_window", 60) * 60
        for t in recent_traffic:
            if current_time - t.get("time", 0) <= _tw_sec2:
                if t.get("service", "").startswith(srv_query) and t.get("iso") == iso_query:
                    num = t.get("number", "").replace("+", "").strip()
                    if num: nums.append(num)
        
        if not nums:
            answer_callback(call["id"], "❌ No recent numbers found for this country!", show_alert=True)
            return
            

        known_ranges = set()
        for _api_cfg in ("voltx_services", "stex_services", "ivasms_services", "mknetwork_services"):
            for s_name, c_dict in bot_settings.get(_api_cfg, {}).items():
                for c_name, r_list in c_dict.items():
                    for r in r_list:
                        known_ranges.add(r)
                    
        sorted_known = sorted(list(known_ranges), key=len, reverse=True)
        
        r_counts = Counter()
        for num in nums:
            matched = False
            for r in sorted_known:
                if num.startswith(r):
                    r_counts[r] += 1
                    matched = True
                    break
            if not matched:
                if len(num) >= 7:
                    r_counts[num[:7]] += 1
                else:
                    r_counts[num] += 1
                    
        r_list = r_counts.most_common(12)
        
        kb = []
        for r, count in r_list:

            kb.append([{"text": f"{r} ({count})", "icon_custom_emoji_id": "5352862640592949843", "copy_text": {"text": r}, "style": "primary"}])
            
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"exp_rng_{srv_query}", "style": "danger"}])
        
        app_full_name, prem_app_html = get_service_info_html(srv_query)
        prem_flag_html = get_flag_info_html(iso_query)
        
        edit_message(chat_id, msg_id, render_body_text(f"📊 <b>Ranges for {_format_svc(app_full_name, prem_app_html)} - {prem_flag_html} {iso_query}</b>\n\nClick on any range to copy it."), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    # --- User Management Flows Integration ---
    elif data == "user_management":
        edit_message(chat_id, msg_id, get_user_management_text(), reply_markup=user_management_keyboard())

    elif data == "um_manage_balance":
        user_states[chat_id] = "wait_for_um_bal_uid"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the User ID to Manage Balance:"), reply_markup=get_cancel_kb())
        
    elif data == "um_ban_unban":
        user_states[chat_id] = "wait_for_um_ban_uid"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the User ID to Ban or Unban:"), reply_markup=get_cancel_kb())

    elif data == "um_user_profile":
        user_states[chat_id] = "wait_for_um_prof_uid"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the User ID to View Profile:"), reply_markup=get_cancel_kb())

    elif data.startswith("um_user_list_"):
        page = int(data.split("_")[-1])
        per_page = 10
        with db_lock:
            conn = get_db_conn()
            total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            rows = conn.execute(
                "SELECT user_id, username, first_name, balance, banned FROM users ORDER BY user_id DESC LIMIT ? OFFSET ?",
                (per_page, page * per_page)
            ).fetchall()
            conn.close()   # BUG FIX: connection was never closed → file-descriptor leak on every page flip
        total_pages = max(1, (total_users + per_page - 1) // per_page)
        kb = []
        for row in rows:
            uid, uname, fname, bal, banned = row
            label_name = f"@{uname}" if uname else (fname or str(uid))
            ban_mark = " 🚫" if banned else ""
            kb.append([{"text": f"{label_name}{ban_mark}  |  💰{format_bdt(bal)}", "callback_data": f"um_view_user_{uid}_{page}", "style": "primary"}])
        nav = []
        if page > 0:
            nav.append({"text": "◀ Prev", "callback_data": f"um_user_list_{page-1}", "style": "primary"})
        if (page + 1) < total_pages:
            nav.append({"text": "Next ▶", "callback_data": f"um_user_list_{page+1}", "style": "primary"})
        if nav: kb.append(nav)
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "user_management", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text(
            f"👥 <b>User List</b>  —  Page {page+1}/{total_pages}\n"
            f"📊 Total: <b>{total_users}</b> users\n\n"
            f"<i>Tap a user to view full profile</i>"
        ), reply_markup={"inline_keyboard": kb})

    elif data.startswith("um_view_user_"):
        parts = data.split("_")
        # format: um_view_user_{uid}_{page}  or legacy um_view_user_{uid}
        target_uid = int(parts[3])
        back_page  = int(parts[4]) if len(parts) > 4 else 0
        u_data = get_user(target_uid)
        if not u_data:
            answer_callback(call["id"], "❌ User not found!", show_alert=True)
        else:
            is_verified = True if u_data.get('total_otps', 0) > 0 else u_data.get('verified', False)
            uname = u_data.get('username')
            fname = html.escape(u_data.get('first_name', '') or '')
            uname_str = f"@{html.escape(uname)}" if uname else "—"
            prof_text = (
                f"➖➖➖➖➖➖➖➖\n"
                f"<b>USER PROFILE</b>\n"
                f"➖➖➖➖➖➖➖➖\n"
                f"ID: <code>{target_uid}</code>\n"
                f"Name: {fname or '—'}\n"
                f"Username: {uname_str}\n"
                f"Balance: <b>{format_bdt(u_data.get('balance', 0.0))}</b>\n"
                f"Total Refers: {u_data.get('total_refers', 0)}\n"
                f"Total OTPs: {u_data.get('total_otps', 0)}\n"
                f"Verified: {'Yes' if is_verified else 'No'}\n"
                f"Banned: {'Yes' if u_data.get('banned', False) else 'No'}\n"
                f"➖➖➖➖➖➖➖➖"
            )
            is_banned = bool(u_data.get('banned', False))
            if is_banned:
                ban_btn_text = "Unban User"
                ban_btn_style = "success"
                ban_btn_icon = "5352694861990501856"
            else:
                ban_btn_text = "Ban User"
                ban_btn_style = "danger"
                ban_btn_icon = "5334807341109908955"
            kb = {"inline_keyboard": [
                [{"text": ban_btn_text, "icon_custom_emoji_id": ban_btn_icon, "callback_data": f"um_ban_{target_uid}_{back_page}", "style": ban_btn_style},
                 {"text": "Edit Balance", "icon_custom_emoji_id": "5190576863226933563", "callback_data": f"um_editbal_{target_uid}", "style": "primary"}],
                [{"text": "Back to List", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"um_user_list_{back_page}", "style": "primary"}]
            ]}
            edit_message(chat_id, msg_id, render_body_text(prof_text), reply_markup=kb)

    elif data.startswith("um_ban_"):
        # format: um_ban_{uid}_{page}
        ban_parts  = data.split("_")
        target_uid = int(ban_parts[2])
        back_page  = int(ban_parts[3]) if len(ban_parts) > 3 else 0
        u_data = get_user(target_uid)
        current_status = u_data.get("banned", False)
        new_status = not current_status
        with db_lock:
            conn = get_db_conn()
            conn.execute("UPDATE users SET banned=? WHERE user_id=?", (1 if new_status else 0, target_uid))
            conn.commit()
            conn.close()
        if target_uid in user_cache: user_cache[target_uid]["banned"] = new_status
        user_banned_cache[target_uid] = {'banned': new_status, 'time': time.time()}
        answer_callback(call["id"], "🚫 User Banned!" if new_status else "✅ User Unbanned!", show_alert=True)
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"um_view_user_{target_uid}_{back_page}", "id": "internal"})

    elif data.startswith("um_editbal_"):
        target_uid = int(data.split("_")[-1])
        u_data = get_user(target_uid)
        user_states[chat_id] = "wait_for_um_edit_bal"
        temp_data[chat_id] = {"msg_id": msg_id, "target_uid": target_uid}
        edit_message(chat_id, msg_id, render_body_text(
            f"💰 <b>Edit Balance</b>\n\n"
            f"🆔 User: <code>{target_uid}</code>\n"
            f"💳 Current Balance: <b>{format_bdt(u_data.get('balance', 0.0))}</b>\n\n"
            f"📝 Send new balance in BDT (e.g. <code>10.5</code>)\n"
            f"Or add/deduct (e.g. <code>+5</code> or <code>-3</code>):"
        ), reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"um_view_user_{target_uid}", "style": "danger"}]]})

    # --- Database Management ---
    elif data in ("fbk_download", "fbk_restore", "fbk_confirm", "fbk_cancel", "fbk_server"):
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        if data == "fbk_download":
            answer_callback(call["id"], "⏳ Preparing full backup...")
            try:
                _parts = _fbk_pack(build_full_backup_bytes(), datetime.now().strftime("%Y%m%d_%H%M%S"))
                _n = len(_parts)
                for _i, (_fn, _b) in enumerate(_parts, 1):
                    if _i == 1:
                        _cap = ("✅ FULL backup: users, withdrawals, leaderboard, history and all settings (panels, groups, prices...).\n"
                                "🔢 No numbers inside (stock, used, sessions, lots, schedules excluded; history numbers masked).\n"
                                "⚠️ Contains panel logins / API keys. Keep it private."
                                + (f"\n📚 Split in {_n} parts (Telegram limit) — send ALL parts when restoring." if _n > 1 else ""))
                    else:
                        _cap = f"Part {_i}/{_n}"
                    _r = requests.post(f"{BASE_URL}/sendDocument", data={"chat_id": chat_id, "caption": _cap},
                                       files={"document": (_fn, _b)}, timeout=300).json()
                    if not _r.get("ok"):
                        raise ValueError(str(_r)[:150])
            except Exception as e:
                send_message(chat_id, render_body_text(f"{PEM['no']} Full backup failed: {html.escape(str(e))}"), reply_markup=database_management_keyboard())
        elif data == "fbk_restore":
            user_states[chat_id] = "wait_for_full_restore"
            temp_data[chat_id] = {"msg_id": msg_id}
            edit_message(chat_id, msg_id, render_body_text(
                f"{PEM['upload']} <b>Full Restore</b>\n\n"
                f"📂 Send the <b>Full Backup</b> file (<code>.db</code> / <code>.db.gz</code>). "
                f"If it came in several <code>.partNofM</code> files, send <b>all</b> of them.\n"
                f"⚠️ Telegram lets a bot read files up to <b>20 MB</b> only. Bigger file? Put it on the server as "
                f"<code>{os.path.abspath('data')}/restore.db</code> (or <code>restore.db.gz</code>) and tap <b>From Server File</b>.\n\n"
                f"You will see a summary and confirm before anything changes. 🔒 Numbers are never touched."
            ), reply_markup={"inline_keyboard": [
                [{"text": "From Server File", "callback_data": "fbk_server", "style": "primary"}],
                [{"text": "❌ Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "fbk_cancel", "style": "danger"}]]})
        elif data == "fbk_server":
            _src = next((x for x in (os.path.join("data", "restore.db"), os.path.join("data", "restore.db.gz")) if os.path.exists(x)), None)
            if not _src:
                answer_callback(call["id"], f"❌ File not found. Put it at {os.path.abspath('data')}/restore.db (or restore.db.gz).", show_alert=True)
                return
            try:
                _tmp_path = os.path.join("data", "_full_restore_tmp.db")
                with open(_src, "rb") as _f:
                    _raw = _f.read()
                if _src.endswith(".gz"):
                    import gzip as _gz
                    _raw = _gz.decompress(_raw)
                with open(_tmp_path, "wb") as _tf:
                    _tf.write(_raw)
                del _raw
                _fbk_preview(chat_id, _tmp_path)
            except Exception as e:
                send_message(chat_id, render_body_text(f"{PEM['no']} Not a valid backup: {html.escape(str(e))}"), reply_markup=database_management_keyboard())
                user_states.pop(chat_id, None); temp_data.pop(chat_id, None)
        elif data == "fbk_cancel":
            _path = (temp_data.get(chat_id) or {}).get("fbk_path")
            _fbk_clear_parts()
            user_states.pop(chat_id, None); temp_data.pop(chat_id, None)
            if _path:
                try: os.remove(_path)
                except Exception: pass
            edit_message(chat_id, msg_id, render_body_text(f"{PEM['no']} Restore cancelled."), reply_markup=database_management_keyboard())
        else:  # fbk_confirm
            _path = (temp_data.get(chat_id) or {}).get("fbk_path")
            if not _path or not os.path.exists(_path):
                answer_callback(call["id"], "⚠️ Session expired. Upload the file again.", show_alert=True)
                return
            edit_message(chat_id, msg_id, render_body_text("⏳ Restoring..."))
            try:
                _st = import_full_backup(_path)
                refresh_after_user_import()
                threading.Thread(target=sync_users_list, daemon=True).start()
                save_db()
                edit_message(chat_id, msg_id, render_body_text(
                    f"{PEM['ok']} <b>Full Restore done!</b>\n\n"
                    f"👤 Users: <b>{_st['users']}</b>\n🏧 Withdrawals: <b>{_st['withdrawals']}</b>\n"
                    f"📊 Leaderboard rows: <b>{_st['daily_leaderboard']}</b>\n"
                    f"🗂 History rows: <b>{_st['otp_history'] + _st['number_history']}</b>\n"
                    f"⚙️ Settings restored: <b>{_st['settings']}</b>\n\n"
                    f"🔒 Numbers were not changed. A safety copy of the old database was saved (<code>{DB_PATH}.backup_…</code>)."
                ), reply_markup=database_management_keyboard())
            except Exception as e:
                edit_message(chat_id, msg_id, render_body_text(f"{PEM['no']} Restore failed: {html.escape(str(e))}\nNothing was changed."), reply_markup=database_management_keyboard())
            finally:
                try: os.remove(_path)
                except Exception: pass
                user_states.pop(chat_id, None); temp_data.pop(chat_id, None)

    elif data == "database_management":
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        with db_lock:
            _conn_tmp = get_db_conn()
            _ucnt = _conn_tmp.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            _conn_tmp.close()
        _fb_st = _firebase_sync.get_status() if _firebase_sync else {"enabled": False, "error": "module unavailable"}
        if _fb_st.get("enabled"):
            _fb_line = (
                f"🔥 Firebase Cloud: <b>🟢 Connected</b> (<code>{html.escape(str(_fb_st.get('project_id', '')))}</code>)\n"
                f"☁️ Syncs: <b>{_fb_st.get('sync_count', 0)}</b> | Size: <b>{_fb_st.get('gz_kb', 0)} KB</b> | Last: <code>{html.escape(str(_fb_st.get('last_sync_iso', '')))}</code>\n"
            )
            if _fb_st.get("error"):
                _fb_line += f"⚠️ Last FB Error: <code>{html.escape(str(_fb_st.get('error'))[:120])}</code>\n"
        else:
            _fb_line = (
                f"🔥 Firebase Cloud: <b>🟡 Not Configured</b>\n"
                f"<i>Set FIREBASE_SERVICE_ACCOUNT_B64 in Render Environment to enable auto cloud sync.</i>\n"
            )
        edit_message(chat_id, msg_id, render_body_text(
            f"{PEM['file']} <b>DATABASE MANAGEMENT</b>\n"
            f"— — — — — — — — — —\n"
            f"{PEM['user']} Total Users: <b>{_ucnt}</b>\n"
            f"{PEM['ok']} DB Path: <code>{DB_PATH}</code>\n"
            f"{_fb_line}"
            f"— — — — — — — — — —\n"
            f"<i>Download / Upload: users, balances, referrals and withdrawals only.\n"
            f"Full Backup / Restore: everything (users, history, panels, groups, prices, settings).\n"
            f"Firebase Sync: auto-saves ALL bot data to Firebase Realtime Database so restarts never lose data.</i>"
        ), reply_markup=database_management_keyboard())

    elif data == "fb_sync_now":
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        if not _firebase_sync or not _firebase_sync.enabled:
            answer_callback(call["id"], "⚠️ Firebase credentials not set in environment!", show_alert=True)
            return
        answer_callback(call["id"], "⏳ Syncing all bot data to Firebase...")
        try:
            save_local_db()
            _res_fb = _firebase_sync.sync_now(force=True)
            if _res_fb.get("ok"):
                send_message(chat_id, render_body_text(
                    f"🔥 <b>Firebase Cloud Sync Complete!</b>\n"
                    f"• Project: <code>{html.escape(_firebase_sync.project_id)}</code>\n"
                    f"• Vault Size: <b>{round(_res_fb.get('gz_bytes', 0)/1024, 1)} KB</b> (raw {round(_res_fb.get('raw_bytes', 0)/1024, 1)} KB)\n"
                    f"• Updated: <code>{html.escape(str(_res_fb.get('updated_iso', '')))}</code>"
                ))
            else:
                send_message(chat_id, render_body_text(f"❌ <b>Firebase Sync Failed:</b> <code>{html.escape(str(_res_fb.get('error') or _res_fb.get('reason')))}</code>"))
        except Exception as _fbe:
            send_message(chat_id, render_body_text(f"❌ <b>Firebase Sync Error:</b> <code>{html.escape(str(_fbe))}</code>"))
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "database_management", "id": "internal"})

    elif data == "fb_restore_prompt":
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        if not _firebase_sync or not _firebase_sync.enabled:
            answer_callback(call["id"], "⚠️ Firebase credentials not set in environment!", show_alert=True)
            return
        edit_message(chat_id, msg_id, render_body_text(
            "☁️ <b>Restore Full Database from Firebase?</b>\n\n"
            "This will download the latest cloud snapshot from Firebase Realtime Database and reload all users, balances, panels, API keys, numbers, and settings."
        ), reply_markup={"inline_keyboard": [
            [{"text": "✅ Confirm Firebase Restore", "callback_data": "fb_restore_confirm", "style": "success"}],
            [{"text": "❌ Cancel", "callback_data": "database_management", "style": "danger"}]
        ]})

    elif data == "fb_restore_confirm":
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        if not _firebase_sync or not _firebase_sync.enabled:
            answer_callback(call["id"], "⚠️ Firebase not configured!", show_alert=True)
            return
        answer_callback(call["id"], "⏳ Restoring from Firebase...")
        _r_fb = _firebase_sync.restore_db_from_firebase(DB_PATH, db_lock=db_lock, force=True)
        if _r_fb.get("restored"):
            user_cache.clear()
            pending_withdrawals.clear()
            user_active_sessions.clear()
            load_db()
            edit_message(chat_id, msg_id, render_body_text(
                f"✅ <b>Firebase Restore Complete!</b>\n"
                f"• Restored: <b>{round(_r_fb.get('raw_bytes', 0)/1024, 1)} KB</b>\n"
                f"• Snapshot Time: <code>{html.escape(str(_r_fb.get('updated_iso', '')))}</code>"
            ), reply_markup=database_management_keyboard())
        else:
            edit_message(chat_id, msg_id, render_body_text(
                f"⚠️ <b>Firebase Restore Skipped/Failed:</b> <code>{html.escape(str(_r_fb.get('error') or _r_fb.get('reason')))}</code>"
            ), reply_markup=database_management_keyboard())

    elif data == "dl_database":
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        try:
            _db_bytes = build_export_db_bytes()
            _fn = datetime.now().strftime("bot_users_%Y%m%d_%H%M%S.db")
            requests.post(f"{BASE_URL}/sendDocument",
                data={"chat_id": chat_id,
                      "caption": "✅ Users database (balances, referrals, withdrawals).\n🔒 Numbers, panel API data and admin settings are not included."},
                files={'document': (_fn, _db_bytes)})
            answer_callback(call["id"], "✅ Downloading database...")
        except Exception as e:
            answer_callback(call["id"], f"❌ Error: {e}", show_alert=True)

    elif data == "upload_database":
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        user_states[chat_id] = "wait_for_db_upload"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text(
            f"{PEM['upload']} <b>Upload Database</b>\n\n"
            f"📂 Send your <b>.db</b> file.\n"
            f"⚠️ <b>Warning:</b> This replaces users, balances and withdrawals.\n"
            f"🔒 Numbers, panel API data and admin settings are NOT changed."
        ), reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "database_management", "style": "danger"}]]})

    elif data == "profile_withdraw":
        if not bot_settings["withdraw_on"]:
            answer_callback(call["id"], "❌ Withdrawals are currently disabled.", show_alert=True)
            return
        u_data = get_user(chat_id)
        bal = round(u_data.get('balance', 0.0), 4)
        min_w = bot_settings['min_withdraw']
        if not bot_settings["w_methods"]:
            answer_callback(call["id"], "❌ No withdrawal methods configured yet.", show_alert=True)
            return
        w_txt = (
            f"💸 <b>Withdrawal</b>\n\n"
            f"💰 <b>Balance:</b> {format_currency(bal)}\n\n"
            f"Select a method below. Each method may have its own minimum:"
        )
        kb = []
        for m in bot_settings["w_methods"]:
            m_str = m.strip()
            m_name = m_str.split(":", 1)[0].strip() if ":" in m_str else m_str
            try:
                m_min = parse_currency_input(m_str.split(":", 1)[1].strip()) if ":" in m_str else min_w
            except Exception:
                m_min = min_w
            emoji_id = get_payment_emoji_id(m_name)
            kb.append([{"text": f"{m_name} min {format_currency(m_min)}", "icon_custom_emoji_id": emoji_id, "callback_data": f"sel_wm_{m_name}"}])
        kb.append([{"text": "❌ Cancel", "callback_data": "close_msg", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text(w_txt), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data.startswith("sel_wm_"):
        method = data.replace("sel_wm_", "")
        bal = get_user(chat_id).get('balance', 0.0)
        min_w = bot_settings['min_withdraw']
        for _m in bot_settings.get("w_methods", []):
            _ms = str(_m).strip()
            if ":" in _ms and _ms.split(":", 1)[0].strip().lower() == method.lower():
                try:
                    min_w = parse_currency_input(_ms.split(":", 1)[1].strip())
                except Exception:
                    pass
                break

        if bal < min_w:
            answer_callback(call["id"], f"❌ Minimum withdrawal: {format_currency(min_w)}\n💰 Balance: {format_currency(bal)}", show_alert=True)
            return

        temp_data[chat_id] = {"method": method, "balance": bal, "min_w": min_w, "msg_id": msg_id}
        user_states[chat_id] = "wait_for_withdraw_amount"
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['ok']} Method: {method}\n💰 Available Balance: {format_currency(bal)}\n\n📝 Enter the amount you want to withdraw (Min: {format_currency(min_w)}):"), reply_markup=get_cancel_kb())
        answer_callback(call["id"])

    elif data == "otp_status":
        edit_message(chat_id, msg_id,
            render_body_text(build_otp_status_text()),
            reply_markup={"inline_keyboard": [
                [{"text": "🔄 Refresh", "icon_custom_emoji_id": "5395444784611480792",
                  "callback_data": "otp_status", "style": "success"}],
                [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176",
                  "callback_data": "system_settings", "style": "danger"}]
            ]})
        answer_callback(call["id"])

    elif data.startswith("sbc_yes_") or data.startswith("sbc_no_"):
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admin only!", show_alert=True)
            return
        _yes = data.startswith("sbc_yes_")
        _token = data.split("_", 2)[2]
        _pending = _pending_stock_broadcasts.pop(_token, None)
        if not _pending:
            edit_message(chat_id, msg_id, render_body_text("⚠️ This broadcast request has expired or was already handled."))
            answer_callback(call["id"])
            return
        if _yes:
            edit_message(chat_id, msg_id, render_body_text(
                f"{PEM['ok']} <b>Numbers added!</b>\n📢 Broadcasting to <b>{len(all_known_users)}</b> users..."))
            threading.Thread(target=_run_stock_broadcast, args=(_pending["txt"], _pending["kb"]), daemon=True).start()
        else:
            edit_message(chat_id, msg_id, render_body_text(
                f"{PEM['ok']} <b>Numbers added!</b>\n🔕 Broadcast skipped — no notification sent to users."))
        answer_callback(call["id"])

    elif data in ("low_stock_alert", "low_stock_toggle", "low_stock_set"):
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admin only!", show_alert=True)
            return
        if data == "low_stock_toggle":
            bot_settings["low_stock_alert_on"] = not bot_settings.get("low_stock_alert_on", True)
            _low_stock_alerted.clear()
            save_db()
        if data == "low_stock_set":
            user_states[chat_id] = "wait_for_low_stock_limit"
            temp_data[chat_id] = {"msg_id": msg_id}
            edit_message(chat_id, msg_id,
                render_body_text("📝 Send the stock limit (number).\nYou will be alerted when a service+country has this many numbers or fewer.\n\nExample: <code>50</code>"),
                reply_markup=get_cancel_kb())
        else:
            edit_message(chat_id, msg_id, render_body_text(build_low_stock_text()), reply_markup=low_stock_keyboard())
        answer_callback(call["id"])

    elif data == "total_balance":
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admin only!", show_alert=True)
            return
        edit_message(chat_id, msg_id,
            render_body_text(build_total_balance_text()),
            reply_markup={"inline_keyboard": [
                [{"text": "🔄 Refresh", "icon_custom_emoji_id": "5395444784611480792",
                  "callback_data": "total_balance", "style": "success"}],
                [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176",
                  "callback_data": "system_settings", "style": "danger"}]
            ]})
        answer_callback(call["id"])

    elif data == "test_message_flow":
        user_states[chat_id] = "wait_for_test_service"
        temp_data[chat_id] = {}
        edit_message(chat_id, msg_id, render_body_text("🧪 <b>Test Mode</b>\n\n📝 Send the Service Name (e.g., IG):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "open_settings", "style": "danger"}]]})

    elif data == "manage_emojis":
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['star']} <b>Premium Emoji Management</b>\n\nUpload your TXT files or manually add them below:"), reply_markup=emoji_settings_keyboard())

    elif data == "up_flags_txt":
        user_states[chat_id] = "wait_for_flag_txt"
        edit_message(chat_id, msg_id, render_body_text("📂 Please upload the <b>Flag Emojis</b> <code>.txt</code> file."), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_emojis", "style": "danger"}]]})

    elif data == "up_apps_txt":
        user_states[chat_id] = "wait_for_app_txt"
        edit_message(chat_id, msg_id, render_body_text("📂 Please upload the <b>Service Apps</b> <code>.txt</code> file."), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_emojis", "style": "danger"}]]})

    elif data == "add_single_emoji":
        user_states[chat_id] = "wait_for_emoji_extract"
        edit_message(chat_id, msg_id, render_body_text("📝   Premium Emoji   (: 🇧🇩  🚫):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_emojis", "style": "danger"}]]})

    elif data == "dl_flags_txt":
        content = generate_emoji_txt("flags")
        if content:
            send_document(chat_id, "Flag_Emojis.txt", content)
            answer_callback(call["id"], "✅ Downloaded!")
        else:
            answer_callback(call["id"], "❌ No Flag Emojis found!", show_alert=True)

    elif data == "dl_apps_txt":
        content = generate_emoji_txt("apps")
        if content:
            send_document(chat_id, "Service_Apps.txt", content)
            answer_callback(call["id"], "✅ Downloaded!")
        else:
            answer_callback(call["id"], "❌ No App Emojis found!", show_alert=True)

    elif data == "del_all_flags":
        bot_settings["premium_flags"] = {}
        save_db()
        answer_callback(call["id"], "✅ All Premium Flags Deleted Successfully!", show_alert=True)

    elif data == "broadcast_msg":
        user_states[chat_id] = "wait_for_broadcast"
        edit_message(chat_id, msg_id, render_body_text("📢 <b>Broadcast Mode</b>\n\nSend the message you want to broadcast (Text, Photo, Video, File etc)."), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]]})

    elif data == "upload_num":
        user_states[chat_id] = "wait_for_txt"
        edit_message(chat_id, msg_id, render_body_text(
            "📂 <b>Upload Numbers File</b>\n\n"
            "✅ Supported formats:\n"
            "<code>.txt, .csv, .xlsx, .xls, .tsv, .json, .ods, .docx, .xml, .html, .vcf, .zip</code>\n\n"
            "🔎 Only valid phone numbers are extracted automatically, and each country is auto-detected!"
        ), reply_markup={"inline_keyboard": [[{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]]})

    elif data == "delete_files":
        kb = []
        apps_db = bot_settings.get("premium_apps", {})
        flags_db = bot_settings.get("premium_flags", {})
        for b_id, b_data in number_batches.items():
            service = b_data.get("service", "UNKNOWN")
            country = b_data.get("country", "UNKNOWN")
            count = len(b_data.get("numbers", []))

            service_char = "📱"
            service_id = "5352694861990501856"
            for app_key, app_data in apps_db.items():
                if service.upper() == app_key or service.upper() in app_key or app_key in service.upper():
                    service_char = app_data.get("char", "📱")
                    if "id" in app_data:
                        service_id = app_data["id"]
                    break

            country_name, _ = _flag_display(country)
            btn_text = f"{service} ({country_name}) — {count}"
            kb.append([{"text": btn_text, "icon_custom_emoji_id": service_id, "callback_data": f"del_b_{b_id}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "primary"}])
        txt = "🗑 Select a stock to delete:" if len(kb) > 1 else f"{PEM['no']} No files found."
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup={"inline_keyboard": kb})

    elif data.startswith("del_b_"):
        b_id = data.split("del_b_")[1]
        with number_batches_lock:
            if b_id in number_batches:
                b_removed = number_batches[b_id]
                _fs_remove_file_for(b_removed.get("service", "UNKNOWN"), b_removed.get("country", "UNKNOWN"))
                del number_batches[b_id]
        if b_id not in number_batches:
            save_db()
            answer_callback(call["id"], "✅ File deleted!", show_alert=True)
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "delete_files", "id": "internal"})

    elif data == "show_used":
        kb = {"inline_keyboard": [
            [{"text": "Download Used Numbers", "icon_custom_emoji_id": "5257969839313526622", "callback_data": "dl_used", "style": "primary"}],
            [{"text": "Add Used Numbers", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "restock_used", "style": "success"}],
            [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]
        ]}
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['ok']} <b>Total Used Numbers:</b> {len(used_numbers_list)}"), reply_markup=kb)

    elif data == "dl_used":
        if not used_numbers_list:
            answer_callback(call["id"], "❌ No used numbers to download!", show_alert=True)
            return
        groups = {}
        for entry in used_numbers_list:
            if isinstance(entry, dict):
                num = entry.get("num")
                service = entry.get("service") or "UNKNOWN"
                country = entry.get("country") or "UNKNOWN"
            else:
                num, service, country = entry, "UNKNOWN", "UNKNOWN"
            if not num:
                continue
            groups.setdefault((service, country), []).append(str(num))
        sent = 0
        for (service, country), nums in groups.items():
            fname = f"{_fs_sanitize(country)}_{_fs_sanitize(service)}_used.txt"
            content = "\n".join(nums).encode('utf-8')
            send_document(chat_id, fname, content)
            sent += 1
        answer_callback(call["id"], f"✅ Sent {sent} file(s), separated by service &amp; country.", show_alert=True)

    elif data == "restock_used":
        if not used_numbers_list:
            answer_callback(call["id"], "❌ No used numbers to restock!", show_alert=True)
            return
        restocked = 0
        for entry in list(used_numbers_list):
            if isinstance(entry, dict):
                num, service, country = entry.get("num"), entry.get("service", "UNKNOWN"), entry.get("country", "UNKNOWN")
            else:
                # Legacy plain-string entries (no service/country info) — restock as UNKNOWN.
                num, service, country = entry, "UNKNOWN", "UNKNOWN"
            if not num:
                continue
            target_b_id = None
            for b_id, b_data in number_batches.items():
                if b_data.get("service") == service and b_data.get("country") == country:
                    target_b_id = b_id
                    break
            if not target_b_id:
                target_b_id = _fs_batch_id(service, country)
            with number_batches_lock:
                if target_b_id not in number_batches:
                    number_batches[target_b_id] = {"filename": "restocked_used_numbers.txt", "service": service, "country": country, "numbers": []}
                number_batches[target_b_id]["numbers"].append({"num": num, "shares": 0, "used_by": []})
            restocked += 1
            _fs_sync_batch(target_b_id)
        used_numbers_list.clear()
        save_db()
        kb = {"inline_keyboard": [[{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]]}
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['ok']} <b>{restocked}</b> used number(s) added back to stock!"), reply_markup=kb)
        answer_callback(call["id"])

    elif data == "show_unused":
        unused_count = sum(len(b["numbers"]) for b in number_batches.values())
        kb = {"inline_keyboard": [[{"text": "Download TXT", "icon_custom_emoji_id": "5257969839313526622", "callback_data": "dlu_svc", "style": "primary"}], [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]]}
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['rocket']} <b>Total Unused Numbers:</b> {unused_count}"), reply_markup=kb)

    elif data == "dlu_svc":
        services = sorted(set(b["service"] for b in number_batches.values() if b.get("numbers")))
        if not services:
            answer_callback(call["id"], "❌ No unused numbers available!", show_alert=True)
            return
        kb = []
        for s in services:
            svc_count = sum(len(b["numbers"]) for b in number_batches.values() if b.get("service") == s)
            icon_id, icon_char = _get_svc_icon_info(s)
            label = f"{s} ({svc_count})"
            btn = {"text": label, "callback_data": f"dlu_cty_{s}", "style": "primary"}
            if icon_id:
                btn["icon_custom_emoji_id"] = icon_id
            elif icon_char:
                btn["text"] = f"{icon_char} {label}"
            kb.append([btn])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "show_unused", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['pin']} <b>Download Unused Numbers</b>\n\nSelect the service:"), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data.startswith("dlu_cty_"):
        service = data[len("dlu_cty_"):]
        countries = sorted(set(b["country"] for b in number_batches.values() if b["service"] == service and b.get("numbers")))
        if not countries:
            answer_callback(call["id"], "❌ No unused numbers found for this service.", show_alert=True)
            return
        flags_db = bot_settings.get("premium_flags", {})
        kb = []
        for c in countries:
            display_name, _ = _flag_display(c)
            base_c = c.split(" ")[0]
            emoji_id = "5780471598922337683"
            for flag_code, flag_data in flags_db.items():
                iso = flag_data.get("iso", "").upper()
                name = flag_data.get("name", "").upper()
                if c == flag_code or _country_code_matches(c, iso, name) or base_c == flag_code or _country_code_matches(base_c, iso, name):
                    if "id" in flag_data:
                        emoji_id = flag_data["id"]
                        break
            c_count = sum(len(b["numbers"]) for b in number_batches.values() if b.get("service") == service and b.get("country") == c)
            kb.append([{"text": f"{display_name} ({c_count})", "icon_custom_emoji_id": emoji_id, "callback_data": f"dlu_go_{service}||{c}", "style": "success"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "dlu_svc", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['pin']} <b>{service}</b>\n\nSelect the country:"), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data.startswith("dlu_go_"):
        payload = data[len("dlu_go_"):]
        service, country = payload.split("||", 1) if "||" in payload else (payload, "UNKNOWN")
        nums = [n["num"] for b in number_batches.values() if b.get("service") == service and b.get("country") == country for n in b.get("numbers", [])]
        if not nums:
            answer_callback(call["id"], "❌ No unused numbers found for this selection.", show_alert=True)
            return
        fname = f"{_fs_sanitize(country)}_{_fs_sanitize(service)}_unused.txt"
        content = "\n".join(nums).encode('utf-8')
        send_document(chat_id, fname, content)
        answer_callback(call["id"], f"✅ Sent {len(nums)} number(s).", show_alert=True)

    elif data == "view_stock":
        # Group by (service, country) — each country gets its own stock line
        svc_country = {}
        for b_data in number_batches.values():
            svc = b_data.get("service") or "UNKNOWN"
            cntry = b_data.get("country") or "UNKNOWN"
            key = (svc, cntry)
            svc_country[key] = svc_country.get(key, 0) + len(b_data.get("numbers", []))
        # Drop entries with zero numbers so empty batches don't pollute the view
        svc_country = {k: v for k, v in svc_country.items() if v > 0}
        if not svc_country:
            txt = f"{PEM['no']} No stock available. Upload numbers first."
        else:
            lines = [f"━━━━━━━━━━━━━━━━━━", f"《 {PEM['graph']} <b>STOCK OVERVIEW</b> 》", "━━━━━━━━━━━━━━━━━━"]
            flags_db = bot_settings.get("premium_flags", {})

            # Build per-service groups sorted by total stock descending
            by_svc = {}
            for (svc, cntry), count in svc_country.items():
                by_svc.setdefault(svc, []).append((cntry, count))
            for svc in sorted(by_svc.keys(), key=lambda s: -sum(c for _, c in by_svc[s])):
                _sfn2, srv_html = get_service_info_html(svc)
                # Sort countries within each service by stock descending
                for cntry, count in sorted(by_svc[svc], key=lambda x: -x[1]):
                    # _flag_display handles suffixed keys like "58 1" → "Venezuela 1" ✅
                    c_display, flag_html = _flag_display(cntry)
                    lines.append(f"{_format_svc(_sfn2, srv_html)} | {flag_html} {c_display} — <code>{count}</code>")

            lines.append("━━━━━━━━━━━━━━━━━━")
            lines.append(f"{PEM['num']} <b>Total:</b> <code>{sum(svc_country.values())}</code> number(s)")
            txt = "\n".join(lines)
        kb = {"inline_keyboard": [[{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]]}
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup=kb)
        answer_callback(call["id"])

    elif data == "num_mgmt":
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        edit_message(chat_id, msg_id, render_body_text(f"📂 <b>NUMBER Management</b>\n\nSelect an action:"), reply_markup=num_mgmt_keyboard())
        answer_callback(call["id"])

    elif data == "num_lock":
        # ── Number Lock: show all services ──────────────────────────────────
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        local_srvs  = sorted(set(b["service"] for b in number_batches.values()))
        voltx_srvs  = sorted(bot_settings.get("voltx_services", {}).keys())
        stex_srvs   = sorted(bot_settings.get("stex_services",  {}).keys())
        ivasms_srvs = sorted(bot_settings.get("ivasms_services", {}).keys())
        mk_srvs     = sorted(bot_settings.get("mknetwork_services", {}).keys())
        all_srvs = sorted(set(local_srvs + voltx_srvs + stex_srvs + ivasms_srvs + mk_srvs))
        if not all_srvs:
            answer_callback(call["id"], "❌ No services found. Upload numbers first.", show_alert=True)
            return
        kb = []
        for s in all_srvs:
            kb.append([_svc_btn(s, f"nl_svc_{s}", "primary")])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "num_mgmt", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text(
            f"🔒 <b>Number Lock</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"Select a service to manage country locks:"
        ), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data.startswith("nl_svc_"):
        # ── Number Lock: show countries for chosen service ───────────────────
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        service = data[len("nl_svc_"):]
        local_cnts  = set(b["country"] for b in number_batches.values() if b["service"] == service)
        voltx_cnts  = set(bot_settings.get("voltx_services", {}).get(service, {}).keys())
        stex_cnts   = set(bot_settings.get("stex_services",  {}).get(service, {}).keys())
        ivasms_cnts = set(bot_settings.get("ivasms_services", {}).get(service, {}).keys())
        mk_cnts     = set(bot_settings.get("mknetwork_services", {}).get(service, {}).keys())
        all_countries = sorted(local_cnts.union(voltx_cnts).union(stex_cnts).union(ivasms_cnts).union(mk_cnts))
        if not all_countries:
            answer_callback(call["id"], "❌ No countries found for this service.", show_alert=True)
            return

        flags_db = bot_settings.get("premium_flags", {})

        # Build header with service emoji
        icon_id, icon_char = _get_svc_icon_info(service)
        svc_label = service
        if icon_id:
            svc_label = f'<tg-emoji emoji-id="{icon_id}">{icon_char or "📱"}</tg-emoji> {service}'
        elif icon_char:
            svc_label = f"{icon_char} {service}"

        kb = []
        for c in all_countries:
            # Resolve country display name and emoji
            display_name, _ = _flag_display(c)
            base_c = c.split(" ")[0]
            flag_emoji_id = "5780471598922337683"
            for flag_code, flag_data in flags_db.items():
                iso = flag_data.get("iso", "").upper()
                name = flag_data.get("name", "").upper()
                if c == flag_code or _country_code_matches(c, iso, name) or base_c == flag_code or _country_code_matches(base_c, iso, name):
                    if "id" in flag_data:
                        flag_emoji_id = flag_data["id"]
                    break

            # Stock count for this country
            stock = sum(
                len(b["numbers"])
                for b in number_batches.values()
                if b.get("service") == service and b.get("country") == c
            )

            locked = is_country_locked(service, c)
            # Action label = what clicking will DO (opposite of current state)
            lock_label = "🔓 Unlock" if locked else "🔒 Lock"
            btn_text = f"{display_name}  Stock:{stock}  {lock_label}"
            btn_style = "danger" if locked else "success"

            kb.append([{
                "text": btn_text,
                "icon_custom_emoji_id": flag_emoji_id,
                "callback_data": f"nl_toggle_{service}||{c}",
                "style": btn_style
            }])

        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "num_lock", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text(
            f"🔒 <b>Number Lock</b> — {svc_label}\n━━━━━━━━━━━━━━━━━━\n"
            f"🔒 Lock = Country hidden from users\n"
            f"✅ Unlock = Country visible to users\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"Tap a country to toggle its lock:"
        ), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data.startswith("nl_toggle_"):
        # ── Number Lock: toggle lock for service+country ─────────────────────
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        payload = data[len("nl_toggle_"):]
        if "||" not in payload:
            answer_callback(call["id"], "❌ Invalid request.", show_alert=True)
            return
        service, country = payload.split("||", 1)

        if "locked_countries" not in bot_settings:
            bot_settings["locked_countries"] = {}
        locked = bot_settings["locked_countries"]

        if service not in locked:
            locked[service] = []

        if country in locked[service]:
            locked[service].remove(country)
            status_msg = f"✅ {country} unlocked for {service}"
        else:
            locked[service].append(country)
            status_msg = f"🔒 {country} locked for {service}"

        save_db()
        answer_callback(call["id"], status_msg, show_alert=True)

        # Refresh the country list for this service
        handle_callback({
            "message": {"chat": {"id": chat_id}, "message_id": msg_id},
            "data": f"nl_svc_{service}",
            "id": "internal"
        })
        return

    elif data == "manage_rate":
        # ── Manage Rate: show all services ──────────────────────────────────
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        local_srvs  = sorted(set(b["service"] for b in number_batches.values()))
        voltx_srvs  = sorted(bot_settings.get("voltx_services", {}).keys())
        stex_srvs   = sorted(bot_settings.get("stex_services",  {}).keys())
        ivasms_srvs = sorted(bot_settings.get("ivasms_services", {}).keys())
        mk_srvs     = sorted(bot_settings.get("mknetwork_services", {}).keys())
        all_srvs   = sorted(set(local_srvs + voltx_srvs + stex_srvs + ivasms_srvs + mk_srvs))
        if not all_srvs:
            answer_callback(call["id"], "❌ No services found. Upload numbers first.", show_alert=True)
            return
        kb = []
        for s in all_srvs:
            kb.append([_svc_btn(s, f"mr_svc_{s}", "primary")])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "num_mgmt", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text(
            f"💰 <b>Manage Rate</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"Select a service to manage country rates:"
        ), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data.startswith("mr_svc_"):
        # ── Manage Rate: show countries for chosen service ───────────────────
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        service = data[len("mr_svc_"):]
        local_cnts  = set(b["country"] for b in number_batches.values() if b["service"] == service)
        voltx_cnts  = set(bot_settings.get("voltx_services", {}).get(service, {}).keys())
        stex_cnts   = set(bot_settings.get("stex_services",  {}).get(service, {}).keys())
        ivasms_cnts = set(bot_settings.get("ivasms_services", {}).get(service, {}).keys())
        mk_cnts     = set(bot_settings.get("mknetwork_services", {}).get(service, {}).keys())
        all_countries = sorted(local_cnts.union(voltx_cnts).union(stex_cnts).union(ivasms_cnts).union(mk_cnts))
        if not all_countries:
            answer_callback(call["id"], "❌ No countries found for this service.", show_alert=True)
            return

        flags_db = bot_settings.get("premium_flags", {})
        svc_prices = bot_settings.get("service_country_prices", {}).get(service, {})
        default_rate = bot_settings.get("service_otp_prices", {}).get(service, bot_settings.get("otp_reward", 0.1))

        icon_id, icon_char = _get_svc_icon_info(service)
        svc_label = service
        if icon_id:
            svc_label = f'<tg-emoji emoji-id="{icon_id}">{icon_char or "📱"}</tg-emoji> {service}'
        elif icon_char:
            svc_label = f"{icon_char} {service}"

        kb = []
        for c in all_countries:
            # _flag_display handles suffixed keys like "58 1" → "Venezuela 1"
            display_name, _ = _flag_display(c)
            # Resolve emoji_id — check full key AND base code for suffixed entries
            base_c = c.split(" ")[0]
            flag_emoji_id = "5780471598922337683"
            for flag_code, flag_data in flags_db.items():
                fiso  = flag_data.get("iso",  "").upper()
                fname = flag_data.get("name", "").upper()
                if (flag_code == c or _country_code_matches(c, fiso, fname) or
                        flag_code == base_c or _country_code_matches(base_c, fiso, fname)):
                    if "id" in flag_data:
                        flag_emoji_id = flag_data["id"]
                    break
            cur_rate = svc_prices.get(c, default_rate)
            btn_text = f"{display_name}  —  {format_currency(cur_rate)}/OTP"
            kb.append([{
                "text": btn_text,
                "icon_custom_emoji_id": flag_emoji_id,
                "callback_data": f"mr_cnt_{service}||{c}",
                "style": "primary"
            }])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_rate", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text(
            f"💰 <b>Manage Rate</b> — {svc_label}\n━━━━━━━━━━━━━━━━━━\n"
            f"Select a country to update its OTP rate:"
        ), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data.startswith("mr_cnt_"):
        # ── Manage Rate: prompt for new rate for service+country ─────────────
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        payload = data[len("mr_cnt_"):]
        if "||" not in payload:
            answer_callback(call["id"], "❌ Invalid request.", show_alert=True)
            return
        service, country = payload.split("||", 1)
        svc_prices = bot_settings.get("service_country_prices", {}).get(service, {})
        default_rate = bot_settings.get("service_otp_prices", {}).get(service, bot_settings.get("otp_reward", 0.1))
        cur_rate = svc_prices.get(country, default_rate)
        country_name, flag_html = _flag_display(country)
        temp_data[chat_id] = {"mr_service": service, "mr_country": country, "mr_msg_id": msg_id}
        user_states[chat_id] = "wait_for_mr_rate"
        edit_message(chat_id, msg_id, render_body_text(
            f"💰 <b>Manage Rate</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"Service: <b>{service}</b>\n"
            f"Country: {flag_html} <b>{country_name}</b>\n"
            f"Current Rate: <b>{format_currency(cur_rate)}</b>\n\n"
            f"Enter the new OTP rate (e.g. <code>0.5</code>)\n"
            f"Enter <code>0</code> for no reward:"
        ), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"mr_svc_{service}", "style": "danger"}]]})
        answer_callback(call["id"])

    elif data == "update_num":
        services = sorted(set(b["service"] for b in number_batches.values()))
        if not services:
            answer_callback(call["id"], "❌ No existing services found. Use 'Upload Number' first to create one.", show_alert=True)
            return
        kb = []
        for s in services:
            kb.append([_svc_btn(s, f"upd_svc_{s}", "primary")])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['pin']} <b>Update Number</b>\n\nSelect the service to add numbers to:"), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data.startswith("upd_svc_"):
        service = data[len("upd_svc_"):]
        countries = sorted(set(b["country"] for b in number_batches.values() if b["service"] == service))
        if not countries:
            answer_callback(call["id"], "❌ No countries found for this service.", show_alert=True)
            return
        flags_db = bot_settings.get("premium_flags", {})
        kb = []
        for c in countries:
            display_name, _ = _flag_display(c)
            base_c = c.split(" ")[0]
            emoji_id = "5780471598922337683"
            for flag_code, flag_data in flags_db.items():
                iso = flag_data.get("iso", "").upper()
                name = flag_data.get("name", "").upper()
                if c == flag_code or _country_code_matches(c, iso, name) or base_c == flag_code or _country_code_matches(base_c, iso, name):
                    if "id" in flag_data:
                        emoji_id = flag_data["id"]
                        break
            kb.append([{"text": display_name, "icon_custom_emoji_id": emoji_id, "callback_data": f"upd_cty_{service}||{c}", "style": "success"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "update_num", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['pin']} <b>{service}</b>\n\nSelect the country to add numbers to:"), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data.startswith("upd_cty_"):
        payload = data[len("upd_cty_"):]
        service, country = payload.split("||", 1) if "||" in payload else (payload, "UNKNOWN")
        temp_data[chat_id] = {"upd_service": service, "upd_country": country}
        user_states[chat_id] = "wait_for_upd_txt"
        country_name, flag_html = _flag_display(country)
        edit_message(chat_id, msg_id, render_body_text(
            f"{PEM['pin']} <b>{service}</b> / {flag_html} <b>{country_name}</b>\n\n"
            f"📂 Upload your numbers file.\n"
            f"✅ Supported: <code>.txt, .csv, .xlsx, .xls, .tsv, .json, .ods, .docx, .xml, .html, .vcf, .zip</code>\n"
            f"🔎 Only valid numbers are extracted &amp; duplicates already in stock are skipped automatically."
        ), reply_markup={"inline_keyboard": [[{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "update_num", "style": "danger"}]]})
        answer_callback(call["id"])

    elif data == "lb_main":
        txt = f"━━━━━━━━━━━━━━━\n《 {PEM['admin']} <b>LEADER BOARD MENU</b> 》\n━━━━━━━━━━━━━━━\n<i>Select a category to view the top performers or history.</i>\n━━━━━━━━━━━━━━━"
        kb = [
            [{"text": "Top Referrers", "icon_custom_emoji_id": "5420145051336485498", "callback_data": "lb_top_refs", "style": "primary"}],
            [{"text": "Top OTP Receivers", "icon_custom_emoji_id": "5353001161878182134", "callback_data": "lb_top_otps", "style": "primary"}],
            [{"text": "Withdrawal History", "icon_custom_emoji_id": "5348469219761626211", "callback_data": "wh_page_0", "style": "success"}],
            [{"text": "Back to Admin", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "back_to_admin", "style": "danger"}]
        ]
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup={"inline_keyboard": kb})
        answer_callback(call["id"])

    elif data.startswith("lb_"):
        # BUG FIX: use slice — .replace("lb_", "") would strip every occurrence
        # of "lb_" inside the string, not just the leading prefix.
        sub = data[len("lb_"):]
        edit_message(chat_id, msg_id, render_body_text("⌛ <i>Fetching Data...</i>"))
        
        num_map = {"1": "1️⃣", "2": "2️⃣", "3": "3️⃣", "4": "4️⃣", "5": "5️⃣", "6": "6️⃣", "7": "7️⃣", "8": "8️⃣", "9": "9️⃣", "0": "0️⃣"}
        def get_p_num(n): return "".join([num_map.get(c, c) for c in str(n)])
        
        try:
            if sub == "top_refs":
                title, field, limit, icon = "TOP 5 REFERRERS", "total_refers", 5, PEM.get('user', '👥')
                with db_lock:
                    conn = get_db_conn()
                    rows = conn.execute(f"SELECT user_id, {field} FROM users WHERE {field}>0 ORDER BY {field} DESC LIMIT {limit}").fetchall()
                    conn.close()
                res_txt = ""
                # BUG FIX: use len(rows) not limit for the └ check — if fewer
                # rows exist than the limit, count never reaches limit and every
                # row incorrectly shows ├ (open branch) instead of └ (last item).
                _total = len(rows)
                for count, row in enumerate(rows, start=1):
                    p = "└" if count == _total else "├"
                    res_txt += f"{p} {get_p_num(count)} <a href='tg://user?id={row[0]}'>{row[0]}</a> ➔ <b>{row[1]}</b>\n"
                if not res_txt: res_txt = "└ <i>No data found.</i>\n"

            elif sub == "top_otps":
                title, field, limit, icon = "TOP 5 OTP RECEIVERS", "total_otps", 5, PEM.get('msg', '📩')
                with db_lock:
                    conn = get_db_conn()
                    rows = conn.execute(f"SELECT user_id, {field} FROM users WHERE {field}>0 ORDER BY {field} DESC LIMIT {limit}").fetchall()
                    conn.close()
                res_txt = ""
                _total = len(rows)
                for count, row in enumerate(rows, start=1):
                    p = "└" if count == _total else "├"
                    res_txt += f"{p} {get_p_num(count)} <a href='tg://user?id={row[0]}'>{row[0]}</a> ➔ <b>{row[1]}</b>\n"
                if not res_txt: res_txt = "└ <i>No data found.</i>\n"

            elif sub == "w_history":
                title, limit, icon = "LAST 10 WITHDRAWALS", 10, PEM.get('money', '💸')
                with db_lock:
                    conn = get_db_conn()
                    ws = conn.execute("SELECT user_id, amount, status, COALESCE(fee,0) FROM withdrawals ORDER BY timestamp DESC LIMIT 10").fetchall()
                    conn.close()
                res_txt = ""
                _total = len(ws)
                for count, w in enumerate(ws, start=1):
                    s = str(w[2]).lower()
                    stat_icon = PEM.get('ok','✅') if s in ["approved","success"] else PEM.get('no','❌') if s=="rejected" else "⏳"
                    p = "└" if count == _total else "├"
                    _amt_txt = (f"<b>{format_currency(max(w[1] - w[3], 0.0))}</b> (req {format_currency(w[1])})"
                                if w[3] and w[3] > 0 else f"<b>{w[1]}</b>")
                    res_txt += f"{p} {get_p_num(count)} <a href='tg://user?id={w[0]}'>{w[0]}</a> ➔ {_amt_txt} {stat_icon}\n"
                if not res_txt: res_txt = "└ <i>No history found.</i>\n"

            final_msg = f"━━━━━━━━━━━━━━━\n{icon} <b>{title}</b>\n━━━━━━━━━━━━━━━\n{res_txt}━━━━━━━━━━━━━━━"
            kb = [[{"text": "Refresh", "icon_custom_emoji_id": "5798596554184986461", "callback_data": data, "style": "success"}, {"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "lb_main", "style": "danger"}]]
            edit_message(chat_id, msg_id, render_body_text(final_msg), reply_markup={"inline_keyboard": kb})

        except Exception as e:
            edit_message(chat_id, msg_id, render_body_text(f"❌ Error: {e}"), reply_markup={"inline_keyboard": [[{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "lb_main", "style": "danger"}]]})
        answer_callback(call["id"])

    elif data == "wh_noop":
        answer_callback(call["id"])   # page indicator button — do nothing

    elif data == "wh_download":
        # ── Download last-100 history as .txt ───────────────────────────────
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        answer_callback(call["id"], "⏳ Generating file…", show_alert=False)
        try:
            with db_lock:
                conn = get_db_conn()
                rows = conn.execute(
                    "SELECT w.id, w.user_id, w.amount, w.method, w.account, w.status, w.timestamp, "
                    "u.username, u.first_name "
                    "FROM withdrawals w LEFT JOIN users u ON w.user_id = u.user_id "
                    "ORDER BY w.timestamp DESC LIMIT 100"
                ).fetchall()
                conn.close()

            cur  = "BDT"
            rate = _bdt_rate()

            output = io.StringIO()
            writer = csv.writer(output, quoting=csv.QUOTE_ALL)
            writer.writerow(["Username", "UserID", "Amount", "Currency", "Method", "Account", "Status", "Date"])
            for r in rows:
                _, user_id, amount, method, account, status, ts, username, first_name = r
                display   = f"@{username}" if username else (first_name or f"User_{user_id}")
                converted = (amount or 0.0) * rate
                date_str  = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts is not None else ""
                writer.writerow([display, user_id, f"{converted:.6f}", cur, method or "", account or "", status, date_str])

            content  = output.getvalue()
            date_now = datetime.now().strftime("%Y-%m-%d")
            filename = f"withdrawal_history_{date_now}.csv"
            send_document(chat_id, filename, content.encode("utf-8"))
        except Exception as e:
            send_message(chat_id, render_body_text(f"❌ Failed to generate file: {e}"))

    elif data == "back_to_admin":
        if chat_id in user_states: del user_states[chat_id]
        edit_message(chat_id, msg_id, get_admin_text(), reply_markup=admin_panel_keyboard())
        
    elif data == "system_settings":
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['gear']} <b>System Settings</b>\nManage advanced bot configurations below:"), reply_markup=system_settings_keyboard())

    elif data == "open_settings":
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['gear']} <b>Settings</b>\nManage maintenance mode & broadcast below:"), reply_markup=settings_keyboard())

    elif data == "toggle_maintenance":
        bot_settings["maintenance_mode"] = not bot_settings.get("maintenance_mode", False)
        save_db()
        state_txt = "ENABLED 🟢" if bot_settings["maintenance_mode"] else "DISABLED 🔴"
        answer_callback(call["id"], f"Maintenance Mode {state_txt}", show_alert=True)
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['gear']} <b>Settings</b>\nManage maintenance mode & broadcast below:"), reply_markup=settings_keyboard())

    elif data == "toggle_numbers_broadcast":
        bot_settings["numbers_broadcast_on"] = not bot_settings.get("numbers_broadcast_on", True)
        save_db()
        state_txt = "ON 🟢" if bot_settings["numbers_broadcast_on"] else "OFF 🔴"
        answer_callback(call["id"], f"Numbers Broadcast {state_txt}", show_alert=True)
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['gear']} <b>Settings</b>\nManage maintenance mode & broadcast below:"), reply_markup=settings_keyboard())

    elif data == "select_currency":
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['gear']} <b>Select Currency</b>\nChoose the currency to display across the bot:"), reply_markup=currency_select_keyboard())

    elif data.startswith("set_currency_"):
        new_cur = data.replace("set_currency_", "")
        if new_cur in bot_settings.get("currency_rates", {}):
            bot_settings["currency"] = new_cur
            save_db()
            answer_callback(call["id"], f"Currency set to {new_cur}", show_alert=True)
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['gear']} <b>Select Currency</b>\nChoose the currency to display across the bot:"), reply_markup=currency_select_keyboard())

    elif data == "voltx_control":
        edit_message(chat_id, msg_id, render_body_text(f"⚡ <b>Voltx Control Panel</b>\n\nTotal API Keys: {len(bot_settings.get('voltx_keys', []))}\nManage your Voltx API Keys below:"), reply_markup=voltx_control_keyboard())

    elif data == "add_voltx_key":
        user_states[chat_id] = "wait_for_add_voltx_key"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the new Voltx API Key:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "voltx_control", "style": "danger"}]]})

    elif data == "view_voltx_keys":
        kb = []
        for idx, key in enumerate(bot_settings.get("voltx_keys", [])):
            safe_name = key[:10] + "..." if len(key)>10 else key
            kb.append([{"text": f"Delete {safe_name}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"del_vtx_{idx}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "voltx_control", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text("🗑 <b>Select Voltx Key to Delete:</b>"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("del_vtx_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings.get("voltx_keys", [])):
            del bot_settings["voltx_keys"][idx]
            save_db()
            answer_callback(call["id"], "✅ Voltx Key Deleted!", show_alert=True)
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "view_voltx_keys", "id": "internal"})

    elif data == "voltx_search_country":
        kb = []
        for idx, c in enumerate(bot_settings.get("voltx_search_countries", [])):
            kb.append([{"text": f"Delete {c}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"del_vsc_{idx}", "style": "danger"}])
        kb.append([{"text": "Add Country Code", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_voltx_search_country", "style": "success"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "voltx_control", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text("🌍 <b>Voltx Allowed Ranges:</b>\nOnly these ranges/codes will be allowed in Voltx Number Lookup."), reply_markup={"inline_keyboard": kb})

    elif data == "add_voltx_search_country":
        user_states[chat_id] = "wait_for_add_vsc"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the Voltx Range Code (e.g. 26134):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "voltx_search_country", "style": "danger"}]]})

    elif data.startswith("del_vsc_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings.get("voltx_search_countries", [])):
            del bot_settings["voltx_search_countries"][idx]
            save_db()
            answer_callback(call["id"], "✅ Voltx Range Deleted!", show_alert=True)
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "voltx_search_country", "id": "internal"})

    elif data == "manage_voltx_srv":
        kb = []
        srvs = bot_settings.get("voltx_services", {})
        for srv in srvs:
            kb.append([_svc_btn(srv, f"vx_srv_{srv}", "primary")])
        kb.append([{"text": "Add New Service", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "vx_add_srv", "style": "success"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "voltx_control", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text("⚡ <b>Voltx Services Manager</b>\nManage your API-based dynamic services below:"), reply_markup={"inline_keyboard": kb})

    elif data == "vx_add_srv":
        user_states[chat_id] = "wait_vx_srv_name"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Enter Service Name (e.g. TELEGRAM):"), reply_markup=get_cancel_kb())

    elif data.startswith("vx_srv_"):
        srv = data.replace("vx_srv_", "")
        kb = []
        countries = bot_settings["voltx_services"].get(srv, {})
        flags_db = bot_settings.get("premium_flags", {})
        for c in countries:
            emoji_id = "5780471598922337683"
            for flag_code, flag_data in flags_db.items():
                iso = flag_data.get("iso", "").upper()
                name = flag_data.get("name", "").upper()
                if _country_code_matches(c, iso, name):
                    if "id" in flag_data: emoji_id = flag_data["id"]; break
            kb.append([{"text": f"{c} ({len(countries[c])} Ranges)", "icon_custom_emoji_id": emoji_id, "callback_data": f"vx_cnt_{srv}_{c}", "style": "primary"}])
        kb.append([{"text": "Add Country", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"vx_add_cnt_{srv}", "style": "success"}])
        kb.append([{"text": "Delete Service", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"vx_del_srv_{srv}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_voltx_srv", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text(f"📂 <b>Service: {srv}</b>\nManage countries for this service:"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("vx_add_cnt_"):
        srv = data.replace("vx_add_cnt_", "")
        user_states[chat_id] = "wait_vx_cnt_name"
        temp_data[chat_id] = {"msg_id": msg_id, "srv": srv}
        edit_message(chat_id, msg_id, render_body_text(f"🌍 Enter Country Name for <b>{srv}</b> (e.g. BD, INDIA):"), reply_markup=get_cancel_kb())

    elif data.startswith("vx_cnt_"):
        parts = data.split("_")
        srv, cnt = parts[2], parts[3]
        ranges = bot_settings["voltx_services"][srv].get(cnt, [])
        kb = []
        row = []
        for r in ranges:
            row.append({"text": f"Delete {r}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"vx_dr_{srv}_{cnt}_{r}", "style": "danger"})
            if len(row) == 2:
                kb.append(row)
                row = []
        if row: kb.append(row)
        kb.append([{"text": "Add Range", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"vx_addr_{srv}_{cnt}", "style": "success"}])
        kb.append([{"text": "Delete Entire Country", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"vx_del_cnt_{srv}_{cnt}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"vx_srv_{srv}", "style": "primary"}])
        txt = f"📍 <b>Service: {srv} | Country: {cnt}</b>\n\n<b>Total Ranges:</b> {len(ranges)}\n<i>Click on a range below to delete it, or add a new one.</i>"
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup={"inline_keyboard": kb})

    elif data.startswith("vx_addr_"):
        parts = data.split("_")
        srv, cnt = parts[2], parts[3]
        user_states[chat_id] = "wait_vx_addr"
        temp_data[chat_id] = {"msg_id": msg_id, "srv": srv, "cnt": cnt}
        edit_message(chat_id, msg_id, render_body_text(f"📝 Send the new Range for <b>{cnt}</b> (e.g. 26134):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"vx_cnt_{srv}_{cnt}", "style": "danger"}]]})

    elif data.startswith("vx_dr_"):
        parts = data.split("_")
        srv, cnt, rng = parts[2], parts[3], parts[4]
        if rng in bot_settings["voltx_services"].get(srv, {}).get(cnt, []):
            bot_settings["voltx_services"][srv][cnt].remove(rng)
            save_db()
            answer_callback(call["id"], f"✅ Range {rng} deleted!", show_alert=True)
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"vx_cnt_{srv}_{cnt}", "id": "internal"})

    elif data.startswith("vx_del_srv_"):
        srv = data.replace("vx_del_srv_", "")
        if srv in bot_settings["voltx_services"]: del bot_settings["voltx_services"][srv]
        save_db()
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "manage_voltx_srv", "id": "internal"})

    elif data.startswith("vx_del_cnt_"):
        parts = data.split("_")
        srv, cnt = parts[3], parts[4]
        if cnt in bot_settings["voltx_services"].get(srv, {}): del bot_settings["voltx_services"][srv][cnt]
        save_db()
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"vx_srv_{srv}", "id": "internal"})

    # ═══════════════════════════════════════════════════
    # STEX SMS PANEL — same logic as Voltx, different API
    # ═══════════════════════════════════════════════════
    elif data == "stex_control":
        edit_message(chat_id, msg_id, render_body_text(f"📡 <b>STEX SMS Control Panel</b>\n\nTotal API Keys: {len(bot_settings.get('stex_keys', []))}\nManage your STEX API Keys below:"), reply_markup=stex_control_keyboard())

    elif data == "add_stex_key":
        user_states[chat_id] = "wait_for_add_stex_key"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the new STEX API Key:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "stex_control", "style": "danger"}]]})

    elif data == "view_stex_keys":
        kb = []
        for idx, key in enumerate(bot_settings.get("stex_keys", [])):
            safe_name = key[:10] + "..." if len(key) > 10 else key
            kb.append([{"text": f"Delete {safe_name}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"del_stx_{idx}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "stex_control", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text("🗑 <b>Select STEX Key to Delete:</b>"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("del_stx_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings.get("stex_keys", [])):
            del bot_settings["stex_keys"][idx]
            save_db()
            answer_callback(call["id"], "✅ STEX Key Deleted!", show_alert=True)
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "view_stex_keys", "id": "internal"})

    elif data == "stex_search_country":
        kb = []
        for idx, c in enumerate(bot_settings.get("stex_search_countries", [])):
            kb.append([{"text": f"Delete {c}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"del_ssc_{idx}", "style": "danger"}])
        kb.append([{"text": "Add Range Code", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_stex_search_country", "style": "success"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "stex_control", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text("🌍 <b>STEX Allowed Ranges:</b>\nOnly these range IDs will be used in STEX Number Lookup."), reply_markup={"inline_keyboard": kb})

    elif data == "add_stex_search_country":
        user_states[chat_id] = "wait_for_add_ssc"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the STEX Range ID (e.g. 22501):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "stex_search_country", "style": "danger"}]]})

    elif data.startswith("del_ssc_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings.get("stex_search_countries", [])):
            del bot_settings["stex_search_countries"][idx]
            save_db()
            answer_callback(call["id"], "✅ STEX Range Deleted!", show_alert=True)
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "stex_search_country", "id": "internal"})

    elif data == "manage_stex_srv":
        kb = []
        srvs = bot_settings.get("stex_services", {})
        for srv in srvs:
            kb.append([_svc_btn(srv, f"stx_srv_{srv}", "primary")])
        kb.append([{"text": "Add New Service", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "stx_add_srv", "style": "success"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "stex_control", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text("📡 <b>STEX Services Manager</b>\nManage your STEX API-based dynamic services below:"), reply_markup={"inline_keyboard": kb})

    elif data == "stx_add_srv":
        user_states[chat_id] = "wait_stx_srv_name"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Enter Service Name (e.g. WHATSAPP):"), reply_markup=get_cancel_kb())

    elif data.startswith("stx_srv_"):
        srv = data.replace("stx_srv_", "")
        kb = []
        countries = bot_settings["stex_services"].get(srv, {})
        flags_db = bot_settings.get("premium_flags", {})
        for c in countries:
            emoji_id = "5780471598922337683"
            for flag_code, flag_data in flags_db.items():
                iso = flag_data.get("iso", "").upper()
                name = flag_data.get("name", "").upper()
                if _country_code_matches(c, iso, name):
                    if "id" in flag_data: emoji_id = flag_data["id"]; break
            kb.append([{"text": f"{c} ({len(countries[c])} Ranges)", "icon_custom_emoji_id": emoji_id, "callback_data": f"stx_cnt_{srv}_{c}", "style": "primary"}])
        kb.append([{"text": "Add Country", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"stx_add_cnt_{srv}", "style": "success"}])
        kb.append([{"text": "Delete Service", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"stx_del_srv_{srv}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_stex_srv", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text(f"📂 <b>STEX Service: {srv}</b>\nManage countries for this service:"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("stx_add_cnt_"):
        srv = data.replace("stx_add_cnt_", "")
        user_states[chat_id] = "wait_stx_cnt_name"
        temp_data[chat_id] = {"msg_id": msg_id, "srv": srv}
        edit_message(chat_id, msg_id, render_body_text(f"🌍 Enter Country Name for <b>{srv}</b> (e.g. SA, INDIA):"), reply_markup=get_cancel_kb())

    elif data.startswith("stx_cnt_"):
        parts = data.split("_")
        srv, cnt = parts[2], parts[3]
        ranges = bot_settings["stex_services"][srv].get(cnt, [])
        kb = []
        row = []
        for r in ranges:
            row.append({"text": f"Delete {r}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"stx_dr_{srv}_{cnt}_{r}", "style": "danger"})
            if len(row) == 2:
                kb.append(row); row = []
        if row: kb.append(row)
        kb.append([{"text": "Add Range ID", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"stx_addr_{srv}_{cnt}", "style": "success"}])
        kb.append([{"text": "Delete Entire Country", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"stx_del_cnt_{srv}_{cnt}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"stx_srv_{srv}", "style": "primary"}])
        txt = f"📍 <b>STEX: {srv} | {cnt}</b>\n\n<b>Total Ranges:</b> {len(ranges)}\n<i>Click a range to delete, or add a new one.</i>"
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup={"inline_keyboard": kb})

    elif data.startswith("stx_addr_"):
        parts = data.split("_")
        srv, cnt = parts[2], parts[3]
        user_states[chat_id] = "wait_stx_addr"
        temp_data[chat_id] = {"msg_id": msg_id, "srv": srv, "cnt": cnt}
        edit_message(chat_id, msg_id, render_body_text(f"📝 Send the STEX Range ID for <b>{cnt}</b> (e.g. 22501):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"stx_cnt_{srv}_{cnt}", "style": "danger"}]]})

    elif data.startswith("stx_dr_"):
        parts = data.split("_")
        srv, cnt, rng = parts[2], parts[3], parts[4]
        if rng in bot_settings["stex_services"].get(srv, {}).get(cnt, []):
            bot_settings["stex_services"][srv][cnt].remove(rng)
            save_db()
            answer_callback(call["id"], f"✅ Range {rng} deleted!", show_alert=True)
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"stx_cnt_{srv}_{cnt}", "id": "internal"})

    elif data.startswith("stx_del_srv_"):
        srv = data.replace("stx_del_srv_", "")
        if srv in bot_settings["stex_services"]: del bot_settings["stex_services"][srv]
        save_db()
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "manage_stex_srv", "id": "internal"})

    elif data.startswith("stx_del_cnt_"):
        parts = data.split("_")
        srv, cnt = parts[3], parts[4]
        if cnt in bot_settings["stex_services"].get(srv, {}): del bot_settings["stex_services"][srv][cnt]
        save_db()
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"stx_srv_{srv}", "id": "internal"})

    # ═══════════════════════════════════════════════════
    # iVASMS PANEL — REST API v1 (Bearer token, GET /numbers, /messages, /statistics)
    # ═══════════════════════════════════════════════════
    elif data == "ivasms_control":
        edit_message(chat_id, msg_id, render_body_text(f"📲 <b>iVASMS Control Panel</b>\n\nTotal API Keys: {len(bot_settings.get('ivasms_keys', []))}\nBase URL: <code>{IVASMS_BASE_URL}</code>\nManage your iVASMS Bearer API Keys & ranges below:"), reply_markup=ivasms_control_keyboard())

    elif data == "add_ivasms_key":
        user_states[chat_id] = "wait_for_add_ivasms_key"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send your iVASMS API Key (e.g. <code>sk_live_...</code>):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "ivasms_control", "style": "danger"}]]})

    elif data == "view_ivasms_keys":
        kb = []
        for idx, key in enumerate(bot_settings.get("ivasms_keys", [])):
            safe_name = (key[:10] + "..." + key[-4:]) if len(key) > 14 else key
            kb.append([{"text": f"Delete {safe_name}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"del_ivs_{idx}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "ivasms_control", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text("🗑 <b>Select iVASMS Key to Delete:</b>"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("del_ivs_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings.get("ivasms_keys", [])):
            del bot_settings["ivasms_keys"][idx]
            save_db()
            answer_callback(call["id"], "✅ iVASMS Key Deleted!", show_alert=True)
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "view_ivasms_keys", "id": "internal"})

    elif data == "ivasms_search_country":
        kb = []
        for idx, c in enumerate(bot_settings.get("ivasms_search_countries", [])):
            kb.append([{"text": f"Delete {c}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"del_isc_{idx}", "style": "danger"}])
        kb.append([{"text": "Add Range Name", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "add_ivasms_search_country", "style": "success"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "ivasms_control", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text("🌍 <b>iVASMS Allowed Ranges:</b>\nRange filter names configured for iVASMS Number Lookup (e.g. <code>MOZAMBIQUE 2950</code> or <code>MOZAMBIQUE</code>)."), reply_markup={"inline_keyboard": kb})

    elif data == "add_ivasms_search_country":
        user_states[chat_id] = "wait_for_add_isc"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the iVASMS Range Name (e.g. <code>MOZAMBIQUE 2950</code> or <code>MOZAMBIQUE</code>):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "ivasms_search_country", "style": "danger"}]]})

    elif data.startswith("del_isc_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings.get("ivasms_search_countries", [])):
            del bot_settings["ivasms_search_countries"][idx]
            save_db()
            answer_callback(call["id"], "✅ iVASMS Range Deleted!", show_alert=True)
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "ivasms_search_country", "id": "internal"})

    elif data == "ivasms_stats":
        keys = bot_settings.get("ivasms_keys", [])
        if not keys:
            answer_callback(call["id"], "❌ No iVASMS API Keys configured!", show_alert=True)
            return
        answer_callback(call["id"], "⏳ Fetching iVASMS account stats...")
        lines = ["📲 <b>iVASMS ACCOUNT STATS & RANGES</b>", "━━━━━━━━━━━━━━━━━━"]
        for k_idx, api_key in enumerate(keys, 1):
            masked_k = (api_key[:10] + "…" + api_key[-4:]) if len(api_key) > 14 else api_key
            lines.append(f"🔑 <b>Key #{k_idx}:</b> <code>{html.escape(masked_k)}</code>")
            try:
                st_code, st_res = _ivasms_api_get(api_key, "statistics")
                if st_code == 200 and st_res.get("success"):
                    summ = st_res.get("summary") or {}
                    earn = summ.get("earnings") or {}
                    usd_earn = earn.get("USD", 0)
                    lines.append(f"  📊 30d Msgs: <b>{summ.get('total_messages', 0)}</b> | USD: <b>${usd_earn}</b>")
                else:
                    err_msg = ((st_res.get("error") or {}).get("message") or f"HTTP {st_code}")
                    lines.append(f"  ⚠️ Stats Error: <code>{html.escape(str(err_msg))}</code>")

                n_code, n_res = _ivasms_api_get(api_key, "numbers", params={"per_page": 100})
                if n_code == 200 and n_res.get("success"):
                    pag = n_res.get("pagination") or {}
                    total_nums = pag.get("total", len(n_res.get("data") or []))
                    rng_counts = {}
                    for item in (n_res.get("data") or []):
                        rn = str(item.get("range_name") or "").strip()
                        if rn:
                            rng_counts[rn] = rng_counts.get(rn, 0) + 1
                    lines.append(f"  📞 Assigned Numbers: <b>{total_nums}</b>")
                    if rng_counts:
                        top_r = ", ".join(f"<code>{html.escape(rn)}</code> ({cnt})" for rn, cnt in list(rng_counts.items())[:8])
                        lines.append(f"  🏷 Sample Ranges: {top_r}")
                else:
                    err_msg2 = ((n_res.get("error") or {}).get("message") or f"HTTP {n_code}")
                    lines.append(f"  ⚠️ Numbers Error: <code>{html.escape(str(err_msg2))}</code>")
            except Exception as ex:
                lines.append(f"  ❌ Error: <code>{html.escape(str(ex))}</code>")
            lines.append("━━━━━━━━━━━━━━━━━━")
        edit_message(chat_id, msg_id, render_body_text("\n".join(lines)), reply_markup={"inline_keyboard": [[{"text": "Refresh", "callback_data": "ivasms_stats", "style": "success"}, {"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "ivasms_control", "style": "primary"}]]})

    elif data == "manage_ivasms_srv":
        kb = []
        srvs = bot_settings.get("ivasms_services", {})
        for srv in srvs:
            kb.append([_svc_btn(srv, f"ivs_srv_{srv}", "primary")])
        kb.append([{"text": "Add New Service", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "ivs_add_srv", "style": "success"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "ivasms_control", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text("📲 <b>iVASMS Services Manager</b>\nManage your iVASMS API-based services below:"), reply_markup={"inline_keyboard": kb})

    elif data == "ivs_add_srv":
        user_states[chat_id] = "wait_ivs_srv_name"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Enter Service Name (e.g. WHATSAPP, GOOGLE):"), reply_markup=get_cancel_kb())

    elif data.startswith("ivs_srv_"):
        srv = data[len("ivs_srv_"):]
        kb = []
        countries = bot_settings.get("ivasms_services", {}).get(srv, {})
        flags_db = bot_settings.get("premium_flags", {})
        for c in countries:
            emoji_id = "5780471598922337683"
            for flag_code, flag_data in flags_db.items():
                iso = flag_data.get("iso", "").upper()
                name = flag_data.get("name", "").upper()
                if flag_code == c or _country_code_matches(c, iso, name):
                    if "id" in flag_data: emoji_id = flag_data["id"]; break
            kb.append([{"text": f"{c} ({len(countries[c])} Ranges)", "icon_custom_emoji_id": emoji_id, "callback_data": f"ivs_cnt_||{srv}||{c}", "style": "primary"}])
        kb.append([{"text": "Add Country", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"ivs_add_cnt_{srv}", "style": "success"}])
        kb.append([{"text": "Delete Service", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"ivs_del_srv_{srv}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_ivasms_srv", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text(f"📂 <b>iVASMS Service: {srv}</b>\nManage countries for this service:"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("ivs_add_cnt_"):
        srv = data[len("ivs_add_cnt_"):]
        user_states[chat_id] = "wait_ivs_cnt_name"
        temp_data[chat_id] = {"msg_id": msg_id, "srv": srv}
        edit_message(chat_id, msg_id, render_body_text(f"🌍 Enter Country Code or Name for <b>{srv}</b> (e.g. 258, MZ, MOZAMBIQUE):"), reply_markup=get_cancel_kb())

    elif data.startswith("ivs_cnt_||"):
        _, srv, cnt = data.split("||", 2)
        ranges = bot_settings.get("ivasms_services", {}).get(srv, {}).get(cnt, [])
        kb = []
        row = []
        for r_idx, r in enumerate(ranges):
            row.append({"text": f"Delete {r}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"ivs_dr_||{r_idx}||{srv}||{cnt}", "style": "danger"})
            if len(row) == 2:
                kb.append(row); row = []
        if row: kb.append(row)
        kb.append([{"text": "Add Range Name", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"ivs_addr_||{srv}||{cnt}", "style": "success"}])
        kb.append([{"text": "Delete Entire Country", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"ivs_del_cnt_||{srv}||{cnt}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"ivs_srv_{srv}", "style": "primary"}])
        txt = f"📍 <b>iVASMS: {srv} | {cnt}</b>\n\n<b>Total Ranges:</b> {len(ranges)}\n<i>Send exact iVASMS range_name (e.g. <code>MOZAMBIQUE 2950</code>, <code>MOZAMBIQUE</code>, or <code>ALL</code>).</i>"
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup={"inline_keyboard": kb})

    elif data.startswith("ivs_addr_||"):
        _, srv, cnt = data.split("||", 2)
        user_states[chat_id] = "wait_ivs_addr"
        temp_data[chat_id] = {"msg_id": msg_id, "srv": srv, "cnt": cnt}
        edit_message(chat_id, msg_id, render_body_text(f"📝 Send the iVASMS Range Name for <b>{cnt}</b> (e.g. <code>MOZAMBIQUE 2950</code>, <code>MOZAMBIQUE</code>, or <code>ALL</code>):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"ivs_cnt_||{srv}||{cnt}", "style": "danger"}]]})

    elif data.startswith("ivs_dr_||"):
        _, r_idx_s, srv, cnt = data.split("||", 3)
        r_idx = int(r_idx_s)
        rng_list = bot_settings.get("ivasms_services", {}).get(srv, {}).get(cnt, [])
        if 0 <= r_idx < len(rng_list):
            removed_rng = rng_list.pop(r_idx)
            save_db()
            answer_callback(call["id"], f"✅ Range {removed_rng} deleted!", show_alert=True)
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"ivs_cnt_||{srv}||{cnt}", "id": "internal"})

    elif data.startswith("ivs_del_srv_"):
        srv = data[len("ivs_del_srv_"):]
        if srv in bot_settings.get("ivasms_services", {}): del bot_settings["ivasms_services"][srv]
        save_db()
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "manage_ivasms_srv", "id": "internal"})

    elif data.startswith("ivs_del_cnt_||"):
        _, srv, cnt = data.split("||", 2)
        if cnt in bot_settings.get("ivasms_services", {}).get(srv, {}): del bot_settings["ivasms_services"][srv][cnt]
        save_db()
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"ivs_srv_{srv}", "id": "internal"})

    # ═══════════════════════════════════════════════════
    # MK NETWORK API v3 — (mknetwork-key header, /whoami, /getnum/number, /check/status, /access_list, /radar)
    # ═══════════════════════════════════════════════════
    elif data == "mknetwork_control":
        with _mknetwork_lock:
            pending_cnt = len(_mknetwork_pending_requests)
        edit_message(
            chat_id,
            msg_id,
            render_body_text(
                f"📡 <b>MK NETWORK API v3 Control Panel</b>\n\n"
                f"🔑 Total API Keys: <b>{len(bot_settings.get('mknetwork_keys', []))}</b>\n"
                f"⏳ Active Polled Numbers: <b>{pending_cnt}</b>\n"
                f"🌐 Base URL: <code>{MKNETWORK_BASE_URL}</code>\n"
                f"Manage your MK Network keys, services, and ranges below:"
            ),
            reply_markup=mknetwork_control_keyboard(),
        )

    elif data == "add_mk_key":
        user_states[chat_id] = "wait_for_add_mk_key"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(
            chat_id,
            msg_id,
            render_body_text("📝 Send your <b>MK Network API Key</b> (<code>mknetwork-key</code> header value):"),
            reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "mknetwork_control", "style": "danger"}]]},
        )

    elif data == "view_mk_keys":
        kb = []
        for idx, key in enumerate(bot_settings.get("mknetwork_keys", [])):
            safe_name = (key[:10] + "..." + key[-4:]) if len(key) > 14 else key
            kb.append([{"text": f"Delete {safe_name}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"del_mk_{idx}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "mknetwork_control", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text("🗑 <b>Select MK Network Key to Delete:</b>"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("del_mk_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings.get("mknetwork_keys", [])):
            del bot_settings["mknetwork_keys"][idx]
            save_db()
            answer_callback(call["id"], "✅ MK Network Key Deleted!", show_alert=True)
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "view_mk_keys", "id": "internal"})

    elif data == "mk_access_list":
        keys = bot_settings.get("mknetwork_keys", [])
        if not keys:
            answer_callback(call["id"], "❌ No MK Network API Keys configured!", show_alert=True)
            return
        answer_callback(call["id"], "⏳ Loading MK Network access list...")
        lines = ["🌍 <b>MK NETWORK ACCESS LIST (Top 25)</b>", "━━━━━━━━━━━━━━━━━━"]
        try:
            st_c, al_res = _mknetwork_api_request(keys[0], "GET", "access_list", params={"limit": 25}, timeout=15)
            if st_c == 200:
                al_data = al_res.get("data")
                items = al_data if isinstance(al_data, list) else (
                    (al_data or {}).get("ranges")
                    or (al_data or {}).get("items")
                    or (al_data or {}).get("access_list")
                    or (al_data or {}).get("results")
                    or []
                )
                if items:
                    for it in items[:25]:
                        if isinstance(it, dict):
                            c_nm = it.get("country") or it.get("country_name") or "?"
                            op_nm = it.get("operator") or ""
                            rng = it.get("range") or it.get("prefix") or it.get("rid") or "?"
                            hlth = it.get("health")
                            extra = f" | {op_nm}" if op_nm else ""
                            extra += f" | {hlth}" if hlth is not None else ""
                            lines.append(f"• <b>{html.escape(str(c_nm))}</b>{html.escape(extra)}: <code>{html.escape(str(rng))}</code>")
                        else:
                            lines.append(f"• <code>{html.escape(str(it))}</code>")
                else:
                    lines.append("<i>No ranges returned by /access_list.</i>")
            else:
                lines.append(f"⚠️ HTTP {st_c}: <code>{html.escape(str(al_res.get('message') or 'error'))}</code>")
        except Exception as _ex:
            lines.append(f"❌ Error: <code>{html.escape(str(_ex))}</code>")
        edit_message(
            chat_id,
            msg_id,
            render_body_text("\n".join(lines)),
            reply_markup={"inline_keyboard": [
                [{"text": "🔍 Search Country / Range", "callback_data": "mk_search_access", "style": "primary"}],
                [{"text": "🔄 Refresh", "callback_data": "mk_access_list", "style": "success"},
                 {"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "mknetwork_control", "style": "danger"}]
            ]},
        )

    elif data == "mk_search_access":
        user_states[chat_id] = "wait_mk_access_query"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(
            chat_id,
            msg_id,
            render_body_text("🔍 Send a country name, operator, or range prefix to search MK Network <code>/access_list</code> (e.g. <code>Sierra Leone</code> or <code>232</code>):"),
            reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "mk_access_list", "style": "danger"}]]},
        )

    elif data == "mk_stats":
        keys = bot_settings.get("mknetwork_keys", [])
        if not keys:
            answer_callback(call["id"], "❌ No MK Network API Keys configured!", show_alert=True)
            return
        answer_callback(call["id"], "⏳ Fetching MK Network account & radar...")
        lines = ["📡 <b>MK NETWORK ACCOUNT & RADAR</b>", "━━━━━━━━━━━━━━━━━━"]
        for k_idx, api_key in enumerate(keys, 1):
            masked_k = (api_key[:10] + "…" + api_key[-4:]) if len(api_key) > 14 else api_key
            lines.append(f"🔑 <b>Key #{k_idx}:</b> <code>{html.escape(masked_k)}</code>")
            try:
                st_c, who_r = _mknetwork_api_request(api_key, "GET", "whoami", timeout=12)
                if st_c == 200:
                    d_who = who_r.get("data") or {}
                    for fld in ("username", "name", "email", "balance", "rate_limit", "status", "active_numbers"):
                        if fld in d_who and d_who[fld] is not None:
                            lines.append(f"  • <b>{fld}:</b> <code>{html.escape(str(d_who[fld]))}</code>")
                    if not any(fld in d_who for fld in ("username", "name", "email", "balance", "rate_limit")):
                        lines.append(f"  🟢 Connected ({html.escape(str(who_r.get('message') or 'OK'))})")
                else:
                    lines.append(f"  ⚠️ Whoami HTTP {st_c}: <code>{html.escape(str(who_r.get('message') or 'error'))}</code>")
            except Exception as _ex:
                lines.append(f"  ❌ Error: <code>{html.escape(str(_ex))}</code>")
            lines.append("━━━━━━━━━━━━━━━━━━")
        # Live Radar preview from first key
        try:
            r_c, r_res = _mknetwork_api_request(keys[0], "GET", "radar", params={"limit": 8}, timeout=12)
            if r_c == 200:
                r_data = r_res.get("data")
                r_items = r_data if isinstance(r_data, list) else (
                    (r_data or {}).get("items")
                    or (r_data or {}).get("messages")
                    or (r_data or {}).get("radar")
                    or (r_data or {}).get("results")
                    or []
                )
                if r_items:
                    lines.append("🛰 <b>LIVE RADAR (Latest):</b>")
                    for ri in r_items[:8]:
                        if isinstance(ri, dict):
                            rc = ri.get("country") or "?"
                            rn = ri.get("number") or ri.get("masked_number") or "?"
                            rs = ri.get("service") or ri.get("sender") or ri.get("cli") or ""
                            lines.append(f"  • {html.escape(str(rc))} {html.escape(str(rs))} — <code>{html.escape(str(rn))}</code>")
        except Exception:
            pass
        edit_message(
            chat_id,
            msg_id,
            render_body_text("\n".join(lines)),
            reply_markup={"inline_keyboard": [
                [{"text": "🔄 Refresh", "callback_data": "mk_stats", "style": "success"},
                 {"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "mknetwork_control", "style": "primary"}]
            ]},
        )

    elif data == "manage_mk_srv":
        kb = []
        srvs = bot_settings.get("mknetwork_services", {})
        for srv in srvs:
            kb.append([_svc_btn(srv, f"mk_srv_{srv}", "primary")])
        kb.append([{"text": "Add New Service", "icon_custom_emoji_id": "5420323438508155202", "callback_data": "mk_add_srv", "style": "success"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "mknetwork_control", "style": "danger"}])
        edit_message(chat_id, msg_id, render_body_text("📡 <b>MK Network Services Manager</b>\nManage your MK Network API v3 services below:"), reply_markup={"inline_keyboard": kb})

    elif data == "mk_add_srv":
        user_states[chat_id] = "wait_mk_srv_name"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Enter Service Name (e.g. FACEBOOK, WHATSAPP, GOOGLE):"), reply_markup=get_cancel_kb())

    elif data.startswith("mk_srv_"):
        srv = data[len("mk_srv_"):]
        kb = []
        countries = bot_settings.get("mknetwork_services", {}).get(srv, {})
        flags_db = bot_settings.get("premium_flags", {})
        for c in countries:
            emoji_id = "5780471598922337683"
            for flag_code, flag_data in flags_db.items():
                iso = flag_data.get("iso", "").upper()
                name = flag_data.get("name", "").upper()
                if flag_code == c or _country_code_matches(c, iso, name):
                    if "id" in flag_data:
                        emoji_id = flag_data["id"]
                        break
            kb.append([{"text": f"{c} ({len(countries[c])} Ranges)", "icon_custom_emoji_id": emoji_id, "callback_data": f"mk_cnt_||{srv}||{c}", "style": "primary"}])
        kb.append([{"text": "Add Country", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"mk_add_cnt_{srv}", "style": "success"}])
        kb.append([{"text": "Delete Service", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"mk_del_srv_{srv}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_mk_srv", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text(f"📂 <b>MK Network Service: {srv}</b>\nManage countries for this service:"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("mk_add_cnt_"):
        srv = data[len("mk_add_cnt_"):]
        user_states[chat_id] = "wait_mk_cnt_name"
        temp_data[chat_id] = {"msg_id": msg_id, "srv": srv}
        edit_message(chat_id, msg_id, render_body_text(f"🌍 Enter Country Name or Code for <b>{srv}</b> (e.g. Sierra Leone, 232, SL):"), reply_markup=get_cancel_kb())

    elif data.startswith("mk_cnt_||"):
        _, srv, cnt = data.split("||", 2)
        ranges = bot_settings.get("mknetwork_services", {}).get(srv, {}).get(cnt, [])
        kb = []
        row = []
        for r_idx, r in enumerate(ranges):
            row.append({"text": f"Delete {r}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"mk_dr_||{r_idx}||{srv}||{cnt}", "style": "danger"})
            if len(row) == 2:
                kb.append(row)
                row = []
        if row:
            kb.append(row)
        kb.append([{"text": "Add Range(s)", "icon_custom_emoji_id": "5420323438508155202", "callback_data": f"mk_addr_||{srv}||{cnt}", "style": "success"}])
        kb.append([{"text": "Delete Entire Country", "icon_custom_emoji_id": "5422557736330106570", "callback_data": f"mk_del_cnt_||{srv}||{cnt}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"mk_srv_{srv}", "style": "primary"}])
        txt = f"📍 <b>MK Network: {srv} | {cnt}</b>\n\n<b>Total Ranges:</b> {len(ranges)}\n<i>Send MK Network range prefix (e.g. <code>23276345XXX</code>; multiple ranges separated by newline or comma).</i>"
        edit_message(chat_id, msg_id, render_body_text(txt), reply_markup={"inline_keyboard": kb})

    elif data.startswith("mk_addr_||"):
        _, srv, cnt = data.split("||", 2)
        user_states[chat_id] = "wait_mk_addr"
        temp_data[chat_id] = {"msg_id": msg_id, "srv": srv, "cnt": cnt}
        edit_message(
            chat_id,
            msg_id,
            render_body_text(f"📝 Send the MK Network Range(s) for <b>{cnt}</b> (e.g. <code>23276345XXX</code>, X's optional):"),
            reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"mk_cnt_||{srv}||{cnt}", "style": "danger"}]]},
        )

    elif data.startswith("mk_dr_||"):
        _, r_idx_s, srv, cnt = data.split("||", 3)
        r_idx = int(r_idx_s)
        rng_list = bot_settings.get("mknetwork_services", {}).get(srv, {}).get(cnt, [])
        if 0 <= r_idx < len(rng_list):
            removed_rng = rng_list.pop(r_idx)
            save_db()
            answer_callback(call["id"], f"✅ Range {removed_rng} deleted!", show_alert=True)
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"mk_cnt_||{srv}||{cnt}", "id": "internal"})

    elif data.startswith("mk_del_srv_"):
        srv = data[len("mk_del_srv_"):]
        if srv in bot_settings.get("mknetwork_services", {}):
            del bot_settings["mknetwork_services"][srv]
        save_db()
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": "manage_mk_srv", "id": "internal"})

    elif data.startswith("mk_del_cnt_||"):
        _, srv, cnt = data.split("||", 2)
        if cnt in bot_settings.get("mknetwork_services", {}).get(srv, {}):
            del bot_settings["mknetwork_services"][srv][cnt]
        save_db()
        handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"mk_srv_{srv}", "id": "internal"})

    elif data == "manage_fj":
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['link']} <b>FORCE JOIN SYSTEM</b>\nManage channels below:"), reply_markup=fj_settings_keyboard())

    elif data == "toggle_fj":
        bot_settings["fj_on"] = not bot_settings["fj_on"]
        save_db()
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['link']} <b>FORCE JOIN SYSTEM</b>\nManage channels below:"), reply_markup=fj_settings_keyboard())

    elif data == "add_fj":
        user_states[chat_id] = "wait_for_add_fj"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send Channel Username or Invite Link:\n<i>(Note: For private channels, use the numeric ID like -100...)</i>"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_fj", "style": "danger"}]]})

    elif data.startswith("del_fj_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["fj_channels"]):
            del bot_settings["fj_channels"][idx]
            save_db()
            answer_callback(call["id"], "✅ Channel deleted!", show_alert=True)
            edit_message(chat_id, msg_id, render_body_text(f"{PEM['link']} <b>FORCE JOIN SYSTEM</b>\nManage channels below:"), reply_markup=fj_settings_keyboard())

    elif data == "manage_admins":
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['user']} <b>ADMIN MANAGEMENT</b>\nManage your bot admins below:"), reply_markup=admin_settings_keyboard())

    elif data == "add_adm":
        user_states[chat_id] = "wait_for_add_adm"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the User ID of the new Admin:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_admins", "style": "danger"}]]})

    elif data.startswith("del_adm_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["admins"]):
            del bot_settings["admins"][idx]
            save_db()
            answer_callback(call["id"], "✅ Admin deleted!", show_alert=True)
            edit_message(chat_id, msg_id, render_body_text(f"{PEM['user']} <b>ADMIN MANAGEMENT</b>\nManage your bot admins below:"), reply_markup=admin_settings_keyboard())

    elif data == "manage_otp_groups":
        edit_message(chat_id, msg_id, render_body_text("🛡 <b>OTP GROUP MANAGEMENT</b>\nManage settings below:"), reply_markup=otp_groups_list_keyboard())

    elif data == "add_fw":
        user_states[chat_id] = "wait_for_add_fw_id"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the Group ID/Username to forward messages to:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_otp_groups", "style": "danger"}]]})

    elif data.startswith("manage_fw_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["fw_groups"]):
            grp = bot_settings["fw_groups"][idx]
            grp_label = grp.get("name") or grp["chat_id"]
            edit_message(chat_id, msg_id, render_body_text(f"🛡 <b>Manage Group:</b> {grp_label}"), reply_markup=specific_fw_group_keyboard(idx))

    elif data.startswith("add_fwbtn_"):
        idx = int(data.split("_")[2])
        user_states[chat_id] = "wait_for_add_fw_btn"
        temp_data[chat_id] = {"msg_id": msg_id, "fw_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📝 Send Custom Inline Button format:\n<code>Button Text - https://link.com</code>"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"manage_fw_{idx}", "style": "danger"}]]})

    elif data.startswith("del_fwbtn_"):
        parts = data.split("_")
        idx, b_idx = int(parts[2]), int(parts[3])
        if 0 <= idx < len(bot_settings["fw_groups"]):
            if 0 <= b_idx < len(bot_settings["fw_groups"][idx]["buttons"]):
                del bot_settings["fw_groups"][idx]["buttons"][b_idx]
                save_db()
                answer_callback(call["id"], "✅ Button deleted!", show_alert=True)
                grp_lbl = bot_settings['fw_groups'][idx].get("name") or bot_settings['fw_groups'][idx]['chat_id']
                edit_message(chat_id, msg_id, render_body_text(f"🛡 <b>Manage Group:</b> {grp_lbl}"), reply_markup=specific_fw_group_keyboard(idx))

    elif data.startswith("del_fw_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["fw_groups"]):
            del bot_settings["fw_groups"][idx]
            save_db()
            answer_callback(call["id"], "✅ Group deleted!", show_alert=True)
            edit_message(chat_id, msg_id, render_body_text("🛡 <b>OTP GROUP MANAGEMENT</b>\nManage settings below:"), reply_markup=otp_groups_list_keyboard())

    elif data == "edit_otp_link":
        user_states[chat_id] = "wait_for_otp_link"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the new OTP Group Link:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_otp_groups", "style": "danger"}]]})

    elif data == "edit_fw_channel_link":
        user_states[chat_id] = "wait_for_fw_channel_link"
        temp_data[chat_id] = {"msg_id": msg_id}
        cur = bot_settings.get("fw_channel_link", "") or "Not set"
        edit_message(chat_id, msg_id, render_body_text(f"📝 Send the Channel link for OTP forward message:\n\nCurrent: <code>{cur}</code>"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_otp_groups", "style": "danger"}]]})

    elif data == "manage_panels":
        api_count = len([p for p in bot_settings["panels"] if p.get("type") == "API Panel"])
        cpt_count = len([p for p in bot_settings["panels"] if p.get("type", "API Panel") == "Auto Captcha Panel"])
        text = f"{PEM['gear']} <b>Panel Management</b>\n\nSelect which type of panel system you want to manage:"
        kb = {"inline_keyboard": [
            [{"text": f"Manage API Panels ({api_count})", "icon_custom_emoji_id": "5336972142066047577", "callback_data": "manage_api_panels", "style": "primary"}],
            [{"text": f"Manage Auto Captcha Panels ({cpt_count})", "icon_custom_emoji_id": "6068830682359010545", "callback_data": "manage_cpt_panels", "style": "success"}],
            [{"text": "Back to System", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "system_settings", "style": "danger"}]
        ]}
        edit_message(chat_id, msg_id, render_body_text(text), reply_markup=kb)

    elif data in ["manage_api_panels", "manage_cpt_panels"]:
        p_type = "API Panel" if data == "manage_api_panels" else "Auto Captcha Panel"
        p_list = [p for p in bot_settings["panels"] if p.get("type", "API Panel") == p_type]
        icon = f"{PEM['world']} API" if p_type == 'API Panel' else f"{PEM['lock']} Auto Captcha"
        
        text = f"{icon} <b>{p_type}s Management</b>\n\n👀 <b>Active Monitors:</b> {len(p_list)}\n\n🟢 <b>Available Providers:</b>\n"
        for p in p_list:
            _pst = p.get('status', 'OFF')
            status = "Monitoring" if _pst == 'ON' else "Stopped"
            login_state = p.get('login_status', '')
            if p.get('type') == 'Auto Captcha Panel':
                conf = f" {login_state}" if login_state else f"{PEM['ok']} Configured"
            else:
                conf = f"{PEM['ok']} Configured" if p.get('api_url') else f"{PEM['no']} Not Configured"
            text += f"• {p.get('name', 'Panel')}: {PEM['ok'] if _pst == 'ON' else PEM['no']} {status} | {conf}\n"
        edit_message(chat_id, msg_id, render_body_text(text), reply_markup=typed_panels_list_keyboard(p_type))

    elif data in ["add_api_panel", "add_cpt_panel"]:
        user_states[chat_id] = "wait_for_panel_name"
        p_type = "api" if data == "add_api_panel" else "logc"
        temp_data[chat_id] = {"msg_id": msg_id, "add_type": p_type}
        edit_message(chat_id, msg_id, render_body_text("📝 Please send the name of the New Provider:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"manage_{'api' if p_type=='api' else 'cpt'}_panels", "style": "danger"}]]})

    elif data.startswith("add_ptype_"):
        pass

    elif data in ["list_del_api", "list_del_cpt"]:
        p_type = "API Panel" if data == "list_del_api" else "Auto Captcha Panel"
        kb = []
        for idx, p in enumerate(bot_settings["panels"]):
            if p.get("type", "API Panel") == p_type:
                kb.append([{"text": f"Delete {p['name']}", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"do_del_pnl_{idx}", "style": "danger"}])
        kb.append([{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"manage_{'api' if p_type=='API Panel' else 'cpt'}_panels", "style": "primary"}])
        edit_message(chat_id, msg_id, render_body_text(f"{PEM['trash']} <b>Select a Provider to Delete:</b>"), reply_markup={"inline_keyboard": kb})

    elif data.startswith("do_del_pnl_"):
        idx = int(data.split("_")[3])
        if 0 <= idx < len(bot_settings["panels"]):
            p_type = bot_settings["panels"][idx].get("type", "API Panel")
            del bot_settings["panels"][idx]
            save_db()
            answer_callback(call["id"], "✅ Provider Deleted!", show_alert=True)
            handle_callback({"message": {"chat": {"id": chat_id}, "message_id": msg_id}, "data": f"manage_{'api' if p_type=='API Panel' else 'cpt'}_panels", "id": "internal"})

    elif data.startswith("tog_pnl_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["panels"]):
            p = bot_settings["panels"][idx]
            turning_off = (p["status"] == "ON")

            p["status"] = "OFF" if turning_off else "ON"

            if p["type"] == "Auto Captcha Panel":
                if turning_off:
                    # ── Panel stopped: close & remove old session immediately ──
                    old_sess = panel_sessions.pop(idx, None)
                    if old_sess:
                        try:
                            old_sess.close()
                        except Exception:
                            pass
                    p["login_status"] = "🔴 Stopped by admin"
                else:
                    # ── Panel re-enabled: reset login cooldown → login right away ──
                    p["last_login_attempt"] = 0
                    p["login_status"] = "⏳ Starting — logging in..."

            save_db()

            if p["type"] == "Auto Captcha Panel":
                text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>Login Status:</b> {p.get('login_status', 'Unknown')}\n<b>Login URL:</b> <code>{p.get('login_url', 'None')}</code>\n<b>User:</b> <code>{p.get('username', 'None')}</code>"
            else:
                text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>API URL:</b> <code>{p.get('api_url', 'None')}</code>\n<b>Token:</b> <code>{p.get('token', 'None')}</code>"
            edit_message(chat_id, msg_id, render_body_text(text), reply_markup=panel_config_keyboard(idx))

    elif data.startswith("conf_pnl_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["panels"]):
            p = bot_settings["panels"][idx]
            if p["type"] == "Auto Captcha Panel":
                text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>Login Status:</b> {p.get('login_status', 'Unknown')}\n<b>Login URL:</b> <code>{p.get('login_url', 'None')}</code>\n<b>User:</b> <code>{p.get('username', 'None')}</code>\n<b>Num Col:</b> {p.get('num_col_name')} (Idx: {p.get('num_col_idx')})\n<b>Msg Col:</b> {p.get('msg_col_name')} (Idx: {p.get('msg_col_idx')})"
            else:
                text = f"⚙️ <b>Configure {p['name']}</b>\n\n<b>Type:</b> {p['type']}\n<b>Status:</b> {'🟢 Monitoring' if p['status'] == 'ON' else '🔴 Stopped'}\n<b>API URL:</b> <code>{p.get('api_url', 'None')}</code>\n<b>Token:</b> <code>{p.get('token', 'None')}</code>\n<b>Full API URL:</b> <code>{p.get('full_api_url', 'None')}</code>"
            edit_message(chat_id, msg_id, render_body_text(text), reply_markup=panel_config_keyboard(idx))

    elif data.startswith("set_p_api_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_p_api"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the API URL for this provider:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})

    elif data.startswith("set_p_tok_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_p_tok"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the Token for this provider:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})

    elif data.startswith("set_p_fapi_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_p_fapi"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the FULL API URL (Example: http://api.com/get?key=YOUR_TOKEN&start=0):"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})

    elif data.startswith("set_p_rec_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_p_rec"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the number of records to fetch (e.g. 10).\nType <code>0</code> for Unlimited:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})

    elif data.startswith("set_p_int_"):
        idx = int(data.split("_")[3])
        user_states[chat_id] = "wait_for_p_int"
        temp_data[chat_id] = {"msg_id": msg_id, "p_idx": idx}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the fetch delay in seconds for THIS panel only (1-30).\nUse 6 or 7 if this provider's API only allows 1 request every 5 seconds.\nOther panels are not affected."), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": f"conf_pnl_{idx}", "style": "danger"}]]})

    elif data.startswith("test_p_conn_"):
        idx = int(data.split("_")[3])
        p = bot_settings["panels"][idx]
        wait_msg = send_message(chat_id, render_body_text("⏳ Testing connection. Please wait..."))
        wait_msg_id = wait_msg.get("result", {}).get("message_id") if wait_msg else None
        answer_callback(call["id"])
        
        try:
            parsed = []
            raw_text = ""
            
            if p["type"] == "Auto Captcha Panel":
                sess = panel_sessions.get(idx)
                if not sess:
                    success = attempt_auto_login(p, idx)
                    if not success:
                        if wait_msg_id: delete_message(chat_id, wait_msg_id)
                        send_message(chat_id, render_body_text(f"❌ <b>Auto Login Failed!</b>\nReason: {html.escape(str(p.get('login_status', 'Unknown')))}"))
                        return
                    sess = panel_sessions.get(idx)
                    
                login_url = p.get("login_url", "").strip()
                if not login_url.startswith("http"): login_url = "http://" + login_url
                msg_link = p.get("msg_link", "").strip()
                if not msg_link.startswith("http") and msg_link != "": msg_link = "http://" + msg_link
                check_url = msg_link if msg_link else f"{login_url.split('/login')[0]}/client/SMSCDRStats"
                
                # 🌟 test connection supports sAjaxSource & HTML table parser
                parsed, raw_text = fetch_cpt_panel_cdrs(p, sess, check_url)
                
            else:
                full_url = p.get("full_api_url", "").strip()
                url = p.get("api_url", "").strip()
                token = p.get("token", "").strip()
                if not full_url and not url:
                    if wait_msg_id: delete_message(chat_id, wait_msg_id)
                    send_message(chat_id, render_body_text("❌ Please Set API URL or Full API URL first!"))
                    return

                # Dedicated smart test for Nexor-IPRN (/api/sms/message & /api/sms/numbers)
                if _is_nexor_iprn_panel(p):
                    base_origin, nx_tok, cfg_num = _nexor_iprn_config(p)
                    if not nx_tok:
                        if wait_msg_id: delete_message(chat_id, wait_msg_id)
                        send_message(chat_id, render_body_text("❌ <b>Missing API Token!</b>\nPlease set your Nexor-IPRN API Key in <b>Set Token</b>."))
                        return
                    st_num, total_alloc, alloc_set, sample_nums, range_counts, raw_alloc = _nexor_iprn_get_allocated_numbers(base_origin, nx_tok, force_refresh=True)
                    if st_num == 401:
                        if wait_msg_id: delete_message(chat_id, wait_msg_id)
                        send_message(chat_id, render_body_text("❌ <b>Connection Failed (401 Unauthorized)!</b>\nYour Nexor-IPRN API key is invalid."))
                        return
                    if st_num != 200:
                        if wait_msg_id: delete_message(chat_id, wait_msg_id)
                        send_message(chat_id, render_body_text(f"❌ <b>Connection Failed (HTTP {st_num})!</b>\n<code>{html.escape(str(raw_alloc)[:250])}</code>"))
                        return

                    # Check active user numbers first, then allocated samples for any live SMS
                    probe_nums = []
                    for _u, _s in list(user_active_sessions.items()):
                        for _n in (_s.get("nums") or []):
                            _nc = re.sub(r'\D', '', str(_n))
                            if _nc and _nc in alloc_set and _nc not in probe_nums:
                                probe_nums.append(_nc)
                    if cfg_num and cfg_num in alloc_set and cfg_num not in probe_nums:
                        probe_nums.append(cfg_num)
                    for _sn in sample_nums:
                        if _sn not in probe_nums:
                            probe_nums.append(_sn)
                    parsed = []
                    for _pn in probe_nums[:3]:
                        _st_m, _it_m, _raw_m = _nexor_iprn_fetch_sms_for_number(base_origin, nx_tok, _pn)
                        if _st_m == 200 and _it_m:
                            parsed.append(_it_m)
                    if wait_msg_id: delete_message(chat_id, wait_msg_id)

                    top_ranges = ", ".join(
                        f"{html.escape(rk)} ({rv})"
                        for rk, rv in sorted(range_counts.items(), key=lambda kv: kv[1], reverse=True)[:5]
                    ) or "N/A"
                    sample_preview = ", ".join(f"<code>+{sn}</code>" for sn in sample_nums[:3]) or "N/A"
                    txt = (
                        f"✅ <b>Nexor-IPRN Connected Successfully!</b>\n\n"
                        f"🌐 <b>Base URL:</b> <code>{html.escape(base_origin)}</code>\n"
                        f"📱 <b>Allocated Numbers:</b> <b>{total_alloc:,}</b>\n"
                        f"📡 <b>Top Ranges:</b> {top_ranges}\n"
                        f"🔢 <b>Sample Numbers:</b> {sample_preview}\n"
                    )
                    if parsed:
                        txt += "\n🎯 <b>Live SMS Sample:</b>\n"
                        for i_s, sample in enumerate(parsed[:3], 1):
                            txt += (
                                f"<b>{i_s}.</b> 📱 <code>{sample['number']}</code> | "
                                f"🔐 <code>{sample['otp']}</code> ({html.escape(sample.get('cli') or 'SMS')})\n"
                            )
                    else:
                        txt += (
                            "\nℹ️ <i>No SMS in the last 10 minutes on the sampled numbers (normal when idle). "
                            "Live OTP monitoring will automatically poll every active user &amp; bulk number from your account!</i>"
                        )
                    send_message(chat_id, render_body_text(txt))
                    return

                urls_to_try = []
                if full_url:
                    urls_to_try.append(full_url)
                else:
                    if "{token}" in url or "{key}" in url:
                        urls_to_try.append(url.replace("{token}", token).replace("{key}", token))
                    elif "token=" in url or "key=" in url:
                        urls_to_try.append(url)
                    else:
                        sep = '&' if '?' in url else '?'
                        urls_to_try.append(f"{url}{sep}token={token}")
                        urls_to_try.append(f"{url}{sep}client_key={token}")
                        urls_to_try.append(f"{url}{sep}key={token}&start=0")
                        urls_to_try.append(f"{url}{sep}key={token}")
                    
                parsed = []
                raw_text = ""
                headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'}
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                for try_url in urls_to_try:
                    try:
                        res = _get_session().get(try_url, headers=headers, timeout=10)
                        raw_text = res.text
                        parsed = parse_panel_response(raw_text, p)
                        if parsed:
                            if not full_url and try_url != url and token:
                                p["api_url"] = try_url.replace(token, "{token}")
                                save_db()
                            break
                    except: pass
                 
            if wait_msg_id: delete_message(chat_id, wait_msg_id)
                 
            if parsed:
                txt = f"✅ <b>Connection Successful!</b>\n\n🎯 <b>Parsed Data Sample (Max 3):</b>\n\n"
                
                for i, sample in enumerate(parsed[:3]):
                    num = sample['number']
                    msg = sample['message']
                    otp = sample['otp']
                    
                    detected_app = detect_service(msg)
                    app_name = detected_app if detected_app else p.get("name", "Unknown")
                    app_full_name, prem_app_html = get_service_info_html(app_name, msg)
                    
                    txt += f"<b>{i+1}.</b> {_format_svc(app_full_name, prem_app_html)}\n"
                    txt += f"📱 Number: <code>{num}</code>\n"
                    txt += f"📝 Full Msg: <code>{html.escape(msg)}</code>\n"
                    txt += f"🔐 OTP: <code>{otp}</code>\n"
                    txt += "➖" * 12 + "\n"
                    
                send_message(chat_id, render_body_text(txt))
            else:
                if p["type"] == "Auto Captcha Panel":
                    try:
                        soup = BeautifulSoup(raw_text, 'html.parser')
                        tables = soup.find_all('table')
                        if tables:
                            full_table_data = "🔍 FULL TABLE DATA (A-Z)\n" + "="*50 + "\n\n"
                            for t_idx, table in enumerate(tables):
                                full_table_data += f"--- Table {t_idx+1} ---\n"
                                rows = table.find_all('tr')
                                for r_idx, row in enumerate(rows):
                                    cols = row.find_all(['th', 'td'])
                                    col_texts = [f"[{c_idx+1}] {c.get_text(separator=' ', strip=True)}" for c_idx, c in enumerate(cols)]
                                    full_table_data += f"Row {r_idx+1}: {' | '.join(col_texts)}\n"
                                full_table_data += "\n" + "="*50 + "\n"
                            soup.decompose()  # BUG FIX: free HTML tree before sending (no longer needed)
                            send_document(chat_id, f"Full_Panel_Data_{idx}.txt", full_table_data.encode('utf-8'))
                            fail_txt = f"⚠️ <b>Connected, but couldn't parse OTP data!</b>\n\n<i>    (A-Z)   Text File  ।     Column Number (: [1], [3])      ।</i>"
                            send_message(chat_id, render_body_text(fail_txt))
                        else:
                            soup.decompose()  # BUG FIX: free tree even when no tables found
                            send_message(chat_id, render_body_text(f"⚠️ <b>Connected, but no HTML Table found!</b>\nMake sure the message link is correct."))
                    except Exception as e:
                        send_message(chat_id, render_body_text(f"❌ <b>Error parsing HTML:</b> {html.escape(str(e))}"))
                else:
                    safe_html = html.escape(str(raw_text)[:300])
                    send_message(chat_id, render_body_text(f"⚠️ <b>Connected, but couldn't find/parse OTP data.</b>\n\n<i>Make sure your API config is correct.</i>\n\nRaw HTML/Data (excerpt):\n<code>{safe_html}...</code>"))
        except Exception as e:
            if wait_msg_id: delete_message(chat_id, wait_msg_id)
            send_message(chat_id, render_body_text(f"❌ <b>Connection Failed!</b>\nError: {html.escape(str(e))}"))

    elif data == "dxa_control":
        if chat_id in user_states: del user_states[chat_id]
        edit_message(chat_id, msg_id, render_body_text("🕹 <b>DEV CONTROL PANEL</b>"), reply_markup=dxa_control_keyboard())

    elif data == "view_w_requests":
        try:
            with db_lock:
                conn = get_db_conn()
                rows = conn.execute(
                    "SELECT id, user_id, amount, method, account, status, timestamp FROM withdrawals WHERE status='pending' ORDER BY timestamp DESC LIMIT 20"
                ).fetchall()
                conn.close()
            w_requests = [tuple(r) for r in rows]
        except:
            w_requests = []
        if not w_requests:
            hdr = (
                f"━━━━━━━━━━━━━━━━━━\n"
                f"《 {PEM['money']} WITHDRAWAL REQUESTS 》\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"{PEM['no']} No pending withdrawal requests.\n"
                f"━━━━━━━━━━━━━━━━━━"
            )
            kb = {"inline_keyboard": [[{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "dxa_control", "style": "danger"}]]}
            edit_message(chat_id, msg_id, render_body_text(hdr), reply_markup=kb)
        else:
            hdr = (
                f"━━━━━━━━━━━━━━━━━━\n"
                f"《 {PEM['money']} WITHDRAWAL REQUESTS 》\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"{PEM['ok']} Pending: <b>{len(w_requests)}</b>\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"Click any request for details:"
            )
            edit_message(chat_id, msg_id, render_body_text(hdr), reply_markup=withdrawal_requests_list_keyboard(w_requests))

    elif data.startswith("wreq_detail_"):
        db_id = data.replace("wreq_detail_", "")
        try:
            with db_lock:
                conn = get_db_conn()
                row = conn.execute(
                    "SELECT id, user_id, amount, method, account, status, timestamp FROM withdrawals WHERE id=?", (db_id,)
                ).fetchone()
                conn.close()
        except:
            row = None
        if not row:
            answer_callback(call["id"], "❌ Request not found!", show_alert=True)
            return
        r_id, r_uid, r_amt, r_method, r_acc, r_status, r_ts = tuple(row)
        ts_str = datetime.fromtimestamp(r_ts).strftime("%Y-%m-%d %H:%M") if r_ts else "N/A"
        r_method_eid = get_payment_emoji_id(r_method)
        r_method_html = f'<tg-emoji emoji-id="{r_method_eid}">💳</tg-emoji>'
        # Fetch username to show instead of raw user ID
        try:
            with db_lock:
                _uc = get_db_conn()
                _ur = _uc.execute("SELECT username, first_name FROM users WHERE user_id=?", (r_uid,)).fetchone()
                _uc.close()
            _uname = _ur[0] if (_ur and _ur[0]) else None
            _fname = _ur[1] if (_ur and _ur[1]) else None
        except Exception:
            _uname, _fname = None, None
        r_display = f"@{_uname}" if _uname else (_fname or str(r_uid))
        detail_txt = (
            f"━━━━━━━━━━━━━━━━━━\n"
            f"《 {PEM['money']} REQUEST #{r_id} 》\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"{PEM['user']} <b>User:</b> <a href='tg://user?id={r_uid}'>{r_display}</a>\n"
            f'{PEM["money"]} <b>Amount:</b> {format_currency(r_amt)}\n'
            f'{PEM["phone"]} <b>Account:</b> <code>{r_acc}</code>\n'
            f'{r_method_html} <b>Method:</b> {r_method}\n'
            f'{PEM["ok"]} <b>Status:</b> {r_status.upper()}\n'
            f'{PEM["star"]} <b>Time:</b> {ts_str}\n'
            f"━━━━━━━━━━━━━━━━━━"
        )
        if r_status == "pending":
            kb = {"inline_keyboard": [
                [{"text": "APPROVE", "icon_custom_emoji_id": "5352694861990501856", "callback_data": f"wappr_{r_id}", "style": "success"},
                 {"text": "REJECT", "icon_custom_emoji_id": "5420130255174145507", "callback_data": f"wrejr_{r_id}", "style": "danger"}],
                [{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "view_w_requests", "style": "primary"}]
            ]}
        else:
            kb = {"inline_keyboard": [[{"text": "Back", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "view_w_requests", "style": "primary"}]]}
        edit_message(chat_id, msg_id, render_body_text(detail_txt), reply_markup=kb)

    elif data.startswith("wappr_") or data.startswith("wrejr_"):
        if not is_admin(chat_id):
            answer_callback(call["id"], "🚫 Admins only!", show_alert=True)
            return
        action = "APPROVE" if data.startswith("wappr_") else "REJECT"
        db_id = data.replace("wappr_", "").replace("wrejr_", "")
        try:
            with db_lock:
                conn = get_db_conn()
                row = conn.execute(
                    "SELECT id, user_id, amount, method, account, status FROM withdrawals WHERE id=?", (db_id,)
                ).fetchone()
                conn.close()
        except:
            row = None
        if not row:
            answer_callback(call["id"], "❌ Request not found!", show_alert=True)
            return
        r_id, r_uid, r_amt, r_method, r_acc, r_status = tuple(row)
        if r_status != "pending":
            answer_callback(call["id"], "❌ Already processed!", show_alert=True)
            return
        new_status = "approved" if action == "APPROVE" else "rejected"
        try:
            with db_lock:
                conn = get_db_conn()
                conn.execute("UPDATE withdrawals SET status=? WHERE id=?", (new_status, db_id))
                conn.commit()
                conn.close()
        except: pass
        if action == "REJECT":
            update_balance(r_uid, r_amt)
            send_message(r_uid, render_body_text(f"{PEM['no']} Your {format_currency(r_amt)} withdrawal request was rejected. Balance refunded."))
        else:
            send_message(r_uid, render_body_text(f"{PEM['ok']} Your {format_currency(r_amt)} withdrawal request has been paid!"))
        status_icon = "5352694861990501856" if action == "APPROVE" else "5420130255174145507"
        r_method_eid2 = get_payment_emoji_id(r_method)
        r_method_html2 = f'<tg-emoji emoji-id="{r_method_eid2}">💳</tg-emoji>'
        # Fetch username for done message
        try:
            with db_lock:
                _dc = get_db_conn()
                _dr = _dc.execute("SELECT username, first_name FROM users WHERE user_id=?", (r_uid,)).fetchone()
                _dc.close()
            _duname = _dr[0] if (_dr and _dr[0]) else None
            _dfname = _dr[1] if (_dr and _dr[1]) else None
        except Exception:
            _duname, _dfname = None, None
        r_done_display = f"@{_duname}" if _duname else (_dfname or str(r_uid))
        done_txt = (
            f"━━━━━━━━━━━━━━━━━━\n"
            f"《 {PEM['money']} REQUEST #{r_id} — {new_status.upper()} 》\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"{PEM['user']} <b>User:</b> <a href='tg://user?id={r_uid}'>{r_done_display}</a>\n"
            f"{PEM['money']} <b>Amount:</b> {format_currency(r_amt)}\n"
            f"{PEM['phone']} <b>Account:</b> <code>{r_acc}</code>\n"
            f"{r_method_html2} <b>Method:</b> {r_method}\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"{PEM['ok'] if action == 'APPROVE' else PEM['no']} <b>Processed by admin</b>"
        )
        kb = {"inline_keyboard": [
            [{"text": new_status.upper(), "icon_custom_emoji_id": status_icon, "callback_data": "ignore", "style": "success" if action == "APPROVE" else "danger"}],
            [{"text": "Back to Requests", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "view_w_requests", "style": "primary"}]
        ]}
        edit_message(chat_id, msg_id, render_body_text(done_txt), reply_markup=kb)
        answer_callback(call["id"])

    elif data == "dxa_toggle_w":
        bot_settings["withdraw_on"] = not bot_settings["withdraw_on"]
        save_db()
        edit_message(chat_id, msg_id, render_body_text("🕹 <b>DEV CONTROL PANEL</b>"), reply_markup=dxa_control_keyboard())

    elif data == "dxa_toggle_refer":
        bot_settings["refer_on"] = not bot_settings.get("refer_on", True)
        save_db()
        status = "ON ✅" if bot_settings["refer_on"] else "OFF ❌"
        answer_callback(call["id"], f"Refer & Earn: {status}", show_alert=True)
        edit_message(chat_id, msg_id, render_body_text("🕹 <b>DEV CONTROL PANEL</b>"), reply_markup=dxa_control_keyboard())

    elif data == "dxa_toggle_ref_notify":
        bot_settings["ref_notify_on"] = not bot_settings.get("ref_notify_on", True)
        save_db()
        status = "ON ✅" if bot_settings["ref_notify_on"] else "OFF ❌"
        answer_callback(call["id"], f"Referral Notification: {status}", show_alert=True)
        edit_message(chat_id, msg_id, render_body_text("🕹 <b>DEV CONTROL PANEL</b>"), reply_markup=dxa_control_keyboard())

    elif data == "dxa_toggle_lb":
        bot_settings["leaderboard_on"] = not bot_settings.get("leaderboard_on", True)
        save_db()
        status = "ON ✅" if bot_settings["leaderboard_on"] else "OFF ❌"
        answer_callback(call["id"], f"Leaderboard: {status}", show_alert=True)
        edit_message(chat_id, msg_id, render_body_text("🕹 <b>DEV CONTROL PANEL</b>"), reply_markup=dxa_control_keyboard())

    elif data == "dxa_toggle_auto_w":
        bot_settings["auto_withdraw"] = not bot_settings.get("auto_withdraw", False)
        save_db()
        status = "ON ✅" if bot_settings["auto_withdraw"] else "OFF ❌"
        answer_callback(call["id"], f"Auto Withdraw: {status}", show_alert=True)
        edit_message(chat_id, msg_id, render_body_text("🕹 <b>DEV CONTROL PANEL</b>"), reply_markup=dxa_control_keyboard())

    elif data == "manage_w_methods":
        edit_message(chat_id, msg_id, render_body_text("💳 <b>WITHDRAWAL METHODS</b>\n\nManage your withdrawal methods below:"), reply_markup=w_methods_keyboard())

    elif data == "add_wm":
        user_states[chat_id] = "wait_for_add_wm"
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text("📝 Send the name of the new Withdrawal Method:"), reply_markup={"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "manage_w_methods", "style": "danger"}]]})

    elif data.startswith("del_wm_"):
        idx = int(data.split("_")[2])
        if 0 <= idx < len(bot_settings["w_methods"]):
            del bot_settings["w_methods"][idx]
            save_db()
            answer_callback(call["id"], "✅ Method deleted!", show_alert=True)
            edit_message(chat_id, msg_id, render_body_text("💳 <b>WITHDRAWAL METHODS</b>\n\nManage your withdrawal methods below:"), reply_markup=w_methods_keyboard())

    elif data.startswith("dxa_"):
        key = data.replace("dxa_", "")
        key_map = {"min_w": "min_withdraw", "otp_r": "otp_reward", "cool": "cooldown", "num_req": "num_req", "sup_link": "support_link", "traffic_w": "traffic_window", "num_expiry": "num_expiry", "old_num": "old_num_window", "ref_comm": "ref_commission", "w_grp": "w_group", "otp_log": "otp_admin_group", "w_fee": "withdraw_fee", "bk_grp": "backup_group", "bk_int": "backup_interval_min", "ulog": "user_log_group"}
        if key in key_map:
            temp_data[chat_id] = {"msg_id": msg_id, "key": key_map[key]}
            user_states[chat_id] = "set_dxa"
            cancel_kb = {"inline_keyboard": [[{"text": "Cancel", "icon_custom_emoji_id": "5267490665117275176", "callback_data": "cancel_dxa_edit", "style": "danger"}]]}
            prompt = f"📝 Please send the new value for <code>{key_map[key]}</code>:"
            if key_map[key] == "withdraw_fee":
                prompt += ("\n\nSend the fee amount. Example: <code>5</code> — the withdraw group shows the request with 5 less "
                           "(PAY AMOUNT) plus the REQUESTED amount, and the user sees the fee too. "
                           "Must be below MIN WITHDRAW. Send <code>0</code> to turn it off.")
            if key_map[key] == "backup_group":
                prompt += ("\n\n⚠️ Use a <b>private group with only admins</b> — backups contain panel logins / API keys. "
                           "Add the bot to it first. Send <code>off</code> to disable.")
            if key_map[key] == "backup_interval_min":
                prompt += ("\n\nHow often should the bot send a backup? Examples: <code>6h</code>, <code>30m</code>, <code>1d</code> "
                           "(plain number = hours, minimum 10m). Send <code>0</code> to stop auto backups.")
            if key_map[key] == "user_log_group":
                prompt += ("\n\nEvery message users send to the bot (text, photos, stickers…) is copied to this group with a USER INFO button. "
                           "Use a <b>private admin-only group</b>. Admins' own messages and 2FA secret keys are never forwarded.")
            if key_map[key] in ("w_group", "otp_admin_group", "backup_group", "user_log_group"):
                prompt += "\n\nSend the group chat ID (e.g. <code>-1001234567890</code>). Bot must be added in that group. Send <code>off</code> to disable."
            edit_message(chat_id, msg_id, render_body_text(prompt), reply_markup=cancel_kb)
            answer_callback(call["id"])

    elif data == "toggle_cc":
        # Add CC / Remove CC removed: numbers always copy without country code.
        answer_callback(call["id"])
        return
        session = user_active_sessions.get(chat_id)
        if not session:
            answer_callback(call["id"], "❌ Session expired. Please get a new number.", show_alert=True)
            return
        cc_on   = not session.get("cc_on", True)
        nums    = session.get("nums", [])
        service = session.get("service", "")
        country = session.get("country", "")
        msg_id  = session.get("msg_id")
        session["cc_on"] = cc_on
        _set_user_cc(chat_id, cc_on)

        emoji_id_srv, _ = _get_svc_icon_info(service)
        if not emoji_id_srv:
            apps_db = bot_settings.get("premium_apps", {})
            for app_key, app_data in apps_db.items():
                if service.upper() == app_key or service.upper() in app_key or app_key in service.upper():
                    if "id" in app_data:
                        emoji_id_srv = app_data["id"]
                        break
        if not emoji_id_srv:
            emoji_id_srv = "5337302974806922068"

        country_name_disp, hdr_flag_html = _flag_display(country)
        app_full_name_tc, srv_html_cb = get_service_info_html(service)
        _tc_otp_price = _get_batch_price(service, country)
        header_txt = _build_number_assigned_text(nums, service, country, _tc_otp_price)
        kb = _build_num_card_kb(nums, service, country, emoji_id_srv, cc_on)

        answer_callback(call["id"])
        if msg_id:
            try:
                edit_message(chat_id, msg_id, header_txt, reply_markup={"inline_keyboard": kb})
            except Exception:
                pass

    elif data == "bulk_menu":
        if not bot_settings.get("bulk_enabled", True):
            answer_callback(call["id"], "🚫 Bulk Number is currently disabled.", show_alert=True)
            return
        b_txt, b_kb = _build_bulk_service_ui()
        edit_message(chat_id, msg_id, b_txt, reply_markup=b_kb)

    elif data.startswith("bulk_svc_"):
        svc_h = data[len("bulk_svc_"):]
        service = _resolve_bulk_service(svc_h)
        if not service:
            answer_callback(call["id"], "❌ Service not found!", show_alert=True)
            return
        b_txt, b_kb = _build_bulk_country_ui(service)
        edit_message(chat_id, msg_id, b_txt, reply_markup=b_kb)

    elif data.startswith("bulk_cnt_"):
        cnt_h = data[len("bulk_cnt_"):]
        if chat_id in user_states and user_states[chat_id] == "wait_for_bulk_count":
            user_states.pop(chat_id, None)
            temp_data.pop(chat_id, None)
        service, country = _resolve_bulk_country(cnt_h)
        if not (service and country):
            answer_callback(call["id"], "❌ Country not found!", show_alert=True)
            return
        b_txt, b_kb = _build_bulk_qty_ui(chat_id, service, country)
        edit_message(chat_id, msg_id, b_txt, reply_markup=b_kb)

    elif data.startswith("bulk_cust_"):
        cnt_h = data[len("bulk_cust_"):]
        service, country = _resolve_bulk_country(cnt_h)
        if not (service and country):
            answer_callback(call["id"], "❌ Session expired!", show_alert=True)
            return
        min_q, max_q = _bulk_get_limits(chat_id)
        user_states[chat_id] = "wait_for_bulk_count"
        temp_data[chat_id] = {"cnt_h": cnt_h, "msg_id": msg_id}
        edit_message(
            chat_id,
            msg_id,
            render_body_text(
                f"🆔 <b>CUSTOM BULK QUANTITY</b>\n\n"
                f"🌐 <b>{html.escape(str(country).upper())} ({html.escape(_svc_display_name(service).upper())})</b>\n"
                f"👉 Enter how many numbers you want (<b>{min_q}-{max_q}</b>):"
            ),
            reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": f"bulk_cnt_{cnt_h}", "style": "danger"}]]},
        )

    elif data.startswith("bulk_gen_"):
        rest = data[len("bulk_gen_"):]
        if "_" not in rest:
            return
        cnt_h, qty_str = rest.rsplit("_", 1)
        if not qty_str.isdigit():
            return
        service, country = _resolve_bulk_country(cnt_h)
        if not (service and country):
            answer_callback(call["id"], "❌ Selection expired. Please open BULK NUMBER again.", show_alert=True)
            return
        answer_callback(call["id"], "⏳ Generating TXT file...")
        _execute_bulk_generation(chat_id, service, country, int(qty_str), msg_id_to_delete=msg_id)

    elif data.startswith("bulk_dl_"):
        bulk_id = data[len("bulk_dl_"):]
        with bulk_sessions_lock:
            bs = dict(bulk_sessions.get(bulk_id) or {})
        if not bs or (bs.get("user_id") != chat_id and not is_admin(chat_id)):
            answer_callback(call["id"], "❌ Bulk session not found or expired!", show_alert=True)
            return
        otps = list(bs.get("otps", []))
        if not otps:
            answer_callback(call["id"], "⏳ No OTPs received for this bulk batch yet!", show_alert=True)
            return
        answer_callback(call["id"])
        lines = [
            f"BULK OTP REPORT | {bs.get('country', '').upper()} ({_svc_display_name(bs.get('service', '')).upper()})",
            f"Total OTPs: {len(otps)}",
            "-" * 45,
        ]
        for idx_o, o in enumerate(otps, 1):
            t_str = datetime.fromtimestamp(float(o.get("ts", time.time())), tz=_BDT_TZ).strftime("%Y-%m-%d %I:%M %p")
            msg_line = str(o.get("message", "")).replace("\n", " ").strip()
            lines.append(f"{idx_o}. {o.get('number', '')} | OTP: {o.get('otp', '')} | {t_str} | {msg_line}")
        safe_fn = re.sub(r'[^A-Za-z0-9_-]+', '_', f"OTP_{bs.get('service', '')}_{bs.get('country', '')}_{bulk_id}").strip('_') + ".txt"
        send_document(chat_id, safe_fn, "\n".join(lines) + "\n")

    elif data == "bulk_admin_ctrl":
        if not is_admin(chat_id):
            return
        b_txt, b_kb = _build_bulk_admin_ui()
        edit_message(chat_id, msg_id, b_txt, reply_markup=b_kb)

    elif data == "toggle_bulk_on":
        if not is_admin(chat_id):
            return
        bot_settings["bulk_enabled"] = not bot_settings.get("bulk_enabled", True)
        save_db()
        answer_callback(call["id"], f"Bulk System {'ON' if bot_settings['bulk_enabled'] else 'OFF'}", show_alert=True)
        b_txt, b_kb = _build_bulk_admin_ui()
        edit_message(chat_id, msg_id, b_txt, reply_markup=b_kb)

    elif data in ("set_bulk_min", "set_bulk_max", "set_bulk_window", "set_bulk_user_limit", "set_bulk_admin_name"):
        if not is_admin(chat_id):
            return
        prompts = {
            "set_bulk_min": ("wait_for_bulk_min", "📝 Send minimum bulk quantity (e.g. <code>10</code>):"),
            "set_bulk_max": ("wait_for_bulk_max", "📝 Send default maximum bulk quantity (e.g. <code>50</code>):"),
            "set_bulk_window": ("wait_for_bulk_window", "🕒 Send bulk OTP active window in minutes (e.g. <code>60</code>):"),
            "set_bulk_user_limit": ("wait_for_bulk_user_limit", "👤 Send <code>user_id limit</code> (e.g. <code>123456789 200</code>, or <code>0</code> as limit to reset):"),
            "set_bulk_admin_name": ("wait_for_bulk_admin_name", "👤 Send Admin Contact Name or @username for the bulk screen (send <code>auto</code> to use Owner name):"),
        }
        st_name, pr_txt = prompts[data]
        user_states[chat_id] = st_name
        temp_data[chat_id] = {"msg_id": msg_id}
        edit_message(chat_id, msg_id, render_body_text(pr_txt), reply_markup={"inline_keyboard": [[{"text": "Cancel", "callback_data": "bulk_admin_ctrl", "style": "danger"}]]})

    elif data == "get_number":
        local_srvs  = set([b["service"] for b in number_batches.values() if b["numbers"]])
        voltx_srvs  = set(bot_settings.get("voltx_services", {}).keys())
        stex_srvs   = set(bot_settings.get("stex_services",  {}).keys())
        ivasms_srvs = set(bot_settings.get("ivasms_services", {}).keys())
        mk_srvs     = set(bot_settings.get("mknetwork_services", {}).keys())
        all_services = local_srvs.union(voltx_srvs).union(stex_srvs).union(ivasms_srvs).union(mk_srvs)
        # Hide services where every country is locked
        all_services = {s for s in all_services if _service_visible_to_users(s)}
        if not all_services:
            answer_callback(call["id"], "❌ No numbers or services available!", show_alert=True)
        else:
            txt = render_body_text("⚙️ Select a service below:")
            gn_kb = []
            for s in sorted(all_services):
                s_stock = sum(len(b["numbers"]) for b in number_batches.values() if b.get("service") == s and b.get("numbers"))
                s_disp = _svc_display_name(s)
                lbl = f"{s_disp} ({s_stock:,})" if s_stock > 0 else s_disp
                gn_kb.append([_svc_btn(s, f"g_s_{s}", "primary", label_override=lbl)])
            edit_message(chat_id, msg_id, txt, reply_markup={"inline_keyboard": gn_kb})

    elif data.startswith("g_s_"):
        service = data.split("g_s_")[1]
        local_cnts  = set([b["country"] for b in number_batches.values() if b["service"] == service and b["numbers"]])
        voltx_cnts  = set(bot_settings.get("voltx_services", {}).get(service, {}).keys())
        stex_cnts   = set(bot_settings.get("stex_services",  {}).get(service, {}).keys())
        ivasms_cnts = set(bot_settings.get("ivasms_services", {}).get(service, {}).keys())
        mk_cnts     = set(bot_settings.get("mknetwork_services", {}).get(service, {}).keys())
        all_countries = local_cnts.union(voltx_cnts).union(stex_cnts).union(ivasms_cnts).union(mk_cnts)

        # Filter out locked countries — users cannot see or select them
        all_countries = {c for c in all_countries if not is_country_locked(service, c)}

        svc_disp = _svc_display_name(service)
        txt = render_body_text(f"🌐 Select a country for <b>{html.escape(svc_disp)}</b>:")
        
        flags_db = bot_settings.get("premium_flags", {})
        kb = []
        for c in sorted(all_countries):
            display_name, _ = _flag_display(c)
            base_c = c.split(" ")[0]
            emoji_id = "5780471598922337683"
            for flag_code, flag_data in flags_db.items():
                fiso = flag_data.get("iso", "").upper()
                fname = flag_data.get("name", "").upper()
                if (flag_code == c or _country_code_matches(c, fiso, fname) or
                        flag_code == base_c or _country_code_matches(base_c, fiso, fname)):
                    if "id" in flag_data:
                        emoji_id = flag_data["id"]
                        break
            c_stock = sum(len(b["numbers"]) for b in number_batches.values() if b.get("service") == service and b.get("country") == c and b.get("numbers"))
            btn_label = f"{display_name} ({c_stock:,})" if c_stock > 0 else f"{display_name}"
            kb.append([{"text": btn_label, "icon_custom_emoji_id": emoji_id, "callback_data": f"g_c_{service}_{c}", "style": "primary"}])
            
        kb.append([{"text": "« Back", "callback_data": "get_number"}])
        edit_message(chat_id, msg_id, txt, reply_markup={"inline_keyboard": kb})

    elif data.startswith("ntf_get_"):
        # format: ntf_get_{service}||{country}  (|| separator avoids breaking on _ in service names)
        payload = data[len("ntf_get_"):]
        if "||" in payload:
            ntf_service, ntf_country = payload.split("||", 1)
        else:
            # Legacy fallback: ntf_get_{service}_{country}
            parts = payload.split("_", 1)
            ntf_service = parts[0] if parts else ""
            ntf_country = parts[1] if len(parts) > 1 else ""

        # Cooldown check — same as normal GET NUMBER
        now = time.time()
        if now - user_cooldowns.get(chat_id, 0) < bot_settings["cooldown"]:
            answer_callback(call["id"], f"⌛ Please wait {int(bot_settings['cooldown'] - (now - user_cooldowns.get(chat_id, 0)))}s.", show_alert=True)
            return
        user_cooldowns[chat_id] = now

        # Build available_indices AND pick/delete in one locked section
        # so no other thread can modify the list between scan and delete.
        with number_batches_lock:
            available_indices = []
            for b_id, b_data in number_batches.items():
                if b_data["service"].upper() == ntf_service.upper() and b_data["country"] == ntf_country:
                    for idx, n_obj in enumerate(b_data["numbers"]):
                        if not n_obj.get("exhausted") and chat_id not in n_obj.get("used_by", []):
                            available_indices.append((b_id, idx))

        if not available_indices:
            answer_callback(call["id"], f"❌ No stock available for {ntf_service}", show_alert=True)
            return

        with number_batches_lock:
            random.shuffle(available_indices)
            fetched_nums = []
            to_delete_ntf = []
            affected_batches_ntf = set()
            for b_id, idx in available_indices:
                if len(fetched_nums) >= bot_settings["num_req"]: break
                if b_id not in number_batches or idx >= len(number_batches[b_id]["numbers"]):
                    continue  # stale index — another thread already deleted it
                n_obj = number_batches[b_id]["numbers"][idx]
                fetched_nums.append(n_obj["num"])
                used_numbers_list.append({
                    "num": n_obj.get("num"),
                    "service": number_batches[b_id].get("service"),
                    "country": number_batches[b_id].get("country")
                })
                to_delete_ntf.append((b_id, idx))
                affected_batches_ntf.add(b_id)
                total_assigned_stats += 1
            # Delete in reverse-index order so earlier indices are not shifted
            for b_id, idx in sorted(to_delete_ntf, key=lambda x: x[1], reverse=True):
                if b_id in number_batches and idx < len(number_batches[b_id]["numbers"]):
                    del number_batches[b_id]["numbers"][idx]
            # Auto-remove batches that are now empty
            for b_id in list(affected_batches_ntf):
                if b_id in number_batches and not number_batches[b_id].get("numbers"):
                    b = number_batches.pop(b_id)
                    _fs_remove_file_for(b.get("service", "UNKNOWN"), b.get("country", "UNKNOWN"))
                    affected_batches_ntf.discard(b_id)

        save_db()
        for b_id in affected_batches_ntf:
            _fs_sync_batch(b_id)

        if not fetched_nums:
            answer_callback(call["id"], "❌ No stock available!", show_alert=True)
            return

        # Build card UI — identical to g_c_ flow
        app_full_name, srv_html_cb = get_service_info_html(ntf_service)
        emoji_id_srv = "5337302974806922068"
        apps_db = bot_settings.get("premium_apps", {})
        for app_key, app_data in apps_db.items():
            if ntf_service.upper() == app_key or ntf_service.upper() in app_key or app_key in ntf_service.upper():
                if "id" in app_data:
                    emoji_id_srv = app_data["id"]
                    break

        country_name_disp, hdr_flag_html = _flag_display(ntf_country)
        _ntf_otp_price = _get_batch_price(ntf_service, ntf_country)
        header_txt = _build_number_assigned_text(fetched_nums, ntf_service, ntf_country, _ntf_otp_price)
        _cc_pref = _user_cc_on(chat_id)
        kb = _build_num_card_kb(fetched_nums, ntf_service, ntf_country, emoji_id_srv, _cc_pref)

        answer_callback(call["id"])
        at_log_number(chat_id, fetched_nums, ntf_service, ntf_country)   # [admin-tools] history
        expire_previous_number(chat_id)
        _evict_number_from_other_sessions(fetched_nums, chat_id)
        num_msg_res = send_message(chat_id, header_txt, reply_markup={"inline_keyboard": kb})
        if num_msg_res and "result" in num_msg_res:
            user_active_sessions[chat_id] = {"msg_id": num_msg_res["result"]["message_id"], "nums": fetched_nums, "service": ntf_service, "country": ntf_country, "cc_on": _cc_pref, "assigned_at": time.time()}

    elif data.startswith("g_c_") or data.startswith("c_n_"):

        now = time.time()
        if now - user_cooldowns.get(chat_id, 0) < bot_settings["cooldown"]:
            answer_callback(call["id"], f"⌛ Please wait {int(bot_settings['cooldown'] - (now - user_cooldowns.get(chat_id, 0)))}s.", show_alert=True)
            return
        

        user_cooldowns[chat_id] = now

        # Immediately clear Telegram's loading spinner on warm keep-alive pool so UI feels instant
        _cb_id_fast = call.get("id")
        if _cb_id_fast and _cb_id_fast != "internal":
            _tl.cb_answered = True
            _bg_tg_submit(api_call, "answerCallbackQuery", {"callback_query_id": _cb_id_fast}, 1, 4)

        parts = data.split("_", 3)
        service = parts[2] if len(parts) > 2 else ""
        country = parts[3] if len(parts) > 3 else ""

        # If only service given (e.g. g_c_WHATSAPP), show country selection
        if not country:
            local_cnts  = set([b["country"] for b in number_batches.values() if b["service"] == service and b["numbers"]])
            voltx_cnts  = set(bot_settings.get("voltx_services", {}).get(service, {}).keys())
            stex_cnts   = set(bot_settings.get("stex_services",  {}).get(service, {}).keys())
            ivasms_cnts = set(bot_settings.get("ivasms_services", {}).get(service, {}).keys())
            mk_cnts     = set(bot_settings.get("mknetwork_services", {}).get(service, {}).keys())
            all_countries = local_cnts.union(voltx_cnts).union(stex_cnts).union(ivasms_cnts).union(mk_cnts)
            all_countries = {c for c in all_countries if not is_country_locked(service, c)}
            svc_disp2 = _svc_display_name(service)
            txt = render_body_text(f"🌐 Select a country for <b>{html.escape(svc_disp2)}</b>:")
            flags_db = bot_settings.get("premium_flags", {})
            ck_kb = []
            for c in sorted(all_countries):
                display_name, _ = _flag_display(c)
                base_c2 = c.split(" ")[0]
                emoji_id = "5780471598922337683"
                for flag_code, flag_data in flags_db.items():
                    iso  = flag_data.get("iso",  "").upper()
                    name = flag_data.get("name", "").upper()
                    if (c == flag_code or _country_code_matches(c, iso, name) or
                            base_c2 == flag_code or _country_code_matches(base_c2, iso, name)):
                        if "id" in flag_data:
                            emoji_id = flag_data["id"]
                        break
                c_stock2 = sum(len(b["numbers"]) for b in number_batches.values() if b.get("service") == service and b.get("country") == c and b.get("numbers"))
                btn_label2 = f"{display_name} ({c_stock2:,})" if c_stock2 > 0 else f"{display_name}"
                ck_kb.append([{"text": btn_label2, "icon_custom_emoji_id": emoji_id, "callback_data": f"g_c_{service}_{c}", "style": "primary"}])
            ck_kb.append([{"text": "« Back", "callback_data": "get_number"}])
            edit_message(chat_id, msg_id, txt, reply_markup={"inline_keyboard": ck_kb})
            return

        # Build available_indices inside lock so the list is consistent.
        with number_batches_lock:
            available_indices = []
            # Check Local Stock First
            for b_id, b_data in number_batches.items():
                if b_data["service"] == service and b_data["country"] == country:
                    for idx, n_obj in enumerate(b_data["numbers"]):
                        if not n_obj.get("exhausted") and chat_id not in n_obj.get("used_by", []):
                            available_indices.append((b_id, idx))

        # IF NO LOCAL STOCK, Check Voltx, then STEX, then iVASMS, then MK Network (in parallel!)
        fetched_nums = []
        _used_api_source = None
        if not available_indices:
            wanted_count = max(1, bot_settings.get("num_req", 1))

            def _fetch_from_api(base_url, api_keys, srv_data, assigned_dict):
                """Fetch wanted_count numbers concurrently from Voltx or STEX with keep-alive."""
                if not (srv_data and len(srv_data) > 0 and api_keys):
                    return []
                pairs = [(r, k) for r in srv_data for k in api_keys]
                def _one(target_range, api_key):
                    try:
                        res = _get_session().post(f"{base_url}/getnum", headers={"mauthapi": api_key}, json={"rid": target_range}, timeout=7)
                        resp_data = res.json()
                        if resp_data.get("meta", {}).get("code") == 200 and "data" in resp_data:
                            full_num = str(resp_data["data"].get("full_number") or resp_data["data"].get("no_plus_number") or "").replace("+", "").strip()
                            if full_num:
                                assigned_dict[full_num] = chat_id
                                return full_num
                    except Exception:
                        pass
                    return None
                return _parallel_fetch_api_numbers(_one, pairs, wanted_count, max_workers=min(6, wanted_count))

            def _fetch_from_ivasms(api_keys, srv_data, count_needed):
                """Fetch assigned numbers from iVASMS GET /numbers (cached briefly to respect 10 req/min)."""
                nums = []
                if not (srv_data and len(srv_data) > 0 and api_keys):
                    return nums
                prev_sess_nums = {
                    re.sub(r'[^\d]', '', str(n))
                    for n in (user_active_sessions.get(chat_id) or {}).get("nums", [])
                }
                busy_nums = set()
                for uid, sdata in list(user_active_sessions.items()):
                    if uid != chat_id:
                        for an in sdata.get("nums", []):
                            busy_nums.add(re.sub(r'[^\d]', '', str(an)))

                ranges_to_try = list(srv_data)
                random.shuffle(ranges_to_try)
                for target_range in ranges_to_try:
                    if len(nums) >= count_needed:
                        break
                    for api_key in api_keys:
                        if len(nums) >= count_needed:
                            break
                        pool_nums = []
                        cache_key = (api_key, str(target_range))
                        now_ts = time.time()
                        with _ivasms_cache_lock:
                            cached = _ivasms_num_cache.get(cache_key)
                            if cached and (now_ts - cached[0]) < 45 and cached[1]:
                                pool_nums = list(cached[1])
                        if not pool_nums:
                            try:
                                params = {"per_page": 100}
                                rng_clean = str(target_range).strip()
                                if rng_clean and rng_clean.upper() not in ("ALL", "*"):
                                    params["range_name"] = rng_clean
                                st_code, resp_data = _ivasms_api_get(api_key, "numbers", params=params, timeout=8)
                                if st_code == 200 and resp_data.get("success") and resp_data.get("data"):
                                    pool_nums = [
                                        re.sub(r'[^\d]', '', str(item.get("number", "")))
                                        for item in resp_data.get("data", [])
                                        if item.get("number")
                                    ]
                                    pool_nums = [n for n in pool_nums if n]
                                    last_page = int((resp_data.get("pagination") or {}).get("last_page", 1) or 1)
                                    if last_page > 1 and all((n in busy_nums or n in prev_sess_nums) for n in pool_nums):
                                        rand_p = random.randint(2, min(last_page, 10))
                                        st2, r2 = _ivasms_api_get(api_key, "numbers", params={**params, "page": rand_p}, timeout=8)
                                        if st2 == 200 and r2.get("success") and r2.get("data"):
                                            extra = [
                                                re.sub(r'[^\d]', '', str(item.get("number", "")))
                                                for item in r2.get("data", [])
                                                if item.get("number")
                                            ]
                                            pool_nums.extend([n for n in extra if n and n not in pool_nums])
                                    if pool_nums:
                                        with _ivasms_cache_lock:
                                            _ivasms_num_cache[cache_key] = (time.time(), list(pool_nums))
                            except Exception:
                                continue
                        if not pool_nums:
                            continue
                        tier1 = [n for n in pool_nums if n not in busy_nums and n not in prev_sess_nums and n not in nums]
                        tier2 = [n for n in pool_nums if n not in prev_sess_nums and n not in nums and n not in tier1]
                        tier3 = [n for n in pool_nums if n not in nums and n not in tier1 and n not in tier2]
                        random.shuffle(tier1)
                        random.shuffle(tier2)
                        random.shuffle(tier3)
                        for full_num in (tier1 + tier2 + tier3):
                            if len(nums) >= count_needed:
                                break
                            nums.append(full_num)
                            ivasms_assigned_numbers[full_num] = chat_id
                return nums

            # Try Voltx first
            voltx_srv_data = bot_settings.get("voltx_services", {}).get(service, {}).get(country)
            voltx_keys = bot_settings.get("voltx_keys", [])
            fetched_nums = _fetch_from_api(VOLTX_BASE_URL, voltx_keys, voltx_srv_data, voltx_assigned_numbers)
            if fetched_nums:
                _used_api_source = "voltx"
                total_assigned_stats += len(fetched_nums)

            # If Voltx gave nothing, try STEX
            if not fetched_nums:
                stex_srv_data = bot_settings.get("stex_services", {}).get(service, {}).get(country)
                stex_keys = bot_settings.get("stex_keys", [])
                fetched_nums = _fetch_from_api(STEX_BASE_URL, stex_keys, stex_srv_data, stex_assigned_numbers)
                if fetched_nums:
                    _used_api_source = "stex"
                    total_assigned_stats += len(fetched_nums)

            # If STEX gave nothing, try iVASMS
            if not fetched_nums:
                ivasms_srv_data = bot_settings.get("ivasms_services", {}).get(service, {}).get(country)
                ivasms_keys = bot_settings.get("ivasms_keys", [])
                fetched_nums = _fetch_from_ivasms(ivasms_keys, ivasms_srv_data, wanted_count)
                if fetched_nums:
                    _used_api_source = "ivasms"
                    total_assigned_stats += len(fetched_nums)

            # If iVASMS gave nothing, try MK NETWORK API v3 (parallel!)
            if not fetched_nums:
                mk_srv_data = bot_settings.get("mknetwork_services", {}).get(service, {}).get(country)
                mk_keys = bot_settings.get("mknetwork_keys", [])
                if mk_srv_data and mk_keys:
                    pairs = [(r, k) for r in mk_srv_data for k in mk_keys]
                    def _mk_gc_one(t_rng, api_key):
                        try:
                            return _mknetwork_reserve_number(api_key, t_rng, chat_id, service=service, country=country, timeout=7)
                        except Exception:
                            return None
                    fetched_nums = _parallel_fetch_api_numbers(_mk_gc_one, pairs, wanted_count, max_workers=min(6, wanted_count))
                if fetched_nums:
                    _used_api_source = "mknetwork"
                    total_assigned_stats += len(fetched_nums)

            if not fetched_nums:
                edit_message(chat_id, msg_id, render_body_text("❌ <b>Number out of stock!</b>\n\nPlease try again later."), reply_markup={"inline_keyboard": [[{"text": "🔄 Try Again", "icon_custom_emoji_id": "5370715282044100355", "callback_data": "get_number", "style": "primary"}, {"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}]]})
                return
        else:
            # number_batches_lock makes the select→delete sequence atomic across threads.
            with number_batches_lock:
                random.shuffle(available_indices)
                to_delete_gc = []
                affected_batches_gc = set()

                for b_id, idx in available_indices:
                    if len(fetched_nums) >= bot_settings["num_req"]: break
                    if b_id not in number_batches or idx >= len(number_batches[b_id]["numbers"]):
                        continue  # stale index — another thread already deleted it
                    n_obj = number_batches[b_id]["numbers"][idx]

                    fetched_nums.append(n_obj["num"])
                    used_numbers_list.append({
                        "num": n_obj.get("num"),
                        "service": number_batches[b_id].get("service"),
                        "country": number_batches[b_id].get("country")
                    })
                    to_delete_gc.append((b_id, idx))
                    affected_batches_gc.add(b_id)
                    total_assigned_stats += 1

                # Delete in reverse-index order so earlier indices are not shifted
                for b_id, idx in sorted(to_delete_gc, key=lambda x: x[1], reverse=True):
                    if b_id in number_batches and idx < len(number_batches[b_id]["numbers"]):
                        del number_batches[b_id]["numbers"][idx]
                # Auto-remove batches that are now empty
                for b_id in list(affected_batches_gc):
                    if b_id in number_batches and not number_batches[b_id].get("numbers"):
                        b = number_batches.pop(b_id)
                        _fs_remove_file_for(b.get("service", "UNKNOWN"), b.get("country", "UNKNOWN"))
                        affected_batches_gc.discard(b_id)

            save_db()
            if affected_batches_gc:
                _aff_gc = list(affected_batches_gc)
                threading.Thread(target=lambda: [_fs_sync_batch(bid) for bid in _aff_gc], daemon=True).start()

            if not fetched_nums:
                edit_message(chat_id, msg_id, render_body_text("❌ <b>Number out of stock!</b>\n\nPlease try again later."), reply_markup={"inline_keyboard": [[{"text": "🔄 Try Again", "icon_custom_emoji_id": "5370715282044100355", "callback_data": "get_number", "style": "primary"}, {"text": "Close", "icon_custom_emoji_id": "5420130255174145507", "callback_data": "close_msg", "style": "danger"}]]})
                return

        app_full_name, srv_html_cb = get_service_info_html(service)
        emoji_id_srv, _srv_char = _get_svc_icon_info(service)
        if not emoji_id_srv:
            emoji_id_srv = "5337302974806922068"

        _gc_otp_price = _get_batch_price(service, country)
        header_txt = _build_number_assigned_text(fetched_nums, service, country, _gc_otp_price)
        # Number rows
        _cc_pref = _user_cc_on(chat_id)
        kb = _build_num_card_kb(fetched_nums, service, country, emoji_id_srv, _cc_pref)

        expire_previous_number(chat_id, current_msg_id=msg_id)
        _evict_number_from_other_sessions(fetched_nums, chat_id)
        # Register active session immediately before Telegram edit so instant OTPs always find owner
        user_active_sessions[chat_id] = {"msg_id": msg_id, "nums": fetched_nums, "service": service, "country": country, "cc_on": _cc_pref, "assigned_at": time.time(), **({"api_source": _used_api_source} if _used_api_source else {})}
        try:
            _em_res = edit_message(chat_id, msg_id, header_txt, reply_markup={"inline_keyboard": kb})
            if _em_res and "result" in _em_res and isinstance(_em_res["result"], dict) and _em_res["result"].get("message_id"):
                user_active_sessions[chat_id]["msg_id"] = _em_res["result"]["message_id"]
        except Exception:
            num_msg_res = send_message(chat_id, header_txt, reply_markup={"inline_keyboard": kb})
            if num_msg_res and "result" in num_msg_res:
                user_active_sessions[chat_id]["msg_id"] = num_msg_res["result"]["message_id"]
        save_db()
        _bg_tg_submit(at_log_number, chat_id, fetched_nums, service, country)

    elif data.startswith("ouinfo_"):
        if not is_admin(call["from"]["id"]):
            answer_callback(call["id"], "🚫 Only Bot Admins can view this!", show_alert=True)
            return
        try:
            _uid = int(data.replace("ouinfo_", ""))
            answer_callback(call["id"], _user_info_text(_uid), show_alert=True)
        except Exception as _e:
            print(f"[OTP-LOG] user info error: {_e}")
            answer_callback(call["id"], "❌ Could not load user info.", show_alert=True)

    elif data.startswith("wuinfo_"):
        if not is_admin(call["from"]["id"]):
            answer_callback(call["id"], "🚫 Only Bot Admins can view this!", show_alert=True)
            return
        _rid = data.replace("wuinfo_", "")
        try:
            _uid = None
            if _rid in pending_withdrawals:
                _uid = pending_withdrawals[_rid]["user_id"]
            with db_lock:
                _c = get_db_conn()
                if _uid is None:
                    _r = _c.execute("SELECT user_id FROM withdrawals WHERE request_id=?", (_rid,)).fetchone()
                    _uid = _r[0] if _r else None
                if _uid is None:
                    _c.close()
                    answer_callback(call["id"], "❌ Request not found!", show_alert=True)
                    return
                _u = _c.execute("SELECT balance, total_otps, total_refers, banned, username, first_name FROM users WHERE user_id=?", (_uid,)).fetchone()
                _w = _c.execute("SELECT COUNT(*), COALESCE(SUM(amount),0) FROM withdrawals WHERE user_id=? AND status='approved'", (_uid,)).fetchone()
                _c.close()
            _uname = f"@{_u[4]}" if _u and _u[4] else "no username"
            _fname = (_u[5] if _u and _u[5] else "-")
            _txt = (f"ID: {_uid}\n{_fname} | {_uname}\n"
                    f"Balance: {format_currency(_u[0] or 0)}\n"
                    f"OTP: {_u[1] or 0} | Refer: {_u[2] or 0}\n"
                    f"Paid: {_w[0]} ({format_currency(_w[1])})\n"
                    f"Banned: {'Yes' if _u[3] else 'No'}") if _u else f"ID: {_uid}\nUser not found in DB"
            answer_callback(call["id"], _txt[:200], show_alert=True)
        except Exception as _e:
            print(f"[withdrawal] user info error: {_e}")
            answer_callback(call["id"], "❌ Could not load user info.", show_alert=True)

    elif data.startswith("wapp_") or data.startswith("wrej_"):

        user_id_clicked = call["from"]["id"]
        if not is_admin(user_id_clicked):
            answer_callback(call["id"], "🚫 Only Bot Admins can process withdrawals!", show_alert=True)
            return
            
        action = "APPROVE" if data.startswith("wapp_") else "REJECT"
        req_id = data.replace("wapp_", "").replace("wrej_", "")
        _adm_name = html.escape(str(call["from"].get("first_name") or call["from"].get("username") or user_id_clicked))
        _adm_tag = f"<a href='tg://user?id={user_id_clicked}'>{_adm_name}</a>"
        
        if req_id in pending_withdrawals:
            req_data = pending_withdrawals[req_id]
            u_id, amt = req_data["user_id"], req_data["amount"]
            num = req_data["number"]
            method = req_data.get("method", "")
            full_name = req_data.get("full_name", u_id)
            _fee = float(req_data.get("fee", 0) or 0)
            # New requests carry the SQLite row id.  Restored requests from
            # older databases carry it as db_id; never use the display
            # request id (W_...) as SQLite's integer primary key.
            db_id = req_data.get("db_id")
            if db_id is None:
                with db_lock:
                    conn = get_db_conn()
                    row = conn.execute(
                        "SELECT id FROM withdrawals "
                        "WHERE request_id=? AND status='pending'",
                        (req_id,),
                    ).fetchone()
                    conn.close()
                db_id = row[0] if row else None
            if action == "REJECT":
                # ── Reject: refund balance ──────────────────────────────────
                update_balance(u_id, amt)
                emoji_icon_id = "5420130255174145507"
                new_text = f"🎙 <b>WITHDRAWAL REJECTED</b>\n\n👤 <b>USER:</b> <a href='tg://user?id={u_id}'>{full_name}</a>\n💳 <b>WITHDRAWAL:</b> {format_currency(amt)}\n🍏 <b>NUMBER:</b> <code>{num}</code>\n🏦 <b>METHOD:</b> {method}\n\n🧾 <b>REQ ID:</b> {req_id}\n❌ <b>REJECTED BY:</b> {_adm_tag}"
                kb = {"inline_keyboard": [[{"text": "REJECTED", "icon_custom_emoji_id": emoji_icon_id, "callback_data": "ignore", "style": "danger"}]]}
                edit_message(chat_id, msg_id, render_body_text(new_text), reply_markup=kb)
                send_message(u_id, render_body_text(f"❌ Your {format_currency(amt)} withdrawal request was rejected. Balance refunded."))
                try:
                    with db_lock:
                        conn = get_db_conn()
                        if db_id is not None:
                            conn.execute(
                                "UPDATE withdrawals SET status='rejected' "
                                "WHERE id=? AND status='pending'",
                                (db_id,),
                            )
                        conn.commit(); conn.close()
                except Exception as db_error:
                    print(f"[withdrawal] reject status update error: {db_error}")

            else:
                # ── Approve ─────────────────────────────────────────────────
                if True:
                    new_text = f"🎙 <b>WITHDRAWAL APPROVED</b>\n\n👤 <b>USER:</b> <a href='tg://user?id={u_id}'>{full_name}</a>\n💳 <b>WITHDRAWAL:</b> {format_currency(amt)}\n🍏 <b>NUMBER:</b> <code>{num}</code>\n🏦 <b>METHOD:</b> {method}\n\n🧾 <b>REQ ID:</b> {req_id}\n✅ <b>APPROVED BY:</b> {_adm_tag}"
                    new_text = new_text.replace(f"💳 <b>WITHDRAWAL:</b> {format_currency(amt)}", _wd_amount_lines(amt, _fee))
                    kb = {"inline_keyboard": [[{"text": "APPROVED", "icon_custom_emoji_id": "5352694861990501856", "callback_data": "ignore", "style": "success"}]]}
                    edit_message(chat_id, msg_id, render_body_text(new_text), reply_markup=kb)
                    _paid_msg = f"{PEM['ok']} Your {format_currency(amt)} withdrawal request has been paid successfully!"
                    if _fee > 0:
                        _paid_msg += f"\n💸 Fee: {format_currency(_fee)}\n✅ You received: {format_currency(max(amt - _fee, 0.0))}"
                    send_message(u_id, render_body_text(_paid_msg))
                    try:
                        with db_lock:
                            conn = get_db_conn()
                            if db_id is not None:
                                conn.execute(
                                    "UPDATE withdrawals SET status='approved' "
                                    "WHERE id=? AND status='pending'",
                                    (db_id,),
                                )
                            conn.commit(); conn.close()
                    except Exception as db_error:
                        print(f"[withdrawal] approve status update error: {db_error}")

            del pending_withdrawals[req_id]
        else:
            answer_callback(call["id"], "❌ Request already processed!", show_alert=True)


def voltx_sms_listener():
    """
    Polls all Voltx API keys for new OTPs every 1 s.
    Each Telegram send is enqueued (non-blocking) so the polling loop
    never stalls waiting for Telegram to respond.
    """
    while True:
        try:
            voltx_keys = bot_settings.get("voltx_keys", [])
            if not voltx_keys:
                time.sleep(5)
                continue
            for api_key in voltx_keys:
                try:
                    headers  = {"mauthapi": api_key}
                    res      = _get_session().get(f"{VOLTX_BASE_URL}/success-otp", headers=headers, timeout=10)
                    resp_data = res.json()

                    if (resp_data.get("meta", {}).get("code") == 200
                            and "data" in resp_data
                            and "otps" in resp_data["data"]):
                        for item in resp_data["data"]["otps"]:
                            num      = str(item.get("number", "")).replace("+", "")
                            msg_text = str(item.get("message", ""))
                            otp_id   = str(item.get("otp_id") or "")

                            if not num:
                                continue

                            # BUG FIX: was `extract_otp_code(msg_text) or "CODE"` —
                            # if no OTP is found the string "CODE" was used as the
                            # OTP code, forwarded to groups/inbox, AND balance was
                            # credited for a non-OTP message.  Skip items with no
                            # extractable OTP code entirely.
                            otp = extract_otp_code(msg_text)
                            if not otp:
                                continue

                            # Use otp_id as dedup anchor when available (stable
                            # across polls); fall back to otp code if absent.
                            dedup_anchor = otp_id if otp_id else otp
                            unique_id  = f"VOLTX_{num}_{dedup_anchor}"
                            if not _otp_mark(unique_id):
                                continue  # already forwarded

                            app_name     = detect_service(msg_text) or "Voltx Service"
                            char, iso    = get_flag_and_code(num)
                            app_full_name, prem_app_html = get_service_info_html(app_name, msg_text)

                            recent_traffic.append({
                                "service": app_full_name, "iso": iso,
                                "flag": char, "number": num, "time": time.time()
                            })
                            # Count ALL Voltx OTPs (not just matched) in today_stats
                            try:
                                _vt_d = datetime.now().strftime("%Y-%m-%d")
                                if today_stats.get("date") != _vt_d:
                                    today_stats.update({"date": _vt_d, "earned": 0.0, "by_service": {}})
                                _vt_s = (app_full_name or "Unknown").strip()
                                _vt_i = iso or "??"
                                today_stats["by_service"].setdefault(_vt_s, {})
                                today_stats["by_service"][_vt_s][_vt_i] = today_stats["by_service"][_vt_s].get(_vt_i, 0) + 1
                            except Exception:
                                pass

                            display_num = f"+{num}" if not str(num).startswith("+") else str(num)
                            display_msg = _build_otp_group_msg(display_num, otp, msg_text, app_full_name, prem_app_html, iso)

                            # Enqueue fw_group sends — non-blocking. Each group
                            # isolated so one broken config can't block others
                            # or the owner-inbox dispatch further below.
                            for fw in bot_settings.get("fw_groups", []):
                                try:
                                    kb = build_otp_fw_kb(otp, fw, msg_text=msg_text)
                                    _enqueue_otp_send(send_otp_message, fw["chat_id"], display_msg, {"inline_keyboard": kb})
                                except Exception as e:
                                    print(f"[OTP] fw_group send failed ({fw.get('chat_id')}): {e}")

                            # Resolve owner (session or voltx_assigned_numbers)
                            clean_api_num = num.replace("+", "").replace(" ", "").replace("-", "").strip()
                            owner_id      = None
                            owner_service = None
                            owner_country = None

                            for uid, session_data in list(user_active_sessions.items()):
                                for act_num in session_data.get("nums", []):
                                    act_clean = str(act_num).replace("+", "").replace(" ", "").replace("-", "").strip()
                                    if _numbers_match(act_clean, clean_api_num):
                                        owner_id      = uid
                                        owner_service = session_data.get("service")
                                        owner_country = session_data.get("country")
                                        break
                                if owner_id:
                                    break

                            if not owner_id:
                                for vtx_n, n_owner in list(voltx_assigned_numbers.items()):
                                    clean_vtx = str(vtx_n).replace("+", "").replace(" ", "").replace("-", "").strip()
                                    if _numbers_match(clean_vtx, clean_api_num):
                                        owner_id = n_owner
                                        break

                            try:
                                _now_b = time.time()
                                _upd_b = []
                                with bulk_sessions_lock:
                                    for _bs in bulk_sessions.values():
                                        if _bs.get("expires_at", 0) >= _now_b and any(_numbers_match(_clean_num_str(bn), clean_api_num) for bn in _bs.get("numbers", [])):
                                            if not owner_id:
                                                owner_id = _bs["user_id"]
                                                owner_service = _bs.get("service")
                                                owner_country = _bs.get("country")
                                            _be = {"number": display_num, "otp": str(otp), "message": str(msg_text or ""), "ts": _now_b}
                                            if not any(o.get("number") == _be["number"] and o.get("otp") == _be["otp"] and abs(_now_b - o.get("ts", 0)) < 5 for o in _bs.get("otps", [])):
                                                _bs.setdefault("otps", []).append(_be)
                                                _upd_b.append(dict(_bs))
                                for _ubs in _upd_b:
                                    _bulk_save_session(_ubs)
                            except Exception:
                                pass

                            if owner_id:
                                if owner_service:
                                    o_app_full, o_prem_html = get_service_info_html(owner_service)
                                else:
                                    o_app_full, o_prem_html = app_full_name, prem_app_html

                                inbox_msg = _build_otp_inbox_msg(display_num, otp, msg_text, o_app_full, o_prem_html, iso)
                                inbox_kb = [[{"text": f"{otp}", "icon_custom_emoji_id": "6068830682359010545",
                                              "copy_text": {"text": otp}, "style": "primary"}]]

                                reward = get_service_otp_reward(o_app_full, owner_country, owner_service)
                                if reward > 0:
                                    update_balance(owner_id, reward)
                                    inbox_kb.append([{"text": f"Added {format_currency(reward)}",
                                                      "icon_custom_emoji_id": "5409048419211682843",
                                                      "callback_data": "ignore", "style": "success"}])
                                pay_ref_commission(owner_id, reward)
                                # Track today earned only (by_service already counted above for all OTPs)
                                _vt_today = datetime.now().strftime("%Y-%m-%d")
                                if today_stats.get("date") != _vt_today:
                                    today_stats.update({"date": _vt_today, "earned": 0.0, "by_service": {}})
                                today_stats["earned"] = today_stats.get("earned", 0.0) + reward

                                _enqueue_otp_send(send_otp_message, owner_id, inbox_msg, {"inline_keyboard": inbox_kb})

                                def _update_db(oid=owner_id):
                                    try:
                                        with db_lock:
                                            conn = get_db_conn()
                                            conn.execute("UPDATE users SET total_otps=total_otps+1 WHERE user_id=?", (oid,))
                                            conn.commit()
                                            conn.close()
                                        if oid in user_cache:
                                            user_cache[oid]["total_otps"] = user_cache[oid].get("total_otps", 0) + 1
                                        # lb_record_otp is the single place that updates both the DB
                                        # leaderboard table AND the in-memory daily_otps mirror.
                                        # It must only be called ONCE per OTP — calling it here (inside
                                        # _update_db which is enqueued) and also outside caused every
                                        # Voltx OTP to be counted twice in leaderboard and "Today OTPs".
                                        lb_record_otp(oid)
                                    except Exception:
                                        pass
                                _enqueue_otp_send(_update_db)
                            _admin_otp_log(num, otp, app_full_name, f"Voltx API (…{str(api_key)[-4:]})", owner_id, (reward if owner_id else 0.0), owner_service, iso)
                except Exception as _voltx_key_err:
                    # BUG FIX: was `except: pass` — all per-key errors (network
                    # failure, bad JSON, parse error) were silently swallowed with
                    # no trace, making it impossible to diagnose Voltx delivery
                    # failures.  Now logged so issues are visible in the console.
                    print(f"[Voltx] key error: {_voltx_key_err}")
        except Exception as _voltx_outer_err:
            print(f"[Voltx] outer loop error: {_voltx_outer_err}")
        time.sleep(1)   # was 2 s → now 1 s for faster OTP pickup

def stex_sms_listener():
    """
    Polls all STEX API keys for new OTPs every 1 s.
    Same logic as voltx_sms_listener but uses STEX_BASE_URL and stex_assigned_numbers.
    """
    while True:
        try:
            stex_keys = bot_settings.get("stex_keys", [])
            if not stex_keys:
                time.sleep(5)
                continue
            for api_key in stex_keys:
                try:
                    headers  = {"mauthapi": api_key}
                    res      = _get_session().get(f"{STEX_BASE_URL}/success-otp", headers=headers, timeout=10)
                    resp_data = res.json()

                    if (resp_data.get("meta", {}).get("code") == 200
                            and "data" in resp_data
                            and "otps" in resp_data["data"]):
                        for item in resp_data["data"]["otps"]:
                            num      = str(item.get("number", "")).replace("+", "")
                            msg_text = str(item.get("message", ""))
                            otp_id   = str(item.get("otp_id") or "")

                            if not num:
                                continue

                            # BUG FIX: same as Voltx — skip items where no OTP
                            # code can be extracted instead of forwarding "CODE"
                            # and wrongly crediting balance for a non-OTP message.
                            otp = extract_otp_code(msg_text)
                            if not otp:
                                continue

                            dedup_anchor = otp_id if otp_id else otp
                            unique_id = f"STEX_{num}_{dedup_anchor}"
                            if not _otp_mark(unique_id):
                                continue  # already forwarded

                            app_name     = detect_service(msg_text) or "STEX SMS"
                            char, iso    = get_flag_and_code(num)
                            app_full_name, prem_app_html = get_service_info_html(app_name, msg_text)

                            recent_traffic.append({
                                "service": app_full_name, "iso": iso,
                                "flag": char, "number": num, "time": time.time()
                            })
                            # Count ALL STEX OTPs (not just matched) in today_stats
                            try:
                                _sx_d = datetime.now().strftime("%Y-%m-%d")
                                if today_stats.get("date") != _sx_d:
                                    today_stats.update({"date": _sx_d, "earned": 0.0, "by_service": {}})
                                _sx_s = (app_full_name or "Unknown").strip()
                                _sx_i = iso or "??"
                                today_stats["by_service"].setdefault(_sx_s, {})
                                today_stats["by_service"][_sx_s][_sx_i] = today_stats["by_service"][_sx_s].get(_sx_i, 0) + 1
                            except Exception:
                                pass

                            display_num = f"+{num}" if not str(num).startswith("+") else str(num)
                            display_msg = _build_otp_group_msg(display_num, otp, msg_text, app_full_name, prem_app_html, iso)

                            for fw in bot_settings.get("fw_groups", []):
                                try:
                                    kb = build_otp_fw_kb(otp, fw, msg_text=msg_text)
                                    _enqueue_otp_send(send_otp_message, fw["chat_id"], display_msg, {"inline_keyboard": kb})
                                except Exception as e:
                                    print(f"[STEX OTP] fw_group send failed ({fw.get('chat_id')}): {e}")

                            clean_api_num = num.replace("+", "").replace(" ", "").replace("-", "").strip()
                            owner_id      = None
                            owner_service = None
                            owner_country = None

                            for uid, session_data in list(user_active_sessions.items()):
                                for act_num in session_data.get("nums", []):
                                    act_clean = str(act_num).replace("+", "").replace(" ", "").replace("-", "").strip()
                                    if _numbers_match(act_clean, clean_api_num):
                                        owner_id      = uid
                                        owner_service = session_data.get("service")
                                        owner_country = session_data.get("country")
                                        break
                                if owner_id:
                                    break

                            if not owner_id:
                                for stx_n, n_owner in list(stex_assigned_numbers.items()):
                                    clean_stx = str(stx_n).replace("+", "").replace(" ", "").replace("-", "").strip()
                                    if _numbers_match(clean_stx, clean_api_num):
                                        owner_id = n_owner
                                        break

                            try:
                                _now_b = time.time()
                                _upd_b = []
                                with bulk_sessions_lock:
                                    for _bs in bulk_sessions.values():
                                        if _bs.get("expires_at", 0) >= _now_b and any(_numbers_match(_clean_num_str(bn), clean_api_num) for bn in _bs.get("numbers", [])):
                                            if not owner_id:
                                                owner_id = _bs["user_id"]
                                                owner_service = _bs.get("service")
                                                owner_country = _bs.get("country")
                                            _be = {"number": display_num, "otp": str(otp), "message": str(msg_text or ""), "ts": _now_b}
                                            if not any(o.get("number") == _be["number"] and o.get("otp") == _be["otp"] and abs(_now_b - o.get("ts", 0)) < 5 for o in _bs.get("otps", [])):
                                                _bs.setdefault("otps", []).append(_be)
                                                _upd_b.append(dict(_bs))
                                for _ubs in _upd_b:
                                    _bulk_save_session(_ubs)
                            except Exception:
                                pass

                            if owner_id:
                                if owner_service:
                                    o_app_full, o_prem_html = get_service_info_html(owner_service)
                                else:
                                    o_app_full, o_prem_html = app_full_name, prem_app_html

                                inbox_msg = _build_otp_inbox_msg(display_num, otp, msg_text, o_app_full, o_prem_html, iso)
                                inbox_kb = [[{"text": f"{otp}", "icon_custom_emoji_id": "6068830682359010545",
                                              "copy_text": {"text": otp}, "style": "primary"}]]

                                reward = get_service_otp_reward(o_app_full, owner_country, owner_service)
                                if reward > 0:
                                    update_balance(owner_id, reward)
                                    inbox_kb.append([{"text": f"Added {format_currency(reward)}",
                                                      "icon_custom_emoji_id": "5409048419211682843",
                                                      "callback_data": "ignore", "style": "success"}])
                                pay_ref_commission(owner_id, reward)
                                # Track today earned only (by_service already counted above for all OTPs)
                                _sx_today = datetime.now().strftime("%Y-%m-%d")
                                if today_stats.get("date") != _sx_today:
                                    today_stats.update({"date": _sx_today, "earned": 0.0, "by_service": {}})
                                today_stats["earned"] = today_stats.get("earned", 0.0) + reward

                                _enqueue_otp_send(send_otp_message, owner_id, inbox_msg, {"inline_keyboard": inbox_kb})

                                def _update_db(oid=owner_id):
                                    try:
                                        with db_lock:
                                            conn = get_db_conn()
                                            conn.execute("UPDATE users SET total_otps=total_otps+1 WHERE user_id=?", (oid,))
                                            conn.commit()
                                            conn.close()
                                        if oid in user_cache:
                                            user_cache[oid]["total_otps"] = user_cache[oid].get("total_otps", 0) + 1
                                        # Single call here — the earlier outer lb_record_otp was removed
                                        # because it caused every STEX OTP to count twice in the
                                        # leaderboard and "Today OTPs" (same fix as Voltx above).
                                        lb_record_otp(oid)
                                    except Exception:
                                        pass
                                _enqueue_otp_send(_update_db)
                            _admin_otp_log(num, otp, app_full_name, f"STEX API (…{str(api_key)[-4:]})", owner_id, (reward if owner_id else 0.0), owner_service, iso)
                except Exception as _stex_key_err:
                    # BUG FIX: was `except: pass` — all per-key errors silently
                    # swallowed with no trace.  Now logged for visibility.
                    print(f"[STEX] key error: {_stex_key_err}")
        except Exception as _stex_outer_err:
            print(f"[STEX] outer loop error: {_stex_outer_err}")
        time.sleep(1)

def ivasms_sms_listener():
    """
    Polls all iVASMS API keys for delivered OTP messages via GET /messages.
    Respects iVASMS 10 req/min rate limit (polls every 8 s per key and honours
    429 Retry-After) and iterates oldest-first using an MD5 dedup fingerprint.
    """
    while True:
        try:
            ivasms_keys = list(bot_settings.get("ivasms_keys", []))
            if not ivasms_keys:
                time.sleep(5)
                continue
            for api_key in ivasms_keys:
                try:
                    start_date = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
                    st_code, resp_data = _ivasms_api_get(
                        api_key,
                        "messages",
                        params={"per_page": 200, "start_date": start_date},
                        timeout=15,
                    )
                    if st_code == 429:
                        continue
                    if st_code == 200 and resp_data.get("success") and isinstance(resp_data.get("data"), list):
                        is_first_poll = api_key not in _ivasms_seeded_keys
                        now_utc = datetime.now(timezone.utc)
                        # API returns newest_first; process oldest first
                        for item in reversed(resp_data["data"]):
                            num = re.sub(r'[^\d]', '', str(item.get("number", "")))
                            msg_text = str(item.get("message", ""))
                            source_name = str(item.get("source") or "").strip()
                            received_at = str(item.get("received_at") or "")

                            if not num or not msg_text:
                                continue

                            otp = extract_otp_code(msg_text)
                            if not otp:
                                continue

                            fp = hashlib.md5(
                                f"{received_at}|{num}|{source_name}|{msg_text}".encode("utf-8")
                            ).hexdigest()[:16]
                            unique_id = f"IVASMS_{num}_{fp}"
                            if not _otp_mark(unique_id):
                                continue

                            # On first poll of a key, silently mark stale messages (>5 min old)
                            # so adding a live account doesn't flood groups with old history.
                            if is_first_poll and received_at:
                                try:
                                    dt_obj = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
                                    if dt_obj.tzinfo is None:
                                        dt_obj = dt_obj.replace(tzinfo=timezone.utc)
                                    if (now_utc - dt_obj).total_seconds() > 300:
                                        continue
                                except Exception:
                                    pass

                            is_num_src = bool(re.match(r'^\+?[\d\s\-]+$', source_name)) if source_name else True
                            app_name = (
                                source_name if (source_name and not is_num_src)
                                else (detect_service(msg_text) or "iVASMS")
                            )
                            char, iso = get_flag_and_code(num)
                            app_full_name, prem_app_html = get_service_info_html(app_name, msg_text)

                            recent_traffic.append({
                                "service": app_full_name, "iso": iso,
                                "flag": char, "number": num, "time": time.time()
                            })
                            try:
                                _iv_d = datetime.now().strftime("%Y-%m-%d")
                                if today_stats.get("date") != _iv_d:
                                    today_stats.update({"date": _iv_d, "earned": 0.0, "by_service": {}})
                                _iv_s = (app_full_name or "Unknown").strip()
                                _iv_i = iso or "??"
                                today_stats["by_service"].setdefault(_iv_s, {})
                                today_stats["by_service"][_iv_s][_iv_i] = today_stats["by_service"][_iv_s].get(_iv_i, 0) + 1
                            except Exception:
                                pass

                            display_num = f"+{num}" if not str(num).startswith("+") else str(num)
                            display_msg = _build_otp_group_msg(display_num, otp, msg_text, app_full_name, prem_app_html, iso)

                            for fw in bot_settings.get("fw_groups", []):
                                try:
                                    kb = build_otp_fw_kb(otp, fw, msg_text=msg_text)
                                    _enqueue_otp_send(send_otp_message, fw["chat_id"], display_msg, {"inline_keyboard": kb})
                                except Exception as e:
                                    print(f"[iVASMS OTP] fw_group send failed ({fw.get('chat_id')}): {e}")

                            clean_api_num = num
                            owner_id = None
                            owner_service = None
                            owner_country = None
                            best_assigned_at = -1

                            for uid, session_data in list(user_active_sessions.items()):
                                for act_num in session_data.get("nums", []):
                                    act_clean = str(act_num).replace("+", "").replace(" ", "").replace("-", "").strip()
                                    if _numbers_match(act_clean, clean_api_num):
                                        ts_at = session_data.get("assigned_at", 0)
                                        if ts_at >= best_assigned_at:
                                            best_assigned_at = ts_at
                                            owner_id = uid
                                            owner_service = session_data.get("service")
                                            owner_country = session_data.get("country")
                                        break

                            if not owner_id:
                                _old = _find_released_owner(clean_api_num)
                                if _old:
                                    owner_id = _old["uid"]
                                    owner_service = _old.get("service")
                                    owner_country = _old.get("country")

                            if not owner_id:
                                for ivs_n, n_owner in list(ivasms_assigned_numbers.items()):
                                    clean_ivs = str(ivs_n).replace("+", "").replace(" ", "").replace("-", "").strip()
                                    if _numbers_match(clean_ivs, clean_api_num):
                                        owner_id = n_owner
                                        break

                            try:
                                _now_b = time.time()
                                _upd_b = []
                                with bulk_sessions_lock:
                                    for _bs in bulk_sessions.values():
                                        if _bs.get("expires_at", 0) >= _now_b and any(_numbers_match(_clean_num_str(bn), clean_api_num) for bn in _bs.get("numbers", [])):
                                            if not owner_id:
                                                owner_id = _bs["user_id"]
                                                owner_service = _bs.get("service")
                                                owner_country = _bs.get("country")
                                            _be = {"number": display_num, "otp": str(otp), "message": str(msg_text or ""), "ts": _now_b}
                                            if not any(o.get("number") == _be["number"] and o.get("otp") == _be["otp"] and abs(_now_b - o.get("ts", 0)) < 5 for o in _bs.get("otps", [])):
                                                _bs.setdefault("otps", []).append(_be)
                                                _upd_b.append(dict(_bs))
                                for _ubs in _upd_b:
                                    _bulk_save_session(_ubs)
                            except Exception:
                                pass

                            reward = 0.0
                            if owner_id:
                                if owner_service:
                                    o_app_full, o_prem_html = get_service_info_html(owner_service)
                                else:
                                    o_app_full, o_prem_html = app_full_name, prem_app_html

                                inbox_msg = _build_otp_inbox_msg(display_num, otp, msg_text, o_app_full, o_prem_html, iso)
                                inbox_kb = [[{"text": f"{otp}", "icon_custom_emoji_id": "6068830682359010545",
                                              "copy_text": {"text": otp}, "style": "primary"}]]

                                reward = get_service_otp_reward(o_app_full, owner_country, owner_service)
                                if reward > 0:
                                    update_balance(owner_id, reward)
                                    inbox_kb.append([{"text": f"Added {format_currency(reward)}",
                                                      "icon_custom_emoji_id": "5409048419211682843",
                                                      "callback_data": "ignore", "style": "success"}])
                                pay_ref_commission(owner_id, reward)
                                at_log_otp(owner_id, num, owner_service or o_app_full, owner_country, reward)

                                _iv_today = datetime.now().strftime("%Y-%m-%d")
                                if today_stats.get("date") != _iv_today:
                                    today_stats.update({"date": _iv_today, "earned": 0.0, "by_service": {}})
                                today_stats["earned"] = today_stats.get("earned", 0.0) + reward

                                _enqueue_otp_send(send_otp_message, owner_id, inbox_msg, {"inline_keyboard": inbox_kb})

                                def _update_db(oid=owner_id):
                                    try:
                                        with db_lock:
                                            conn = get_db_conn()
                                            conn.execute("UPDATE users SET total_otps=total_otps+1 WHERE user_id=?", (oid,))
                                            conn.commit()
                                            conn.close()
                                        if oid in user_cache:
                                            user_cache[oid]["total_otps"] = user_cache[oid].get("total_otps", 0) + 1
                                        lb_record_otp(oid)
                                    except Exception:
                                        pass
                                _enqueue_otp_send(_update_db)

                            _admin_otp_log(num, otp, app_full_name, f"iVASMS API (…{str(api_key)[-4:]})", owner_id, (reward if owner_id else 0.0), owner_service, iso)
                        _ivasms_seeded_keys.add(api_key)
                except Exception as _ivasms_key_err:
                    print(f"[iVASMS] key error: {_ivasms_key_err}")
        except Exception as _ivasms_outer_err:
            print(f"[iVASMS] outer loop error: {_ivasms_outer_err}")
        time.sleep(8)   # ~7.5 req/min per key — safely under iVASMS 10 req/min limit

def mknetwork_sms_listener():
    """
    Polls MK NETWORK API v3 via POST /check/status in batches of up to 100
    request_ids every 4 seconds. Keeps polling each number until expired or
    not_found to catch multiple SMS messages, deduplicating permanently on sms_id.
    """
    while True:
        try:
            now_ts = time.time()
            by_key = {}
            expired_ids = []
            with _mknetwork_lock:
                for rid, info in list(_mknetwork_pending_requests.items()):
                    if now_ts > info.get("expires_at", 0):
                        expired_ids.append(rid)
                        continue
                    ak = info.get("api_key")
                    if ak:
                        by_key.setdefault(ak, []).append(rid)
                for rid in expired_ids:
                    _mknetwork_pending_requests.pop(rid, None)

            if not by_key:
                time.sleep(3)
                continue

            for api_key, req_ids in by_key.items():
                for i in range(0, len(req_ids), 100):
                    batch_ids = req_ids[i:i + 100]
                    try:
                        st_code, resp_data = _mknetwork_api_request(
                            api_key, "POST", "check/status", payload={"request_ids": batch_ids}, timeout=15
                        )
                        if st_code == 429:
                            break
                        if st_code != 200:
                            continue
                        data_obj = resp_data.get("data") or {}
                        results = data_obj.get("results") or []
                        for item in results:
                            if not isinstance(item, dict):
                                continue
                            rid = item.get("request_id")
                            status = str(item.get("status") or "").lower()
                            if status in ("expired", "not_found"):
                                with _mknetwork_lock:
                                    _mknetwork_pending_requests.pop(rid, None)
                                continue
                            if status not in ("success", "multiple"):
                                continue

                            with _mknetwork_lock:
                                req_info = dict(_mknetwork_pending_requests.get(rid) or {})

                            raw_num = str(
                                item.get("full_number") or item.get("number") or req_info.get("number") or ""
                            ).replace("+", "").replace(" ", "").replace("-", "").strip()
                            if not raw_num:
                                continue

                            msgs = item.get("messages")
                            entries = []
                            if isinstance(msgs, list) and msgs:
                                for m in msgs:
                                    if isinstance(m, dict):
                                        entries.append({
                                            "sms_id": m.get("sms_id"),
                                            "otp_code": m.get("otp_code"),
                                            "full_sms": m.get("full_sms") or m.get("message") or "",
                                            "received_at": m.get("received_at") or m.get("received_at_iso") or "",
                                        })
                            else:
                                top_sms = item.get("full_sms") or ""
                                top_otp = item.get("otp_code") or ""
                                if top_sms or top_otp:
                                    entries.append({
                                        "sms_id": None,
                                        "otp_code": top_otp,
                                        "full_sms": top_sms,
                                        "received_at": "",
                                    })

                            for ent in entries:
                                msg_text = str(ent.get("full_sms") or "").strip()
                                otp = str(ent.get("otp_code") or "").strip()
                                if not otp and msg_text:
                                    otp = extract_otp_code(msg_text) or ""
                                if not otp:
                                    continue
                                if not msg_text:
                                    msg_text = f"OTP: {otp}"

                                sms_id = ent.get("sms_id")
                                if sms_id:
                                    unique_id = f"MKNET_{sms_id}"
                                else:
                                    fp = hashlib.md5(f"{rid}|{raw_num}|{otp}|{msg_text}".encode("utf-8")).hexdigest()[:16]
                                    unique_id = f"MKNET_{rid}_{fp}"
                                if not _otp_mark(unique_id):
                                    continue

                                app_name = req_info.get("service") or detect_service(msg_text) or "MK Network"
                                char, iso = get_flag_and_code(raw_num)
                                app_full_name, prem_app_html = get_service_info_html(app_name, msg_text)

                                recent_traffic.append({
                                    "service": app_full_name, "iso": iso,
                                    "flag": char, "number": raw_num, "time": time.time()
                                })
                                try:
                                    _mk_d = datetime.now().strftime("%Y-%m-%d")
                                    if today_stats.get("date") != _mk_d:
                                        today_stats.update({"date": _mk_d, "earned": 0.0, "by_service": {}})
                                    _mk_s = (app_full_name or "Unknown").strip()
                                    _mk_i = iso or "??"
                                    today_stats["by_service"].setdefault(_mk_s, {})
                                    today_stats["by_service"][_mk_s][_mk_i] = today_stats["by_service"][_mk_s].get(_mk_i, 0) + 1
                                except Exception:
                                    pass

                                display_num = f"+{raw_num}" if not str(raw_num).startswith("+") else str(raw_num)
                                display_msg = _build_otp_group_msg(display_num, otp, msg_text, app_full_name, prem_app_html, iso)

                                for fw in bot_settings.get("fw_groups", []):
                                    try:
                                        kb = build_otp_fw_kb(otp, fw, msg_text=msg_text)
                                        _enqueue_otp_send(send_otp_message, fw["chat_id"], display_msg, {"inline_keyboard": kb})
                                    except Exception as e:
                                        print(f"[MKNET OTP] fw_group send failed ({fw.get('chat_id')}): {e}")

                                # Record OTP into matching active bulk sessions
                                try:
                                    _now_rec = time.time()
                                    _upd_bulk = []
                                    with bulk_sessions_lock:
                                        for bs in bulk_sessions.values():
                                            if bs.get("expires_at", 0) >= _now_rec and any(_numbers_match(_clean_num_str(bn), raw_num) for bn in bs.get("numbers", [])):
                                                _entry = {"number": display_num, "otp": str(otp), "message": str(msg_text), "ts": _now_rec}
                                                if not any(o.get("number") == _entry["number"] and o.get("otp") == _entry["otp"] and abs(_now_rec - o.get("ts", 0)) < 5 for o in bs.get("otps", [])):
                                                    bs.setdefault("otps", []).append(_entry)
                                                    _upd_bulk.append(dict(bs))
                                    for _ubs in _upd_bulk:
                                        _bulk_save_session(_ubs)
                                except Exception:
                                    pass

                                owner_id = None
                                owner_service = req_info.get("service")
                                owner_country = req_info.get("country")
                                best_assigned_at = -1

                                for uid, session_data in list(user_active_sessions.items()):
                                    for act_num in session_data.get("nums", []):
                                        act_clean = str(act_num).replace("+", "").replace(" ", "").replace("-", "").strip()
                                        if _numbers_match(act_clean, raw_num):
                                            ts_at = session_data.get("assigned_at", 0)
                                            if ts_at >= best_assigned_at:
                                                best_assigned_at = ts_at
                                                owner_id = uid
                                                owner_service = session_data.get("service") or owner_service
                                                owner_country = session_data.get("country") or owner_country
                                            break

                                if not owner_id:
                                    _now_b = time.time()
                                    with bulk_sessions_lock:
                                        _matched_b = [
                                            bs for bs in bulk_sessions.values()
                                            if bs.get("expires_at", 0) >= _now_b
                                            and any(_numbers_match(_clean_num_str(bn), raw_num) for bn in bs.get("numbers", []))
                                        ]
                                    if _matched_b:
                                        _best_b = max(_matched_b, key=lambda b: b.get("created_at", 0))
                                        owner_id = _best_b["user_id"]
                                        owner_service = _best_b.get("service") or owner_service
                                        owner_country = _best_b.get("country") or owner_country

                                if not owner_id and req_info.get("user_id"):
                                    owner_id = req_info["user_id"]

                                if not owner_id:
                                    _old = _find_released_owner(raw_num)
                                    if _old:
                                        owner_id = _old["uid"]
                                        owner_service = _old.get("service") or owner_service
                                        owner_country = _old.get("country") or owner_country

                                if not owner_id:
                                    for mk_n, n_owner in list(mknetwork_assigned_numbers.items()):
                                        if _numbers_match(str(mk_n), raw_num):
                                            owner_id = n_owner
                                            break

                                reward = 0.0
                                if owner_id:
                                    if owner_service:
                                        o_app_full, o_prem_html = get_service_info_html(owner_service)
                                    else:
                                        o_app_full, o_prem_html = app_full_name, prem_app_html

                                    inbox_msg = _build_otp_inbox_msg(display_num, otp, msg_text, o_app_full, o_prem_html, iso)
                                    inbox_kb = [[{"text": f"{otp}", "icon_custom_emoji_id": "6068830682359010545",
                                                  "copy_text": {"text": otp}, "style": "primary"}]]

                                    reward = get_service_otp_reward(o_app_full, owner_country, owner_service)
                                    if reward > 0:
                                        update_balance(owner_id, reward)
                                        inbox_kb.append([{"text": f"Added {format_currency(reward)}",
                                                          "icon_custom_emoji_id": "5409048419211682843",
                                                          "callback_data": "ignore", "style": "success"}])
                                    pay_ref_commission(owner_id, reward)
                                    at_log_otp(owner_id, raw_num, owner_service or o_app_full, owner_country, reward)

                                    _mk_today = datetime.now().strftime("%Y-%m-%d")
                                    if today_stats.get("date") != _mk_today:
                                        today_stats.update({"date": _mk_today, "earned": 0.0, "by_service": {}})
                                    today_stats["earned"] = today_stats.get("earned", 0.0) + reward

                                    _enqueue_otp_send(send_otp_message, owner_id, inbox_msg, {"inline_keyboard": inbox_kb})

                                    def _update_db(oid=owner_id):
                                        try:
                                            with db_lock:
                                                conn = get_db_conn()
                                                conn.execute("UPDATE users SET total_otps=total_otps+1 WHERE user_id=?", (oid,))
                                                conn.commit()
                                                conn.close()
                                            if oid in user_cache:
                                                user_cache[oid]["total_otps"] = user_cache[oid].get("total_otps", 0) + 1
                                            lb_record_otp(oid)
                                        except Exception:
                                            pass
                                    _enqueue_otp_send(_update_db)

                                _admin_otp_log(raw_num, otp, app_full_name, f"MK Network v3 (…{str(api_key)[-4:]})", owner_id, (reward if owner_id else 0.0), owner_service, iso)
                    except Exception as _mk_batch_err:
                        print(f"[MKNET] poll error: {_mk_batch_err}", flush=True)
        except Exception as _mk_outer_err:
            print(f"[MKNET] outer loop error: {_mk_outer_err}", flush=True)
        time.sleep(4)   # Poll every 4s (recommended 3-5s window in MK Network API v3)

def global_sms_listener():
    # Nexa SMS polling removed — panels handled by panel_monitor_thread and scraper2
    while True:
        time.sleep(60)

def _scraper2_otp_callback(num: str, otp: str, msg_text: str, panel_name: str, cli: str = "", received_ts: str = ""):
    """
    Called from scraper2's asyncio thread — MUST return in microseconds.

    BUG FIX (high-load OTP skip): the old version ran detect_service(),
    get_flag_and_code(), render_body_text(), and built display_msg all
    SYNCHRONOUSLY here in the asyncio event loop thread, then enqueued the
    result.  Under high load (200 OTPs/batch) that is ~2 ms per OTP ×
    200 = 400 ms of event-loop blocking, during which fetch_records() on
    all other panels cannot run — new records pile up on the server and
    can fall off its visible list before the next poll, causing permanent
    OTP loss.

    Fix: make this callback identical to _process_otp_item — just parse
    the timestamp, dedup-check, and enqueue.  All enrichment (service
    detection, flag lookup, display message formatting) runs in a sender
    thread via _enrich_and_forward_otp, completely off the asyncio loop.
    The dedup key and forwarding logic are identical to the API-panel path
    so cross-source deduplication continues to work correctly.
    """
    # Parse received_ts string → Unix float (or None if absent/unparseable).
    # Must happen here because _parse_row_timestamp is not async-safe to
    # call from a sender thread (it only reads, but keep it on this side
    # to keep item dict self-contained).
    _recv_ts = _parse_row_timestamp(received_ts) if received_ts else None

    # Build a normalised item dict compatible with _process_otp_item /
    # _enrich_and_forward_otp — same shape as what parse_panel_response
    # produces for the API-panel path.
    item = {
        "number":      num,
        "otp":         otp,
        "message":     msg_text,
        "cli":         cli,
        "received_ts": _recv_ts,
    }

    # Delegate to the shared hot path: dedup + enqueue enrichment.
    # Returns in ~1 µs; all heavy work runs in a sender thread.
    _process_otp_item(item, panel_name)


# ==========================================================================
# 🛠 ADMIN TOOLS  (user search + full history, stats dashboard,
#                  segmented broadcast, scheduled broadcast, extras)
# --------------------------------------------------------------------------
# All callbacks start with "at_" and all text-states start with "at_".
# Everything here is admin-only (checked in handle_callback / message hook).
# ==========================================================================
try:
    from zoneinfo import ZoneInfo as _ZI
    BD_TZ = _ZI("Asia/Dhaka")
except Exception:                                   # tzdata missing -> fixed UTC+6
    from datetime import timezone as _tzmod, timedelta as _tdmod
    BD_TZ = _tzmod(_tdmod(hours=6))
from datetime import timedelta as _AT_TD

_AT_PAGE = 10                    # rows per history page
_AT_MAX_LATE = 6 * 3600          # a scheduled broadcast older than this (bot was down) is skipped
_AT_SUSPICIOUS_MIN_NUMBERS = 20  # numbers taken in 24h before a user shows in "Suspicious"
_AT_ACTION_LABELS = {"ban": "BAN/UNBAN", "dm": "DM USER", "bc_now": "BROADCAST", "bc_sched": "SCHEDULE",
                     "bc_cancel": "CANCEL SCHED", "bal": "BALANCE"}


# ───────────────────────── small helpers ─────────────────────────────────
def _b(text, cb, style=None):
    d = {"text": text, "callback_data": cb}
    if style:
        d["style"] = style
    return d

def _at_now_bd():
    return datetime.now(BD_TZ)

def _at_fmt(ts):
    if not ts:
        return "—"
    try:
        return datetime.fromtimestamp(float(ts), BD_TZ).strftime("%d %b %y, %H:%M")
    except Exception:
        return "—"

def _at_day_start(days_ago=0):
    d = _at_now_bd().replace(hour=0, minute=0, second=0, microsecond=0) - _AT_TD(days=days_ago)
    return d.timestamp()

def _at_esc(s):
    return html.escape(str(s)) if s is not None else ""

def _at_cut(text, n=3900):
    text = str(text)
    return text if len(text) <= n else text[:n - 20] + "\n…(cut)"

def _at_qdb(sql, params=(), one=False):
    with db_lock:
        conn = get_db_conn()
        try:
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
    if one:
        return rows[0] if rows else None
    return rows

def _at_exec(sql, params=()):
    with db_lock:
        conn = get_db_conn()
        try:
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.rowcount, cur.lastrowid
        finally:
            conn.close()

def _at_edit(chat_id, msg_id, text, kb=None):
    _edit_or_send(chat_id, msg_id, render_body_text(_at_cut(text)), kb)

def _at_send(chat_id, text, kb=None):
    return send_message(chat_id, render_body_text(_at_cut(text)), reply_markup=kb)

def _at_cancel_kb():
    return {"inline_keyboard": [[_b("Cancel", "at_cancel", "danger")]]}

def _at_user_label(uid):
    r = _at_qdb("SELECT username, first_name FROM users WHERE user_id=?", (uid,), one=True)
    if not r:
        return str(uid)
    if r[1]:
        return str(r[1])[:24]
    if r[0]:
        return "@" + str(r[0])
    return str(uid)

def at_audit(admin_id, action, target="", detail=""):
    try:
        _at_exec("INSERT INTO admin_audit (ts, admin_id, action, target, detail) VALUES (?,?,?,?,?)",
                 (time.time(), int(admin_id), str(action), str(target), str(detail)[:300]))
    except Exception as e:
        print(f"[at_audit] {e}")

def _at_spark(vals):
    bars = "▁▂▃▄▅▆▇█"
    mx = max(vals) if vals else 0
    if mx <= 0:
        return "▁" * len(vals)
    return "".join(bars[min(7, int(v / mx * 7))] for v in vals)


# ───────────────────── history logging (non-blocking) ────────────────────
_at_q = _collections.deque()
_at_ev = threading.Event()

def at_log_number(uid, nums, service, country):
    """Called when numbers are handed to a user."""
    try:
        ts = time.time()
        for n in (nums or []):
            _at_q.append(("n", int(uid), str(n), str(service or ""), str(country or ""), ts))
        _at_ev.set()
    except Exception:
        pass

def at_log_otp(uid, num, service, country, reward):
    """Called when an OTP is delivered to a user. The OTP code itself is NOT stored."""
    try:
        _at_q.append(("o", int(uid), str(num), str(service or ""), str(country or ""),
                      float(reward or 0), time.time()))
        _at_ev.set()
    except Exception:
        pass

def _at_writer_thread():
    while True:
        _at_ev.wait(timeout=2.0)
        _at_ev.clear()
        batch = []
        while _at_q:
            try:
                batch.append(_at_q.popleft())
            except IndexError:
                break
        if not batch:
            continue
        try:
            with db_lock:
                conn = get_db_conn()
                try:
                    for b in batch:
                        if b[0] == "n":
                            conn.execute("INSERT INTO number_history (user_id,number,service,country,ts) "
                                         "VALUES (?,?,?,?,?)", b[1:])
                        else:
                            conn.execute("INSERT INTO otp_history (user_id,number,service,country,reward,ts) "
                                         "VALUES (?,?,?,?,?,?)", b[1:])
                    conn.commit()
                finally:
                    conn.close()
        except Exception as e:
            print(f"[at_writer] DB error, re-queued {len(batch)} rows: {e}")
            if len(_at_q) < 200000:
                _at_q.extendleft(reversed(batch))
            time.sleep(3)


# ─────────────────────────── segments ────────────────────────────────────
_AT_SEGS = [
    ("all",      "👥 All users"),
    ("act24",    "🟢 Active 24h"),
    ("act7",     "🟢 Active 7d"),
    ("inact7",   "😴 Inactive 7d+"),
    ("inact30",  "💤 Inactive 30d+"),
    ("new7",     "🆕 New (7d)"),
    ("earners",  "🔐 Got ≥1 OTP"),
    ("noearn",   "🚫 Never got OTP"),
    ("hasbal",   "💰 Has balance"),
    ("pendingw", "⏳ Pending withdraw"),
    ("top100",   "🏆 Top 100 (OTP)"),
]

def _at_seg_label(key):
    for k, lab in _AT_SEGS:
        if k == key:
            return lab
    if key.startswith("svc:"):
        return f"📲 Used {key[4:]} (30d)"
    if key.startswith("lang:"):
        return f"🌐 Language {key[5:]}"
    return key

def _at_seg_where(key, now):
    base = "COALESCE(banned,0)=0 AND COALESCE(blocked,0)=0"
    if key == "all":      return base, []
    if key == "act24":    return base + " AND last_active>=?", [now - 86400]
    if key == "act7":     return base + " AND last_active>=?", [now - 7 * 86400]
    if key == "inact7":   return base + " AND (last_active IS NULL OR last_active<?)", [now - 7 * 86400]
    if key == "inact30":  return base + " AND (last_active IS NULL OR last_active<?)", [now - 30 * 86400]
    if key == "new7":     return base + " AND joined_at>=?", [now - 7 * 86400]
    if key == "earners":  return base + " AND total_otps>0", []
    if key == "noearn":   return base + " AND COALESCE(total_otps,0)=0", []
    if key == "hasbal":   return base + " AND balance>0", []
    if key == "pendingw":
        return base + " AND user_id IN (SELECT user_id FROM withdrawals WHERE LOWER(status)='pending')", []
    if key == "top100":
        return base + " AND total_otps>0 ORDER BY total_otps DESC LIMIT 100", []
    if key.startswith("svc:"):
        return (base + " AND user_id IN (SELECT DISTINCT user_id FROM otp_history WHERE service=? AND ts>=?)",
                [key[4:], now - 30 * 86400])
    if key.startswith("lang:"):
        return base + " AND language=?", [key[5:]]
    return base + " AND 1=0", []

def _at_seg_ids(key):
    where, params = _at_seg_where(key, time.time())
    return [r[0] for r in _at_qdb(f"SELECT user_id FROM users WHERE {where}", params)]

def _at_seg_count(key):
    where, params = _at_seg_where(key, time.time())
    r = _at_qdb(f"SELECT COUNT(*) FROM (SELECT user_id FROM users WHERE {where})", params, one=True)
    return r[0] if r else 0

def _at_seg_menu(chat_id, mode):
    """mode: 'n' (send now) or 's' (schedule). Returns (text, keyboard)."""
    dyn = {}
    rows, cur = [], []
    for key, lab in _AT_SEGS:
        cur.append(_b(f"{lab} ({_at_seg_count(key)})", f"at_sg_{mode}_{key}"))
        if len(cur) == 2:
            rows.append(cur); cur = []
    if cur:
        rows.append(cur)
    try:   # dynamic: top services (last 30d) and languages
        svcs = _at_qdb("SELECT service, COUNT(DISTINCT user_id) c FROM otp_history "
                       "WHERE ts>=? AND service!='' GROUP BY service ORDER BY c DESC LIMIT 6",
                       (time.time() - 30 * 86400,))
        cur = []
        for i, (svc, cnt) in enumerate(svcs):
            tok = f"s{i}"; dyn[tok] = f"svc:{svc}"
            cur.append(_b(f"📲 {str(svc)[:14]} ({cnt})", f"at_sg_{mode}_{tok}"))
            if len(cur) == 2:
                rows.append(cur); cur = []
        if cur:
            rows.append(cur)
        langs = _at_qdb("SELECT language, COUNT(*) c FROM users WHERE language IS NOT NULL AND language!='' "
                        "GROUP BY language ORDER BY c DESC LIMIT 4")
        cur = []
        for i, (lg, cnt) in enumerate(langs):
            tok = f"l{i}"; dyn[tok] = f"lang:{lg}"
            cur.append(_b(f"🌐 {lg} ({cnt})", f"at_sg_{mode}_{tok}"))
            if len(cur) == 2:
                rows.append(cur); cur = []
        if cur:
            rows.append(cur)
    except Exception as e:
        print(f"[at_seg_menu] dynamic segments failed: {e}")
    rows.append([_b("⬅️ Back", "at_main", "primary")])
    temp_data.setdefault(chat_id, {})["dyn"] = dyn
    title = "📢 <b>SEGMENTED BROADCAST</b>" if mode == "n" else "⏰ <b>SCHEDULE BROADCAST</b>"
    txt = (f"{title}\n━━━━━━━━━━━━━━━\nChoose who should receive the message.\n"
           f"<i>Banned users and users who blocked the bot are always excluded.</i>")
    return txt, {"inline_keyboard": rows}


# ─────────────────────────── broadcast runner ────────────────────────────
def _at_run_broadcast(from_chat, msg_id, user_ids, notify_chat, label, sched_id=None, late_note=""):
    res = {"ok": 0, "fail": 0, "blocked": 0}
    blocked_ids = []
    lock = threading.Lock()

    def _one(uid):
        payload = {"chat_id": uid, "from_chat_id": from_chat, "message_id": msg_id}
        for attempt in range(2):
            try:
                r = _get_session().post(f"{BASE_URL}/copyMessage", json=payload, timeout=15).json()
            except Exception:
                r = {}
            if r.get("ok"):
                with lock:
                    res["ok"] += 1
                return
            code = r.get("error_code")
            if code == 429 and attempt == 0:
                time.sleep(min(r.get("parameters", {}).get("retry_after", 3), 30) + 1)
                continue
            with lock:
                res["fail"] += 1
                if code == 403:
                    res["blocked"] += 1
                    blocked_ids.append(uid)
            return

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=20) as ex:
        for i, uid in enumerate(user_ids):
            ex.submit(_one, uid)
            if i % 25 == 24:
                time.sleep(1.0)          # ~25 msg/sec, inside Telegram limits

    for i in range(0, len(blocked_ids), 500):          # remember who blocked the bot
        chunk = blocked_ids[i:i + 500]
        try:
            _at_exec(f"UPDATE users SET blocked=1 WHERE user_id IN ({','.join('?' * len(chunk))})", tuple(chunk))
        except Exception as e:
            print(f"[at_broadcast] blocked-mark failed: {e}")

    if sched_id:
        try:
            _at_exec("UPDATE scheduled_broadcasts SET status='done', sent=?, failed=?, total=?, finished_at=? WHERE id=?",
                     (res["ok"], res["fail"], len(user_ids), time.time(), sched_id))
        except Exception as e:
            print(f"[at_broadcast] sched update failed: {e}")
    secs = int(time.time() - t0)
    _at_send(notify_chat,
             f"📢 <b>Broadcast Completed!</b>{late_note}\n━━━━━━━━━━━━━━━\n"
             f"🎯 Segment: {_at_esc(label)}\n✅ Delivered: <b>{res['ok']}</b>\n"
             f"❌ Failed: <b>{res['fail']}</b>  (🚫 blocked bot: {res['blocked']})\n"
             f"👥 Targeted: {len(user_ids)}\n⏱ Took: {secs}s")
    return res

def _at_run_sched(sid):
    try:
        r = _at_qdb("SELECT from_chat, msg_id, segment, run_at, created_by FROM scheduled_broadcasts WHERE id=?",
                    (sid,), one=True)
        if not r:
            return
        from_chat, mid, seg, run_at, creator = r
        late = time.time() - float(run_at)
        if late > _AT_MAX_LATE:
            _at_exec("UPDATE scheduled_broadcasts SET status='missed', finished_at=? WHERE id=?", (time.time(), sid))
            _at_send(creator, f"⚠️ Scheduled broadcast <b>#{sid}</b> was skipped: the bot was offline and it is now "
                              f"{int(late // 3600)}h late.")
            return
        ids = _at_seg_ids(seg)
        note = f"\n⏰ Scheduled #{sid}" + (f" (ran {int(late // 60)} min late)" if late > 300 else "")
        _at_run_broadcast(from_chat, mid, ids, creator, _at_seg_label(seg), sched_id=sid, late_note=note)
    except Exception as e:
        print(f"[at_sched #{sid}] {e}")
        traceback.print_exc()
        try:
            _at_exec("UPDATE scheduled_broadcasts SET status='failed', finished_at=? WHERE id=?", (time.time(), sid))
        except Exception:
            pass

def _at_scheduler_thread():
    try:   # a job left in 'running' by a crash is never re-sent (avoids duplicate spam)
        _at_exec("UPDATE scheduled_broadcasts SET status='interrupted' WHERE status='running'")
    except Exception as e:
        print(f"[at_scheduler] startup cleanup failed: {e}")
    while True:
        try:
            due = _at_qdb("SELECT id FROM scheduled_broadcasts WHERE status='pending' AND run_at<=? ORDER BY run_at",
                          (time.time(),))
            for (sid,) in due:
                n, _ = _at_exec("UPDATE scheduled_broadcasts SET status='running', started_at=? "
                                "WHERE id=? AND status='pending'", (time.time(), sid))
                if n:
                    threading.Thread(target=_at_run_sched, args=(sid,), daemon=True, name=f"at-sched-{sid}").start()
        except Exception as e:
            print(f"[at_scheduler] {e}")
        time.sleep(15)


# ─────────────────────────── time parsing ────────────────────────────────
_AT_TIME_CODES = {"m30": "30m", "h1": "1h", "h3": "3h", "h6": "6h",
                  "t9": "tomorrow 09:00", "t20": "tomorrow 20:00"}

def _at_parse_when(txt):
    """Returns epoch seconds or None. Accepts: 30m / 2h / 1d2h / 21:30 / tomorrow 09:00 / 2026-12-25 18:00 (Bangladesh time)."""
    t = (txt or "").strip().lower()
    if not t:
        return None
    now_bd = _at_now_bd()
    m = re.fullmatch(r"(?:(\d+)\s*d)?\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?", t)
    if m and any(m.groups()):
        d, h, mi = [int(x) if x else 0 for x in m.groups()]
        return time.time() + d * 86400 + h * 3600 + mi * 60
    try:
        m = re.fullmatch(r"(?:tomorrow|tmr|কাল)\s+(\d{1,2}):(\d{2})", t)
        if m:
            d = (now_bd + _AT_TD(days=1)).replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
            return d.timestamp()
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", t)
        if m:
            d = now_bd.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
            if d.timestamp() <= time.time() + 30:
                d += _AT_TD(days=1)
            return d.timestamp()
        m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})[ t]+(\d{1,2}):(\d{2})", t)
        if m:
            y, mo, dd, hh, mm = map(int, m.groups())
            return datetime(y, mo, dd, hh, mm, tzinfo=BD_TZ).timestamp()
    except ValueError:
        return None
    return None

def _at_time_kb():
    return {"inline_keyboard": [
        [_b("+30 min", "at_t_m30"), _b("+1 hour", "at_t_h1"), _b("+3 hours", "at_t_h3")],
        [_b("+6 hours", "at_t_h6"), _b("Tomorrow 9 AM", "at_t_t9"), _b("Tomorrow 8 PM", "at_t_t20")],
        [_b("Cancel", "at_cancel", "danger")]]}


# ───────────────────────── user search & report ──────────────────────────
def _at_find_users(q):
    q = (q or "").strip()
    if q.startswith("@"):
        q = q[1:]
    if not q:
        return []
    cols = "user_id, username, first_name, balance, total_otps, banned"
    if q.isdigit():
        rows = _at_qdb(f"SELECT {cols} FROM users WHERE user_id=?", (int(q),))
        if rows:
            return rows
    esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like = f"%{esc}%"
    return _at_qdb(f"SELECT {cols} FROM users WHERE username LIKE ? ESCAPE '\\' OR first_name LIKE ? ESCAPE '\\' "
                   f"ORDER BY total_otps DESC LIMIT 10", (like, like))

def _at_user_report(uid):
    r = _at_qdb("SELECT * FROM users WHERE user_id=?", (uid,), one=True)
    if not r:
        return None, None
    u = dict(r)
    now = time.time()
    nt = _at_qdb("SELECT COUNT(*), SUM(ts>=?) FROM number_history WHERE user_id=?", (now - 86400, uid), one=True)
    ot = _at_qdb("SELECT COUNT(*), SUM(reward), SUM(ts>=?), SUM(ts>=?) FROM otp_history WHERE user_id=?",
                 (now - 86400, now - 7 * 86400, uid), one=True)
    taken = {x[0]: x[1] for x in _at_qdb("SELECT service, COUNT(*) FROM number_history WHERE user_id=? GROUP BY service", (uid,))}
    got = _at_qdb("SELECT service, COUNT(*), SUM(reward) FROM otp_history WHERE user_id=? "
                  "GROUP BY service ORDER BY 2 DESC LIMIT 6", (uid,))
    wd = {str(x[0]): (x[1], x[2] or 0) for x in _at_qdb(
        "SELECT LOWER(status), COUNT(*), SUM(amount) FROM withdrawals WHERE user_id=? GROUP BY LOWER(status)", (uid,))}
    refs = _at_qdb("SELECT COUNT(*) FROM users WHERE referred_by=?", (uid,), one=True)[0]
    last_nums = _at_qdb(
        "SELECT n.number, n.service, n.country, n.ts, "
        "(SELECT COUNT(*) FROM otp_history o WHERE o.user_id=n.user_id AND o.number=n.number AND o.ts>=n.ts) "
        "FROM number_history n WHERE n.user_id=? ORDER BY n.ts DESC LIMIT 5", (uid,))
    since = _at_qdb("SELECT MIN(ts) FROM number_history", one=True)[0]

    nums_total, nums_24 = nt[0] or 0, int(nt[1] or 0)
    otp_total, earned, otp_24, otp_7 = ot[0] or 0, ot[1] or 0, int(ot[2] or 0), int(ot[3] or 0)
    name = _at_esc(u.get("first_name") or "—")
    uname = f"@{_at_esc(u['username'])}" if u.get("username") else "—"
    flags = []
    if u.get("banned"):   flags.append("🚫 BANNED")
    if u.get("blocked"):  flags.append("📴 blocked the bot")
    if not flags:         flags.append("✅ OK")
    joined = _at_fmt(u.get("joined_at")) if u.get("joined_at") else "before tracking"

    def w(st):
        c, s = wd.get(st, (0, 0))
        return f"{c} ({format_bdt(s)})"

    lines = [
        "👤 <b>USER FULL REPORT</b>", "━━━━━━━━━━━━━━━",
        f"🆔 <code>{uid}</code>  •  {name}  •  {uname}",
        f"📌 Status: {' • '.join(flags)}",
        f"📅 Joined: {joined}  •  Last seen: {_at_fmt(u.get('last_active'))}",
        f"🌐 Lang: {_at_esc(u.get('language') or '—')}  •  🤝 Refers: {refs}"
        + (f"  •  Invited by <code>{u['referred_by']}</code>" if u.get("referred_by") else ""),
        "━━━━━━━━━━━━━━━",
        f"💰 Balance: <b>{format_bdt(u.get('balance') or 0)}</b>",
        f"🔐 All-time OTP counter: <b>{u.get('total_otps') or 0}</b>",
        "━━━━━━━━━━━━━━━", "📱 <b>NUMBERS</b> (tracked)",
        f"Taken: <b>{nums_total}</b>  (24h: {nums_24})",
        f"🔐 <b>OTPs</b> (tracked): <b>{otp_total}</b>  (24h: {otp_24} • 7d: {otp_7})",
        f"💵 Earned from OTPs: <b>{format_bdt(earned)}</b>",
    ]
    if got or taken:
        lines.append("— <i>per service: numbers → OTPs</i>")
        got_map = {g[0]: g[1] for g in got}
        for svc in sorted(set(list(taken) + list(got_map)), key=lambda s: -got_map.get(s, 0))[:6]:
            lines.append(f"• {_at_esc(svc or 'unknown')}: {taken.get(svc, 0)} → {got_map.get(svc, 0)}")
    lines += ["━━━━━━━━━━━━━━━", "💸 <b>WITHDRAWALS</b>",
              f"✅ Approved: {w('approved')}", f"⏳ Pending: {w('pending')}", f"❌ Rejected: {w('rejected')}"]
    if last_nums:
        lines += ["━━━━━━━━━━━━━━━", "🕘 <b>Last numbers</b>"]
        for n in last_nums:
            lines.append(f"<code>{_at_esc(n[0])}</code> • {_at_esc(n[1])} • {_at_fmt(n[3])} → <b>{n[4]}</b> OTP")
    if since:
        lines.append(f"\nℹ️ <i>Detailed history is tracked since {_at_fmt(since)}. Older activity exists only in the all-time counter.</i>")

    kb = {"inline_keyboard": [
        [_b("📱 Numbers", f"at_h_{uid}_n_0", "primary"), _b("🔐 OTPs", f"at_h_{uid}_o_0", "primary"),
         _b("💸 Withdraws", f"at_h_{uid}_w_0", "primary")],
        [_b("📄 Export CSV", f"at_csv_{uid}", "success"), _b("✉️ Message user", f"at_dm_{uid}", "success")],
        [_b("✅ Unban" if u.get("banned") else "🚫 Ban", f"at_ban_{uid}", "danger"),
         _b("💰 Edit balance", f"at_bal_{uid}", "danger")],
        [_b("🔄 Refresh", f"at_u_{uid}"), _b("⬅️ Tools", "at_main")]]}
    return "\n".join(lines), kb

def _at_hist_page(uid, kind, page):
    off = page * _AT_PAGE
    if kind == "n":
        total = _at_qdb("SELECT COUNT(*) FROM number_history WHERE user_id=?", (uid,), one=True)[0]
        rows = _at_qdb(
            "SELECT n.number, n.service, n.country, n.ts, "
            "(SELECT COUNT(*) FROM otp_history o WHERE o.user_id=n.user_id AND o.number=n.number AND o.ts>=n.ts) "
            "FROM number_history n WHERE n.user_id=? ORDER BY n.ts DESC LIMIT ? OFFSET ?", (uid, _AT_PAGE, off))
        title = "📱 NUMBERS TAKEN"
        lines = [f"<code>{_at_esc(r[0])}</code> • {_at_esc(r[1])} {_at_esc(r[2])} • {_at_fmt(r[3])} → <b>{r[4]}</b> OTP" for r in rows]
    elif kind == "o":
        total = _at_qdb("SELECT COUNT(*) FROM otp_history WHERE user_id=?", (uid,), one=True)[0]
        rows = _at_qdb("SELECT number, service, country, reward, ts FROM otp_history WHERE user_id=? "
                       "ORDER BY ts DESC LIMIT ? OFFSET ?", (uid, _AT_PAGE, off))
        title = "🔐 OTPs RECEIVED"
        lines = [f"<code>{_at_esc(r[0])}</code> • {_at_esc(r[1])} {_at_esc(r[2])} • +{format_bdt(r[3])} • {_at_fmt(r[4])}" for r in rows]
    else:
        total = _at_qdb("SELECT COUNT(*) FROM withdrawals WHERE user_id=?", (uid,), one=True)[0]
        rows = _at_qdb("SELECT id, amount, method, account, status, timestamp FROM withdrawals WHERE user_id=? "
                       "ORDER BY timestamp DESC LIMIT ? OFFSET ?", (uid, _AT_PAGE, off))
        title = "💸 WITHDRAWALS"
        icon = {"approved": "✅", "pending": "⏳", "rejected": "❌"}
        lines = [f"#{r[0]} • <b>{format_bdt(r[1])}</b> • {_at_esc(r[2])} • <code>{_at_esc(r[3])}</code> • "
                 f"{icon.get(str(r[4]).lower(), '•')} {_at_esc(r[4])} • {_at_fmt(r[5])}" for r in rows]
    pages = max(1, (total + _AT_PAGE - 1) // _AT_PAGE)
    txt = (f"{title}\n👤 {_at_esc(_at_user_label(uid))} (<code>{uid}</code>)\n"
           f"Page {page + 1}/{pages} • total {total}\n━━━━━━━━━━━━━━━\n"
           + ("\n".join(f"{off + i + 1}. {l}" for i, l in enumerate(lines)) if lines else "<i>Nothing recorded yet.</i>"))
    nav = []
    if page > 0:
        nav.append(_b("⬅️ Prev", f"at_h_{uid}_{kind}_{page - 1}"))
    if page + 1 < pages:
        nav.append(_b("Next ➡️", f"at_h_{uid}_{kind}_{page + 1}"))
    kb = {"inline_keyboard": ([nav] if nav else []) + [[_b("⬅️ Back to user", f"at_u_{uid}", "primary")]]}
    return txt, kb

def _at_export_user_csv(chat_id, uid):
    buf = io.StringIO()
    wr = csv.writer(buf)
    wr.writerow(["type", "time_bd", "number_or_account", "service_or_method", "country", "amount_bdt", "extra"])
    rate = _bdt_rate()
    for r in _at_qdb("SELECT ts, number, service, country FROM number_history WHERE user_id=? ORDER BY ts LIMIT 20000", (uid,)):
        wr.writerow(["number_taken", _at_fmt(r[0]), r[1], r[2], r[3], "", ""])
    for r in _at_qdb("SELECT ts, number, service, country, reward FROM otp_history WHERE user_id=? ORDER BY ts LIMIT 20000", (uid,)):
        wr.writerow(["otp_received", _at_fmt(r[0]), r[1], r[2], r[3], f"{(r[4] or 0) * rate:.4f}", ""])
    for r in _at_qdb("SELECT timestamp, account, method, amount, status FROM withdrawals WHERE user_id=? ORDER BY timestamp", (uid,)):
        wr.writerow(["withdrawal", _at_fmt(r[0]), r[1], r[2], "", f"{(r[3] or 0) * rate:.2f}", r[4]])
    send_document(chat_id, f"user_{uid}_history.csv", buf.getvalue().encode("utf-8-sig"))

def _at_export_users_csv(chat_id):
    buf = io.StringIO()
    wr = csv.writer(buf)
    wr.writerow(["user_id", "username", "first_name", "balance_bdt", "total_otps", "total_refers",
                 "banned", "blocked", "language", "joined_bd", "last_active_bd"])
    rate = _bdt_rate()
    for r in _at_qdb("SELECT user_id, username, first_name, balance, total_otps, total_refers, banned, blocked, "
                     "language, joined_at, last_active FROM users ORDER BY user_id"):
        wr.writerow([r[0], r[1] or "", r[2] or "", f"{(r[3] or 0) * rate:.2f}", r[4] or 0, r[5] or 0,
                     r[6] or 0, r[7] or 0, r[8] or "", _at_fmt(r[9]) if r[9] else "", _at_fmt(r[10]) if r[10] else ""])
    send_document(chat_id, "users_export.csv", buf.getvalue().encode("utf-8-sig"))


# ───────────────────────── statistics dashboard ──────────────────────────
def _at_stats(period):
    now = time.time()
    since = {"today": _at_day_start(0), "7d": _at_day_start(6), "30d": _at_day_start(29), "all": 0}[period]
    plabel = {"today": "TODAY", "7d": "LAST 7 DAYS", "30d": "LAST 30 DAYS", "all": "ALL TIME"}[period]
    q1 = lambda sql, p=(): _at_qdb(sql, p, one=True)

    total_users = q1("SELECT COUNT(*) FROM users")[0]
    new_users = q1("SELECT COUNT(*) FROM users WHERE joined_at>=?", (max(since, 1),))[0]
    active = q1("SELECT COUNT(*) FROM users WHERE last_active>=?", (since,))[0]
    banned = q1("SELECT COUNT(*) FROM users WHERE COALESCE(banned,0)=1")[0]
    blocked = q1("SELECT COUNT(*) FROM users WHERE COALESCE(blocked,0)=1")[0]
    earners = q1("SELECT COUNT(*) FROM users WHERE total_otps>0")[0]
    bal_sum = q1("SELECT SUM(balance) FROM users")[0] or 0

    nums = q1("SELECT COUNT(*) FROM number_history WHERE ts>=?", (since,))[0]
    otps, paid = q1("SELECT COUNT(*), SUM(reward) FROM otp_history WHERE ts>=?", (since,))
    paid = paid or 0
    hit = q1("SELECT COUNT(*) FROM (SELECT DISTINCT user_id, number FROM otp_history WHERE ts>=?)", (since,))[0]
    rate = f"{hit * 100 / nums:.0f}%" if nums else "—"

    svc = _at_qdb("SELECT service, COUNT(*) c FROM otp_history WHERE ts>=? GROUP BY service ORDER BY c DESC LIMIT 5", (since,))
    cty = _at_qdb("SELECT country, COUNT(*) c FROM otp_history WHERE ts>=? GROUP BY country ORDER BY c DESC LIMIT 5", (since,))
    top = _at_qdb("SELECT user_id, COUNT(*) c, SUM(reward) FROM otp_history WHERE ts>=? GROUP BY user_id "
                  "ORDER BY c DESC LIMIT 5", (since,))
    wd_p = q1("SELECT COUNT(*), SUM(amount) FROM withdrawals WHERE LOWER(status)='pending'")
    wd_a = q1("SELECT COUNT(*), SUM(amount) FROM withdrawals WHERE LOWER(status)='approved' AND timestamp>=?", (since,))
    wd_r = q1("SELECT COUNT(*) FROM withdrawals WHERE LOWER(status)='rejected' AND timestamp>=?", (since,))

    hourly = [0] * 24
    for h, c in _at_qdb("SELECT CAST((ts-?)/3600 AS INT), COUNT(*) FROM otp_history WHERE ts>=? GROUP BY 1",
                        (now - 86400, now - 86400)):
        if 0 <= h < 24:
            hourly[int(h)] = c
    d0 = _at_day_start(6)
    daily = [0] * 7
    for d, c in _at_qdb("SELECT CAST((ts-?)/86400 AS INT), COUNT(*) FROM otp_history WHERE ts>=? GROUP BY 1", (d0, d0)):
        if 0 <= d < 7:
            daily[int(d)] = c

    avail = sum(1 for b in number_batches.values() for n in b.get("numbers", []) if not n.get("exhausted"))

    L = [f"📊 <b>STATISTICS — {plabel}</b>", "━━━━━━━━━━━━━━━",
         "👥 <b>USERS</b>",
         f"Total: <b>{total_users}</b>  •  New: <b>{new_users}</b>  •  Active: <b>{active}</b>",
         f"Ever got OTP: {earners}  •  🚫 Banned: {banned}  •  📴 Blocked bot: {blocked}",
         "━━━━━━━━━━━━━━━", "📱 <b>ACTIVITY</b>",
         f"Numbers given: <b>{nums}</b>  •  OTPs: <b>{otps}</b>",
         f"Number→OTP hit rate: <b>{rate}</b>  •  Paid to users: <b>{format_bdt(paid)}</b>",
         f"24h by hour: {_at_spark(hourly)}", f"7 days:       {_at_spark(daily)}  ({'/'.join(map(str, daily))})"]
    if svc:
        L.append("🔝 Services: " + " • ".join(f"{_at_esc(s[0] or '?')} {s[1]}" for s in svc))
    if cty:
        L.append("🌍 Countries: " + " • ".join(f"{_at_esc(c[0] or '?')} {c[1]}" for c in cty))
    if top:
        L.append("🏆 <b>Top users</b>")
        for i, t in enumerate(top, 1):
            L.append(f"{i}. {_at_esc(_at_user_label(t[0]))} (<code>{t[0]}</code>) — {t[1]} OTP • {format_bdt(t[2] or 0)}")
    L += ["━━━━━━━━━━━━━━━", "💸 <b>WITHDRAWALS</b>",
          f"⏳ Pending: <b>{wd_p[0]}</b> ({format_bdt(wd_p[1] or 0)})",
          f"✅ Approved: {wd_a[0]} ({format_bdt(wd_a[1] or 0)})  •  ❌ Rejected: {wd_r[0]}",
          f"💰 Total user balances (liability): <b>{format_bdt(bal_sum)}</b>",
          f"📦 Numbers in stock (free): <b>{avail}</b>"]
    if period == "all" or period == "30d":
        since_ts = q1("SELECT MIN(ts) FROM otp_history")[0]
        if since_ts:
            L.append(f"\nℹ️ <i>Activity/OTP data tracked since {_at_fmt(since_ts)}.</i>")
    kb = {"inline_keyboard": [
        [_b(("• " if period == p else "") + lab, f"at_stats_{p}", "primary" if period == p else None)
         for p, lab in (("today", "Today"), ("7d", "7d"), ("30d", "30d"), ("all", "All"))],
        [_b("🔄 Refresh", f"at_stats_{period}"), _b("⬅️ Tools", "at_main")]]}
    return "\n".join(L), kb

def _at_suspicious():
    now = time.time()
    rows = _at_qdb(
        "SELECT n.user_id, COUNT(*) taken, "
        "(SELECT COUNT(*) FROM otp_history o WHERE o.user_id=n.user_id AND o.ts>=?) otps "
        "FROM number_history n WHERE n.ts>=? GROUP BY n.user_id HAVING taken>=? "
        "ORDER BY (otps*1.0/taken) ASC, taken DESC LIMIT 12", (now - 86400, now - 86400, _AT_SUSPICIOUS_MIN_NUMBERS))
    L = ["🕵️ <b>SUSPICIOUS USERS (last 24h)</b>", "━━━━━━━━━━━━━━━",
         f"<i>Users who took ≥{_AT_SUSPICIOUS_MIN_NUMBERS} numbers, lowest OTP hit-rate first. "
         f"A signal to review, not proof.</i>", ""]
    kb_rows = []
    if not rows:
        L.append("Nobody matches right now ✅")
    for r in rows:
        L.append(f"• {_at_esc(_at_user_label(r[0]))} (<code>{r[0]}</code>) — {r[1]} numbers → {r[2]} OTP")
        if len(kb_rows) < 8:
            kb_rows.append([_b(f"🔎 {_at_user_label(r[0])} · {r[0]}", f"at_u_{r[0]}")])
    kb_rows.append([_b("⬅️ Tools", "at_main", "primary")])
    return "\n".join(L), {"inline_keyboard": kb_rows}


# ─────────────────────────── scheduled list ──────────────────────────────
def _at_sched_list():
    rows = _at_qdb("SELECT id, segment, run_at, status, sent, failed, total FROM scheduled_broadcasts "
                   "ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, run_at DESC LIMIT 12")
    icon = {"pending": "⏳", "running": "🔄", "done": "✅", "cancelled": "🚫", "missed": "⚠️",
            "failed": "❌", "interrupted": "⚠️"}
    L = ["📅 <b>SCHEDULED BROADCASTS</b>", "━━━━━━━━━━━━━━━"]
    kb_rows = []
    if not rows:
        L.append("<i>Nothing scheduled yet.</i>")
    for r in rows:
        extra = f" • sent {r[4]}/{r[6]}" if r[3] == "done" else ""
        L.append(f"{icon.get(r[3], '•')} <b>#{r[0]}</b> • {_at_fmt(r[2])} • {_at_esc(_at_seg_label(r[1]))} • {r[3]}{extra}")
        if r[3] == "pending":
            kb_rows.append([_b(f"🗑 Cancel #{r[0]}", f"at_sc_{r[0]}", "danger")])
    kb_rows.append([_b("⬅️ Tools", "at_main", "primary")])
    return "\n".join(L), {"inline_keyboard": kb_rows}


# ───────────────────────────── main menu ─────────────────────────────────
def _at_main_kb():
    return {"inline_keyboard": [
        [_b("🔎 User Search", "at_search", "success"), _b("📊 Statistics", "at_stats_today", "primary")],
        [_b("📢 Segmented Broadcast", "at_bc", "success"), _b("⏰ Schedule Broadcast", "at_sbc", "success")],
        [_b("📅 Scheduled List", "at_sl", "primary"), _b("🕵️ Suspicious", "at_sus", "danger")],
        [_b("🧾 Admin Log", "at_audit", "primary"), _b("📤 Export Users CSV", "at_exp_users", "primary")],
        [_b("⬅️ Back", "back_to_admin", "danger")]]}

def _at_main_text():
    pend = _at_qdb("SELECT COUNT(*) FROM scheduled_broadcasts WHERE status='pending'", one=True)[0]
    return ("🛠 <b>ADMIN TOOLS</b>\n━━━━━━━━━━━━━━━\n"
            "🔎 Search any user → full history\n📊 Live statistics dashboard\n"
            "📢 Segmented & ⏰ scheduled broadcasts\n🕵️ Suspicious-user finder • 🧾 admin log\n\n"
            f"⏳ Pending scheduled: <b>{pend}</b>")

def _at_clear_state(chat_id):
    user_states.pop(chat_id, None)
    temp_data.pop(chat_id, None)


# ─────────────────────── confirm screens (broadcast) ─────────────────────
def _at_show_confirm(chat_id, td):
    seg = td["seg"]
    cnt = _at_seg_count(seg)
    api_call("copyMessage", {"chat_id": chat_id, "from_chat_id": chat_id, "message_id": td["msg_id"]})   # preview
    if td["mode"] == "n":
        _at_send(chat_id, f"👆 <b>Preview above.</b>\n🎯 Segment: {_at_esc(_at_seg_label(seg))}\n"
                          f"👥 Will be sent to: <b>{cnt}</b> users\n\nSend it now?",
                 {"inline_keyboard": [[_b("✅ Send now", "at_go", "success"), _b("❌ Cancel", "at_cancel", "danger")]]})
    else:
        _at_send(chat_id, f"👆 <b>Preview above.</b>\n🎯 Segment: {_at_esc(_at_seg_label(seg))}\n"
                          f"👥 Audience right now: <b>{cnt}</b> users (recalculated at send time)\n"
                          f"⏰ Send at: <b>{_at_fmt(td['when'])}</b> (Bangladesh time)\n\nConfirm schedule?",
                 {"inline_keyboard": [[_b("✅ Confirm", "at_sgo", "success"), _b("❌ Cancel", "at_cancel", "danger")]]})


# ───────────────────────── text-state handler ────────────────────────────
def _at_handle_state(chat_id, state, text, msg):
    """Returns True if the message was consumed."""
    text = text or ""
    if state == "at_search":
        if not text.strip():
            return True
        rows = _at_find_users(text)
        if not rows:
            _at_send(chat_id, "❌ No user found.\nSend a <b>User ID</b>, <b>@username</b> or part of the <b>name</b>:",
                     _at_cancel_kb())
            return True
        _at_clear_state(chat_id)
        if len(rows) == 1:
            txt, kb = _at_user_report(rows[0][0])
            _at_send(chat_id, txt, kb)
        else:
            kb = {"inline_keyboard": [[_b(f"{(r[2] or r[1] or r[0])} · {r[0]} · {r[4] or 0} OTP", f"at_u_{r[0]}")] for r in rows]
                  + [[_b("⬅️ Tools", "at_main", "primary")]]}
            _at_send(chat_id, f"🔎 <b>{len(rows)} matches</b> — pick one:", kb)
        return True

    if state == "at_bc_msg":
        td = temp_data.get(chat_id) or {}
        if "seg" not in td:
            _at_clear_state(chat_id)
            return True
        td["msg_id"] = msg["message_id"]
        if td["mode"] == "n":
            user_states[chat_id] = "at_bc_confirm"
            _at_show_confirm(chat_id, td)
        else:
            user_states[chat_id] = "at_sched_time"
            _at_send(chat_id, "⏰ <b>When should it be sent?</b> (Bangladesh time)\n\nPick a quick option or type:\n"
                              "<code>30m</code> / <code>2h</code> / <code>1d2h</code>\n"
                              "<code>21:30</code> • <code>tomorrow 09:00</code>\n"
                              "<code>2026-12-25 18:00</code>", _at_time_kb())
        return True

    if state == "at_sched_time":
        td = temp_data.get(chat_id) or {}
        when = _at_parse_when(text)
        if not when or when < time.time() + 30:
            _at_send(chat_id, "❌ Couldn't read that time (or it is in the past). Try <code>2h</code>, <code>21:30</code> "
                              "or <code>2026-12-25 18:00</code>.", _at_time_kb())
            return True
        td["when"] = when
        user_states[chat_id] = "at_bc_confirm"
        _at_show_confirm(chat_id, td)
        return True

    if state == "at_dm_msg":
        td = temp_data.get(chat_id) or {}
        target = td.get("target")
        _at_clear_state(chat_id)
        if not target:
            return True
        r = api_call("copyMessage", {"chat_id": target, "from_chat_id": chat_id, "message_id": msg["message_id"]})
        ok = bool(r.get("ok"))
        at_audit(chat_id, "dm", target, "ok" if ok else str(r.get("description", "failed")))
        _at_send(chat_id, ("✅ Message delivered to " if ok else "❌ Could not deliver to ") + f"<code>{target}</code>",
                 {"inline_keyboard": [[_b("⬅️ Back to user", f"at_u_{target}", "primary")]]})
        return True

    if state == "at_bc_confirm":          # admin typed something instead of pressing a button
        _at_send(chat_id, "Please use the buttons above (✅ / ❌).")
        return True
    return False


# ─────────────────────────── callback handler ────────────────────────────
def _at_handle_callback(call, chat_id, msg_id, data):
    try:
        _at_handle_callback_inner(call, chat_id, msg_id, data)
    except Exception as e:
        print(f"[at_callback] {data}: {type(e).__name__}: {e}")
        traceback.print_exc()
        try:
            answer_callback(call["id"], f"⚠️ Error: {type(e).__name__}", show_alert=True)
        except Exception:
            pass

def _at_handle_callback_inner(call, chat_id, msg_id, data):
    if data == "at_main":
        _at_clear_state(chat_id)
        _at_edit(chat_id, msg_id, _at_main_text(), _at_main_kb())

    elif data == "at_cancel":
        _at_clear_state(chat_id)
        _at_edit(chat_id, msg_id, _at_main_text(), _at_main_kb())

    # ── user search / report ────────────────────────────────────────────
    elif data == "at_search":
        user_states[chat_id] = "at_search"
        temp_data[chat_id] = {}
        _at_edit(chat_id, msg_id, "🔎 <b>USER SEARCH</b>\n\nSend a <b>User ID</b>, <b>@username</b> or part of the <b>name</b>:",
                 _at_cancel_kb())

    elif data.startswith("at_u_"):
        uid = int(data[5:])
        _at_clear_state(chat_id)
        txt, kb = _at_user_report(uid)
        if not txt:
            _at_edit(chat_id, msg_id, "❌ User not found.", {"inline_keyboard": [[_b("⬅️ Tools", "at_main")]]})
        else:
            _at_edit(chat_id, msg_id, txt, kb)

    elif data.startswith("at_h_"):
        _, _, uid, kind, page = data.split("_")
        txt, kb = _at_hist_page(int(uid), kind, int(page))
        _at_edit(chat_id, msg_id, txt, kb)

    elif data.startswith("at_csv_"):
        _at_export_user_csv(chat_id, int(data[7:]))

    elif data.startswith("at_ban_"):
        uid = int(data[7:])
        r = _at_qdb("SELECT COALESCE(banned,0) FROM users WHERE user_id=?", (uid,), one=True)
        if r is None:
            return
        new = 0 if r[0] else 1
        _at_exec("UPDATE users SET banned=? WHERE user_id=?", (new, uid))
        if uid in user_cache:
            user_cache[uid]["banned"] = bool(new)
        user_banned_cache[uid] = {"banned": bool(new), "time": time.time()}
        at_audit(chat_id, "ban", uid, "banned" if new else "unbanned")
        txt, kb = _at_user_report(uid)
        _at_edit(chat_id, msg_id, txt, kb)

    elif data.startswith("at_bal_"):
        uid = int(data[7:])
        user_states[chat_id] = "wait_for_um_edit_bal"       # re-uses the existing balance editor
        temp_data[chat_id] = {"target_uid": uid, "msg_id": msg_id}
        at_audit(chat_id, "bal", uid, "editor opened")
        _at_edit(chat_id, msg_id, f"💰 <b>Edit balance</b> of <code>{uid}</code>\n\nSend the <b>new balance in BDT</b> "
                                  f"(e.g. <code>120</code>) or an adjustment like <code>+50</code> / <code>-20</code>:",
                 _at_cancel_kb())

    elif data.startswith("at_dm_"):
        uid = int(data[6:])
        user_states[chat_id] = "at_dm_msg"
        temp_data[chat_id] = {"target": uid}
        _at_edit(chat_id, msg_id, f"✉️ Send the message for <code>{uid}</code> (text, photo, file…):", _at_cancel_kb())

    # ── statistics / tools ──────────────────────────────────────────────
    elif data.startswith("at_stats_"):
        txt, kb = _at_stats(data[9:] if data[9:] in ("today", "7d", "30d", "all") else "today")
        _at_edit(chat_id, msg_id, txt, kb)

    elif data == "at_sus":
        txt, kb = _at_suspicious()
        _at_edit(chat_id, msg_id, txt, kb)

    elif data == "at_audit":
        rows = _at_qdb("SELECT ts, admin_id, action, target, detail FROM admin_audit ORDER BY ts DESC LIMIT 15")
        L = ["🧾 <b>ADMIN LOG</b> (last 15)", "━━━━━━━━━━━━━━━"]
        for r in rows:
            L.append(f"{_at_fmt(r[0])} • <code>{r[1]}</code> • {_at_esc(_AT_ACTION_LABELS.get(r[2], r[2]))} "
                     f"{_at_esc(r[3])} {_at_esc(r[4])}")
        if not rows:
            L.append("<i>No actions logged yet.</i>")
        _at_edit(chat_id, msg_id, "\n".join(L), {"inline_keyboard": [[_b("⬅️ Tools", "at_main", "primary")]]})

    elif data == "at_exp_users":
        _at_export_users_csv(chat_id)

    # ── broadcast flows ─────────────────────────────────────────────────
    elif data in ("at_bc", "at_sbc"):
        _at_clear_state(chat_id)
        txt, kb = _at_seg_menu(chat_id, "n" if data == "at_bc" else "s")
        _at_edit(chat_id, msg_id, txt, kb)

    elif data.startswith("at_sg_"):
        _, _, mode, tok = data.split("_")
        td = temp_data.setdefault(chat_id, {})
        seg = td.get("dyn", {}).get(tok) if tok[0] in "sl" and tok[1:].isdigit() else tok
        if not seg:
            txt, kb = _at_seg_menu(chat_id, mode)
            _at_edit(chat_id, msg_id, txt, kb)
            return
        cnt = _at_seg_count(seg)
        if cnt == 0:
            answer_callback(call["id"], "No users in this segment right now.", show_alert=True)
            return
        temp_data[chat_id] = {"seg": seg, "mode": mode}
        user_states[chat_id] = "at_bc_msg"
        _at_edit(chat_id, msg_id, f"🎯 Segment: <b>{_at_esc(_at_seg_label(seg))}</b> — <b>{cnt}</b> users\n\n"
                                  f"📝 Now send the message to broadcast (text, photo, video, file…).\n"
                                  f"<i>Keep that message in this chat until the broadcast has finished.</i>",
                 _at_cancel_kb())

    elif data.startswith("at_t_"):
        td = temp_data.get(chat_id) or {}
        when = _at_parse_when(_AT_TIME_CODES.get(data[5:], ""))
        if user_states.get(chat_id) != "at_sched_time" or not when or "msg_id" not in td:
            _at_edit(chat_id, msg_id, "⚠️ Session expired. Start again.", _at_main_kb())
            return
        td["when"] = when
        user_states[chat_id] = "at_bc_confirm"
        _at_show_confirm(chat_id, td)

    elif data == "at_go":
        td = temp_data.get(chat_id) or {}
        if user_states.get(chat_id) != "at_bc_confirm" or td.get("mode") != "n" or "msg_id" not in td:
            _at_edit(chat_id, msg_id, "⚠️ Session expired. Start again.", _at_main_kb())
            return
        ids = _at_seg_ids(td["seg"])
        label = _at_seg_label(td["seg"])
        at_audit(chat_id, "bc_now", td["seg"], f"{len(ids)} users")
        _at_clear_state(chat_id)
        _at_edit(chat_id, msg_id, f"🚀 Broadcast started → <b>{len(ids)}</b> users ({_at_esc(label)}).\nYou will get a report when finished.",
                 {"inline_keyboard": [[_b("⬅️ Tools", "at_main", "primary")]]})
        threading.Thread(target=_at_run_broadcast, args=(chat_id, td["msg_id"], ids, chat_id, label),
                         daemon=True, name="at-broadcast").start()

    elif data == "at_sgo":
        td = temp_data.get(chat_id) or {}
        if user_states.get(chat_id) != "at_bc_confirm" or td.get("mode") != "s" or "when" not in td:
            _at_edit(chat_id, msg_id, "⚠️ Session expired. Start again.", _at_main_kb())
            return
        _, sid = _at_exec("INSERT INTO scheduled_broadcasts (from_chat, msg_id, segment, run_at, status, created_by, created_at) "
                          "VALUES (?,?,?,?,?,?,?)", (chat_id, td["msg_id"], td["seg"], td["when"], "pending", chat_id, time.time()))
        at_audit(chat_id, "bc_sched", f"#{sid}", f"{td['seg']} @ {_at_fmt(td['when'])}")
        _at_clear_state(chat_id)
        _at_edit(chat_id, msg_id, f"✅ <b>Scheduled #{sid}</b>\n🎯 {_at_esc(_at_seg_label(td['seg']))}\n⏰ {_at_fmt(td['when'])} (Bangladesh time)",
                 {"inline_keyboard": [[_b("📅 Scheduled list", "at_sl", "primary"), _b("⬅️ Tools", "at_main")]]})

    elif data == "at_sl":
        txt, kb = _at_sched_list()
        _at_edit(chat_id, msg_id, txt, kb)

    elif data.startswith("at_sc_"):
        sid = int(data[6:])
        n, _ = _at_exec("UPDATE scheduled_broadcasts SET status='cancelled', finished_at=? WHERE id=? AND status='pending'",
                        (time.time(), sid))
        if n:
            at_audit(chat_id, "bc_cancel", f"#{sid}")
        txt, kb = _at_sched_list()
        _at_edit(chat_id, msg_id, txt, kb)


def _start_health_server():
    port_raw = os.environ.get("PORT", "").strip()
    if not port_raw or not port_raw.isdigit():
        return
    port = int(port_raw)
    try:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class _HealthHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                fb_state = "connected" if (_firebase_sync and _firebase_sync.enabled) else "disabled"
                body = json.dumps({"ok": True, "firebase": fb_state}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                return

        srv = ThreadingHTTPServer(("0.0.0.0", port), _HealthHandler)
        threading.Thread(target=srv.serve_forever, daemon=True, name="render-health").start()
        print(f"🌐 Health server listening on 0.0.0.0:{port}")
    except Exception as e:
        print(f"⚠️ Health server failed on port {port}: {e}")


def main():
    global BOT_USERNAME, BOT_NAME
    _start_health_server()
    try:
        api_call("deleteWebhook", {"drop_pending_updates": False}, _retry=1)
    except Exception:
        pass
    res = api_call("getMe", _retry=2)
    if res.get("ok"):
        BOT_USERNAME = res["result"]["username"]
        BOT_NAME = res["result"].get("first_name", BOT_USERNAME)
        print(f"🤖 Bot is starting... @{BOT_USERNAME} (owner={OWNER_ID})", flush=True)
        threading.Thread(target=_audit_all_custom_emoji_ids, daemon=True, name="emoji-check").start()
    else:
        _tok_prefix = TOKEN[:4] if len(TOKEN) >= 4 else TOKEN
        print(
            f"❌ getMe failed! Telegram returned: {res} | "
            f"Token check: len={len(TOKEN)}, has_colon={':' in TOKEN}, prefix={_tok_prefix!r}. "
            f"Update Render -> Environment -> BOT_TOKEN with the exact token from @BotFather.",
            flush=True,
        )

    # Migrate start message to new clean format
    NEW_START_TEXT = (
        "👋 Hi <b>{name}</b>!\n\n"
        "Welcome to <b>NumberBot</b> (@{bot_username}).\n\n"
        "• Get a temporary number\n"
        "• Earn from OTP receipts\n"
        "• Refer friends to earn more\n"
        "Tip: Use /methods anytime to view payout methods."
    )
    bot_settings.setdefault("custom_messages", {}).setdefault("start", {})["text"] = NEW_START_TEXT
    save_db()

    if _firebase_sync is not None:
        _firebase_sync.bind(
            DB_PATH,
            db_lock,
            context_provider=lambda: {
                "bot_settings": bot_settings,
                "number_batches": number_batches,
                "today_stats": today_stats,
                "bot_username": BOT_USERNAME,
                "owner_id": OWNER_ID,
            },
        )
        if _firebase_sync.enabled:
            _firebase_sync.start_background_sync()
        else:
            print(
                "ℹ️ [Firebase] Cloud sync inactive (set FIREBASE_SERVICE_ACCOUNT_B64 or "
                "FIREBASE_SERVICE_ACCOUNT_JSON in Render Environment to enable).",
                flush=True,
            )
    
    threading.Thread(target=panel_monitor_thread, daemon=True).start()
    threading.Thread(target=low_stock_monitor_thread, daemon=True, name="low-stock-monitor").start()
    threading.Thread(target=_at_writer_thread, daemon=True, name="at-history-writer").start()      # [admin-tools]
    threading.Thread(target=_at_scheduler_thread, daemon=True, name="at-scheduler").start()        # [admin-tools]
    threading.Thread(target=global_sms_listener, daemon=True).start()
    threading.Thread(target=voltx_sms_listener,  daemon=True).start()
    threading.Thread(target=stex_sms_listener,   daemon=True).start()
    threading.Thread(target=ivasms_sms_listener, daemon=True).start()
    threading.Thread(target=mknetwork_sms_listener, daemon=True, name="mknetwork-sms").start()
    threading.Thread(target=scheduled_upload_worker, daemon=True, name="sched-upload").start()
    threading.Thread(target=user_log_worker, daemon=True, name="user-log").start()
    print("📡 Background APIs & Global SMS Listener Started!", flush=True)

    # 🌟 Scraper2 — Method 2 (IVAS, PSCall, Multi-Panel backup method)
    try:
        import scraper2
        scraper2.start(on_otp_found=_scraper2_otp_callback, get_settings=lambda: bot_settings)
        print("🔄 Scraper2 (Method 2) Started!", flush=True)
    except Exception as e:
        print(f"⚠️ Scraper2 load error: {e}", flush=True)
    
    # ─── MAXIMUM THROUGHPUT SYSTEM ───────────────────────────────────────────
    threading.stack_size((1024 * 1024) if _IS_RENDER else (2 * 1024 * 1024))

    # Start OTP forwarding queue workers BEFORE panels start delivering OTPs
    for _i in range(OTP_SENDER_THREADS):
        threading.Thread(target=_otp_sender_worker, daemon=True,
                         name=f"otp-sender-{_i}").start()
    print(f"⚡ {OTP_SENDER_THREADS} OTP sender threads started!", flush=True)

    # Start the persistent OTP retry worker
    threading.Thread(target=_otp_retry_worker, daemon=True,
                     name="otp-retry-worker").start()
    print("⚡ OTP retry worker started (persistent queue active)", flush=True)

    msg_executor  = ThreadPoolExecutor(max_workers=REAL_MESSAGE_WORKERS)   # message handlers
    cb_executor   = ThreadPoolExecutor(max_workers=REAL_CALLBACK_WORKERS)   # callback handlers

    import queue as _queue
    _update_q = _queue.Queue(maxsize=LOGICAL_WORKER_CAP)

    def _run_callback_safely(callback):
        """Run a callback without allowing executor failures to disappear."""
        try:
            handle_callback(callback)
        except Exception as exc:
            print(f"[callback-worker] unhandled error: {exc}", flush=True)
            traceback.print_exc()
            try:
                cid = callback.get("id")
                if cid and cid != "internal":
                    answer_callback(cid, "⚠️ Error, please try again.", show_alert=True)
            except Exception:
                pass

    def _dispatch_worker():
        """Pulls updates from queue and submits to the right executor."""
        while True:
            try:
                update = _update_q.get()
                if "message" in update:
                    msg_executor.submit(handle_message, update["message"])
                elif "callback_query" in update:
                    cb_executor.submit(_run_callback_safely, update["callback_query"])
            except Exception as exc:
                print(f"[dispatch-worker] error: {exc}", flush=True)
                traceback.print_exc()
            finally:
                try:
                    _update_q.task_done()
                except Exception:
                    pass

    for _ in range(4):
        threading.Thread(target=_dispatch_worker, daemon=True).start()

    # Lightweight external health warm-ping if Render exposes RENDER_EXTERNAL_URL
    _render_ext_url = (os.environ.get("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
    if _render_ext_url:
        def _render_keepalive_loop():
            while True:
                time.sleep(540)  # every 9 minutes
                try:
                    _get_session().get(f"{_render_ext_url}/health", timeout=8)
                except Exception:
                    pass
        threading.Thread(target=_render_keepalive_loop, daemon=True, name="render-keepalive").start()

    print("🚀 Telegram getUpdates polling loop active!", flush=True)
    offset = None
    while True:
        try:
            _poll_payload = {"timeout": 25, "allowed_updates": ["message", "callback_query"]}
            if offset is not None:
                _poll_payload["offset"] = offset
            updates = api_call("getUpdates", payload=_poll_payload, _retry=1, _timeout=35, _session=tg_session)
            if updates and updates.get("ok") is False:
                err_code = updates.get("error_code")
                print(f"[getUpdates ERROR] code={err_code} desc={updates.get('description')}", flush=True)
                if err_code == 409:
                    api_call("deleteWebhook", {"drop_pending_updates": False}, _retry=1)
                    time.sleep(3)
                elif err_code in (401, 404):
                    print(
                        "❌ Invalid BOT_TOKEN in Render Environment! Open Render -> Environment -> "
                        "BOT_TOKEN and paste ONLY the exact token (digits:secret) with no extra words/spaces, then Save Changes.",
                        flush=True,
                    )
                    time.sleep(10)
                else:
                    time.sleep(2)
            elif updates and "result" in updates:
                for update in updates["result"]:
                    try:
                        _update_q.put(update, timeout=0.25)
                    except _queue.Full:
                        print(f"[dispatch-worker] logical queue full ({LOGICAL_WORKER_CAP}); pausing poll", flush=True)
                        break
                    offset = update["update_id"] + 1
        except Exception as _poll_exc:
            print(f"[getUpdates EXC] {type(_poll_exc).__name__}: {_poll_exc}", flush=True)
            time.sleep(1)

if __name__ == "__main__":
    main()
