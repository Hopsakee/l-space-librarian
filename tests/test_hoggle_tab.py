"""Documents Hoggle wrote for him to read (`source = 'hoggle'`): their own tab,
out of the Artikelen tab and outside the cap (Jelle, 2026-11-28)."""
import pytest

from consume_selection import consume_list as cl

Q = "2026-Q4"


def put(conn, title, media="article", source=None, status="todo", quarters=f'["{Q}"]',
        lane=None, finished=None):
    cur = conn.execute(
        "INSERT INTO consume_items (title, media_type, source, status, quarters, lane, "
        "date_added, date_finished, updated_at) VALUES (?, ?, ?, ?, ?, ?, '2026-11-01', ?, 'x')",
        (title, media, source, status, quarters, lane, finished))
    conn.commit()
    return cur.lastrowid


@pytest.fixture
def conn(db):
    put(db, "Polder pumps", source="readwise")
    put(db, "No source at all")
    put(db, "Plan: papers test", source="hoggle")
    put(db, "Old report", source="hoggle", quarters='["2026-Q3"]')
    put(db, "A video Hoggle summarised", media="watch", source="hoggle")
    return db


def titles(rows):
    return sorted(r["title"] for r in rows)


def test_hoggle_tab_holds_only_his_documents(conn):
    assert titles(cl.list_items(conn, Q, "hoggle")) == ["Plan: papers test"]


def test_article_tab_no_longer_shows_them(conn):
    assert titles(cl.list_items(conn, Q, "article")) == ["No source at all", "Polder pumps"]


def test_only_articles_move_other_media_stay_put(conn):
    assert titles(cl.list_items(conn, Q, "watch")) == ["A video Hoggle summarised"]


def test_counts_per_tab(conn):
    n = cl.counts(conn, Q)
    assert (n["article"], n["hoggle"], n["watch"]) == (2, 1, 1)
    assert set(n) == set(cl.TABS)


def test_stale_items_follow_their_tab(conn):
    assert titles(cl.stale_open(conn, Q, "hoggle")) == ["Old report"]
    assert cl.stale_open(conn, Q, "article") == []


def test_cap_ignores_his_documents(conn):
    # 2 articles + 1 video are capped; the 2 hoggle documents are not.
    assert cl.wip(conn)["open"] == 3
    put(conn, "Finished plan", source="hoggle", status="done", finished="2099-01-01")
    assert cl.wip(conn)["done_in_window"] == 0


def test_make_room_never_drops_his_documents(conn):
    put(conn, "Advised plan", source="hoggle", lane="werk")
    for k in range(cl.WIP_MIN_CAP + 1):
        put(conn, f"filler {k}", media="watch")
    assert cl.wip(conn)["over_cap"]
    assert cl.make_room(conn, "article", keep=0, title="x") is None


def test_unknown_tab_is_refused(conn):
    with pytest.raises(ValueError):
        cl.list_items(conn, Q, "x' OR 1=1 --")
