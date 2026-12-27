# /// script
# requires-python = ">=3.12"
# dependencies = ["python-fasthtml==0.14.12"]
# ///
"""Consumelijst: the consume list as a small web page for phone, Boox and Mac.

Reads and writes `consume_items` in l-space.db (see consume_selection/consume_list.py).
No accounts: it listens on the Mac Mini's Tailscale address only, so the tailnet
is the login (decided 2026-10-23). Writes are plain form POSTs, refused unless
they come from this page itself (see `same_origin`).

Plain HTML and a few lines of inline JS, no CDN: the Boox's e-ink browser gets a
fast, high-contrast page, and the page works with no internet beyond the tailnet.

    CONSUME_DB=~/data/l-space-librarian/l-space.db uv run consume_web/app.py
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import secrets
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fasthtml.common import (A, Article, Beforeware, Button, Details, Div, FastHTML, FileResponse,
                             Form, H1, H2, Header, Input, JSONResponse, Label, Link, Main, Meta, Nav, Option,
                             P, Progress, RedirectResponse, Response, Script, Select, Small, Span, Style,
                             Summary, Title, serve)

from consume_selection import consume_list as cl
from consume_selection.db import connect, db_path, init_schema

MEDIA_LABEL = {"book": "Boeken", "article": "Artikelen", "watch": "Kijken", "listen": "Luisteren",
               "work": "Werk", "prive": "Privé"}
DAYS = ("ma", "di", "wo", "do", "vr", "za", "zo")
MONTHS = ("jan", "feb", "mrt", "apr", "mei", "jun", "jul", "aug", "sep", "okt", "nov", "dec")
STATUS_LABEL = {"todo": "Te doen", "doing": "Bezig", "done": "Klaar"}
# "add" is not a status: it is the page with the search and add forms, so a
# search lands at the top instead of below the whole list (Jelle, 2026-11-28).
SHOW_LABEL = {"open": "Open", "done": "Klaar", "dropped": "Gevallen", "add": "Toevoegen"}

CSS = """
:root { --fg:#000; --bg:#fff; --line:#000; --soft:#444; --on-fg:#fff; }
@media (prefers-color-scheme: dark) { :root { --fg:#eee; --bg:#111; --line:#bbb; --soft:#bbb; --on-fg:#111; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg); font:18px/1.4 system-ui, sans-serif; }
main { max-width: 46rem; margin: 0 auto; padding: 0 16px 4rem; }
header h1 { font-size: 1.4rem; margin: 1rem 0 .25rem; }
nav { display:flex; flex-wrap:wrap; gap:.4rem; margin:.6rem 0; }
nav a, button, .btn { display:inline-flex; align-items:center; min-height:44px; padding:0 .8rem;
  border:2px solid var(--line); border-radius:6px; background:var(--bg); color:var(--fg);
  text-decoration:none; font:inherit; font-size:1rem; cursor:pointer; }
nav a.on, button.on { background:var(--fg); color:var(--on-fg); font-weight:700; }
.wip { color:var(--soft); margin:0; }
.wip.over { color:var(--fg); font-weight:700; }
.wip a { color:inherit; }
.late { font-weight:700; }
article { border:2px solid var(--line); border-radius:8px; padding:.75rem; margin:.9rem 0; }
article h2 { font-size:1.1rem; margin:0 0 .3rem; overflow-wrap:anywhere; }
.meta, .landing { color:var(--soft); margin:.2rem 0; font-size:.95rem; }
.row { display:flex; flex-wrap:wrap; gap:.4rem; margin:.5rem 0; align-items:center; }
.row form { display:contents; }
.copy { display:flex; gap:.4rem; margin:.5rem 0; }
.copy input { flex:1; min-width:0; min-height:44px; font:inherit; font-size:.9rem; padding:0 .5rem;
  border:2px solid var(--line); border-radius:6px; background:var(--bg); color:var(--fg); }
details { margin-top:.4rem; }
summary { cursor:pointer; min-height:44px; display:flex; align-items:center; font-size:1rem; text-decoration:underline; }
details form, form.addwork { display:grid; gap:.5rem; margin-top:.4rem; }
form.addwork > *, form.addwork select { width:100%; min-width:0; }
form.addwork label { display:grid; gap:.2rem; color:var(--soft); }
form.addwork input { min-height:44px; font:inherit; padding:0 .5rem; border:2px solid var(--line);
  border-radius:6px; background:var(--bg); color:var(--fg); }
details.tr-tree { border:2px solid var(--line); border-radius:6px; padding:.4rem .6rem; }
details.tr-tree summary { min-height:44px; display:flex; align-items:center; }
details.tr-dir { margin-left:1rem; }
details.tr-dir > summary { min-height:40px; display:flex; align-items:center; font-weight:600; }
form.addwork label.tr-file { display:flex; align-items:flex-start; gap:.5rem; min-height:40px;
  margin-left:1rem; color:var(--fg); word-break:break-word; }
form.addwork label.tr-file input { min-height:0; width:auto; margin-top:.35rem; }
input[type=date] { min-height:44px; font:inherit; padding:0 .5rem; border:2px solid var(--line);
  border-radius:6px; background:var(--bg); color:var(--fg); }
select, textarea { min-height:44px; font:inherit; border:2px solid var(--line); border-radius:6px;
  background:var(--bg); color:var(--fg); padding:0 .5rem; }
h2.section { font-size:1.1rem; margin:2rem 0 .2rem; }
.page input { width:6rem; min-height:44px; font:inherit; padding:0 .5rem;
  border:2px solid var(--line); border-radius:6px; background:var(--bg); color:var(--fg); }
progress { width:100%; height:.6rem; accent-color:var(--fg); }
.find { display:flex; gap:.4rem; margin:.6rem 0; }
.find input { flex:1; min-width:0; min-height:44px; font:inherit; padding:0 .5rem;
  border:2px solid var(--line); border-radius:6px; background:var(--bg); color:var(--fg); }
.empty { color:var(--soft); }
"""

# Copy without the Clipboard API: that API needs HTTPS or localhost, and the
# page is also opened over plain HTTP when developing. execCommand works on both.
JS = """
function cp(b){const i=b.previousElementSibling;i.focus();i.select();i.setSelectionRange(0,9999);
let ok=false;try{ok=document.execCommand('copy')}catch(e){}
b.textContent=ok?'Gekopieerd':'Selecteer en kopieer';}
"""


def same_origin(req, sess=None):
    """Refuse a POST that another web page made the browser send. There are no
    logins here, so without this any site open on the phone could post a form
    to this address and change the list."""
    if req.method != "POST":
        return None
    # Behind `tailscale serve` the browser's host may arrive as X-Forwarded-Host.
    # Only the proxy can set it: the container listens on 127.0.0.1, and a form
    # posted by another site cannot add headers.
    host = req.headers.get("x-forwarded-host") or req.headers.get("host", "")
    src = req.headers.get("origin") or req.headers.get("referer") or ""
    if not host or urlsplit(src).netloc != host:
        return Response("Geweigerd: verzoek kwam niet van deze pagina.", status_code=403)
    return None


app = FastHTML(default_hdrs=False, canonical=False, secret_key=secrets.token_hex(16),
               before=Beforeware(same_origin),
               hdrs=(Meta(name="viewport", content="width=device-width, initial-scale=1"),
                     # Home-screen app: own icon, opens without the browser bar.
                     Link(rel="manifest", href="/manifest.webmanifest"),
                     Link(rel="apple-touch-icon", href="/icon-180.png"),
                     Meta(name="apple-mobile-web-app-capable", content="yes"),
                     Meta(name="mobile-web-app-capable", content="yes"),
                     Meta(name="apple-mobile-web-app-title", content="Consume"),
                     Meta(name="theme-color", content="#ffffff"),
                     Style(CSS), Script(JS)))

ICONS = Path(__file__).resolve().parent / "icons"
MANIFEST = {
    "name": "Consumelijst", "short_name": "Consume", "lang": "nl",
    "start_url": "/", "scope": "/", "display": "standalone",
    "background_color": "#ffffff", "theme_color": "#ffffff",
    "icons": [{"src": f"/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png"} for n in (180, 512)],
}


@app.get("/manifest.webmanifest")
def manifest():
    return JSONResponse(MANIFEST, media_type="application/manifest+json")


@app.get("/icon-{size}.png")
def icon(size: int):
    if size not in (180, 512):
        return Response(status_code=404)
    return FileResponse(ICONS / f"icon-{size}.png", media_type="image/png")


def db() -> sqlite3.Connection:
    return connect()


# --- links -----------------------------------------------------------------

def _label(url: str) -> str:
    host = urlsplit(url).netloc.removeprefix("www.")
    if "youtube" in host or host == "youtu.be":
        return "YouTube"
    if host == "read.readwise.io":
        return "Reader"
    if host == "share.snipd.com":
        return "Snipd"
    return host or "Openen"


def _obsidian(vault: str, path: str) -> str:
    return f"obsidian://open?vault={quote(vault)}&file={quote(path.removesuffix('.md'))}"


def copy_box(value: str):
    return Div(Input(value=value, readonly=True, aria_label="tekst om te kopiëren"),
               Button("Kopieer", type="button", onclick="cp(this)"), cls="copy")


def open_links(r):
    """Every way to open the item, best first. A podcast without a Snipd link
    gets its title to copy, so it can be found with Snipd's search."""
    links = []
    for col in ("snipd_url", "reader_url", "url"):
        if r[col]:
            links.append(A(f"{_label(r[col])} ↗", href=r[col], cls="btn", target="_blank",
                           rel="noopener"))
    fname = r["file_name"] or ""
    if fname.startswith("Hopswiki:"):
        links.append(A("Hopswiki ↗", href=_obsidian("Hopswiki", fname.split(":", 1)[1].strip()),
                       cls="btn"))
        fname = ""
    if not links and not fname and r["note_path"]:
        # The note IS the item: a report written into the vault.
        links.append(A("Braincave ↗", href=_obsidian("Braincave", r["note_path"]), cls="btn"))
    out = [Div(*links, cls="row")] if links else []
    if fname:
        out.append(copy_box(Path(fname).name if "/" in fname else fname))
    if r["media_type"] == "listen" and not r["snipd_url"]:
        out.append(copy_box(r["title"]))
    return out


# --- one item --------------------------------------------------------------

def _post(iid: int, action: str, back: str, *children, **kw):
    return Form(*children, Input(type="hidden", name="back", value=back),
                method="post", action=f"/item/{iid}/{action}", **kw)


def meta_line(r) -> str:
    bits = [r["author"], r["source"]]
    if r["auto_rating"]:
        bits.append(f"AI {r['auto_rating']}")
    if r["rang"]:
        bits.append(f"rang {r['rang']}")
    bits += json.loads(r["goals"] or "[]")
    if r["lane"]:
        bits.append(r["lane"])
    if r["revisit"]:
        bits.append("🔁 opnieuw")
    return " · ".join(b for b in bits if b)


def ear_line(r):
    """Listen or read, and why: decided by the box's classifier or by him."""
    if r["media_type"] != "article" or r["by_ear"] is None:
        return None
    txt = "🎧 Voorlezen" if r["by_ear"] else "👁 Zelf lezen"
    if r["by_ear"] and not r["reader_url"]:
        txt += " (nog niet in Reader)"
    if r["by_ear_by"] == "jelle":
        txt += " · jouw keuze"
    elif r["by_ear_why"]:
        txt += f" · {r['by_ear_why']}"
    return P(txt, cls="meta ear")


def ear_buttons(r, back: str):
    """His own choice wins over the classifier. Tapping the chosen one again
    clears it, so the classifier judges it again tonight."""
    def btn(val: int, label: str):
        on = r["by_ear"] == val and r["by_ear_by"] == "jelle"
        return Button(label, name="ear", value="" if on else str(val),
                      cls="on" if on else "", aria_pressed=str(on).lower())
    return Div(Span("Oor of oog", cls="meta"),
               _post(r["id"], "ear", back, btn(1, "🎧 Voorlezen"), btn(0, "👁 Zelf lezen")),
               cls="row")


def card(r, back: str, stale: str | None = None):
    iid = r["id"]
    parts = [Header(H2(r["title"])), P(meta_line(r), cls="meta"), ear_line(r)]
    if r["landing"]:
        parts.append(P(f"→ {r['landing']}", cls="landing"))
    parts += open_links(r)

    if stale:  # not on this quarter: carry it or drop it
        parts.append(Div(_post(iid, "carry", back,
                               Input(type="hidden", name="quarter", value=stale),
                               Button(f"Naar {stale}")), cls="row"))
    elif r["on_hold_since"]:
        parts += progress_line(r)
        parts.append(P(f"On hold sinds {nl_date(r['on_hold_since'])}", cls="meta"))
        parts.append(Div(_post(iid, "carry", back,
                               Input(type="hidden", name="quarter", value=cl.current_quarter()),
                               Button("Verder lezen")), cls="row"))
    elif r["status"] == "dropped":
        parts.append(P(f"Gevallen {r['dropped_at'] or ''}: {r['drop_code'] or '—'}"
                       + (f" — {r['drop_text']}" if r["drop_text"] else ""), cls="meta"))
        parts.append(Div(_post(iid, "status", back, Button("Terugzetten", name="status",
                                                           value="todo")), cls="row"))
        return Article(*parts, id=f"i{iid}")
    else:
        if r["deadline"]:
            parts.append(deadline_line(r))
        if r["media_type"] in cl.PAGED:
            parts += book_progress(r, back)
        parts.append(Div(_post(iid, "status", back, *[
            Button(lbl, name="status", value=s, cls="on" if r["status"] == s else "")
            for s, lbl in STATUS_LABEL.items()]),
            _post(iid, "hold", back, Button("On hold"))
            if r["media_type"] == "book" and r["status"] != "done" else None, cls="row"))

    work = r["media_type"] == "work"
    if not stale and not work:  # his verdict tunes the rating prompts; work isn't rated
        parts.append(Div(Span("Mijn oordeel", cls="meta"), _post(iid, "rating", back, *[
            Button(t, name="tier", value="" if r["my_rating"] == t else t,
                   cls="on" if r["my_rating"] == t else "",
                   aria_pressed=str(r["my_rating"] == t).lower())
            for t in cl.TIERS]), cls="row"))
    # Depth changes rarely, so it sits under "Meer" with the drop form.
    more = [] if work else [Div(Span("Diepte", cls="meta"), _post(iid, "stage", back, *[
                Button(s, name="stage", value=s, cls="on" if r["stage"] == s else "")
                for s in cl.STAGES]), cls="row")]
    if r["deadline"] and r["status"] != "done":
        # Done, a new deadline, or off the list: the three ways out of a deadline.
        parts.append(Div(_post(iid, "deadline", back,
                               Input(name="deadline", type="date", value=r["deadline"] or "",
                                     aria_label="nieuwe deadline", required=True),
                               Button("Deadline verzetten")), cls="row"))
    more += [_post(iid, "drop", back,
                  # No reason chosen beforehand: a drop must be a decision, not a
                  # mis-tap on the button with the first reason already filled in.
                  Select(Option("kies een reden…", value="", selected=True, disabled=True),
                         *[Option(c, value=c) for c in cl.DROP_CODES], name="code",
                         aria_label="reden", required=True),
                  Input(name="text", placeholder="toelichting (mag leeg)"),
                  Button("Laten vallen"))]
    if r["media_type"] in cl.PAGED:
        more.append(_post(iid, "pages", back,
                          Input(name="pages", type="number", inputmode="numeric", min="1",
                                value=r["pages_total"] or "", placeholder="aantal pagina's",
                                aria_label="aantal pagina's"),
                          Button("Pagina's bewaren")))
    if r["media_type"] == "article":
        more.append(ear_buttons(r, back))
    if r["media_type"] == "listen":
        more.append(_post(iid, "snipd", back,
                          Input(name="url", value=r["snipd_url"] or "",
                                placeholder="https://share.snipd.com/episode/…"),
                          Button("Snipd-link bewaren")))
    parts.append(Details(Summary("Meer"), *more))
    return Article(*parts, id=f"i{iid}")


def nl_date(iso: str) -> str:
    d = _dt.date.fromisoformat(iso)
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}"


def deadline_line(r):
    days = (_dt.date.fromisoformat(r["deadline"]) - _dt.date.today()).days
    if r["status"] == "done":
        return P(f"Deadline was {nl_date(r['deadline'])}", cls="meta")
    if days < 0:
        return P(f"Te laat sinds {nl_date(r['deadline'])} — klaar, verzetten of laten vallen",
                 cls="late")
    when = {0: "vandaag", 1: "morgen"}.get(days, f"over {days} dagen")
    return P(f"Deadline {nl_date(r['deadline'])} ({when})", cls="late" if days <= 1 else "meta")


def work_warning(w):
    """On every tab, so a deadline is never out of sight."""
    bits = ([f"{w['work_late']} te laat"] if w["work_late"] else []) + \
           ([f"{w['work_soon']} deze week"] if w["work_soon"] else [])
    if not bits:
        return None
    return P(A(f"Werk: {' · '.join(bits)}", href="/?m=work"),
             cls="wip over" if w["work_late"] else "wip")


def _tree_count(node) -> int:
    return len(node["files"]) + sum(_tree_count(n) for n in node["dirs"].values())


def _file_name(f) -> str:
    return (f["location"] or f["title"]).rsplit("/", 1)[-1]


def toread_tree_nodes(node) -> list:
    """Folders (collapsed) then files, in the order they sit in ToRead; a radio per file."""
    out = [Details(Summary(f"{name} ({_tree_count(sub)})"), *toread_tree_nodes(sub), cls="tr-dir")
           for name, sub in sorted(node["dirs"].items(), key=lambda kv: kv[0].lower())]
    out += [Label(Input(type="radio", name="item_id", value=f["id"]),
                  f" {_file_name(f)}" + (f" ({f['pages']} p.)" if f["pages"] else ""),
                  cls="tr-file")
            for f in sorted(node["files"], key=lambda f: _file_name(f).lower())]
    return out


def add_work_form(files) -> list:
    """Work reading is added by hand only (decided 2026-10-24), always with a deadline.
    The ToRead files are shown as the folders they sit in."""
    tree = Details(Summary(f"Of kies een bestand uit ToRead ({len(files)})"),
                   Label(Input(type="radio", name="item_id", value="", checked=True),
                         " geen bestand (titel hierboven)", cls="tr-file"),
                   *toread_tree_nodes(cl.toread_tree(files)), cls="tr-tree")
    return [H2("Werkdocument toevoegen", cls="section"),
            Form(Input(name="title", placeholder="titel (leeg = naam van het bestand)",
                       aria_label="titel"),
                 tree,
                 Label("Deadline", Input(name="deadline", type="date", required=True)),
                 Input(name="pages", type="number", inputmode="numeric", min="1",
                       placeholder="aantal pagina's (mag leeg)", aria_label="aantal pagina's"),
                 Input(name="url", type="url", placeholder="link (mag leeg)", aria_label="link"),
                 Button("Toevoegen"), method="post", action="/work/add", cls="addwork")]


def progress_line(r) -> list:
    """Where he is in a book."""
    page, total = r["page_current"] or 0, r["pages_total"]
    if total:
        txt = f"p. {page} / {total} · {round(100 * page / total)}%"
        return [P(txt, cls="meta"), Progress(value=str(page), max=str(total))]
    return [P(f"p. {page}" + (" · aantal pagina's onbekend (zie Meer)"), cls="meta")]


def book_progress(r, back: str) -> list:
    """Where he is in a book, and one field to move the bookmark."""
    iid, page, total = r["id"], r["page_current"] or 0, r["pages_total"]
    out = progress_line(r)
    out.append(Div(_post(iid, "page", back,
                         Input(name="page", type="number", inputmode="numeric", min="0",
                               max=str(total) if total else None, value=str(page),
                               aria_label="pagina"),
                         Button("Bladwijzer"), cls="page"), cls="row"))
    return out


def find_books(zoek: str, results, q: str) -> list:
    """Add a book he owns (decided 2026-10-24). Books have their own cap, so
    nothing makes way for one; see find_items for the other media."""
    out = [H2("Boek toevoegen", cls="section"),
           Form(Input(name="zoek", value=zoek, placeholder="titel of auteur", type="search",
                      aria_label="zoek een boek"),
                Input(type="hidden", name="m", value="book"), Input(type="hidden", name="q", value=q),
                Input(type="hidden", name="show", value="add"),
                Button("Zoek"), method="get", action="/", cls="find")]
    if zoek and not results:
        out.append(P("Geen boek gevonden in LibraryThing of ToRead.", cls="meta"))
    for b in results:
        bits = [b["author"], "LibraryThing" if b["source"] == "librarything" else "ToRead",
                f"{b['pages']} p." if b["pages"] else None, "gelezen" if b["consumed"] else None]
        out.append(Article(Header(H2(b["title"])), P(" · ".join(x for x in bits if x), cls="meta"),
                           Form(Input(type="hidden", name="item_id", value=b["id"]),
                                Input(type="hidden", name="q", value=q),
                                Button(f"Op de lijst voor {q}"),
                                method="post", action="/book/add")))
    return out


ADD_LABEL = {"article": ("Artikel toevoegen", "Geen artikel gevonden in Readwise, ToRead of Hopswiki."),
             "watch": ("Video toevoegen", "Geen video gevonden in Watch Later of Readwise."),
             "listen": ("Aflevering toevoegen", "Geen aflevering gevonden in je podcastfeeds of Snipd.")}
SOURCE_LABEL = {"youtube-wl": "Watch Later", "youtube-course": "cursus",
                "youtube-link": "YouTube-link", "podcast-opml": "podcastfeed",
                "readwise": "Readwise", "toread": "ToRead", "hopswiki": "Hopswiki"}
DONE_LABEL = {"article": "gelezen", "watch": "gezien", "listen": "geluisterd"}


# Media whose catalogue the box can refresh on request: the YouTube playlist and
# Readwise Reader. Podcast episodes come from feeds the Mac fetches at night.
REFRESHABLE = ("watch", "article")


def _hhmm(iso: str) -> str:
    return _dt.datetime.fromisoformat(iso).astimezone().strftime("%H:%M")


def refresh_line(st: dict, m: str, q: str, zoek: str) -> list:
    """How fresh the catalogue is, and a button to refresh it now. While the box
    has a request open the page reloads itself, so the new items just appear."""
    if st["stuck"]:
        txt, cls = "Verversen wacht al minuten: de box-job catalogue-refresh draait niet.", "late"
    elif st["pending"]:
        txt, cls = "Playlist en Reader worden ververst… de pagina laadt zo vanzelf opnieuw.", "late"
    elif st["done_at"]:
        txt = f"Catalogus ververst om {_hhmm(st['done_at'])}: {st['result'] or ''}"
        cls = "meta" if st["ok"] else "late"
    else:
        txt, cls = "Catalogus nog niet ververst sinds de nacht.", "meta"
    out = [P(txt, cls=cls)]
    if not st["pending"] or st["stuck"]:
        out.append(Form(Input(type="hidden", name="m", value=m), Input(type="hidden", name="q", value=q),
                        Input(type="hidden", name="zoek", value=zoek),
                        Input(type="hidden", name="force", value="1"),
                        Button("Nu verversen"), method="post", action="/find", cls="row"))
    elif not st["stuck"]:
        out.append(Script("setTimeout(()=>location.reload(),5000)"))
    return out


def find_items(m: str, zoek: str, results, q: str, st: dict | None = None,
               vid: str | None = None, listed=None) -> list:
    """Add an article, video or podcast from the catalogue (Jelle, 2026-11-12).
    Over the cap, an item the advice chose makes way (see cl.make_room). For
    video and articles a search first asks the box to refresh the catalogue,
    because what he adds is mostly what he just saved. On Kijken a YouTube link
    works too (2026-12-27): `vid` is its video, `listed` its row when on the list."""
    title, none = ADD_LABEL[m]
    hint = "titel, kanaal of YouTube-link" if m == "watch" else "titel, kanaal of auteur"
    out = [H2(title, cls="section"),
           Form(Input(name="zoek", value=zoek, placeholder=hint, type="search",
                      aria_label=title.lower()),
                Input(type="hidden", name="m", value=m), Input(type="hidden", name="q", value=q),
                Input(type="hidden", name="show", value="add"),
                Button("Zoek"), method="post" if st else "get", action="/find" if st else "/",
                cls="find")]
    if st:
        out += refresh_line(st, m, q, zoek)
    if listed:
        out.append(P(f"Staat al op je lijst: „{listed['title']}”.", cls="meta"))
    elif vid and not results:
        # Why a lookup failed is the box's to say, in the refresh line above.
        busy = st["pending"] and not st["stuck"] and st["video_id"] == vid
        out.append(P("Deze video wordt opgezocht op YouTube." if busy else
                     "Deze video staat niet in de catalogus.", cls="meta"))
    elif zoek and not results:
        out.append(P(none + (" Net bewaard? Wacht op het verversen." if st and st["pending"] else ""),
                     cls="meta"))
    elif results:
        out.append(P("Boven de grens gaat er een advies-item af dat je nog niet bent begonnen.",
                     cls="meta"))
    for r in results:
        bits = [r["author"], SOURCE_LABEL.get(r["source"], r["source"]),
                f"AI {r['ai_tier']}" if r["ai_tier"] else None,
                DONE_LABEL[m] if r["consumed"] else None]
        out.append(Article(Header(H2(r["title"] or r["id"])),
                           P(" · ".join(x for x in bits if x), cls="meta"),
                           Form(Input(type="hidden", name="item_id", value=r["id"]),
                                Input(type="hidden", name="m", value=m),
                                Input(type="hidden", name="q", value=q),
                                Button(f"Op de lijst voor {q}"),
                                method="post", action="/item/add")))
    return out


def made_way(r, back: str):
    """The advice item that left so a hand-added one fits, with a way back.
    The add redirects here, not to the new item, so this is never missed."""
    added = (r["drop_text"] or "").removeprefix("plaats gemaakt voor: ")
    return Article(P(f"„{added}” staat erop; om plaats te maken ging eraf: {r['title']}",
                     cls="late"),
                   Div(_post(r["id"], "status", back, Button("Terugzetten", name="status",
                                                              value="todo")), cls="row"),
                   cls="notice", id="weg")


# --- pages -----------------------------------------------------------------

def _qs(**kw) -> str:
    return urlencode({k: v for k, v in kw.items() if v})


@app.get("/")
def index(q: str = "", m: str = "listen", show: str = "open", zoek: str = "", weg: int = 0,
          oor: int = 0):
    now = cl.current_quarter()
    q = q if len(q) == 7 and q[4:6] == "-Q" else now
    m = "prive" if m == "hoggle" else m  # the tab's name until 2026-12-01; old bookmarks
    m = m if m in cl.TABS else "listen"
    # Privé has no add form: its items come from Hoggle or from Braincave.
    shows = [k for k in SHOW_LABEL if k != "add" or m in cl.MEDIA]
    show = show if show in shows else "open"
    add = show == "add"
    oor = 1 if oor and m == "article" else 0
    back = _qs(q=q, m=m, show=show, oor=oor or None)
    with closing(db()) as conn:
        items = [] if add else cl.list_items(conn, q, m, show, by_ear=bool(oor))
        by_ear_nav = m == "article" and not add
        n_ear = len(cl.list_items(conn, q, m, show, by_ear=True)) if by_ear_nav else 0
        n = cl.counts(conn, q, "open" if add else show)
        w = cl.wip(conn)
        stale = cl.stale_open(conn, q, m, by_ear=bool(oor)) if show == "open" and q == now else []
        held = cl.on_hold(conn) if m == "book" and show == "open" and q == now else []
        found, vid, listed = [], None, None
        if zoek.strip() and add:
            vid = cl.youtube_id(zoek) if m == "watch" else None
            if vid:
                listed = cl.open_video(conn, vid)
                found = [] if listed else cl.find_video(conn, vid)
            elif m == "book":
                found = cl.search_books(conn, zoek)
            elif m in cl.HAND_MEDIA:
                found = cl.search_items(conn, m, zoek)
        st = cl.refresh_state(conn) if m in REFRESHABLE and add else None
        gone = cl.get(conn, weg) if weg else None
        gone = gone if gone and gone["status"] == "dropped" else None
        files = cl.toread_files(conn) if m == "work" and add else []

    wip_txt = (f"Open: {w['open']} ({w['this_quarter']} dit kwartaal, "
               f"{w['open'] - w['this_quarter']} uit eerdere) · grens {w['cap']} "
               f"({w['done_in_window']} klaar in 90 dagen)")
    if w["over_cap"]:
        wip_txt += " — eerst iets afmaken of laten vallen"
    body = [
        Header(H1(f"Consumelijst {q}"),
               P(wip_txt, cls="wip over" if w["over_cap"] else "wip"),
               work_warning(w) if m != "work" else None,
               # Work reading runs on deadlines, not quarters.
               None if m == "work" else Nav(A(f"← {cl.shift_quarter(q, -1)}", href="/?" + _qs(q=cl.shift_quarter(q, -1), m=m, show=show)),
                   *([A("nu", href="/?" + _qs(m=m, show=show))] if q != now else []),
                   A(f"{cl.shift_quarter(q, 1)} →", href="/?" + _qs(q=cl.shift_quarter(q, 1), m=m, show=show)))),
        Nav(*[A(f"{MEDIA_LABEL[k]} ({n[k]})", href="/?" + _qs(q=q, m=k, show=show),
                cls="on" if k == m else "") for k in cl.TABS]),
        Nav(*[A(SHOW_LABEL[k], href="/?" + _qs(q=q, m=m, show=k), cls="on" if k == show else "")
              for k in shows]),
    ]
    if by_ear_nav:
        # On the bike he wants only what works by ear (Jelle, 2026-11-18).
        body.append(Nav(A("Alles", href="/?" + _qs(q=q, m=m, show=show), cls="" if oor else "on"),
                        A(f"🎧 Voorlezen ({n_ear})", href="/?" + _qs(q=q, m=m, show=show, oor=1),
                          cls="on" if oor else "")))
    if m == "book":
        over = w["books_over_cap"]
        body.append(P(f"Boeken open: {w['books_open']} · grens {w['book_cap']}"
                      + (" — eerst een boek afmaken, on hold zetten of laten vallen" if over else ""),
                      cls="wip over" if over else "wip"))
    if gone:
        body.append(made_way(gone, back))
    if not add:
        body += [card(r, back) for r in items] or [P("Niets hier.", cls="empty")]
    elif m == "book":
        body += find_books(zoek, found, q)
    elif m == "work":
        body += add_work_form(files)
    else:
        body += find_items(m, zoek, found, q, st, vid, listed)
    if stale:
        body.append(H2(f"Open uit eerdere kwartalen ({len(stale)})", cls="section"))
        body.append(P("Meenemen naar dit kwartaal, of laten vallen.", cls="meta"))
        body += [card(r, back, stale=q) for r in stale]
    if held:
        body.append(H2(f"On hold ({len(held)})", cls="section"))
        body.append(P("Telt niet mee voor de grens.", cls="meta"))
        body += [card(r, back) for r in held]
    return Title(f"Consumelijst {q}"), Main(*body)


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


def _back(iid: int, back: str):
    # `back` is our own query string; rebuild it so nothing else gets through.
    p = {k: v[0] for k, v in parse_qs(back).items() if k in ("q", "m", "show", "oor")}
    return RedirectResponse(f"/?{_qs(**p)}#i{iid}", status_code=303)


def _apply(iid: int, back: str, fn, *args):
    try:
        with closing(db()) as conn:
            fn(conn, iid, *args)
    except ValueError as e:
        return Response(f"Niet opgeslagen: {e}", status_code=400)
    return _back(iid, back)


@app.post("/item/{iid}/status")
def post_status(iid: int, status: str, back: str = ""):
    return _apply(iid, back, cl.set_status, status)


@app.post("/item/{iid}/stage")
def post_stage(iid: int, stage: str, back: str = ""):
    return _apply(iid, back, cl.set_stage, stage)


@app.post("/item/{iid}/rating")
def post_rating(iid: int, tier: str = "", back: str = ""):
    return _apply(iid, back, cl.set_my_rating, tier)


@app.post("/item/{iid}/drop")
def post_drop(iid: int, code: str, text: str = "", back: str = ""):
    return _apply(iid, back, cl.drop, code, text)


@app.post("/item/{iid}/page")
def post_page(iid: int, page: int, back: str = ""):
    return _apply(iid, back, cl.set_page, page)


@app.post("/item/{iid}/hold")
def post_hold(iid: int, back: str = ""):
    return _apply(iid, back, cl.hold)


@app.post("/item/{iid}/pages")
def post_pages(iid: int, pages: str = "", back: str = ""):
    return _apply(iid, back, cl.set_pages_total, int(pages) if pages.strip().isdigit() else None)


@app.post("/book/add")
def post_add_book(item_id: str, q: str = ""):
    q = q if len(q) == 7 and q[4:6] == "-Q" else cl.current_quarter()
    try:
        with closing(db()) as conn:
            iid = cl.add_book(conn, item_id, q)
    except ValueError as e:
        return Response(f"Niet opgeslagen: {e}", status_code=400)
    return RedirectResponse(f"/?{_qs(q=q, m='book')}#i{iid}", status_code=303)


@app.post("/find")
def post_find(m: str, q: str = "", zoek: str = "", force: str = ""):
    """A search on a refreshable tab: ask the box for fresh items (unless it just
    refreshed), then show the results of what is there now. A YouTube link asks
    for that one video, and asks nothing when the video is known already, unless
    he forces a refresh (then an ordinary one)."""
    if m in REFRESHABLE:
        vid = cl.youtube_id(zoek) if m == "watch" else None
        with closing(db()) as conn:
            known = vid and (cl.open_video(conn, vid) or cl.find_video(conn, vid))
            if force or not known:
                cl.request_refresh(conn, force=bool(force), video_id=None if known else vid)
    return RedirectResponse(f"/?{_qs(q=q, m=m, show='add', zoek=zoek.strip())}", status_code=303)


@app.post("/item/add")
def post_add_item(item_id: str, m: str, q: str = ""):
    q = q if len(q) == 7 and q[4:6] == "-Q" else cl.current_quarter()
    try:
        with closing(db()) as conn:
            iid, gone = cl.add_item(conn, item_id, m, q)
    except ValueError as e:
        return Response(f"Niet opgeslagen: {e}", status_code=400)
    if gone:
        return RedirectResponse(f"/?{_qs(q=q, m=m, weg=gone['id'])}#weg", status_code=303)
    return RedirectResponse(f"/?{_qs(q=q, m=m)}#i{iid}", status_code=303)


@app.post("/item/{iid}/deadline")
def post_deadline(iid: int, deadline: str, back: str = ""):
    return _apply(iid, back, cl.set_deadline, deadline)


@app.post("/work/add")
def post_add_work(deadline: str, title: str = "", item_id: str = "", pages: str = "",
                  url: str = ""):
    try:
        with closing(db()) as conn:
            iid = cl.add_work(conn, title, deadline, int(pages) if pages.strip().isdigit() else None,
                              url, item_id)
    except ValueError as e:
        return Response(f"Niet opgeslagen: {e}", status_code=400)
    return RedirectResponse(f"/?m=work#i{iid}", status_code=303)


@app.post("/item/{iid}/carry")
def post_carry(iid: int, quarter: str, back: str = ""):
    return _apply(iid, back, cl.carry, quarter)


@app.post("/item/{iid}/ear")
def post_ear(iid: int, ear: str = "", back: str = ""):
    val = {"1": 1, "0": 0, "": None}.get(ear.strip())
    if val is None and ear.strip():
        return Response("Niet opgeslagen: kies voorlezen of zelf lezen", status_code=400)
    return _apply(iid, back, cl.set_by_ear, val, "", "jelle")


@app.post("/item/{iid}/snipd")
def post_snipd(iid: int, url: str = "", back: str = ""):
    return _apply(iid, back, cl.set_snipd_url, url)


if __name__ == "__main__":
    with closing(connect()) as c:
        init_schema(c)
    print(f"database: {db_path()}")
    serve(appname="__main__", host=os.environ.get("HOST", "127.0.0.1"),
          port=int(os.environ.get("PORT", "8765")), reload=False)
