"""SQLite 连接与 schema。

表关系：

sources（原素材）
  └─ forbidden_segments（原片禁用画段 video / 声段 audio）
versions（剪辑版本，parent_id 指向上一剪）
  └─ citations（声画引用：原素材 + 原片起止 + 成片起点，原速映射；HTTP 路径仍叫 /references）
       └─ repairs（成片上已登记的打码 mask / 消音 mute）
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from flask import g

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    duration    REAL,
    note        TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS forbidden_segments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL CHECK (kind IN ('video', 'audio')),
    src_start   REAL NOT NULL,
    src_end     REAL NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_forbidden_source ON forbidden_segments(source_id);

CREATE TABLE IF NOT EXISTS versions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    parent_id     INTEGER REFERENCES versions(id) ON DELETE SET NULL,
    note          TEXT NOT NULL DEFAULT '',
    carry_report  TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS citations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id      INTEGER NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    source_id       INTEGER NOT NULL REFERENCES sources(id),
    src_start       REAL NOT NULL,
    src_end         REAL NOT NULL,
    film_start      REAL NOT NULL,
    note            TEXT NOT NULL DEFAULT '',
    lineage_ref_id  INTEGER,
    created_at      TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_refs_version ON citations(version_id);
CREATE INDEX IF NOT EXISTS idx_refs_source ON citations(source_id);

CREATE TABLE IF NOT EXISTS repairs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    reference_id     INTEGER NOT NULL REFERENCES citations(id) ON DELETE CASCADE,
    kind             TEXT NOT NULL CHECK (kind IN ('mask', 'mute')),
    film_start       REAL NOT NULL,
    film_end         REAL NOT NULL,
    note             TEXT NOT NULL DEFAULT '',
    origin_repair_id INTEGER REFERENCES repairs(id) ON DELETE SET NULL,
    created_at       TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_repairs_ref ON repairs(reference_id);

-- ---------------------------------------------------------------------------
-- 展位轮播串音核对
--
-- booths：相邻展位（两边各登记自己的轮播）。
-- carousels：一次轮播登记。登记时选择一个“可交片（无缺口）”的成片版本，并把
--   该版本当时的引用与消音按不可变快照（snapshot_json）冻结下来；之后版本再
--   改剪（删引用、删消音、复制新版）都不影响本条登记，投诉始终按原记录查。
-- crosstalk_complaints：一次投诉的起止时间与查询结果（result_json 同样留档）。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS booths (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    note        TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS carousels (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    booth_id       INTEGER NOT NULL REFERENCES booths(id) ON DELETE CASCADE,
    version_id     INTEGER NOT NULL REFERENCES versions(id),
    start_at       REAL NOT NULL,           -- 开播时刻（自开展起的秒数，毫秒精度）
    period         REAL NOT NULL,           -- 轮播周期（秒，不得短于成片时长）
    stop_at        REAL,                    -- 停播时刻（可补记；停播后不再计入）
    note           TEXT NOT NULL DEFAULT '',
    snapshot_json  TEXT NOT NULL,           -- 登记时刻版本引用+消音的不可变快照
    created_at     TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_carousels_booth ON carousels(booth_id);

CREATE TABLE IF NOT EXISTS crosstalk_complaints (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    carousel_a_id   INTEGER NOT NULL REFERENCES carousels(id) ON DELETE CASCADE,
    carousel_b_id   INTEGER NOT NULL REFERENCES carousels(id) ON DELETE CASCADE,
    window_start    REAL NOT NULL,
    window_end      REAL NOT NULL,
    note            TEXT NOT NULL DEFAULT '',
    result_json     TEXT NOT NULL,
    created_at      TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_complaints_a ON crosstalk_complaints(carousel_a_id);
CREATE INDEX IF NOT EXISTS idx_complaints_b ON crosstalk_complaints(carousel_b_id);
"""


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def default_db_path() -> Path:
    return Path(os.environ.get("AUDIT_DB", str(project_root() / "data" / "audit.db")))


def connect(path: str | os.PathLike | None = None) -> sqlite3.Connection:
    """打开一个启用外键、Row 工厂的 SQLite 连接。"""
    db_path = Path(path) if path is not None else default_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def get_db() -> sqlite3.Connection:
    """Flask 请求内复用同一个连接。"""
    if "db" not in g:
        conn = connect()
        g.db = conn
    return g.db


def close_db(exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()
