"""The consume list: what Jelle has DECIDED to read, watch or listen to.

Reading is two media since 2026-10-24: a `book` takes days or weeks and is read
in sessions, with its pages tracked; an `article` (also a document or a
Braincave note) is one sitting. `item_media` decides which a catalogue item is.
`work` is reading his job requires: added by hand only, always with a deadline.
Articles, videos and podcasts come from the advice, or by hand from the
catalogue (2026-11-12); a hand-added one past the cap pushes out an advice item.

Everything else in l-space.db is the firehose (what was collected and how the
models rated it). `consume_items` is the commitment layer on top of it: the
items taken on for a quarter, tracked to done or dropped, with his own rating.

It lives in the same database as `items` and `ratings` on purpose (decided
2026-10-23): tuning the rating prompt needs the model's tier and his verdict
side by side, and that is one join here instead of a sync between two stores.

Until 2026-10 this list lived as frontmatter on Braincave notes
(`processing_stage` as membership marker). `consume_import.py` moves it here.

Stdlib only, so the web app and the box skills can both use it.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import sqlite3

MEDIA = ("book", "article", "watch", "listen", "work")
# A tab is a medium, plus one that is not a medium: "prive", reading for his
# private projects. It holds the documents Hoggle wrote for him to read (plans,
# reports; `source = 'hoggle'`, Jelle 2026-11-28, then called the Hoggle tab) and
# any non-work item with a deadline: reading he must have finished by a date
# (Jelle, 2026-12-01). Werk is the same for work. Both stay outside the cap.
# Reading without a real deadline (a learning set, a project's background) lands
# in its own medium's tab instead, released on its scheduled date by the
# Braincave `#cl` sync in the box.
TABS = MEDIA + ("prive",)
_IS_HOGGLE = "(media_type = 'article' AND coalesce(source, '') = 'hoggle')"
_IS_PRIVE = f"({_IS_HOGGLE} OR (media_type <> 'work' AND deadline IS NOT NULL))"
_CAPPED = f"media_type NOT IN ('book','work') AND NOT {_IS_PRIVE}"


def _tab_where(tab: str) -> str:
    """The SQL condition for one tab. Only ever called with a value from TABS."""
    if tab not in TABS:
        raise ValueError(f"tab must be one of {TABS}, not {tab!r}")
    if tab == "prive":
        return _IS_PRIVE
    if tab == "work":
        return "media_type = 'work'"
    return f"(media_type = '{tab}' AND NOT {_IS_PRIVE})"
# Media he reads in sessions, with a bookmark: pages_total / page_current.
PAGED = ("book", "work")
STAGES = ("skim", "consume", "highlight", "visualise")
STATUSES = ("todo", "doing", "done", "dropped")
TIERS = ("S", "A", "B", "C", "D")

# Why an item was dropped. Copy of Braincave `Extra/metadata/advies-feedback.md`
# without `geaccepteerd`, which means "followed the advice" and is never a reason
# to drop something.
DROP_CODES = (
    "iets-urgenter",
    "geen-energie-of-tijd",
    "advies-was-fout",
    "interesse-verschoven",
    "schatting-fout",
    "niet-meer-relevant",
)

# The WIP cap: open items against twice what got finished in the last quarter,
# never below the floor. Same formula as _CONSUME_LIST's ConsumeList.py.
# Books have their own fixed cap and do not count here (Jelle, 2026-10-24: one
# for the G8 reading club, one for the ds. Dekker kring, a story, one or two more).
WIP_WINDOW_DAYS = 90
WIP_MIN_CAP = 10
BOOK_CAP = 5
# Work reading has no cap: it is an obligation, and its deadline is the control.
WORK_SOON_DAYS = 7  # "deze week" in the warning line

# A ToRead PDF longer than this is a book; shorter is a document (an article).
# Pages are stored as word_count = pages x WORDS_PER_PAGE, as LibraryThing does.
BOOK_MIN_PAGES = 25
WORDS_PER_PAGE = 275

CONSUME_ITEMS_DDL = """
CREATE TABLE IF NOT EXISTS consume_items (
    id               INTEGER PRIMARY KEY,
    item_id          TEXT REFERENCES items(id),   -- the catalogue row, when there is one
    title            TEXT NOT NULL,
    author           TEXT,
    media_type       TEXT NOT NULL CHECK (media_type IN ('book','article','watch','listen','work')),
    source           TEXT,               -- youtube | readwise | podcast | boek | hoggle | ...
    -- where to open it; any of these may be empty
    url              TEXT,               -- the original: YouTube, article, episode page
    reader_url       TEXT,               -- read.readwise.io/read/<id>
    snipd_url        TEXT,               -- share.snipd.com/episode/<id>, pasted by hand
    file_name        TEXT,               -- a local file, shown as copyable text
    stage            TEXT CHECK (stage IN ('skim','consume','highlight','visualise')),
    status           TEXT NOT NULL DEFAULT 'todo'
                     CHECK (status IN ('todo','doing','done','dropped')),
    revisit          INTEGER NOT NULL DEFAULT 0,  -- 1 = already consumed, on the list to revisit
    quarters         TEXT NOT NULL DEFAULT '[]',  -- JSON list of YYYY-QN, CUMULATIVE
    -- why it was advised, as stamped by _READING_ADVICE
    rang             INTEGER,            -- 1 (highest) .. 4
    lane             TEXT,
    goals            TEXT NOT NULL DEFAULT '[]',  -- JSON list
    projects         TEXT NOT NULL DEFAULT '[]',  -- JSON list
    landing          TEXT,               -- what it should feed
    auto_rating      TEXT CHECK (auto_rating IN ('S','A','B','C','D')),
    auto_rating_date TEXT,
    my_rating        TEXT CHECK (my_rating IN ('S','A','B','C','D')),
    date_added       TEXT,
    date_finished    TEXT,
    drop_code        TEXT,
    drop_text        TEXT,
    dropped_at       TEXT,
    note_path        TEXT UNIQUE,        -- the Braincave note it was imported from
    pages_total      INTEGER,            -- books: from the catalogue, editable
    page_current     INTEGER,            -- books: the page he is on
    deadline         TEXT,               -- work: the day it must be read (YYYY-MM-DD)
    on_hold_since    TEXT,               -- books: paused on this day, NULL = not on hold
    -- articles: can he follow it by ear (Reader's text-to-speech) or must he see it?
    by_ear           INTEGER CHECK (by_ear IN (0, 1)),   -- 1 listen, 0 read, NULL not judged
    by_ear_why       TEXT,               -- one line, Dutch
    by_ear_by        TEXT CHECK (by_ear_by IN ('rules','model','jelle')),
    updated_at       TEXT NOT NULL,
    CHECK (media_type <> 'work' OR deadline IS NOT NULL)
);
"""

# Which consume medium a catalogue item is. The one place the book rule lives:
# books come from LibraryThing, or are a ToRead EPUB or a ToRead PDF over
# BOOK_MIN_PAGES; any other text (Readwise, Hopswiki, short PDFs) is an article.
_PAGES_SQL = f"CAST(round(word_count * 1.0 / {WORDS_PER_PAGE}) AS INTEGER)"
ITEM_MEDIA_DDL = f"""
CREATE VIEW item_media AS
SELECT id AS item_id,
       CASE WHEN item_type = 'video' THEN 'watch'
            WHEN item_type = 'podcast' THEN 'listen'
            WHEN source = 'librarything' THEN 'book'
            WHEN source = 'toread' AND item_type = 'epub' THEN 'book'
            WHEN source = 'toread' AND item_type = 'pdf'
                 AND word_count > {BOOK_MIN_PAGES * WORDS_PER_PAGE} THEN 'book'
            ELSE 'article' END AS media,
       {_PAGES_SQL} AS pages
FROM items;
"""

# The columns of `items` that every ingest writes (see ingest.upsert_row). Here and
# not in ingest.py, because the web container has only this module and db.py.
INGEST_COLS = ("source", "title", "author", "url", "source_url", "site_name",
               "summary", "item_type", "word_count", "location", "added_at", "ingested_at")

# Books he owns but has not marked To read / Read / Currently reading (LibraryThing
# 'Your library', 'pBook', ...). Kept OUT of `items` on purpose: every candidate
# query (advice, topic tags, BM25) takes `items` with consumed=0, and owning a book
# is no reason to recommend it. The add search reads this table too, because
# owning it is exactly why he may pick it himself (Jelle, 2026-11-28, Moby Dick).
# `add_book` copies a row over.
LT_OWNED_DDL = f"""
CREATE TABLE IF NOT EXISTS lt_owned (
    id TEXT PRIMARY KEY,
    {", ".join(c + (" INTEGER" if c == "word_count" else " TEXT") for c in INGEST_COLS)}
);
"""

# Asking the box to refresh the catalogue (Jelle, 2026-11-12: what he adds by
# hand is almost always what he just saved, and the nightly intake is too late).
# The app runs on the Mac and cannot fetch YouTube or Readwise; the box can. So
# the app writes a request here and the box's `catalogue-refresh` job (every
# minute, _CONSUME_LIST/Tools/CatalogueRefresh.py) claims it, fetches the
# playlist and recent Reader saves, and writes the result back.
REFRESH_DDL = """
CREATE TABLE IF NOT EXISTS catalogue_refresh (
    id           INTEGER PRIMARY KEY,
    requested_at TEXT NOT NULL,       -- UTC ISO, by the app
    started_at   TEXT,                -- by the box, when it claims the request
    done_at      TEXT,                -- by the box
    ok           INTEGER,             -- 1 = every step worked
    result       TEXT,                -- one line for the page, Dutch
    video_id     TEXT                 -- also look up this YouTube video (a pasted link)
);
"""
REFRESH_FRESH_MIN = 10   # a search within this many minutes of a refresh asks none
REFRESH_STUCK_MIN = 5    # a request still waiting after this long: the box job is not running

# Columns added after the table first shipped. SQLite adds a column in place, so
# these need no rebuild; `add_columns` adds what an older table lacks.
ADDED_COLUMNS = {
    # 2026-11-18, Jelle: articles he can listen to in Reader on the bike instead
    # of reading. Strict: needing a graph, table, code or formula means read.
    "by_ear": "INTEGER CHECK (by_ear IN (0, 1))",
    "by_ear_why": "TEXT",
    "by_ear_by": "TEXT CHECK (by_ear_by IN ('rules','model','jelle'))",
    # 2026-12-27, Jelle: a book waits while another must be finished first (G8, the
    # ds. Dekker kring). Not a status: it is still todo or doing underneath, so
    # whatever asks "is it on the list" needs no change.
    "on_hold_since": "TEXT",
}
EAR_BY = ("rules", "model", "jelle")

CONSUME_INDEXES_DDL = [
    "CREATE INDEX IF NOT EXISTS idx_consume_status ON consume_items(status);",
    "CREATE INDEX IF NOT EXISTS idx_consume_item ON consume_items(item_id);",
]


def init_consume_schema(conn: sqlite3.Connection) -> None:
    conn.execute("DROP VIEW IF EXISTS item_media")  # recreated, so a rule change lands
    conn.execute(ITEM_MEDIA_DDL)
    conn.execute(CONSUME_ITEMS_DDL)
    conn.execute(REFRESH_DDL)
    conn.execute(LT_OWNED_DDL)
    _rebuild_if_old(conn)
    add_columns(conn, "consume_items", ADDED_COLUMNS)
    add_columns(conn, "catalogue_refresh", {"video_id": "TEXT"})  # 2026-12-27
    for ddl in CONSUME_INDEXES_DDL:
        conn.execute(ddl)
    conn.commit()


def _rebuild_if_old(conn: sqlite3.Connection) -> None:
    """Bring a table made by an earlier version up to CONSUME_ITEMS_DDL. SQLite
    cannot change a CHECK in place, so the table is rebuilt and the rows copied.
    Rows from before 2026-10-24, when reading was one medium `read`, become a
    book or an article by `item_media`; a row with no catalogue item is an
    article unless it was imported as source `boek`."""
    ddl = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'consume_items'").fetchone()[0]
    if all(f"'{m}'" in ddl for m in MEDIA) and "deadline" in ddl:
        return
    old_cols = [r[1] for r in conn.execute("PRAGMA table_info(consume_items)")]
    book = ("(o.source = 'boek' OR (SELECT media FROM item_media m "
            "WHERE m.item_id = o.item_id) = 'book')")
    new = {"media_type": f"CASE WHEN o.media_type <> 'read' THEN o.media_type "
                         f"WHEN {book} THEN 'book' ELSE 'article' END"}
    if "pages_total" not in old_cols:
        new["pages_total"] = ("(SELECT pages FROM item_media m WHERE m.item_id = o.item_id "
                              "AND m.media = 'book')")
    cols = old_cols + [c for c in new if c not in old_cols]
    select = ", ".join(new.get(c, f"o.{c}") for c in cols)
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("ALTER TABLE consume_items RENAME TO consume_items_old")
    conn.execute(CONSUME_ITEMS_DDL)
    conn.execute(f"INSERT INTO consume_items ({', '.join(cols)}) "
                 f"SELECT {select} FROM consume_items_old o")
    conn.execute("DROP TABLE consume_items_old")
    conn.commit()


def add_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    """Add the columns an older table lacks. Idempotent."""
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    for col, decl in columns.items():
        if col not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _today() -> str:
    return _dt.date.today().isoformat()


def current_quarter(today: _dt.date | None = None) -> str:
    today = today or _dt.date.today()
    return f"{today.year}-Q{(today.month - 1) // 3 + 1}"


def shift_quarter(q: str, n: int) -> str:
    year, num = int(q[:4]), int(q[-1])
    idx = year * 4 + (num - 1) + n
    return f"{idx // 4}-Q{idx % 4 + 1}"


# --- reading ---------------------------------------------------------------

_IN_QUARTER = "EXISTS (SELECT 1 FROM json_each(quarters) WHERE value = :q)"
# _OPEN: on the list, on hold or not. _ACTIVE: without the books on hold.
_OPEN = "status IN ('todo','doing')"
_ACTIVE = f"({_OPEN} AND on_hold_since IS NULL)"
_SHOW = {"open": _ACTIVE, "done": "status = 'done'", "dropped": "status = 'dropped'"}
_ORDER = "ORDER BY rang IS NULL, rang, date_added, id"


def list_items(conn, quarter: str, media: str, show: str = "open",
               by_ear: bool = False) -> list[sqlite3.Row]:
    """The items of one quarter and one medium. `show` is open | done | dropped.
    Work reading has a deadline instead of a quarter: all of it, soonest first.
    `by_ear` keeps only what he can listen to. Open leaves out books on hold
    (see `on_hold`)."""
    where = _SHOW[show]
    if media == "work":
        return conn.execute(f"SELECT * FROM consume_items WHERE media_type = 'work' "
                            f"AND {where} ORDER BY deadline, id").fetchall()
    if media == "prive":
        # Deadline items, like work, regardless of quarter and soonest first;
        # Hoggle's documents by quarter, after them.
        return conn.execute(
            f"SELECT * FROM consume_items WHERE {_IS_PRIVE} AND {where} "
            f"AND (deadline IS NOT NULL OR EXISTS (SELECT 1 FROM json_each(quarters) WHERE value = ?)) "
            "ORDER BY deadline IS NULL, deadline, rang IS NULL, rang, date_added, id",
            (quarter,)).fetchall()
    ear = "AND by_ear = 1 " if by_ear else ""
    sql = (f"SELECT * FROM consume_items WHERE {_tab_where(media)} AND {where} "
           f"AND EXISTS (SELECT 1 FROM json_each(quarters) WHERE value = ?) {ear}{_ORDER}")
    return conn.execute(sql, (quarter,)).fetchall()


def counts(conn, quarter: str, show: str = "open") -> dict[str, int]:
    """Items per tab for one quarter, for the tab labels."""
    where = _SHOW[show]
    rows = conn.execute(
        f"SELECT CASE WHEN {_IS_PRIVE} THEN 'prive' ELSE media_type END AS tab, count(*) "
        f"FROM consume_items WHERE {where} AND deadline IS NULL "
        f"AND EXISTS (SELECT 1 FROM json_each(quarters) WHERE value = ?) GROUP BY tab",
        (quarter,)).fetchall()
    out = dict.fromkeys(TABS, 0)
    out.update({m: n for m, n in rows})
    out["work"] = conn.execute(f"SELECT count(*) FROM consume_items WHERE media_type = 'work' "
                               f"AND {where}").fetchone()[0]
    out["prive"] += conn.execute(f"SELECT count(*) FROM consume_items WHERE media_type <> 'work' "
                                 f"AND deadline IS NOT NULL AND {where}").fetchone()[0]
    return out


def stale_open(conn, quarter: str, media: str, by_ear: bool = False) -> list[sqlite3.Row]:
    """Open items NOT on this quarter: never carried over, or never given one.
    Each needs a decision, carry it or drop it. Work reading has no quarter."""
    if media == "work":
        return []
    ear = "AND by_ear = 1 " if by_ear else ""
    # An item with a deadline runs on that date, not on quarters (work and prive).
    return conn.execute(
        f"SELECT * FROM consume_items WHERE {_tab_where(media)} AND {_ACTIVE} "
        f"AND deadline IS NULL AND NOT {_IN_QUARTER} {ear}{_ORDER}", {"q": quarter}).fetchall()


def on_hold(conn) -> list[sqlite3.Row]:
    """The books on hold, whatever their quarter, longest waiting first."""
    return conn.execute(f"SELECT * FROM consume_items WHERE {_OPEN} AND on_hold_since IS NOT NULL "
                        "ORDER BY on_hold_since, id").fetchall()


def wip(conn, today: _dt.date | None = None) -> dict:
    """Open items against the cap. A signal, not a gate. The cap counts every
    open item except books, work and the Prive tab (Hoggle's documents, deadline items); `this_quarter` says
    how many are on the current quarter. Books are counted against their own BOOK_CAP,
    without those on hold (Jelle, 2026-12-27); work reading
    by its deadlines (`work_late`, `work_soon`)."""
    today = today or _dt.date.today()
    cutoff = (today - _dt.timedelta(days=WIP_WINDOW_DAYS)).isoformat()
    capped = _CAPPED
    open_ = f"{_OPEN} AND {capped}"
    n_open = conn.execute(f"SELECT count(*) FROM consume_items WHERE {open_}").fetchone()[0]
    done = conn.execute(
        f"SELECT count(*) FROM consume_items WHERE status = 'done' AND {capped} "
        "AND date_finished >= ?", (cutoff,)).fetchone()[0]
    on_q = conn.execute(f"SELECT count(*) FROM consume_items WHERE {open_} AND {_IN_QUARTER}",
                        {"q": current_quarter(today)}).fetchone()[0]
    books = conn.execute("SELECT count(*) FROM consume_items WHERE media_type = 'book' "
                         f"AND {_ACTIVE}").fetchone()[0]
    soon = (today + _dt.timedelta(days=WORK_SOON_DAYS)).isoformat()
    late, due_soon = conn.execute(
        "SELECT count(*) FILTER (WHERE deadline < :t), "
        "       count(*) FILTER (WHERE deadline >= :t AND deadline <= :s) "
        f"FROM consume_items WHERE media_type = 'work' AND {_OPEN}",
        {"t": today.isoformat(), "s": soon}).fetchone()
    cap = max(2 * done, WIP_MIN_CAP)
    return {"open": n_open, "this_quarter": on_q, "cap": cap, "done_in_window": done,
            "over_cap": n_open > cap, "books_open": books, "book_cap": BOOK_CAP,
            "books_over_cap": books > BOOK_CAP, "work_late": late, "work_soon": due_soon}


def get(conn, iid: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM consume_items WHERE id = ?", (iid,)).fetchone()


# --- writing ---------------------------------------------------------------
# Every write is one UPDATE of one row, committed at once. Each raises
# ValueError on a value outside its enum, so a bad form post changes nothing.

def _update(conn, iid: int, **cols) -> None:
    if "status" in cols:
        cols["on_hold_since"] = None  # any status ends a hold
    cols["updated_at"] = _now()
    sets = ", ".join(f"{k} = :{k}" for k in cols)
    cur = conn.execute(f"UPDATE consume_items SET {sets} WHERE id = :id", {**cols, "id": iid})
    if cur.rowcount != 1:
        raise ValueError(f"no consume item {iid}")
    conn.commit()


def set_status(conn, iid: int, status: str) -> None:
    """todo / doing / done. Done stamps date_finished; leaving done clears it.
    Dropping goes through `drop`, because it needs a reason."""
    if status not in ("todo", "doing", "done"):
        raise ValueError(f"status must be todo, doing or done, not {status!r}")
    _update(conn, iid, status=status,
            date_finished=_today() if status == "done" else None,
            drop_code=None, drop_text=None, dropped_at=None)


def set_stage(conn, iid: int, stage: str) -> None:
    if stage not in STAGES:
        raise ValueError(f"stage must be one of {STAGES}, not {stage!r}")
    _update(conn, iid, stage=stage)


def set_my_rating(conn, iid: int, tier: str) -> None:
    """His own verdict. An empty tier clears it."""
    tier = tier.strip().upper()
    if tier and tier not in TIERS:
        raise ValueError(f"rating must be one of {TIERS}, not {tier!r}")
    _update(conn, iid, my_rating=tier or None)


def drop(conn, iid: int, code: str, text: str = "") -> None:
    """Take an item off the list with a reason. The row stays, for the ledger."""
    if code not in DROP_CODES:
        raise ValueError(f"reason must be one of {DROP_CODES}, not {code!r}")
    _update(conn, iid, status="dropped", drop_code=code,
            drop_text=text.strip() or None, dropped_at=_today(), date_finished=None)


def carry(conn, iid: int, quarter: str) -> None:
    """Put an open item on `quarter` too. History is kept: quarters only grow.
    A book on hold continues with this."""
    row = get(conn, iid)
    if row is None:
        raise ValueError(f"no consume item {iid}")
    quarters = json.loads(row["quarters"] or "[]")
    if quarter not in quarters:
        quarters.append(quarter)
    _update(conn, iid, quarters=json.dumps(sorted(quarters)), on_hold_since=None)


def set_snipd_url(conn, iid: int, url: str) -> None:
    url = url.strip()
    if url and not url.startswith("https://share.snipd.com/"):
        raise ValueError("a Snipd link starts with https://share.snipd.com/")
    _update(conn, iid, snipd_url=url or None)


def set_by_ear(conn, iid: int, by_ear: int | None, why: str = "", by: str = "jelle") -> None:
    """Listen (1), read (0) or not judged (None). His own choice (`by='jelle'`) is
    final: the box's classifier never overwrites it."""
    if by_ear not in (0, 1, None):
        raise ValueError(f"by_ear must be 0, 1 or empty, not {by_ear!r}")
    if by not in EAR_BY:
        raise ValueError(f"by must be one of {EAR_BY}, not {by!r}")
    if by_ear is None:
        _update(conn, iid, by_ear=None, by_ear_why=None, by_ear_by=None)
    else:
        _update(conn, iid, by_ear=by_ear, by_ear_why=why.strip() or None, by_ear_by=by)


# --- books -----------------------------------------------------------------

def set_page(conn, iid: int, page: int) -> None:
    """The page he is on. Starting a book moves it from todo to doing."""
    row = get(conn, iid)
    if row is None or row["media_type"] not in PAGED:
        raise ValueError(f"no book or work document {iid}")
    if page < 0 or (row["pages_total"] and page > row["pages_total"]):
        raise ValueError(f"pagina {page} ligt buiten 0–{row['pages_total']}")
    cols = {"page_current": page}
    if row["status"] == "todo" and page > 0:
        cols["status"] = "doing"
    _update(conn, iid, **cols)


def hold(conn, iid: int) -> None:
    """Pause an open book. It keeps its status and bookmark; `carry` continues it."""
    row = get(conn, iid)
    if row is None or row["media_type"] != "book" or row["status"] not in ("todo", "doing"):
        raise ValueError(f"geen open boek {iid}")
    _update(conn, iid, on_hold_since=row["on_hold_since"] or _today())


def set_pages_total(conn, iid: int, pages: int | None) -> None:
    if pages is not None and pages < 1:
        raise ValueError("aantal pagina's moet minstens 1 zijn")
    _update(conn, iid, pages_total=pages)


def search_books(conn, text: str, limit: int = 15) -> list[sqlite3.Row]:
    """Books he owns (LibraryThing, ToRead, and owned-only LibraryThing books in
    `lt_owned`) whose title or author contains `text`, not already open on the
    list. Unread first."""
    like = f"%{text.strip()}%"
    return conn.execute(
        "SELECT * FROM ("
        " SELECT i.id, i.title, i.author, i.source, i.consumed, m.pages FROM items i"
        " JOIN item_media m ON m.item_id = i.id"
        " WHERE m.media = 'book' AND (i.location IS NULL OR i.location NOT LIKE 'GONE:%')"
        " UNION ALL"
        f" SELECT id, title, author, source, 0, {_PAGES_SQL} FROM lt_owned"
        " WHERE id NOT IN (SELECT id FROM items))"
        " WHERE (title LIKE :t OR author LIKE :t)"
        " AND id NOT IN (SELECT item_id FROM consume_items WHERE item_id IS NOT NULL"
        f"                  AND {_OPEN})"
        " ORDER BY consumed, title LIMIT :n", {"t": like, "n": limit}).fetchall()


def add_book(conn, item_id: str, quarter: str) -> int:
    """Put a book he owns on the list for `quarter`, by hand: the one thing the
    app may add (Jelle, 2026-10-24: books he picks himself). A book that was on
    the list before comes back to todo on this quarter instead of a second row.
    An owned-only book (`lt_owned`) enters `items` now, as an unread book; once on
    the list, advice never offers it (it skips anything on consume_items)."""
    cols = ", ".join(("id", *INGEST_COLS))
    conn.execute(f"INSERT INTO items ({cols}) SELECT {cols} FROM lt_owned "
                 "WHERE id = ? AND id NOT IN (SELECT id FROM items)", (item_id,))
    item = conn.execute(
        "SELECT i.*, m.pages FROM items i JOIN item_media m ON m.item_id = i.id "
        "WHERE i.id = ? AND m.media = 'book'", (item_id,)).fetchone()
    if item is None:
        raise ValueError(f"geen boek {item_id}")
    old = conn.execute("SELECT id FROM consume_items WHERE item_id = ? ORDER BY id DESC",
                       (item_id,)).fetchone()
    if old:
        carry(conn, old["id"], quarter)
        set_status(conn, old["id"], "todo")
        return old["id"]
    local = item["source"] == "toread"
    cur = conn.execute(
        "INSERT INTO consume_items (item_id, title, author, media_type, source, url, file_name, "
        "status, quarters, revisit, pages_total, date_added, updated_at) "
        "VALUES (?, ?, ?, 'book', 'boek', ?, ?, 'todo', ?, ?, ?, ?, ?)",
        (item_id, item["title"], item["author"], None if local else item["url"],
         item["location"] if local else None, json.dumps([quarter]), item["consumed"],
         item["pages"], _today(), _now()))
    conn.commit()
    return cur.lastrowid


# --- catalogue refresh -----------------------------------------------------

def _utc(now: _dt.datetime | None = None) -> _dt.datetime:
    return (now or _dt.datetime.now(_dt.timezone.utc)).replace(microsecond=0)


def refresh_state(conn, now: _dt.datetime | None = None) -> dict:
    """The newest request and the newest finished one, for the page.
    `pending`: a request the box has not finished. `stuck`: pending so long that
    the box job is evidently not running. `fresh`: finished within REFRESH_FRESH_MIN."""
    now = _utc(now)
    last = conn.execute("SELECT * FROM catalogue_refresh ORDER BY id DESC LIMIT 1").fetchone()
    done = conn.execute("SELECT * FROM catalogue_refresh WHERE done_at IS NOT NULL "
                        "ORDER BY id DESC LIMIT 1").fetchone()
    pending = last is not None and last["done_at"] is None
    age = (now - _dt.datetime.fromisoformat(last["requested_at"])).total_seconds() / 60 \
        if pending else 0
    done_age = (now - _dt.datetime.fromisoformat(done["done_at"])).total_seconds() / 60 \
        if done else None
    return {"pending": pending, "stuck": pending and age > REFRESH_STUCK_MIN,
            "done_at": done["done_at"] if done else None, "ok": bool(done and done["ok"]),
            "result": done["result"] if done else None,
            "video_id": last["video_id"] if last else None,
            "fresh": done_age is not None and done_age < REFRESH_FRESH_MIN}


def request_refresh(conn, force: bool = False, now: _dt.datetime | None = None,
                    video_id: str | None = None) -> bool:
    """Ask the box to refresh the catalogue, unless a request is already waiting
    or (without `force`) the last refresh is recent. True when one was written.
    With `video_id` the box also looks up that one video; only a request for the
    same video can then stand in for this one."""
    st = refresh_state(conn, now)
    covered = video_id in (None, st["video_id"])
    if covered and ((st["pending"] and not st["stuck"]) or (st["fresh"] and not force)):
        return False
    conn.execute("INSERT INTO catalogue_refresh (requested_at, video_id) VALUES (?, ?)",
                 (_utc(now).isoformat(), video_id))
    conn.commit()
    return True


# --- articles, videos, podcasts by hand ------------------------------------
# Jelle, 2026-11-12: like books, he may add an article, video or podcast from
# the catalogue himself. The cap stays a filter: when a hand-added item puts
# the list over it, one item the advice chose makes way.

HAND_MEDIA = ("article", "watch", "listen")
# catalogue source -> consume_items.source, so the card reads like advice rows
_SOURCE = {"youtube-wl": "youtube", "youtube-course": "youtube", "youtube-link": "youtube",
           "podcast-opml": "podcast"}
# A model's tier for an item, from `ratings`: Sonnet raters first (the nightly
# YouTube and podcast raters), never his own ('ik') or the untagged 'bare'.
_AI_TIER = ("(SELECT upper(r.tier) FROM ratings r WHERE r.item_id = i.id "
            "AND r.rater NOT IN ('ik','bare') AND upper(r.tier) IN ('S','A','B','C','D') "
            "ORDER BY r.rater LIKE 'claude-sonnet%' DESC, r.rater LIMIT 1)")


# A YouTube link in any form the share buttons give, also inside other text.
_YOUTUBE_RE = re.compile(
    r"(?<![\w.-])(?:www\.|m\.|music\.)?"
    r"(?:youtu\.be/|youtube\.com/(?:shorts/|live/|embed/|watch\?(?:[^\s#]*&)?v=))"
    r"([\w-]{11})(?![\w-])", re.ASCII)


def youtube_id(text: str) -> str | None:
    """The video id in a YouTube link, or None when `text` holds no such link."""
    m = _YOUTUBE_RE.search(text or "")
    return m.group(1) if m else None


def open_video(conn, video_id: str) -> sqlite3.Row | None:
    """The open list row for this YouTube video, however it was added."""
    return conn.execute(
        "SELECT c.* FROM consume_items c LEFT JOIN items i ON i.id = c.item_id "
        "WHERE c.status IN ('todo','doing') AND (c.item_id = :v OR instr(c.url, :v) > 0 "
        "OR instr(i.source_url, :v) > 0) ORDER BY c.id DESC LIMIT 1", {"v": video_id}).fetchone()


def search_items(conn, media: str, text: str, limit: int = 15) -> list[sqlite3.Row]:
    """Catalogue items of one medium whose title or author contains `text`, not
    already open on the list. Not yet consumed first, then the best AI tier."""
    if media not in HAND_MEDIA:
        raise ValueError(f"medium must be one of {HAND_MEDIA}, not {media!r}")
    return _pickable(conn, media, "(i.title LIKE :t OR i.author LIKE :t) "
                     "AND (i.location IS NULL OR i.location NOT LIKE 'GONE:%')",
                     f"%{text.strip()}%", limit)


def find_video(conn, video_id: str) -> list[sqlite3.Row]:
    """The catalogue rows of one YouTube video, also when it has left the
    playlist. Same rows as `search_items`; ask `open_video` first."""
    return _pickable(conn, "watch", "(i.id = :t OR instr(i.source_url, :t) > 0)", video_id)


def _pickable(conn, media: str, match: str, value: str, limit: int = 15) -> list[sqlite3.Row]:
    return conn.execute(
        f"SELECT * FROM (SELECT i.id, i.title, i.author, i.source, i.consumed, "
        f"{_AI_TIER} AS ai_tier FROM items i "
        "JOIN item_media m ON m.item_id = i.id "
        f"WHERE m.media = :m AND {match} "
        "AND i.id NOT IN (SELECT item_id FROM consume_items WHERE item_id IS NOT NULL "
        f"                 AND {_OPEN})) "
        "ORDER BY consumed, ai_tier IS NULL, ai_tier, title LIMIT :n",
        {"m": media, "t": value, "n": limit}).fetchall()


def _links(item) -> dict:
    """Where to open a catalogue item, in consume_items columns."""
    url, loc = item["url"] or "", item["location"] or ""
    out = {"url": None, "reader_url": None, "file_name": None}
    if "read.readwise.io" in url:
        out["reader_url"] = url
        src = item["source_url"] or ""
        out["url"] = src if src.startswith("http") else None
    elif url.startswith("http"):
        out["url"] = url
    if "/Obsidian/Hopswiki/" in loc:
        out["file_name"] = "Hopswiki: " + loc.split("/Obsidian/Hopswiki/", 1)[1]
    elif loc.startswith("/"):
        out["file_name"] = loc
    return out


def make_room(conn, media: str, keep: int, title: str) -> sqlite3.Row | None:
    """If the list is over its cap, drop one item the advice chose (it has a
    `lane`; hand-added and imported rows have none) that he has not started:
    the oldest of `media`, else the oldest of another capped medium. Returns
    the dropped row, or None when under the cap or nothing may make way."""
    if not wip(conn)["over_cap"]:
        return None
    row = conn.execute(
        "SELECT * FROM consume_items WHERE status = 'todo' AND lane IS NOT NULL "
        f"AND {_CAPPED} AND id <> ? "
        "ORDER BY media_type <> ?, date_added, id LIMIT 1", (keep, media)).fetchone()
    if row is None:
        return None
    drop(conn, row["id"], "iets-urgenter", f"plaats gemaakt voor: {title}")
    return get(conn, row["id"])


def add_item(conn, item_id: str, media: str, quarter: str) -> tuple[int, sqlite3.Row | None]:
    """Put a catalogue article, video or podcast on the list for `quarter`, by
    hand. Returns (its id, the advice item that made way or None). An item that
    was on the list before comes back to todo on this quarter, no second row."""
    item = conn.execute(
        f"SELECT i.*, {_AI_TIER} AS ai_tier FROM items i JOIN item_media m ON m.item_id = i.id "
        "WHERE i.id = ? AND m.media = ?", (item_id, media)).fetchone()
    if item is None or media not in HAND_MEDIA:
        raise ValueError(f"geen {media} {item_id}")
    old = conn.execute("SELECT id FROM consume_items WHERE item_id = ? ORDER BY id DESC",
                       (item_id,)).fetchone()
    if old:
        carry(conn, old["id"], quarter)
        set_status(conn, old["id"], "todo")
        iid = old["id"]
    else:
        links = _links(item)
        cur = conn.execute(
            "INSERT INTO consume_items (item_id, title, author, media_type, source, url, "
            "reader_url, file_name, status, quarters, revisit, auto_rating, auto_rating_date, "
            "date_added, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'todo', ?, ?, ?, ?, ?, ?)",
            (item_id, item["title"] or item_id, item["author"], media,
             _SOURCE.get(item["source"], item["source"]), links["url"], links["reader_url"],
             links["file_name"], json.dumps([quarter]), item["consumed"],
             item["ai_tier"], _today() if item["ai_tier"] else None, _today(), _now()))
        conn.commit()
        iid = cur.lastrowid
    return iid, make_room(conn, media, iid, item["title"] or item_id)


# --- work reading ----------------------------------------------------------
# What his job needs him to read, by a date (Jelle, 2026-10-24). Added by hand
# only, never recommended; no cap, the deadline is the control.

def _date(value: str) -> str:
    try:
        return _dt.date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise ValueError(f"geen geldige datum: {value!r}") from None


def toread_files(conn) -> list[sqlite3.Row]:
    """The files in ToRead now, to pick a work document from."""
    return conn.execute(
        "SELECT i.id, i.title, i.location, m.pages FROM items i JOIN item_media m ON m.item_id = i.id "
        "WHERE i.source = 'toread' AND i.location NOT LIKE 'GONE:%' ORDER BY i.title").fetchall()


def toread_tree(files) -> dict:
    """The ToRead files as the folder tree they sit in: {"dirs": {name: node}, "files": [row]}.
    The folder comes from the path after `/ToRead/` in `location`; a file with no
    such path (should not happen) sits at the top."""
    root: dict = {"dirs": {}, "files": []}
    for f in files:
        _, sep, rel = (f["location"] or "").partition("/ToRead/")
        parts = rel.split("/")[:-1] if sep else []
        node = root
        for d in parts:
            node = node["dirs"].setdefault(d, {"dirs": {}, "files": []})
        node["files"].append(f)
    return root


def add_work(conn, title: str, deadline: str, pages: int | None = None, url: str = "",
             item_id: str = "", quarter: str | None = None) -> int:
    """A work document, typed in or picked from ToRead (which fills the title,
    the file and the pages when left empty)."""
    item = None
    if item_id:
        item = conn.execute("SELECT i.*, m.pages FROM items i JOIN item_media m "
                            "ON m.item_id = i.id WHERE i.id = ? AND i.source = 'toread'",
                            (item_id,)).fetchone()
        if item is None:
            raise ValueError(f"geen ToRead-bestand {item_id}")
    title = title.strip() or (item["title"] if item else "")
    if not title:
        raise ValueError("titel ontbreekt")
    if pages is not None and pages < 1:
        raise ValueError("aantal pagina's moet minstens 1 zijn")
    if url.strip() and not url.strip().startswith(("https://", "http://")):
        raise ValueError("een link begint met https://")
    cur = conn.execute(
        "INSERT INTO consume_items (item_id, title, media_type, source, url, file_name, status, "
        "quarters, pages_total, deadline, date_added, updated_at) "
        "VALUES (?, ?, 'work', 'werk', ?, ?, 'todo', ?, ?, ?, ?, ?)",
        (item["id"] if item else None, title, url.strip() or None,
         item["location"] if item else None, json.dumps([quarter or current_quarter()]),
         pages or (item["pages"] if item else None), _date(deadline), _today(), _now()))
    conn.commit()
    return cur.lastrowid


def set_deadline(conn, iid: int, deadline: str) -> None:
    row = get(conn, iid)
    if row is None or (row["media_type"] != "work" and row["deadline"] is None):
        raise ValueError(f"geen item met een deadline {iid}")
    _update(conn, iid, deadline=_date(deadline))
