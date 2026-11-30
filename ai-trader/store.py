"""SQLite tár (WAL). Egyetlen folyamat, egyetlen kapcsolat, zárral védve.

Minden állapot itt van, így egy újraindítás nem veszít pozíciót, döntést vagy beszélgetést.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, level TEXT NOT NULL, kind TEXT NOT NULL,
  symbol TEXT, message TEXT NOT NULL, data TEXT);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS positions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, side TEXT NOT NULL, qty REAL NOT NULL,
  entry_price REAL NOT NULL, stop REAL, take_profit REAL, opened_at REAL NOT NULL, status TEXT NOT NULL,
  exit_price REAL, closed_at REAL, pnl REAL, fees REAL NOT NULL DEFAULT 0, reason TEXT, source TEXT,
  proposal_id INTEGER, high_water REAL, low_water REAL, initial_stop REAL, stop_order_id TEXT, meta TEXT);
CREATE INDEX IF NOT EXISTS positions_status ON positions(status);
CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT, client_id TEXT NOT NULL UNIQUE, symbol TEXT NOT NULL, side TEXT NOT NULL,
  qty REAL NOT NULL, purpose TEXT NOT NULL, status TEXT NOT NULL, price REAL, fee REAL, exchange_id TEXT,
  position_id INTEGER, error TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, triggers TEXT NOT NULL, source TEXT NOT NULL,
  model TEXT, market_view TEXT, raw TEXT NOT NULL, cost_usd REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS proposals (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, decision_id INTEGER, source TEXT NOT NULL,
  symbol TEXT NOT NULL, action TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL, reason TEXT,
  expires_at REAL, updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS proposals_status ON proposals(status);
CREATE TABLE IF NOT EXISTS news (
  id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL UNIQUE, source TEXT NOT NULL, title TEXT NOT NULL,
  url TEXT, summary TEXT, published REAL, seen REAL NOT NULL, prefilter REAL NOT NULL DEFAULT 0,
  triaged INTEGER NOT NULL DEFAULT 0, sentiment REAL, impact REAL, urgency TEXT, assets TEXT, rationale TEXT);
CREATE INDEX IF NOT EXISTS news_seen ON news(seen);
CREATE TABLE IF NOT EXISTS digests (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
  data TEXT, sources TEXT);
CREATE TABLE IF NOT EXISTS chat (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, meta TEXT);
CREATE TABLE IF NOT EXISTS equity (ts REAL NOT NULL, equity REAL NOT NULL, cash REAL NOT NULL, exposure REAL NOT NULL);
CREATE INDEX IF NOT EXISTS equity_ts ON equity(ts);
CREATE TABLE IF NOT EXISTS llm_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, purpose TEXT NOT NULL, model TEXT NOT NULL,
  input_tokens INTEGER, output_tokens INTEGER, cache_read INTEGER, cache_write INTEGER,
  web_searches INTEGER, cost_usd REAL NOT NULL);
CREATE INDEX IF NOT EXISTS llm_usage_ts ON llm_usage(ts);
CREATE TABLE IF NOT EXISTS lessons (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, text TEXT NOT NULL);
"""


def _dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"), sort_keys=True, default=str)


def _row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in ("data", "payload", "raw", "meta", "assets", "sources", "triggers"):
        if k in d and isinstance(d[k], str):
            try:
                d[k] = json.loads(d[k])
            except ValueError:
                pass
    return d


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # --- alacsony szint -------------------------------------------------------------
    def _exec(self, sql: str, params: Iterable = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, tuple(params))

    def _all(self, sql: str, params: Iterable = ()) -> list[dict]:
        with self._lock:
            return [_row(r) for r in self._db.execute(sql, tuple(params)).fetchall()]

    def _one(self, sql: str, params: Iterable = ()) -> dict | None:
        with self._lock:
            return _row(self._db.execute(sql, tuple(params)).fetchone())

    def transaction(self):
        store = self

        class _Tx:
            def __enter__(self):
                store._lock.acquire()
                store._db.execute("BEGIN IMMEDIATE")
                return store

            def __exit__(self, exc_type, exc, tb):
                try:
                    store._db.execute("ROLLBACK" if exc_type else "COMMIT")
                finally:
                    store._lock.release()
                return False

        return _Tx()

    # --- kulcs-érték ---------------------------------------------------------------
    def get(self, key: str, default: Any = None) -> Any:
        r = self._one("SELECT value FROM kv WHERE key=?", (key,))
        if r is None:
            return default
        try:
            return json.loads(r["value"])
        except ValueError:
            return default

    def set(self, key: str, value: Any) -> None:
        self._exec(
            "INSERT INTO kv(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, _dumps(value), time.time()),
        )

    # --- események -----------------------------------------------------------------
    def event(self, level: str, kind: str, message: str, symbol: str | None = None, data: Any = None) -> int:
        cur = self._exec(
            "INSERT INTO events(ts,level,kind,symbol,message,data) VALUES(?,?,?,?,?,?)",
            (time.time(), level, kind, symbol, message[:2000], _dumps(data) if data is not None else None),
        )
        return int(cur.lastrowid)

    def events(self, after: int = 0, limit: int = 200) -> list[dict]:
        if after:
            return self._all("SELECT * FROM events WHERE id>? ORDER BY id ASC LIMIT ?", (after, limit))
        return list(reversed(self._all("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))))

    # --- pozíciók ------------------------------------------------------------------
    def open_position(self, **f: Any) -> int:
        meta = f.pop("meta", None)
        cols = ["symbol", "side", "qty", "entry_price", "stop", "take_profit", "opened_at", "status",
                "fees", "reason", "source", "proposal_id", "high_water", "low_water", "initial_stop", "stop_order_id"]
        f.setdefault("opened_at", time.time())
        f.setdefault("status", "open")
        f.setdefault("fees", 0.0)
        f.setdefault("high_water", f["entry_price"])
        f.setdefault("low_water", f["entry_price"])
        f.setdefault("initial_stop", f.get("stop"))
        vals = [f.get(c) for c in cols]
        cur = self._exec(
            f"INSERT INTO positions({','.join(cols)},meta) VALUES({','.join('?' * len(cols))},?)",
            vals + [_dumps(meta) if meta is not None else None],
        )
        return int(cur.lastrowid)

    def update_position(self, pid: int, **f: Any) -> None:
        if not f:
            return
        if "meta" in f:
            f["meta"] = _dumps(f["meta"])
        sets = ",".join(f"{k}=?" for k in f)
        self._exec(f"UPDATE positions SET {sets} WHERE id=?", list(f.values()) + [pid])

    def position(self, pid: int) -> dict | None:
        return self._one("SELECT * FROM positions WHERE id=?", (pid,))

    def open_positions(self) -> list[dict]:
        return self._all("SELECT * FROM positions WHERE status='open' ORDER BY id")

    def closed_positions(self, limit: int = 100) -> list[dict]:
        return self._all("SELECT * FROM positions WHERE status='closed' ORDER BY closed_at DESC LIMIT ?", (limit,))

    def last_closed(self, symbol: str) -> dict | None:
        return self._one(
            "SELECT * FROM positions WHERE status='closed' AND symbol=? ORDER BY closed_at DESC LIMIT 1", (symbol,))

    def entries_since(self, ts: float) -> int:
        r = self._one("SELECT COUNT(*) AS n FROM positions WHERE opened_at>=?", (ts,))
        return int(r["n"]) if r else 0

    def closed_since(self, ts: float) -> list[dict]:
        return self._all("SELECT * FROM positions WHERE status='closed' AND closed_at>=? ORDER BY closed_at", (ts,))

    def events_since(self, ts: float, kind: str | None = None) -> list[dict]:
        if kind:
            return self._all("SELECT * FROM events WHERE ts>=? AND kind=? ORDER BY id", (ts, kind))
        return self._all("SELECT * FROM events WHERE ts>=? ORDER BY id", (ts,))

    def realized_pnl_since(self, ts: float) -> float:
        r = self._one("SELECT COALESCE(SUM(pnl),0) AS s FROM positions WHERE status='closed' AND closed_at>=?", (ts,))
        return float(r["s"]) if r else 0.0

    # --- megbízások ----------------------------------------------------------------
    def add_order(self, client_id: str, symbol: str, side: str, qty: float, purpose: str,
                  position_id: int | None = None) -> bool:
        now = time.time()
        try:
            self._exec(
                "INSERT INTO orders(client_id,symbol,side,qty,purpose,status,position_id,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (client_id, symbol, side, qty, purpose, "pending", position_id, now, now),
            )
            return True
        except sqlite3.IntegrityError:
            return False  # ugyanez a megbízás már létezik: nem küldjük el kétszer

    def update_order(self, client_id: str, **f: Any) -> None:
        f["updated_at"] = time.time()
        sets = ",".join(f"{k}=?" for k in f)
        self._exec(f"UPDATE orders SET {sets} WHERE client_id=?", list(f.values()) + [client_id])

    def order(self, client_id: str) -> dict | None:
        return self._one("SELECT * FROM orders WHERE client_id=?", (client_id,))

    def orders_with_status(self, status: str) -> list[dict]:
        return self._all("SELECT * FROM orders WHERE status=? ORDER BY id", (status,))

    # --- döntések és javaslatok -----------------------------------------------------
    def add_decision(self, triggers: list, source: str, model: str | None, market_view: str,
                     raw: Any, cost_usd: float) -> int:
        cur = self._exec(
            "INSERT INTO decisions(ts,triggers,source,model,market_view,raw,cost_usd) VALUES(?,?,?,?,?,?,?)",
            (time.time(), _dumps(triggers), source, model, market_view[:4000], _dumps(raw), cost_usd),
        )
        return int(cur.lastrowid)

    def decisions(self, limit: int = 30) -> list[dict]:
        return self._all("SELECT * FROM decisions ORDER BY id DESC LIMIT ?", (limit,))

    def last_decision(self) -> dict | None:
        return self._one("SELECT * FROM decisions ORDER BY id DESC LIMIT 1")

    def decisions_since(self, ts: float) -> int:
        r = self._one("SELECT COUNT(*) AS n FROM decisions WHERE ts>=? AND source='ai'", (ts,))
        return int(r["n"]) if r else 0

    def add_proposal(self, source: str, symbol: str, action: str, payload: dict, status: str,
                     reason: str | None = None, decision_id: int | None = None,
                     expires_at: float | None = None) -> int:
        now = time.time()
        cur = self._exec(
            "INSERT INTO proposals(ts,decision_id,source,symbol,action,payload,status,reason,expires_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (now, decision_id, source, symbol, action, _dumps(payload), status, reason, expires_at, now),
        )
        return int(cur.lastrowid)

    def set_proposal_status(self, pid: int, status: str, reason: str | None = None,
                            only_from: tuple[str, ...] | None = None) -> bool:
        """Állapotváltás; only_from esetén csak akkor, ha a jelenlegi állapot ezek egyike (versenyhelyzet ellen)."""
        if only_from:
            q = ",".join("?" * len(only_from))
            cur = self._exec(
                f"UPDATE proposals SET status=?, reason=COALESCE(?,reason), updated_at=? WHERE id=? AND status IN ({q})",
                (status, reason, time.time(), pid, *only_from),
            )
        else:
            cur = self._exec(
                "UPDATE proposals SET status=?, reason=COALESCE(?,reason), updated_at=? WHERE id=?",
                (status, reason, time.time(), pid),
            )
        return cur.rowcount > 0

    def proposal(self, pid: int) -> dict | None:
        return self._one("SELECT * FROM proposals WHERE id=?", (pid,))

    def proposals(self, status: str | None = None, limit: int = 50) -> list[dict]:
        if status:
            return self._all("SELECT * FROM proposals WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit))
        return self._all("SELECT * FROM proposals ORDER BY id DESC LIMIT ?", (limit,))

    def proposals_for_decision(self, decision_id: int) -> list[dict]:
        return self._all("SELECT * FROM proposals WHERE decision_id=? ORDER BY id", (decision_id,))

    def expire_proposals(self, now: float | None = None) -> int:
        now = now or time.time()
        cur = self._exec(
            "UPDATE proposals SET status='expired', updated_at=? WHERE status='pending' AND expires_at IS NOT NULL AND expires_at<?",
            (now, now),
        )
        return cur.rowcount

    # --- hírek ---------------------------------------------------------------------
    def add_news(self, uid: str, source: str, title: str, url: str | None, summary: str | None,
                 published: float | None, prefilter: float) -> int | None:
        try:
            cur = self._exec(
                "INSERT INTO news(uid,source,title,url,summary,published,seen,prefilter) VALUES(?,?,?,?,?,?,?,?)",
                (uid, source, title[:500], url, (summary or "")[:1500], published, time.time(), prefilter),
            )
            return int(cur.lastrowid)
        except sqlite3.IntegrityError:
            return None

    def untriaged_news(self, min_prefilter: float, limit: int) -> list[dict]:
        return self._all(
            "SELECT * FROM news WHERE triaged=0 AND prefilter>=? ORDER BY id DESC LIMIT ?", (min_prefilter, limit))

    def mark_triaged(self, nid: int, sentiment: float | None, impact: float | None, urgency: str | None,
                     assets: list | None, rationale: str | None) -> None:
        self._exec(
            "UPDATE news SET triaged=1, sentiment=?, impact=?, urgency=?, assets=?, rationale=? WHERE id=?",
            (sentiment, impact, urgency, _dumps(assets or []), (rationale or "")[:500], nid),
        )

    def skip_triage(self, ids: list[int]) -> None:
        for nid in ids:
            self._exec("UPDATE news SET triaged=2 WHERE id=?", (nid,))

    def recent_news(self, since: float, limit: int = 100, triaged_only: bool = False) -> list[dict]:
        extra = " AND triaged=1" if triaged_only else ""
        return self._all(f"SELECT * FROM news WHERE seen>=?{extra} ORDER BY id DESC LIMIT ?", (since, limit))

    def prune_news(self, older_than: float) -> None:
        self._exec("DELETE FROM news WHERE seen<?", (older_than,))

    # --- összefoglalók (webes keresés) ---------------------------------------------
    def add_digest(self, kind: str, text: str, data: Any = None, sources: Any = None) -> int:
        cur = self._exec(
            "INSERT INTO digests(ts,kind,text,data,sources) VALUES(?,?,?,?,?)",
            (time.time(), kind, text[:8000], _dumps(data), _dumps(sources or [])),
        )
        return int(cur.lastrowid)

    def digests(self, kind: str, limit: int = 10) -> list[dict]:
        return self._all("SELECT * FROM digests WHERE kind=? ORDER BY id DESC LIMIT ?", (kind, limit))

    # --- chat ----------------------------------------------------------------------
    def add_chat(self, role: str, content: str, meta: Any = None) -> int:
        cur = self._exec("INSERT INTO chat(ts,role,content,meta) VALUES(?,?,?,?)",
                         (time.time(), role, content[:20000], _dumps(meta) if meta is not None else None))
        return int(cur.lastrowid)

    def chat_after(self, after_id: int) -> list[dict]:
        return self._all("SELECT * FROM chat WHERE id>? ORDER BY id", (after_id,))

    def relay_pending(self) -> list[dict]:
        return self._all("SELECT * FROM chat WHERE role='user' AND meta LIKE '%\"relay\":\"pending\"%' ORDER BY id")

    def relay_done(self, chat_id: int) -> bool:
        cur = self._exec("UPDATE chat SET meta=? WHERE id=? AND meta LIKE '%\"relay\":\"pending\"%'",
                         (_dumps({"relay": "done"}), chat_id))
        return cur.rowcount > 0

    def chat_history(self, limit: int = 50) -> list[dict]:
        return list(reversed(self._all("SELECT * FROM chat ORDER BY id DESC LIMIT ?", (limit,))))

    # --- tőkegörbe -----------------------------------------------------------------
    def add_equity(self, equity: float, cash: float, exposure: float) -> None:
        self._exec("INSERT INTO equity(ts,equity,cash,exposure) VALUES(?,?,?,?)", (time.time(), equity, cash, exposure))

    def equity_series(self, since: float) -> list[dict]:
        return self._all("SELECT * FROM equity WHERE ts>=? ORDER BY ts", (since,))

    # --- AI-költség ----------------------------------------------------------------
    def add_usage(self, purpose: str, model: str, input_tokens: int, output_tokens: int, cache_read: int,
                  cache_write: int, web_searches: int, cost_usd: float) -> None:
        self._exec(
            "INSERT INTO llm_usage(ts,purpose,model,input_tokens,output_tokens,cache_read,cache_write,web_searches,cost_usd) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (time.time(), purpose, model, input_tokens, output_tokens, cache_read, cache_write, web_searches, cost_usd),
        )

    def cost_since(self, ts: float) -> float:
        r = self._one("SELECT COALESCE(SUM(cost_usd),0) AS s FROM llm_usage WHERE ts>=?", (ts,))
        return float(r["s"]) if r else 0.0

    def usage_by_purpose(self, ts: float) -> list[dict]:
        return self._all(
            "SELECT purpose, COUNT(*) AS calls, SUM(cost_usd) AS cost, SUM(web_searches) AS searches "
            "FROM llm_usage WHERE ts>=? GROUP BY purpose ORDER BY cost DESC", (ts,))

    # --- tanulságok (a modell saját jegyzetei) --------------------------------------
    def add_lesson(self, text: str, keep: int = 25) -> None:
        self._exec("INSERT INTO lessons(ts,text) VALUES(?,?)", (time.time(), text[:400]))
        self._exec("DELETE FROM lessons WHERE id NOT IN (SELECT id FROM lessons ORDER BY id DESC LIMIT ?)", (keep,))

    def lessons(self, limit: int = 25) -> list[dict]:
        return self._all("SELECT * FROM lessons ORDER BY id DESC LIMIT ?", (limit,))
