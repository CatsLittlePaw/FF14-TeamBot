"""SQLite 儲存：招募 (recruits) 與應徵 (applications)。"""
import json
import sqlite3
import time
from pathlib import Path

DB_PATH = Path(__file__).with_name("recruit.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS recruits (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER,
    thread_id   INTEGER,
    message_id  INTEGER,
    leader_id   INTEGER NOT NULL,
    data        TEXT    NOT NULL,             -- JSON：版本、副本、時間、說明…
    filled      TEXT    NOT NULL DEFAULT '[]', -- JSON：已有人的位置
    status      TEXT    NOT NULL DEFAULT 'open',
    created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS applications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    recruit_id  INTEGER NOT NULL REFERENCES recruits(id),
    user_id     INTEGER NOT NULL,
    positions   TEXT    NOT NULL,             -- JSON list
    jobs        TEXT    NOT NULL,
    experience  TEXT,
    logs_url    TEXT,
    status      TEXT    NOT NULL DEFAULT 'pending',
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL,
    UNIQUE (recruit_id, user_id)
);
CREATE TABLE IF NOT EXISTS polls (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER,
    channel_id  INTEGER NOT NULL,
    message_id  INTEGER,
    creator_id  INTEGER NOT NULL,
    title       TEXT    NOT NULL,
    slots       TEXT    NOT NULL,             -- JSON list：時段文字
    threshold   INTEGER NOT NULL,
    members     TEXT    NOT NULL DEFAULT '[]', -- JSON list：需要投票的成員；空＝任何人都能投
    status      TEXT    NOT NULL DEFAULT 'open',
    created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS poll_votes (
    poll_id     INTEGER NOT NULL REFERENCES polls(id),
    user_id     INTEGER NOT NULL,
    slots       TEXT    NOT NULL,             -- JSON list：選擇的時段索引
    updated_at  INTEGER NOT NULL,
    PRIMARY KEY (poll_id, user_id)
);
CREATE TABLE IF NOT EXISTS gear (
    channel_id  INTEGER NOT NULL,             -- 缺裝總表以頻道／討論串為單位（一團一張）
    user_id     INTEGER NOT NULL,
    name        TEXT    NOT NULL,
    main_tag    TEXT    NOT NULL DEFAULT '',
    alt_tag     TEXT    NOT NULL DEFAULT '',
    main_need   TEXT    NOT NULL DEFAULT '[]',
    alt_need    TEXT    NOT NULL DEFAULT '[]',
    main_got    TEXT    NOT NULL DEFAULT '[]',
    alt_got     TEXT    NOT NULL DEFAULT '[]',
    PRIMARY KEY (channel_id, user_id)
);
CREATE TABLE IF NOT EXISTS loot_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id  INTEGER NOT NULL,
    item        TEXT    NOT NULL,
    gear_set    TEXT    NOT NULL,             -- main / alt
    user_id     INTEGER NOT NULL,
    recorder_id INTEGER NOT NULL,
    created_at  INTEGER NOT NULL
);
"""

_conn: sqlite3.Connection | None = None


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(DB_PATH)
        _conn.row_factory = sqlite3.Row
        _conn.executescript(SCHEMA)
        _migrate(_conn)
    return _conn


def _migrate(c: sqlite3.Connection) -> None:
    """舊資料庫補上新欄位。"""
    cols = {r["name"] for r in c.execute("PRAGMA table_info(recruits)")}
    if "sticky_id" not in cols:  # 跟在貼文最下面的快捷按鈕列
        c.execute("ALTER TABLE recruits ADD COLUMN sticky_id INTEGER")
    c.execute("CREATE INDEX IF NOT EXISTS idx_recruits_thread ON recruits(thread_id)")
    c.commit()


def set_sticky(recruit_id: int, message_id: int | None) -> None:
    c = conn()
    c.execute("UPDATE recruits SET sticky_id=? WHERE id=?", (message_id, recruit_id))
    c.commit()


def init() -> None:
    conn()


# ---------- recruits ----------

def create_recruit(guild_id: int, leader_id: int, data: dict, filled: list[str]) -> int:
    c = conn()
    cur = c.execute(
        "INSERT INTO recruits (guild_id, leader_id, data, filled, created_at) VALUES (?, ?, ?, ?, ?)",
        (guild_id, leader_id, json.dumps(data, ensure_ascii=False), json.dumps(filled), int(time.time())),
    )
    c.commit()
    return cur.lastrowid


def set_recruit_post(recruit_id: int, thread_id: int, message_id: int) -> None:
    c = conn()
    c.execute("UPDATE recruits SET thread_id=?, message_id=? WHERE id=?", (thread_id, message_id, recruit_id))
    c.commit()


def delete_recruit(recruit_id: int) -> None:
    c = conn()
    c.execute("DELETE FROM recruits WHERE id=?", (recruit_id,))
    c.commit()


def get_recruit(recruit_id: int) -> dict | None:
    row = conn().execute("SELECT * FROM recruits WHERE id=?", (recruit_id,)).fetchone()
    if row is None:
        return None
    rec = dict(row)
    rec["data"] = json.loads(rec["data"])
    rec["filled"] = json.loads(rec["filled"])
    return rec


def update_recruit_data(recruit_id: int, data: dict) -> None:
    c = conn()
    c.execute("UPDATE recruits SET data=? WHERE id=?", (json.dumps(data, ensure_ascii=False), recruit_id))
    c.commit()


def update_filled(recruit_id: int, filled: list[str]) -> None:
    c = conn()
    c.execute("UPDATE recruits SET filled=? WHERE id=?", (json.dumps(filled), recruit_id))
    c.commit()


def set_recruit_status(recruit_id: int, status: str) -> None:
    c = conn()
    c.execute("UPDATE recruits SET status=? WHERE id=?", (status, recruit_id))
    c.commit()


# ---------- applications ----------

def _app(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    app = dict(row)
    app["positions"] = json.loads(app["positions"])
    return app


def get_application(app_id: int) -> dict | None:
    return _app(conn().execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone())


def get_user_application(recruit_id: int, user_id: int) -> dict | None:
    return _app(conn().execute(
        "SELECT * FROM applications WHERE recruit_id=? AND user_id=?", (recruit_id, user_id)
    ).fetchone())


def upsert_application(recruit_id: int, user_id: int, positions: list[str],
                       jobs: str, experience: str, logs_url: str) -> tuple[int, bool]:
    """同一人對同一團只會有一筆；再次應徵會更新原資料並重回待審。回傳 (id, 是否新建)。"""
    c = conn()
    now = int(time.time())
    pos = json.dumps(positions)
    row = c.execute(
        "SELECT id FROM applications WHERE recruit_id=? AND user_id=?", (recruit_id, user_id)
    ).fetchone()
    if row:
        c.execute(
            "UPDATE applications SET positions=?, jobs=?, experience=?, logs_url=?, "
            "status='pending', updated_at=? WHERE id=?",
            (pos, jobs, experience, logs_url, now, row["id"]),
        )
        c.commit()
        return row["id"], False
    cur = c.execute(
        "INSERT INTO applications (recruit_id, user_id, positions, jobs, experience, logs_url, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (recruit_id, user_id, pos, jobs, experience, logs_url, now, now),
    )
    c.commit()
    return cur.lastrowid, True


def list_applications(recruit_id: int, status: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM applications WHERE recruit_id=?", [recruit_id]
    if status:
        sql, args = sql + " AND status=?", args + [status]
    return [_app(r) for r in conn().execute(sql, args).fetchall()]


def set_application_status(app_id: int, status: str) -> None:
    c = conn()
    c.execute("UPDATE applications SET status=?, updated_at=? WHERE id=?", (status, int(time.time()), app_id))
    c.commit()


def get_recruit_by_thread(thread_id: int) -> dict | None:
    row = conn().execute("SELECT id FROM recruits WHERE thread_id=?", (thread_id,)).fetchone()
    return get_recruit(row["id"]) if row else None


def accepted_user_ids(recruit_id: int) -> list[int]:
    rows = conn().execute(
        "SELECT user_id FROM applications WHERE recruit_id=? AND status='accepted'", (recruit_id,)
    ).fetchall()
    return [r["user_id"] for r in rows]


# ---------- polls ----------

def create_poll(guild_id: int, channel_id: int, creator_id: int, title: str,
                slots: list[str], threshold: int, members: list[int]) -> int:
    c = conn()
    cur = c.execute(
        "INSERT INTO polls (guild_id, channel_id, creator_id, title, slots, threshold, members, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (guild_id, channel_id, creator_id, title, json.dumps(slots, ensure_ascii=False),
         threshold, json.dumps(members), int(time.time())),
    )
    c.commit()
    return cur.lastrowid


def set_poll_message(poll_id: int, message_id: int) -> None:
    c = conn()
    c.execute("UPDATE polls SET message_id=? WHERE id=?", (message_id, poll_id))
    c.commit()


def delete_poll(poll_id: int) -> None:
    c = conn()
    c.execute("DELETE FROM polls WHERE id=?", (poll_id,))
    c.commit()


def get_poll(poll_id: int) -> dict | None:
    row = conn().execute("SELECT * FROM polls WHERE id=?", (poll_id,)).fetchone()
    if row is None:
        return None
    poll = dict(row)
    poll["slots"] = json.loads(poll["slots"])
    poll["members"] = json.loads(poll["members"])
    return poll


def set_poll_status(poll_id: int, status: str) -> None:
    c = conn()
    c.execute("UPDATE polls SET status=? WHERE id=?", (status, poll_id))
    c.commit()


def open_polls(channel_id: int) -> list[dict]:
    rows = conn().execute("SELECT id FROM polls WHERE channel_id=? AND status='open'", (channel_id,)).fetchall()
    return [get_poll(r["id"]) for r in rows]


def set_poll_members(poll_id: int, members: list[int]) -> None:
    c = conn()
    c.execute("UPDATE polls SET members=? WHERE id=?", (json.dumps(members), poll_id))
    c.commit()


def delete_vote(poll_id: int, user_id: int) -> None:
    c = conn()
    c.execute("DELETE FROM poll_votes WHERE poll_id=? AND user_id=?", (poll_id, user_id))
    c.commit()


def get_votes(poll_id: int) -> dict[int, list[int]]:
    rows = conn().execute("SELECT user_id, slots FROM poll_votes WHERE poll_id=?", (poll_id,)).fetchall()
    return {r["user_id"]: json.loads(r["slots"]) for r in rows}


def set_vote(poll_id: int, user_id: int, slots: list[int]) -> None:
    c = conn()
    c.execute(
        "INSERT INTO poll_votes (poll_id, user_id, slots, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (poll_id, user_id) DO UPDATE SET slots=excluded.slots, updated_at=excluded.updated_at",
        (poll_id, user_id, json.dumps(slots), int(time.time())),
    )
    c.commit()


# ---------- gear / loot ----------

_GEAR_JSON = ("main_need", "alt_need", "main_got", "alt_got")


def _gear(row: sqlite3.Row) -> dict:
    g = dict(row)
    for k in _GEAR_JSON:
        g[k] = json.loads(g[k])
    return g


def get_gear(channel_id: int, user_id: int) -> dict | None:
    row = conn().execute("SELECT * FROM gear WHERE channel_id=? AND user_id=?", (channel_id, user_id)).fetchone()
    return _gear(row) if row else None


def list_gear(channel_id: int) -> list[dict]:
    rows = conn().execute("SELECT * FROM gear WHERE channel_id=? ORDER BY rowid", (channel_id,)).fetchall()
    return [_gear(r) for r in rows]


def save_gear(g: dict) -> None:
    c = conn()
    c.execute(
        "INSERT INTO gear (channel_id, user_id, name, main_tag, alt_tag, main_need, alt_need, main_got, alt_got) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (channel_id, user_id) DO UPDATE SET "
        "name=excluded.name, main_tag=excluded.main_tag, alt_tag=excluded.alt_tag, "
        "main_need=excluded.main_need, alt_need=excluded.alt_need, main_got=excluded.main_got, alt_got=excluded.alt_got",
        (g["channel_id"], g["user_id"], g["name"], g["main_tag"], g["alt_tag"],
         *(json.dumps(g[k]) for k in _GEAR_JSON)),
    )
    c.commit()


def delete_gear(channel_id: int, user_id: int) -> None:
    c = conn()
    c.execute("DELETE FROM gear WHERE channel_id=? AND user_id=?", (channel_id, user_id))
    c.commit()


def log_loot(channel_id: int, item: str, gear_set: str, user_id: int, recorder_id: int) -> None:
    c = conn()
    c.execute(
        "INSERT INTO loot_log (channel_id, item, gear_set, user_id, recorder_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (channel_id, item, gear_set, user_id, recorder_id, int(time.time())),
    )
    c.commit()
