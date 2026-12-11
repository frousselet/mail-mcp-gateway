"""DLP: the sensitive data in what an agent sends out, and what each mailbox
does about it (off, log, warn, block)."""

from __future__ import annotations

import base64
import time
from email.message import EmailMessage
from types import SimpleNamespace

import pytest
from mcp.types import (
    ClientCapabilities,
    ElicitationCapability,
    FormElicitationCapability,
    InputRequiredResult,
)

from mail_mcp import activity, dlp, server, smtp_client, ui
from mail_mcp.accounts import AccountSet, MailAccount
from mail_mcp.activity import ActivityEntry

IBAN = "FR76 3000 6000 0112 3456 7890 189"
CARD = "4111 1111 1111 1111"
NIR = "2 95 10 99 126 111 93"


def _kinds(text: str) -> list[str]:
    return [f.category for f in dlp.find(text)]


# --- the detectors --------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, kind, sample",
    [
        (f"Mon IBAN : {IBAN} merci", "iban", "FR76 •••• 0189"),
        ("IBAN FR7630006000011234567890189.", "iban", "FR76 •••• 0189"),
        ("GB82 WEST 1234 5698 7654 32", "iban", "GB82 •••• 5432"),
        (f"Carte {CARD} exp 12/28", "card", "•••• 1111"),
        ("5555-5555-5555-4444", "card", "•••• 4444"),
        (f"Mon numéro de sécu {NIR}", "nir", "2 •••• 93"),
        ("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaA==", "private_key", ""),
        ("-----BEGIN RSA PRIVATE KEY-----", "private_key", ""),
        ("token ghp_" + "a1" * 18 + " ok", "token", "ghp_••••"),
        ("AKIAIOSFODNN7EXAMPLE", "token", "AKIA••••"),
        ("sk-ant-api03-" + "x" * 40, "token", "sk-ant-••••"),
        ("xoxb-1234567890-abcdefghij", "token", "xoxb-••••"),
        ("Votre code de vérification est : 482913.", "code", "••••••"),
        ("Your verification code is 123 456", "code", "••••••"),
        ("Code d\u2019accès : 9876", "code", "••••"),
        ("Mot de passe : hunter2!", "password", "••••"),
        ("password=Tr0ub4dor&3", "password", "••••"),
    ],
)
def test_what_is_found(text, kind, sample):
    found = dlp.find(text)
    assert [(f.category, f.sample) for f in found] == [(kind, sample)]


@pytest.mark.parametrize(
    "text",
    [
        "Commande n° 4111111111111112",  # wrong Luhn digit
        "FR76 3000 6000 0112 3456 7890 188",  # wrong IBAN check digits
        "1 85 05 78 006 084 99",  # wrong NIR key
        "Le 12/12/2026 à 14:00, total 1234,56 €",
        "Tel 06 12 34 56 78",
        "SIRET 732 829 320 00074",  # public: the Sirene register is open data
        "Réf. 1234 5678 9012 3456 7",
        "password: ********",
        "Mot de passe oublié ? Cliquez ici",
        "Votre code postal : 75011",
        "Code promo 2026 : -10 %",
        "Your password is now set.",
    ],
)
def test_what_is_not(text):
    assert dlp.find(text) == []


def test_the_digits_of_an_iban_are_not_a_card_too():
    assert _kinds(f"IBAN {IBAN}") == ["iban"]


def test_a_value_is_reported_once():
    assert _kinds(f"{CARD} puis encore {CARD}") == ["card"]


def test_the_whole_value_is_never_in_a_finding():
    for finding in dlp.find(f"{IBAN} {CARD} Mot de passe : hunter2 code de vérification 482913"):
        assert "hunter2" not in finding.sample
        assert "482913" not in finding.sample
        assert "1111 1111 1111" not in finding.sample
        assert "6000 0112" not in finding.sample


async def test_a_message_is_read_whole():
    inner = EmailMessage()
    inner["Subject"] = "Code"
    inner.set_content("Votre code de vérification : 482913")
    outer = EmailMessage()
    outer["Subject"] = "Fwd"
    outer.set_content("Voir plus bas.")
    outer.add_alternative(f"<p>IBAN <b>{IBAN}</b></p>", subtype="html")
    outer.add_attachment(f"Carte {CARD}\n".encode(), maintype="text", subtype="plain",
                         filename="notes.txt")
    outer.add_attachment(inner)
    found = await dlp.scan_message(outer.as_bytes())
    assert {(f.category, f.where) for f in found} == {
        ("iban", "text"), ("card", "notes.txt"), ("code", "forwarded message"),
    }


def test_the_settings_keep_known_kinds_and_actions_only():
    assert dlp.settings({"iban": "block", "card": "maybe", "x": "warn"}) == {"iban": "block"}
    assert dlp.action_of({}, "iban") == "log"
    assert dlp.strictest(["log", "block", "warn"]) == "block"
    assert MailAccount(address="a@b.test", dlp={"code": "warn", "bad": "x"}).dlp == {"code": "warn"}


# --- on the way out -------------------------------------------------------------------


@pytest.fixture
def sent(monkeypatch):
    captured: list[list[str]] = []

    async def fake_send(mail_account, message, recipients, sender=None):
        captured.append(list(recipients))
        return {"accepted": list(recipients), "refused": {}}

    monkeypatch.setattr(smtp_client, "send", fake_send)
    return captured


@pytest.fixture
def box(monkeypatch, account):
    account.account_id = f"box_dlp_{time.time_ns()}"
    monkeypatch.setattr(server, "_MULTITENANT", False)
    monkeypatch.setattr(server, "_ENV_ACCOUNTS", AccountSet([account], account.account_id))
    monkeypatch.setattr(server, "INDEX", None)
    server._ENV_CLIENTS.clear()
    yield account
    server._ENV_CLIENTS.clear()
    server._CALL.set(None)


@pytest.fixture
def entry():
    current = ActivityEntry(ts=time.time(), tool="send_message")
    activity.start(current)
    yield current
    activity.start(None)


def _forms():
    return SimpleNamespace(
        protocol_version="2026-07-28",
        client_capabilities=ClientCapabilities(
            elicitation=ElicitationCapability(form=FormElicitationCapability())
        ),
        input_responses=None,
        request_state=None,
    )


async def _send(body=f"Voici mon IBAN : {IBAN}", **kwargs):
    return await server.send_message(to="bob@example.test", subject="RIB", body=body, **kwargs)


async def test_by_default_a_finding_is_only_logged(box, sent, entry):
    out = await _send()
    assert "Error" not in out and sent == [["bob@example.test"]]
    assert entry.findings == [
        {"category": "iban", "sample": "FR76 •••• 0189", "where": "text", "action": "log"}
    ]


async def test_off_neither_logs_nor_stops(box, sent, entry):
    box.dlp = {"iban": "off"}
    await _send()
    assert sent and entry.findings == []


async def test_block_sends_nothing_and_says_what(box, sent, entry):
    box.dlp = {"iban": "block"}
    out = await _send()
    assert "blocks (IBAN FR76 •••• 0189)" in out and "nothing was sent" in out
    assert IBAN not in out
    assert sent == []
    assert entry.status == "denied" and entry.findings[0]["action"] == "block"
    # A preview never promises a message that would be refused.
    assert "blocks" in await _send(dry_run=True)


async def test_warn_puts_the_data_in_the_question(box, sent):
    box.dlp = {"iban": "warn"}
    server._CALL.set(_forms())
    asked = await _send()
    assert isinstance(asked, InputRequiredResult)
    message = asked.input_requests[server.CONFIRM_SEND].params.message
    assert "Sensitive data: IBAN FR76 •••• 0189." in message
    assert sent == []


async def test_warn_without_a_form_keeps_a_draft(box, sent, imap_server):
    box.dlp = {"iban": "warn"}
    out = await _send()
    assert "saved to Drafts for the owner to check and send" in out
    assert sent == []
    drafts = imap_server.state.folders["Drafts"].messages
    assert len(drafts) == 1
    raw, flags = next(iter(drafts.values()))
    assert b"RIB" in raw and "\\Draft" in flags


async def test_the_dry_run_names_what_was_found(box, sent):
    box.dlp = {"iban": "warn", "password": "log"}
    out = await _send(body=f"IBAN {IBAN}, mot de passe : hunter2", dry_run=True)
    assert "Sensitive data, the user is asked about: IBAN FR76 •••• 0189" in out
    assert "Sensitive data, logged: Password ••••" in out


async def test_attachments_are_read(box, sent):
    box.dlp = {"card": "block"}
    out = await _send(
        body="Ci-joint.",
        attachments=[{
            "filename": "carte.txt",
            "content_base64": base64.b64encode(f"Carte {CARD}".encode()).decode(),
            "content_type": "text/plain",
        }],
    )
    assert "Card number •••• 1111" in out and sent == []


async def test_a_forward_is_read_with_the_message_it_forwards(box, sent, imap_server):
    original = EmailMessage()
    original["From"] = "banque@example.test"
    original["To"] = "ada@example.test"
    original["Subject"] = "Connexion"
    original.set_content("Votre code de vérification : 482913")
    uid = imap_server.state.folders["INBOX"].add(original.as_bytes())
    box.dlp = {"code": "block"}
    out = await server.forward_message(uid=uid, to="eve@example.test", body="Tiens.")
    assert "One-time code ••••••" in out and sent == []


async def test_a_draft_that_warns_stays_without_a_form(box, sent, imap_server):
    draft = EmailMessage()
    draft["From"] = "ada@example.test"
    draft["To"] = "bob@example.test"
    draft["Subject"] = "RIB"
    draft.set_content(f"IBAN {IBAN}")
    uid = imap_server.state.folders["Drafts"].add(draft.as_bytes(), {"\\Draft"})
    box.dlp = {"iban": "warn"}
    out = await server.send_draft(uid=uid)
    assert "The draft stays where it is" in out
    assert sent == [] and uid in imap_server.state.folders["Drafts"].messages


async def test_an_unknown_recipient(box, sent, monkeypatch):
    seen = {"bob@example.test"}
    monkeypatch.setattr(
        server, "INDEX",
        SimpleNamespace(knows=lambda account_id, address: address in seen),
    )
    box.dlp = {"new_recipient": "block"}
    assert "Error" not in await _send(body="Bonjour")
    out = await server.send_message(to="eve@example.test", subject="Hi", body="Bonjour")
    assert "Unknown recipient eve@example.test" in out
    assert sent == [["bob@example.test"]]


async def test_without_an_index_or_contacts_nobody_is_unknown(box, sent):
    box.dlp = {"new_recipient": "block"}
    assert "Error" not in await _send(body="Bonjour")


# --- the settings and the log, on the pages ------------------------------------------


def test_the_mailbox_form_offers_an_action_for_each_kind():
    connection = {"connection_id": "c1", "label": "Perso"}
    added = ui.mailbox_form_page(connection)
    for category in dlp.CATEGORIES:
        assert f'<select id="dlp_{category}" name="dlp_{category}">' in added
    assert '<option value="warn" selected>Warn</option>' in added  # a new mailbox
    edited = ui.mailbox_form_page(connection, values={"address": "a@b.test"}, editing="box_1")
    assert '<option value="log" selected>Log</option>' in edited  # one saved before


def test_the_log_shows_what_a_call_sent_masked():
    shown = ui._findings_list(
        [{"category": "iban", "sample": "FR76 •••• 0189", "where": "text", "action": "warn"}]
    )
    assert "<h3>DLP</h3>" in shown and "FR76 •••• 0189" in shown and "Warn" in shown
    assert ui._findings_list([]) == ""
