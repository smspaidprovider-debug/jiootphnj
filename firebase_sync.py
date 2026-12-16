"""
Firebase Realtime Database Cloud Sync Engine for NumberBot.

Provides:
  1. Automatic full SQLite vault backup & restore (all 12 tables: users,
     balances, withdrawals, 2FA secrets, bulk sessions, bot_settings_store,
     uploaded number batches, panels, API keys, OTP dedup, daily leaderboard,
     OTP retry queue, histories, scheduled broadcasts, admin audit).
  2. Live human-readable structured mirror under /<FIREBASE_ROOT_PATH>/live/
     (summary, settings, users, withdrawals, bulk_sessions, stock, leaderboard,
     today_stats) so admins can inspect real-time bot state in Firebase Console.
  3. Automatic change detection (watches DB + WAL mtime/size plus explicit
     mark_dirty() from save_db()) with debounced background sync and graceful
     SIGTERM/atexit flush for Render Free ephemeral filesystems.

Credentials are NEVER hardcoded in source code. Supply the Firebase Admin SDK
service account JSON via one of:
  - FIREBASE_SERVICE_ACCOUNT_JSON  (raw JSON string in env)
  - FIREBASE_SERVICE_ACCOUNT_B64   (base64-encoded JSON string in env)
  - FIREBASE_CREDENTIALS_PATH / GOOGLE_APPLICATION_CREDENTIALS (file path)
  - /etc/secrets/firebase-service-account.json (Render Secret File)
  - firebase-service-account.json or data/firebase-service-account.json (local)
"""

import atexit
import base64
import gzip
import hashlib
import json
import os
import re
import signal
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

try:
    import requests as _requests
except Exception:
    _requests = None

try:
    from google.oauth2 import service_account as _google_sa
    from google.auth.transport.requests import Request as _GoogleAuthRequest
except Exception:
    _google_sa = None
    _GoogleAuthRequest = None


# Non-secret public Firebase project configuration (defaults to user's project;
# all values can be overridden via environment variables).
DEFAULT_FIREBASE_PROJECT_ID = "otp-group-8bf7e"
DEFAULT_FIREBASE_DATABASE_URL = "https://otp-group-8bf7e-default-rtdb.firebaseio.com"
DEFAULT_FIREBASE_ROOT_PATH = "numberbot_cloud"

FIREBASE_SCOPES = (
    "https://www.googleapis.com/auth/firebase.database",
    "https://www.googleapis.com/auth/userinfo.email",
)

# Max chunk size (~1.5 MB base64 per RTDB node; well below RTDB's 10-16 MB node limit)
_CHUNK_SIZE = 1_500_000


def _sanitize_env_str(val: str) -> str:
    s = re.sub(r"[\u200b-\u200f\ufeff]", "", str(val or "")).strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"', "`"):
        s = s[1:-1].strip()
    return s


def _rtdb_safe_key(k) -> str:
    """Firebase RTDB forbids . $ # [ ] / and control chars in keys."""
    s = str(k if k is not None else "_empty_")
    s = re.sub(r'[.$#\[\]/\x00-\x1f\x7f]', '_', s).strip()
    return s[:128] if s else "_empty_"


def _rtdb_sanitize_obj(obj, max_depth=8):
    """Recursively convert any Python object into Firebase-RTDB-safe JSON."""
    if max_depth <= 0:
        return str(obj)[:500]
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        return obj if len(obj) <= 10000 else (obj[:10000] + "…")
    if isinstance(obj, dict):
        out = {}
        for k, v in list(obj.items())[:2000]:
            out[_rtdb_safe_key(k)] = _rtdb_sanitize_obj(v, max_depth - 1)
        return out
    if isinstance(obj, (list, tuple, set)):
        return [_rtdb_sanitize_obj(x, max_depth - 1) for x in list(obj)[:2000]]
    return str(obj)[:500]


def _parse_service_account_json(raw_text: str):
    """Parse a service account JSON string tolerating Render env escaping."""
    if not raw_text:
        return None
    txt = _sanitize_env_str(raw_text)
    if not txt:
        return None
    # Try direct JSON first
    candidates = [txt]
    # Sometimes Render/shell double-escapes quotes or newlines
    if '\\"' in txt and not txt.startswith("{"):
        candidates.append(txt.replace('\\"', '"'))
    # Base64 fallback if someone put b64 into JSON env var
    if not txt.lstrip().startswith("{"):
        try:
            dec = base64.b64decode(txt).decode("utf-8", errors="strict")
            if dec.lstrip().startswith("{"):
                candidates.insert(0, dec)
        except Exception:
            pass
    for cand in candidates:
        try:
            data = json.loads(cand)
            if isinstance(data, str):
                data = json.loads(data)
            if isinstance(data, dict) and data.get("private_key") and data.get("client_email"):
                # Normalize literal \n in private_key if env flattened newlines
                pk = str(data["private_key"])
                if "\\n" in pk and "\n" not in pk:
                    data["private_key"] = pk.replace("\\n", "\n")
                return data
        except Exception:
            continue
    return None


class FirebaseSyncManager:
    def __init__(self):
        self.project_id = _sanitize_env_str(
            os.environ.get("FIREBASE_PROJECT_ID") or DEFAULT_FIREBASE_PROJECT_ID
        )
        self.database_url = _sanitize_env_str(
            os.environ.get("FIREBASE_DATABASE_URL") or DEFAULT_FIREBASE_DATABASE_URL
        ).rstrip("/")
        self.root_path = _sanitize_env_str(
            os.environ.get("FIREBASE_ROOT_PATH") or DEFAULT_FIREBASE_ROOT_PATH
        ).strip("/") or DEFAULT_FIREBASE_ROOT_PATH

        self._sa_info = None
        self._creds_source = None
        self._google_creds = None
        self._access_token = None
        self._token_expiry = 0.0
        self._token_lock = threading.Lock()
        self._sync_lock = threading.Lock()

        self._dirty = threading.Event()
        self._dirty_since = 0.0
        self._last_uploaded_sha256 = None
        self._last_sync_at = 0.0
        self._last_sync_ok = False
        self._last_error = ""
        self._sync_count = 0
        self._last_gz_bytes = 0
        self._last_raw_bytes = 0
        self._last_db_sig = None

        self._worker_started = False
        self._db_path = None
        self._db_lock = None
        self._context_provider = None

        self._load_credentials()

    def _load_credentials(self):
        # 1. Raw JSON env var
        env_json = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON", "")
        if env_json:
            info = _parse_service_account_json(env_json)
            if info:
                self._sa_info = info
                self._creds_source = "env:FIREBASE_SERVICE_ACCOUNT_JSON"
                self._apply_sa_defaults(info)
                return

        # 2. Base64-encoded JSON env var (recommended single-line Render env var)
        env_b64 = os.environ.get("FIREBASE_SERVICE_ACCOUNT_B64", "")
        if env_b64:
            try:
                decoded = base64.b64decode(_sanitize_env_str(env_b64)).decode("utf-8")
                info = _parse_service_account_json(decoded)
                if info:
                    self._sa_info = info
                    self._creds_source = "env:FIREBASE_SERVICE_ACCOUNT_B64"
                    self._apply_sa_defaults(info)
                    return
            except Exception as exc:
                self._last_error = f"Invalid FIREBASE_SERVICE_ACCOUNT_B64: {exc}"

        # 3. File path env vars or well-known Render / local secret paths
        candidate_paths = []
        for env_key in ("FIREBASE_CREDENTIALS_PATH", "GOOGLE_APPLICATION_CREDENTIALS"):
            p = _sanitize_env_str(os.environ.get(env_key, ""))
            if p:
                candidate_paths.append(p)
        base_dir = os.path.dirname(os.path.abspath(__file__))
        candidate_paths.extend([
            "/etc/secrets/firebase-service-account.json",
            os.path.join(base_dir, "firebase-service-account.json"),
            os.path.join(base_dir, "data", "firebase-service-account.json"),
        ])
        for path in candidate_paths:
            if path and os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        info = _parse_service_account_json(fh.read())
                    if info:
                        self._sa_info = info
                        self._creds_source = f"file:{os.path.basename(path)}"
                        self._apply_sa_defaults(info)
                        return
                except Exception as exc:
                    self._last_error = f"Failed reading {path}: {exc}"

    def _apply_sa_defaults(self, info: dict):
        if info.get("project_id") and not os.environ.get("FIREBASE_PROJECT_ID"):
            self.project_id = str(info["project_id"]).strip()
        if not os.environ.get("FIREBASE_DATABASE_URL") and self.project_id:
            if not self.database_url:
                self.database_url = f"https://{self.project_id}-default-rtdb.firebaseio.com"

    @property
    def enabled(self) -> bool:
        return bool(self._sa_info and self.database_url)

    def _get_access_token(self) -> str:
        if not self._sa_info:
            raise RuntimeError("Firebase service account credentials not configured")
        with self._token_lock:
            now = time.time()
            if self._access_token and now < self._token_expiry - 300:
                return self._access_token

            # Preferred path: official google-auth library
            if _google_sa is not None and _GoogleAuthRequest is not None:
                if self._google_creds is None:
                    self._google_creds = _google_sa.Credentials.from_service_account_info(
                        self._sa_info, scopes=list(FIREBASE_SCOPES)
                    )
                self._google_creds.refresh(_GoogleAuthRequest())
                self._access_token = self._google_creds.token
                exp = getattr(self._google_creds, "expiry", None)
                if exp is not None:
                    if exp.tzinfo is None:
                        self._token_expiry = exp.replace(tzinfo=timezone.utc).timestamp()
                    else:
                        self._token_expiry = exp.timestamp()
                else:
                    self._token_expiry = now + 3300
                return self._access_token

            # Lightweight fallback: RS256 JWT via openssl + stdlib urllib
            token_uri = self._sa_info.get("token_uri", "https://oauth2.googleapis.com/token")
            iat = int(now)
            b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")
            hdr = b64u(json.dumps({"alg": "RS256", "typ": "JWT"}).encode("utf-8"))
            clm = b64u(json.dumps({
                "iss": self._sa_info["client_email"],
                "scope": " ".join(FIREBASE_SCOPES),
                "aud": token_uri,
                "iat": iat,
                "exp": iat + 3600,
            }).encode("utf-8"))
            signing_input = f"{hdr}.{clm}".encode("ascii")

            kf = None
            try:
                with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tf:
                    tf.write(self._sa_info["private_key"])
                    kf = tf.name
                try:
                    os.chmod(kf, 0o600)
                except Exception:
                    pass
                proc = subprocess.run(
                    ["openssl", "dgst", "-sha256", "-sign", kf],
                    input=signing_input,
                    capture_output=True,
                    check=True,
                )
            finally:
                if kf and os.path.exists(kf):
                    try:
                        os.unlink(kf)
                    except Exception:
                        pass

            assertion = f"{hdr}.{clm}.{b64u(proc.stdout)}"
            body = urllib.parse.urlencode({
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            }).encode("utf-8")
            req = urllib.request.Request(
                token_uri,
                data=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                tok_data = json.loads(resp.read().decode("utf-8"))
            self._access_token = tok_data["access_token"]
            self._token_expiry = now + int(tok_data.get("expires_in", 3600))
            return self._access_token

    def _rtdb_request(self, method: str, rel_path: str, payload=None, timeout: int = 25):
        token = self._get_access_token()
        clean_path = rel_path.strip("/")
        url = f"{self.database_url}/{self.root_path}/{clean_path}.json" if clean_path else f"{self.database_url}/{self.root_path}.json"
        headers = {"Authorization": f"Bearer {token}"}
        data_bytes = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

        if _requests is not None:
            resp = _requests.request(method, url, headers=headers, data=data_bytes, timeout=timeout)
            if resp.status_code == 401:
                # Force token refresh once
                with self._token_lock:
                    self._access_token = None
                    self._token_expiry = 0.0
                headers["Authorization"] = f"Bearer {self._get_access_token()}"
                resp = _requests.request(method, url, headers=headers, data=data_bytes, timeout=timeout)
            if resp.status_code >= 400:
                raise RuntimeError(f"RTDB {method} /{clean_path} -> HTTP {resp.status_code}: {resp.text[:200]}")
            return resp.json() if resp.content else None

        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else None

    def _db_file_signature(self, db_path: str):
        parts = []
        for p in (db_path, db_path + "-wal"):
            try:
                st = os.stat(p)
                parts.append((st.st_mtime_ns, st.st_size))
            except FileNotFoundError:
                parts.append((0, 0))
        return tuple(parts)

    def _snapshot_sqlite_bytes(self, db_path: str, db_lock) -> bytes:
        """Take a consistent online backup of SQLite without locking out readers."""
        tmp_path = None
        try:
            fd, tmp_path = tempfile.mkstemp(prefix="fb_snap_", suffix=".db")
            os.close(fd)
            if db_lock is not None:
                with db_lock:
                    src = sqlite3.connect(db_path, check_same_thread=False)
                    dst = sqlite3.connect(tmp_path)
                    try:
                        src.backup(dst)
                    finally:
                        dst.close()
                        src.close()
            else:
                src = sqlite3.connect(db_path, check_same_thread=False)
                dst = sqlite3.connect(tmp_path)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
            with open(tmp_path, "rb") as fh:
                return fh.read()
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass

    def restore_db_from_firebase(self, db_path: str, db_lock=None, force: bool = False) -> dict:
        """Restore SQLite database from Firebase RTDB vault.
        Called on bot startup BEFORE init_db()/load_db(), or manually by admin.
        """
        if not self.enabled:
            return {"restored": False, "reason": "disabled"}

        with self._sync_lock:
            try:
                meta = self._rtdb_request("GET", "vault/meta", timeout=20)
                if not isinstance(meta, dict) or not meta.get("chunks") or not meta.get("sha256"):
                    print("🔥 [Firebase] No cloud snapshot found yet (fresh start).", flush=True)
                    return {"restored": False, "reason": "no_snapshot"}

                cloud_ts = float(meta.get("updated_at") or 0)
                if not force and os.path.isfile(db_path) and os.path.getsize(db_path) > 4096:
                    # Check if local DB already has users and is newer than cloud snapshot
                    local_mtime = os.path.getmtime(db_path)
                    local_users = 0
                    try:
                        c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
                        local_users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                        c.close()
                    except Exception:
                        local_users = 0
                    if local_users > 0 and local_mtime > cloud_ts + 5:
                        print(
                            f"🔥 [Firebase] Local DB is newer ({local_users} users); skipping startup overwrite.",
                            flush=True,
                        )
                        return {"restored": False, "reason": "local_newer"}

                num_chunks = int(meta["chunks"])
                b64_parts = []
                for idx in range(num_chunks):
                    part = self._rtdb_request("GET", f"vault/chunks/{idx}", timeout=30)
                    if not isinstance(part, str):
                        raise RuntimeError(f"Missing vault chunk {idx}/{num_chunks}")
                    b64_parts.append(part)

                gz_bytes = base64.b64decode("".join(b64_parts))
                raw_bytes = gzip.decompress(gz_bytes)
                actual_sha = hashlib.sha256(raw_bytes).hexdigest()
                if actual_sha != meta["sha256"]:
                    raise RuntimeError("Firebase snapshot checksum mismatch")

                os.makedirs(os.path.dirname(db_path) or "data", exist_ok=True)
                tmp_path = db_path + ".fb_restore_tmp"
                with open(tmp_path, "wb") as fh:
                    fh.write(raw_bytes)

                # Validate SQLite integrity before swapping
                chk = sqlite3.connect(tmp_path)
                try:
                    ic = chk.execute("PRAGMA integrity_check").fetchone()
                    if not ic or str(ic[0]).lower() != "ok":
                        raise RuntimeError(f"Restored SQLite failed integrity_check: {ic}")
                finally:
                    chk.close()

                def _swap():
                    for suffix in ("-wal", "-shm"):
                        p = db_path + suffix
                        if os.path.exists(p):
                            try:
                                os.unlink(p)
                            except Exception:
                                pass
                    os.replace(tmp_path, db_path)

                if db_lock is not None:
                    with db_lock:
                        _swap()
                else:
                    _swap()

                self._last_uploaded_sha256 = actual_sha
                self._last_gz_bytes = len(gz_bytes)
                self._last_raw_bytes = len(raw_bytes)
                self._last_db_sig = self._db_file_signature(db_path)
                self._last_sync_ok = True
                self._last_error = ""
                print(
                    f"🔥 [Firebase] Restored DB from cloud ({len(raw_bytes)//1024} KB raw, "
                    f"{len(gz_bytes)//1024} KB gz, updated {meta.get('updated_iso', '?')})",
                    flush=True,
                )
                return {
                    "restored": True,
                    "raw_bytes": len(raw_bytes),
                    "gz_bytes": len(gz_bytes),
                    "updated_iso": meta.get("updated_iso", ""),
                }
            except Exception as exc:
                self._last_error = str(exc)
                print(f"⚠️ [Firebase] Startup restore failed: {exc}", flush=True)
                return {"restored": False, "error": str(exc)}

    def _build_live_mirror(self, db_path: str, db_lock, ctx: dict) -> dict:
        """Build a clean, human-readable JSON mirror of all bot systems for Firebase Console."""
        now_ts = time.time()
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

        users_map = {}
        withdrawals_map = {}
        bulk_map = {}
        leaderboard_map = {}
        total_users = 0
        total_balance = 0.0
        total_otps = 0
        pending_w = 0

        def _read_tables():
            nonlocal total_users, total_balance, total_otps, pending_w
            conn = sqlite3.connect(db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                cur = conn.cursor()
                row = cur.execute(
                    "SELECT COUNT(*) AS c, COALESCE(SUM(balance),0) AS b, COALESCE(SUM(total_otps),0) AS o FROM users"
                ).fetchone()
                if row:
                    total_users = int(row["c"] or 0)
                    total_balance = round(float(row["b"] or 0.0), 4)
                    total_otps = int(row["o"] or 0)

                for u in cur.execute(
                    "SELECT user_id, balance, COALESCE(deposit_balance,0) AS deposit_balance, "
                    "total_refers, total_otps, banned, verified, username, first_name, joined_at, last_active "
                    "FROM users ORDER BY COALESCE(last_active, joined_at, 0) DESC LIMIT 2000"
                ).fetchall():
                    users_map[str(u["user_id"])] = {
                        "balance": round(float(u["balance"] or 0.0), 4),
                        "deposit_balance": round(float(u["deposit_balance"] or 0.0), 4),
                        "total_refers": int(u["total_refers"] or 0),
                        "total_otps": int(u["total_otps"] or 0),
                        "banned": bool(u["banned"]),
                        "verified": bool(u["verified"]),
                        "username": u["username"] or "",
                        "first_name": u["first_name"] or "",
                        "joined_at": u["joined_at"] or 0,
                        "last_active": u["last_active"] or 0,
                    }

                pending_w = int(
                    cur.execute("SELECT COUNT(*) FROM withdrawals WHERE LOWER(status)='pending'").fetchone()[0] or 0
                )
                for w in cur.execute(
                    "SELECT id, user_id, amount, method, account, request_id, status, COALESCE(fee,0) AS fee, timestamp "
                    "FROM withdrawals ORDER BY id DESC LIMIT 500"
                ).fetchall():
                    withdrawals_map[str(w["id"])] = {
                        "user_id": w["user_id"],
                        "amount": round(float(w["amount"] or 0.0), 4),
                        "fee": round(float(w["fee"] or 0.0), 4),
                        "method": w["method"] or "",
                        "account": w["account"] or "",
                        "request_id": w["request_id"] or "",
                        "status": w["status"] or "",
                        "timestamp": w["timestamp"] or 0,
                    }

                for bs in cur.execute(
                    "SELECT bulk_id, user_id, service, country, numbers_json, otps_json, rate, created_at, expires_at "
                    "FROM bulk_sessions ORDER BY created_at DESC LIMIT 300"
                ).fetchall():
                    try:
                        n_cnt = len(json.loads(bs["numbers_json"] or "[]"))
                    except Exception:
                        n_cnt = 0
                    try:
                        o_cnt = len(json.loads(bs["otps_json"] or "[]"))
                    except Exception:
                        o_cnt = 0
                    bulk_map[_rtdb_safe_key(bs["bulk_id"])] = {
                        "user_id": bs["user_id"],
                        "service": bs["service"],
                        "country": bs["country"],
                        "numbers_count": n_cnt,
                        "otps_count": o_cnt,
                        "rate": float(bs["rate"] or 0.0),
                        "created_at": bs["created_at"],
                        "expires_at": bs["expires_at"],
                    }

                for lb in cur.execute(
                    "SELECT user_id, date, count FROM daily_leaderboard ORDER BY date DESC, count DESC LIMIT 500"
                ).fetchall():
                    dkey = _rtdb_safe_key(lb["date"])
                    leaderboard_map.setdefault(dkey, {})[str(lb["user_id"])] = int(lb["count"] or 0)
            finally:
                conn.close()

        if db_lock is not None:
            with db_lock:
                _read_tables()
        else:
            _read_tables()

        bs = ctx.get("bot_settings") or {}
        batches = ctx.get("number_batches") or {}
        today_st = ctx.get("today_stats") or {}

        stock_summary = {}
        total_stock = 0
        for _bid, bdata in list(batches.items()):
            svc = _rtdb_safe_key(bdata.get("service", "UNKNOWN"))
            cnt = _rtdb_safe_key(bdata.get("country", "UNKNOWN"))
            nlen = len(bdata.get("numbers") or [])
            if nlen > 0:
                stock_summary.setdefault(svc, {})[cnt] = stock_summary.get(svc, {}).get(cnt, 0) + nlen
                total_stock += nlen

        # Omit bulky static emoji lookup tables from the live mirror (they are still in the full SQLite vault!)
        settings_mirror = {}
        for k, v in list(bs.items()):
            if k in ("premium_flags", "premium_apps"):
                settings_mirror[k + "_count"] = len(v) if isinstance(v, dict) else 0
                continue
            settings_mirror[_rtdb_safe_key(k)] = _rtdb_sanitize_obj(v, max_depth=6)

        return {
            "summary": {
                "bot_username": ctx.get("bot_username") or "",
                "owner_id": ctx.get("owner_id") or 0,
                "project_id": self.project_id,
                "total_users": total_users,
                "total_balance": total_balance,
                "total_otps": total_otps,
                "pending_withdrawals": pending_w,
                "total_stock": total_stock,
                "active_bulk_sessions": len(bulk_map),
                "panels_count": len(bs.get("panels") or []),
                "mknetwork_keys": len(bs.get("mknetwork_keys") or []),
                "voltx_keys": len(bs.get("voltx_keys") or []),
                "stex_keys": len(bs.get("stex_keys") or []),
                "ivasms_keys": len(bs.get("ivasms_keys") or []),
                "currency": bs.get("currency", "BDT"),
                "maintenance_mode": bool(bs.get("maintenance_mode", False)),
                "last_sync_at": now_ts,
                "last_sync_iso": now_iso,
            },
            "settings": settings_mirror,
            "users": users_map,
            "withdrawals": withdrawals_map,
            "bulk_sessions": bulk_map,
            "stock": stock_summary,
            "leaderboard": leaderboard_map,
            "today_stats": _rtdb_sanitize_obj(today_st, max_depth=4),
        }

    def sync_now(self, force: bool = False) -> dict:
        """Upload SQLite vault snapshot + live structured mirror to Firebase RTDB."""
        if not self.enabled:
            return {"ok": False, "reason": "disabled"}
        if not self._db_path or not os.path.isfile(self._db_path):
            return {"ok": False, "reason": "no_db_file"}

        with self._sync_lock:
            try:
                raw_bytes = self._snapshot_sqlite_bytes(self._db_path, self._db_lock)
                sha = hashlib.sha256(raw_bytes).hexdigest()
                if not force and sha == self._last_uploaded_sha256:
                    self._last_db_sig = self._db_file_signature(self._db_path)
                    return {"ok": True, "skipped": True, "reason": "unchanged"}

                gz_bytes = gzip.compress(raw_bytes, compresslevel=6)
                b64_str = base64.b64encode(gz_bytes).decode("ascii")
                chunks = [b64_str[i:i + _CHUNK_SIZE] for i in range(0, len(b64_str), _CHUNK_SIZE)] or [""]

                ctx = {}
                if callable(self._context_provider):
                    try:
                        ctx = self._context_provider() or {}
                    except Exception:
                        ctx = {}

                # Upload chunks first, then write meta atomically
                for idx, chunk in enumerate(chunks):
                    self._rtdb_request("PUT", f"vault/chunks/{idx}", chunk, timeout=30)

                now_ts = time.time()
                now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                meta = {
                    "version": 1,
                    "sha256": sha,
                    "chunks": len(chunks),
                    "raw_bytes": len(raw_bytes),
                    "gz_bytes": len(gz_bytes),
                    "updated_at": now_ts,
                    "updated_iso": now_iso,
                    "project_id": self.project_id,
                    "bot_username": ctx.get("bot_username") or "",
                    "owner_id": ctx.get("owner_id") or 0,
                }
                self._rtdb_request("PUT", "vault/meta", meta, timeout=20)

                # Update live structured mirror for Firebase Console visibility
                try:
                    live_payload = self._build_live_mirror(self._db_path, self._db_lock, ctx)
                    self._rtdb_request("PUT", "live", live_payload, timeout=30)
                except Exception as live_exc:
                    print(f"⚠️ [Firebase] Live mirror warning (vault saved OK): {live_exc}", flush=True)

                self._last_uploaded_sha256 = sha
                self._last_sync_at = now_ts
                self._last_sync_ok = True
                self._last_error = ""
                self._sync_count += 1
                self._last_gz_bytes = len(gz_bytes)
                self._last_raw_bytes = len(raw_bytes)
                self._last_db_sig = self._db_file_signature(self._db_path)
                return {
                    "ok": True,
                    "raw_bytes": len(raw_bytes),
                    "gz_bytes": len(gz_bytes),
                    "chunks": len(chunks),
                    "updated_iso": now_iso,
                }
            except Exception as exc:
                self._last_sync_ok = False
                self._last_error = str(exc)
                print(f"⚠️ [Firebase] Sync error: {exc}", flush=True)
                return {"ok": False, "error": str(exc)}

    def bind(self, db_path: str, db_lock, context_provider=None):
        self._db_path = db_path
        self._db_lock = db_lock
        self._context_provider = context_provider
        if os.path.isfile(db_path):
            self._last_db_sig = self._db_file_signature(db_path)

    def mark_dirty(self):
        if not self.enabled:
            return
        if not self._dirty.is_set():
            self._dirty_since = time.time()
        self._dirty.set()

    def start_background_sync(self, debounce_sec: float = 3.0, min_interval_sec: float = 10.0, poll_sec: float = 5.0):
        if not self.enabled or self._worker_started:
            return
        self._worker_started = True

        def _worker():
            # Initial sync after startup so fresh DB or updated settings land in Firebase right away
            time.sleep(4)
            self.sync_now(force=False)
            while True:
                try:
                    time.sleep(poll_sec)
                    if self._db_path and os.path.isfile(self._db_path):
                        sig = self._db_file_signature(self._db_path)
                        if sig != self._last_db_sig:
                            self.mark_dirty()

                    if self._dirty.is_set():
                        now = time.time()
                        waited_debounce = (now - self._dirty_since) >= debounce_sec
                        waited_interval = (now - self._last_sync_at) >= min_interval_sec
                        if waited_debounce and waited_interval:
                            self._dirty.clear()
                            self.sync_now(force=False)
                except Exception as exc:
                    print(f"⚠️ [Firebase] Background worker error: {exc}", flush=True)

        threading.Thread(target=_worker, daemon=True, name="firebase-sync").start()

        # Flush cleanly on container shutdown / Render redeploy
        def _flush_on_exit():
            try:
                if self.enabled and self._db_path and os.path.isfile(self._db_path):
                    self.sync_now(force=False)
            except Exception:
                pass

        atexit.register(_flush_on_exit)

        def _sigterm_handler(signum, _frame):
            print("🔥 [Firebase] SIGTERM received — flushing final DB snapshot to Firebase...", flush=True)
            _flush_on_exit()
            os._exit(0)

        try:
            signal.signal(signal.SIGTERM, _sigterm_handler)
        except Exception:
            pass

        print(
            f"🔥 [Firebase] Cloud Sync ACTIVE -> {self.database_url}/{self.root_path} "
            f"(creds={self._creds_source})",
            flush=True,
        )

    def get_status(self) -> dict:
        if not self.enabled:
            return {
                "enabled": False,
                "project_id": self.project_id,
                "database_url": self.database_url,
                "root_path": self.root_path,
                "error": self._last_error or "FIREBASE_SERVICE_ACCOUNT_JSON / FIREBASE_SERVICE_ACCOUNT_B64 not set",
            }
        last_iso = (
            datetime.fromtimestamp(self._last_sync_at, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            if self._last_sync_at
            else "Pending..."
        )
        return {
            "enabled": True,
            "project_id": self.project_id,
            "database_url": self.database_url,
            "root_path": self.root_path,
            "creds_source": self._creds_source,
            "sync_count": self._sync_count,
            "last_sync_ok": self._last_sync_ok,
            "last_sync_iso": last_iso,
            "raw_kb": round(self._last_raw_bytes / 1024.0, 1),
            "gz_kb": round(self._last_gz_bytes / 1024.0, 1),
            "error": self._last_error,
        }


firebase_sync = FirebaseSyncManager()
