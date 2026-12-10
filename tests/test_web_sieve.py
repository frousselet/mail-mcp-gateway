"""Turning server-side filters on for a mailbox, in the web UI."""

from __future__ import annotations

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import FormClient
from fake_sieve import FakeSieveServer, FakeSieveState, closed_port
from test_web_onboarding import _mailbox_form, _new_connector

from mail_mcp import server, smtp_client, ui, web

USER_ID = "usr_sieve_form"


@pytest.fixture
async def client(monkeypatch):
    monkeypatch.setattr(web, "_uid", lambda request: USER_ID)
    async with LifespanManager(web.build_app()) as manager, FormClient(
        transport=httpx.ASGITransport(app=manager.app),
        base_url="https://gateway.test",
        follow_redirects=False,
    ) as http:
        yield http


@pytest.fixture(autouse=True)
def smtp_ok(monkeypatch):
    async def fake_check(account):
        return {"ok": True, "host": f"{account.smtp_host}:{account.smtp_port}"}

    monkeypatch.setattr(smtp_client, "check", fake_check)


def test_the_form_offers_filters_off_by_default():
    view = {"connection_id": "con_1", "label": "Work", "accounts": [], "calendars": []}
    html = ui.mailbox_form_page(view)
    assert 'id="sieve" name="sieve" value="1">' in html
    assert 'name="sieve_port" type="number"' in html and 'value="4190"' in html
    assert '<option value="starttls" selected>STARTTLS</option>' in html
    assert "None (plain)" not in html.split('id="sieve_security"')[1].split("</select>")[0]


async def test_a_mailbox_with_filters_is_checked_then_saved(client, imap_server):
    state = FakeSieveState(
        username=imap_server.state.username,
        password=imap_server.state.password,
        scripts={"main": "keep;\n"},
        active="main",
    )
    with FakeSieveServer(state) as sieve_server:
        connection_id = await _new_connector(client, "Filters")
        form = {
            **_mailbox_form(imap_server),
            "sieve": "1",
            "sieve_host": sieve_server.host,
            "sieve_port": str(sieve_server.port),
            "sieve_security": "starttls",
        }
        response = await client.post(f"/connections/{connection_id}/mailboxes", data=form)
        assert response.status_code == 303, response.text
    box = server.STORE.get_connection(connection_id).accounts[0]
    assert box.sieve and box.sieve_port == sieve_server.port
    assert "LISTSCRIPTS" in state.commands

    page = await client.get(
        f"/mailboxes/edit?connection_id={connection_id}&account_id={box.account_id}"
    )
    assert 'id="sieve" name="sieve" value="1" checked>' in page.text
    connectors = await client.get("/connectors")
    assert f"{sieve_server.host}:{sieve_server.port} (starttls)" in connectors.text


async def test_filters_without_a_server_stop_the_save(client, imap_server):
    connection_id = await _new_connector(client, "No filters")
    form = {
        **_mailbox_form(imap_server),
        "sieve": "1",
        "sieve_host": "127.0.0.1",
        "sieve_port": str(closed_port()),
    }
    response = await client.post(f"/connections/{connection_id}/mailboxes", data=form)
    assert response.status_code == 400
    assert "Filters (ManageSieve): Cannot reach the ManageSieve server" in response.text
    assert "Turn server-side filters off to save the mailbox without them." in response.text
    assert server.STORE.get_connection(connection_id).accounts == []


async def _with_filters(client, imap_server, sieve_server) -> tuple[str, str]:
    connection_id = await _new_connector(client, "Filters page")
    form = {
        **_mailbox_form(imap_server),
        "sieve": "1",
        "sieve_host": sieve_server.host,
        "sieve_port": str(sieve_server.port),
    }
    response = await client.post(f"/connections/{connection_id}/mailboxes", data=form)
    assert response.status_code == 303, response.text
    return connection_id, server.STORE.get_connection(connection_id).accounts[0].account_id


async def test_the_filters_page_shows_every_script(client, imap_server):
    state = FakeSieveState(
        username=imap_server.state.username,
        password=imap_server.state.password,
        scripts={
            "old": 'if header :contains "subject" "<b>sale</b>" { fileinto "Promos"; }\n',
            "main": 'require ["fileinto"];\nfileinto "Newsletters";\n',
        },
        active="main",
    )
    with FakeSieveServer(state) as sieve_server:
        connection_id, account_id = await _with_filters(client, imap_server, sieve_server)
        query = f"connection_id={connection_id}&account_id={account_id}"
        page = await client.get(f"/mailboxes/filters?{query}")
    assert page.status_code == 200
    html = page.text
    assert "<h1>Filters</h1>" in html
    assert f"{sieve_server.host}:{sieve_server.port}" in html and "Fake Pigeonhole" in html
    # The active script first, each with its state, the text escaped.
    assert html.index(">main</h3>") < html.index(">old</h3>")
    assert "Active: it runs" in html and "Not active" in html
    assert "&lt;b&gt;sale&lt;/b&gt;" in html and "<b>sale</b>" not in html
    assert "fileinto imap4flags vacation" in html
    assert not any(c.startswith(("PUTSCRIPT", "SETACTIVE", "DELETESCRIPT")) for c in state.commands)

    connectors = await client.get("/connectors")
    assert f'href="/mailboxes/filters?connection_id={connection_id}&amp;account_id={account_id}"' in (
        connectors.text
    )
    stats = await client.get(f"/mailboxes/stats?{query}")
    assert "/mailboxes/filters?" in stats.text


async def test_the_filters_page_when_off_or_unreachable(client, imap_server):
    connection_id = await _new_connector(client, "No filters page")
    response = await client.post(
        f"/connections/{connection_id}/mailboxes", data=_mailbox_form(imap_server)
    )
    assert response.status_code == 303
    box = server.STORE.get_connection(connection_id).accounts[0]
    query = f"connection_id={connection_id}&account_id={box.account_id}"
    page = await client.get(f"/mailboxes/filters?{query}")
    server_part = page.text.split('id="server"')[1]
    assert "Off. Turn on <strong>Let the agent read and change the filters" in server_part
    assert "/mailboxes/filters?" not in (await client.get("/connectors")).text.split(
        f"c-{connection_id}"
    )[1].split("</article>")[0]

    # Filters turned on, then the server went away.
    box.sieve, box.sieve_host, box.sieve_port = True, "127.0.0.1", closed_port()
    assert await server.STORE.update_account(connection_id, box, owner_id=USER_ID)
    page = await client.get(f"/mailboxes/filters?{query}")
    assert page.status_code == 200
    assert "Cannot reach the ManageSieve server" in page.text


async def test_the_filters_page_is_for_the_owner_only(client, imap_server, monkeypatch):
    connection_id = await _new_connector(client, "Private filters")
    await client.post(f"/connections/{connection_id}/mailboxes", data=_mailbox_form(imap_server))
    box = server.STORE.get_connection(connection_id).accounts[0]
    monkeypatch.setattr(web, "_uid", lambda request: "usr_someone_else")
    page = await client.get(
        f"/mailboxes/filters?connection_id={connection_id}&account_id={box.account_id}"
    )
    assert "That connector no longer exists." in page.text
    assert "<h1>Filters</h1>" not in page.text


# ---------------------------------------------------------------------------
# Rules the gateway runs itself
# ---------------------------------------------------------------------------

RULES = 'require "fileinto";\nif header :contains "subject" "invoice" { fileinto "Bills"; }\n'


def test_the_form_offers_gateway_rules_off_by_default():
    view = {"connection_id": "con_1", "label": "Work", "accounts": [], "calendars": []}
    html = ui.mailbox_form_page(view)
    assert 'id="rules_on" name="rules_on" value="1">' in html
    assert "<span>Apply rules in the gateway</span>" in html


async def _with_rules(client, imap_server) -> tuple[str, str]:
    connection_id = await _new_connector(client, "Rules page")
    form = {**_mailbox_form(imap_server), "rules_on": "1"}
    response = await client.post(f"/connections/{connection_id}/mailboxes", data=form)
    assert response.status_code == 303, response.text
    box = server.STORE.get_connection(connection_id).accounts[0]
    assert box.rules_on and box.rules == ""
    return connection_id, box.account_id


async def test_rules_are_written_on_the_filters_page(client, imap_server):
    connection_id, account_id = await _with_rules(client, imap_server)
    query = f"connection_id={connection_id}&account_id={account_id}"
    connectors = await client.get("/connectors")
    assert f'href="/mailboxes/filters?connection_id={connection_id}&amp;account_id={account_id}"' in (
        connectors.text
    )
    page = await client.get(f"/mailboxes/filters?{query}")
    assert 'action="/mailboxes/rules"' in page.text
    assert "Nothing sorted since the gateway started." in page.text

    ids = {"connection_id": connection_id, "account_id": account_id}
    tried = await client.post("/mailboxes/rules", data={**ids, "rules": RULES, "do": "preview"})
    assert tried.status_code == 200
    assert "Result of the try" in tried.text  # it runs in the background, on the whole inbox
    assert "Try on the whole inbox</button>" in tried.text
    await server.WATCHER._trial_tasks[account_id]
    part = await client.get(f"/mailboxes/rules/trial?{query}")
    assert part.status_code == 200 and "data-refresh" not in part.text  # done
    assert "Tried on 3 messages" in part.text and "The rules would act on 2 of them." in part.text
    assert "moved to Bills" in part.text and "no folder Bills" in part.text
    assert server.STORE.get_connection(connection_id).accounts[0].rules == ""
    elsewhere = await client.get(f"/mailboxes/rules/trial?connection_id={connection_id}&account_id=nope")
    assert elsewhere.status_code == 404

    saved = await client.post("/mailboxes/rules", data={**ids, "rules": RULES, "do": "save"})
    assert saved.status_code == 303
    assert server.STORE.get_connection(connection_id).accounts[0].rules == RULES
    page = await client.get(saved.headers["location"])
    # Saved rules open in the form: a card with the condition and the folder.
    assert "Rules saved." in page.text
    assert 'name="mode" value="form"' in page.text
    assert 'value="invoice"' in page.text and 'value="Bills"' in page.text

    # Editing the mailbox keeps the rules.
    form = {**_mailbox_form(imap_server), "rules_on": "1", **ids}
    form.pop("secret", None)
    response = await client.post("/mailboxes/update", data=form)
    assert response.status_code == 303, response.text
    assert server.STORE.get_connection(connection_id).accounts[0].rules == RULES


async def test_rules_that_cannot_run_are_not_saved(client, imap_server):
    connection_id, account_id = await _with_rules(client, imap_server)
    ids = {"connection_id": connection_id, "account_id": account_id}
    response = await client.post(
        "/mailboxes/rules", data={**ids, "rules": 'redirect "x@evil.test";', "do": "save"}
    )
    assert response.status_code == 400
    assert "Not saved. Line 1: the gateway does not run redirect" in response.text
    # What was typed stays in the box.
    assert "redirect &quot;x@evil.test&quot;;" in response.text
    assert server.STORE.get_connection(connection_id).accounts[0].rules == ""


async def test_rules_need_the_setting_on(client, imap_server):
    connection_id = await _new_connector(client, "Rules off")
    await client.post(f"/connections/{connection_id}/mailboxes", data=_mailbox_form(imap_server))
    box = server.STORE.get_connection(connection_id).accounts[0]
    ids = {"connection_id": connection_id, "account_id": box.account_id}
    page = await client.get(
        f"/mailboxes/filters?connection_id={connection_id}&account_id={box.account_id}"
    )
    assert "Off. Turn on <strong>Apply rules in the gateway</strong>" in page.text
    response = await client.post("/mailboxes/rules", data={**ids, "rules": RULES})
    assert response.status_code == 400
    assert server.STORE.get_connection(connection_id).accounts[0].rules == ""


async def test_rules_are_for_the_owner_only(client, imap_server, monkeypatch):
    connection_id, account_id = await _with_rules(client, imap_server)
    monkeypatch.setattr(web, "_uid", lambda request: "usr_someone_else")
    response = await client.post(
        "/mailboxes/rules",
        data={"connection_id": connection_id, "account_id": account_id, "rules": RULES},
    )
    assert "That connector no longer exists." in response.text
    assert server.STORE.get_connection(connection_id).accounts[0].rules == ""


# ---------------------------------------------------------------------------
# Rules as a form
# ---------------------------------------------------------------------------

FORM_RULE = {
    "mode": "form",
    "requires": "",
    "head": "",
    "tail": "",
    "item": "i0",
    "i0.kind": "rule",
    "i0.name": "Bills",
    "i0.match": "all",
    "i0.cond": "c0",
    "i0.c0.field": "subject",
    "i0.c0.op": "contains",
    "i0.c0.value": "invoice",
    "i0.act": "a0",
    "i0.a0.kind": "move",
    "i0.a0.value": "Bills",
}
FORM_SCRIPT = (
    'require "fileinto";\n\n# rule:[Bills]\n'
    'if header :contains "subject" "invoice" {\n    fileinto "Bills";\n}\n'
)


async def test_rules_are_saved_from_the_form(client, imap_server):
    connection_id, account_id = await _with_rules(client, imap_server)
    ids = {"connection_id": connection_id, "account_id": account_id}
    page = await client.get(f"/mailboxes/filters?connection_id={connection_id}&account_id={account_id}")
    assert "data-rule-sheet" in page.text and "No rule yet." in page.text
    # The folders of the mailbox are offered.
    assert '<datalist id="folders-gateway"><option value="' in page.text

    saved = await client.post("/mailboxes/rules", data={**ids, **FORM_RULE, "do": "save"})
    assert saved.status_code == 303, saved.text
    assert server.STORE.get_connection(connection_id).accounts[0].rules == FORM_SCRIPT

    # The same rules as Sieve text, and back to the form.
    text = await client.post("/mailboxes/rules", data={**ids, **FORM_RULE, "do": "text"})
    assert 'name="mode" value="text"' in text.text
    assert "fileinto &quot;Bills&quot;;" in text.text
    back = await client.post(
        "/mailboxes/rules", data={**ids, "mode": "text", "rules": FORM_SCRIPT, "do": "form"}
    )
    assert 'name="mode" value="form"' in back.text and 'value="invoice"' in back.text


LIST_SCRIPT = (
    'require ["fileinto", "imap4flags"];\n\n'
    "# Newsletters: straight to Trash\n"
    'if address :is "from" ["news@a.example", "news@b.example"] {\n'
    '    addflag "\\\\Seen";\n'
    '    fileinto "Trash";\n'
    "    stop;\n"
    '} elsif header :comparator "i;octet" :contains "subject" "X" {\n'
    '    fileinto :create "X";\n'
    "} else {\n"
    "    keep;\n"
    "}\n"
)


async def test_every_part_of_the_rules_opens_as_a_card(client, imap_server):
    connection_id, account_id = await _with_rules(client, imap_server)
    ids = {"connection_id": connection_id, "account_id": account_id}
    page = await client.post(
        "/mailboxes/rules", data={**ids, "mode": "text", "rules": LIST_SCRIPT, "do": "form"}
    )
    assert 'name="mode" value="form"' in page.text and "rule-raw" not in page.text
    assert f'<input type="hidden" name="account_id" value="{account_id}">' in page.text
    # Each sender in its own box, the comment above the rule in its own.
    assert 'name="i0.c0.value" class="cond-value" dir="auto" value="news@a.example"' in page.text
    assert 'name="i0.c0.value" class="cond-value" dir="auto" value="news@b.example"' in page.text
    assert ">Newsletters: straight to Trash</textarea>" in page.text
    # The elsif and the else are branches; what the form does not know stays as Sieve.
    assert 'data-key="i0.b0" data-kind="elsif"' in page.text
    assert 'data-key="i0.b1" data-kind="else"' in page.text
    assert "header :comparator &quot;i;octet&quot; :contains &quot;subject&quot; &quot;X&quot;" in page.text
    assert "fileinto :create &quot;X&quot;;</textarea>" in page.text

    form = {
        **ids, **FORM_RULE, "do": "save", "i0.name": "", "i0.note": "Newsletters: straight to Trash",
        "i0.c0.field": "from", "i0.c0.op": "is", "i0.c0.value": ["news@a.example", "news@b.example"],
        "i0.a0.kind": "read", "i0.act": ["a0", "a1"], "i0.a1.kind": "move", "i0.a1.value": "Trash",
        "i0.stop": "on", "requires": "fileinto imap4flags",
        "i0.branch": ["b0", "b1"], "i0.b0.kind": "elsif", "i0.b0.match": "all",
        "i0.b0.cond": "c0", "i0.b0.c0.field": "sieve",
        "i0.b0.c0.sieve": 'header :comparator "i;octet" :contains "subject" "X"',
        "i0.b0.act": "a0", "i0.b0.a0.kind": "sieve", "i0.b0.a0.sieve": 'fileinto :create "X";',
        "i0.b1.kind": "else", "i0.b1.act": "a0", "i0.b1.a0.kind": "keep",
    }
    saved = await client.post("/mailboxes/rules", data=form)
    assert saved.status_code == 303, saved.text
    assert server.STORE.get_connection(connection_id).accounts[0].rules == LIST_SCRIPT


async def test_an_incomplete_rule_of_the_form_is_not_saved(client, imap_server):
    connection_id, account_id = await _with_rules(client, imap_server)
    ids = {"connection_id": connection_id, "account_id": account_id}
    form = {**ids, **FORM_RULE, "i0.c0.value": "", "i0.name": "Kept name", "do": "save"}
    response = await client.post("/mailboxes/rules", data=form)
    assert response.status_code == 400
    assert "Not saved. Rule 1 has a condition without a value." in response.text
    # The form comes back as it was sent.
    assert 'value="Kept name"' in response.text and 'name="mode" value="form"' in response.text
    assert server.STORE.get_connection(connection_id).accounts[0].rules == ""


async def test_rules_that_are_not_sieve_open_as_text(client, imap_server):
    connection_id, account_id = await _with_rules(client, imap_server)
    ids = {"connection_id": connection_id, "account_id": account_id}
    response = await client.post(
        "/mailboxes/rules", data={**ids, "mode": "text", "rules": "keep", "do": "form"}
    )
    assert response.status_code == 400
    assert "The form cannot open these rules: Line 1: the script ends too early" in response.text
    assert 'name="mode" value="text"' in response.text


async def _with_script(client, imap_server, scripts: dict[str, str], active: str = "main"):
    state = FakeSieveState(
        username=imap_server.state.username,
        password=imap_server.state.password,
        scripts=dict(scripts),
        active=active,
    )
    return state


async def test_a_filter_script_is_changed_in_the_form(client, imap_server):
    vacation = 'require ["vacation"];\nvacation "Away until Monday";\n'
    state = await _with_script(client, imap_server, {"main": vacation})
    with FakeSieveServer(state) as sieve_server:
        connection_id, account_id = await _with_filters(client, imap_server, sieve_server)
        query = f"connection_id={connection_id}&account_id={account_id}"
        filters = await client.get(f"/mailboxes/filters?{query}")
        assert f'href="/mailboxes/filters/script?{query.replace("&", "&amp;")}&amp;name=main"' in (
            filters.text
        )
        page = await client.get(f"/mailboxes/filters/script?{query}&name=main")
        assert page.status_code == 200
        assert "<h1>Filter script main</h1>" in page.text
        assert "It is the active script" in page.text
        assert "vacation &quot;Away until Monday&quot;;" in page.text  # kept as written

        ids = {"connection_id": connection_id, "account_id": account_id, "name": "main"}
        form = {
            **ids, **FORM_RULE, "requires": "vacation",
            "item": ["x0", "i0"], "x0.kind": "raw", "x0.raw": 'vacation "Away until Monday";',
        }
        saved = await client.post("/mailboxes/filters/script", data={**form, "do": "save"})
        assert saved.status_code == 303, saved.text
        assert saved.headers["location"].endswith("&saved=script&name=main")
        assert state.scripts["main"] == (
            'require ["vacation", "fileinto"];\n\nvacation "Away until Monday";\n\n'
            '# rule:[Bills]\nif header :contains "subject" "invoice" {\n'
            '    fileinto "Bills";\n}\n'
        )
        assert state.active == "main"
        done = await client.get(saved.headers["location"])
        assert "Saved main on the server." in done.text

        # A new rule that sends mail away is refused; the one there stays.
        text = {**ids, "mode": "text", "do": "save",
                "script": state.scripts["main"] + 'redirect "x@evil.example";\n'}
        refused = await client.post("/mailboxes/filters/script", data=text)
        assert refused.status_code == 400
        assert "Nothing was saved: the gateway does not set up rules that use redirect" in (
            refused.text
        )
        broken = {**text, "script": "BROKEN;\n"}
        refused = await client.post("/mailboxes/filters/script", data=broken)
        assert "The server refused the script, and nothing was saved" in refused.text
        assert "redirect" not in state.scripts["main"] and "BROKEN" not in state.scripts["main"]


async def test_a_new_filter_script_is_created_and_turned_on(client, imap_server):
    state = await _with_script(client, imap_server, {}, active="")
    with FakeSieveServer(state) as sieve_server:
        connection_id, account_id = await _with_filters(client, imap_server, sieve_server)
        query = f"connection_id={connection_id}&account_id={account_id}"
        filters = await client.get(f"/mailboxes/filters?{query}")
        assert "Create a script" in filters.text
        page = await client.get(f"/mailboxes/filters/script?{query}&new=1")
        assert "<h1>New filter script</h1>" in page.text
        assert 'name="activate" checked' in page.text
        ids = {"connection_id": connection_id, "account_id": account_id}
        bad = await client.post("/mailboxes/filters/script", data={
            **ids, **FORM_RULE, "new": "1", "name": 'a"b', "activate": "on", "do": "save"})
        assert bad.status_code == 400 and "A filter script needs a name" in bad.text
        saved = await client.post("/mailboxes/filters/script", data={
            **ids, **FORM_RULE, "new": "1", "name": "sorting", "activate": "on", "do": "save"})
        assert saved.status_code == 303, saved.text
        assert state.scripts == {"sorting": FORM_SCRIPT} and state.active == "sorting"
        again = await client.post("/mailboxes/filters/script", data={
            **ids, **FORM_RULE, "new": "1", "name": "sorting", "do": "save"})
        assert "A script named sorting is already on the server." in again.text


async def test_a_read_only_mailbox_does_not_change_its_filters(client, imap_server):
    state = await _with_script(client, imap_server, {"main": "keep;\n"})
    with FakeSieveServer(state) as sieve_server:
        connection_id, account_id = await _with_filters(client, imap_server, sieve_server)
        box = server.STORE.get_connection(connection_id).accounts[0]
        box.read_only = True
        assert await server.STORE.update_account(connection_id, box, owner_id=USER_ID)
        query = f"connection_id={connection_id}&account_id={account_id}"
        filters = await client.get(f"/mailboxes/filters?{query}")
        assert "/mailboxes/filters/script?" not in filters.text
        response = await client.post("/mailboxes/filters/script", data={
            "connection_id": connection_id, "account_id": account_id, "name": "main",
            "mode": "text", "script": "discard;\n", "do": "save"})
        assert response.status_code == 303
        assert state.scripts == {"main": "keep;\n"} and state.uploads == []
