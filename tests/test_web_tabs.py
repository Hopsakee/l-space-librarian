"""The page itself: the Toevoegen tab was once lost by accident and no test saw
it. Needs FastHTML, which only the web app depends on:

    uv run --with pytest --with python-fasthtml==0.14.12 pytest -q
"""
import pytest

pytest.importorskip("fasthtml")
from starlette.testclient import TestClient  # noqa: E402

from consume_selection.db import connect, init_schema  # noqa: E402

FORMS = {"book": "Boek toevoegen", "article": "Artikel toevoegen", "watch": "Video toevoegen",
         "listen": "Aflevering toevoegen", "work": "Werkdocument toevoegen"}


@pytest.fixture
def page(tmp_path, monkeypatch):
    path = tmp_path / "l-space.db"
    conn = connect(str(path))
    init_schema(conn)
    conn.close()
    monkeypatch.setenv("CONSUME_DB", str(path))
    from consume_web.app import app
    return TestClient(app, base_url="http://testserver", headers={"Origin": "http://testserver"})


@pytest.mark.parametrize("m", FORMS)
def test_the_add_form_has_its_own_tab(page, m):
    add, open_ = page.get(f"/?m={m}&show=add").text, page.get(f"/?m={m}").text
    assert FORMS[m] in add and "Niets hier." not in add
    assert FORMS[m] not in open_ and "show=add" in open_


def test_prive_has_no_add_tab(page):
    html = page.get("/?m=prive&show=add").text
    assert "Niets hier." in html and ">Toevoegen<" not in html


def test_a_search_stays_on_the_add_tab(page):
    r = page.post("/find", data={"m": "watch", "zoek": "dams"}, follow_redirects=False)
    assert r.status_code == 303 and "show=add" in r.headers["location"]
