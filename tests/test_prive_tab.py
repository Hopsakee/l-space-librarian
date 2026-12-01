"""The Prive tab (Hoggle until 2026-12-01): documents Hoggle wrote for him to read
(`source = 'hoggle'`, 2026-11-28) and non-work items with a deadline (2026-12-01).
Out of their medium's tab and outside the cap."""
import pytest

from consume_selection import consume_list as cl

Q = "2026-Q4"


def put(conn, title, media="article", source=None, status="todo", quarters=f'["{Q}"]',
        lane=None, finished=None, deadline=None):
    cur = conn.execute(
        "INSERT INTO consume_items (title, media_type, source, status, quarters, lane, "
        "date_added, date_finished, deadline, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, '2026-11-01', ?, ?, 'x')",
        (title, media, source, status, quarters, lane, finished, deadline))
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


def test_prive_tab_holds_his_documents(conn):
    assert titles(cl.list_items(conn, Q, "prive")) == ["Plan: papers test"]


def test_article_tab_no_longer_shows_them(conn):
    assert titles(cl.list_items(conn, Q, "article")) == ["No source at all", "Polder pumps"]


def test_only_articles_move_other_media_stay_put(conn):
    assert titles(cl.list_items(conn, Q, "watch")) == ["A video Hoggle summarised"]


def test_counts_per_tab(conn):
    n = cl.counts(conn, Q)
    assert (n["article"], n["prive"], n["watch"]) == (2, 1, 1)
    assert set(n) == set(cl.TABS)


def test_stale_items_follow_their_tab(conn):
    assert titles(cl.stale_open(conn, Q, "prive")) == ["Old report"]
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


# --- deadline items (2026-12-01) -------------------------------------------------

def test_a_deadline_moves_an_item_to_prive_whatever_its_medium(conn):
    put(conn, "Read before the meeting", deadline="2026-12-20", quarters="[]")
    put(conn, "Talk to watch first", media="watch", deadline="2026-12-10", quarters="[]")
    assert [r["title"] for r in cl.list_items(conn, Q, "prive")] == [
        "Talk to watch first", "Read before the meeting", "Plan: papers test"]
    assert "Read before the meeting" not in titles(cl.list_items(conn, Q, "article"))
    assert titles(cl.list_items(conn, Q, "watch")) == ["A video Hoggle summarised"]


def test_deadline_items_are_counted_whatever_the_quarter(conn):
    put(conn, "Due later", deadline="2027-02-01", quarters="[]")
    n = cl.counts(conn, Q)
    assert (n["prive"], n["article"]) == (2, 2)


def test_deadline_items_are_never_stale(conn):
    put(conn, "Due later", deadline="2027-02-01", quarters="[]")
    assert titles(cl.stale_open(conn, Q, "prive")) == ["Old report"]


def test_deadline_items_are_outside_the_cap(conn):
    before = cl.wip(conn)["open"]
    put(conn, "Due later", deadline="2027-02-01")
    assert cl.wip(conn)["open"] == before


def test_work_stays_in_werk(conn):
    put(conn, "Policy memo", media="work", deadline="2026-12-15", quarters="[]")
    assert titles(cl.list_items(conn, Q, "work")) == ["Policy memo"]
    assert "Policy memo" not in titles(cl.list_items(conn, Q, "prive"))


def test_deadline_can_move_on_a_prive_item_but_not_be_invented(conn):
    iid = put(conn, "Due later", deadline="2027-02-01")
    cl.set_deadline(conn, iid, "2027-02-08")
    assert cl.get(conn, iid)["deadline"] == "2027-02-08"
    with pytest.raises(ValueError):
        cl.set_deadline(conn, 1, "2027-02-08")  # "Polder pumps" has no deadline
