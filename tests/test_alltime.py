"""Statistics over all the indexed mail, whatever its age: the people written
to, the spam kept in Junk and the files received and sent."""

from __future__ import annotations

import os
from dataclasses import replace
from email.message import EmailMessage

import pytest
from fake_imap import Mailbox

from mail_mcp import mailstats, ui
from mail_mcp.fulltext import Indexer, MailIndex

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 4000


def _mail(sender: str, to: str, *, cc: str = "", date: str = "Wed, 23 Sep 2026 08:00:00 +0000",
          files: list[tuple[bytes, str, str, str]] = (), subject: str = "Hello") -> bytes:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = to
    if cc:
        message["Cc"] = cc
    message["Date"] = date
    message["Message-ID"] = f"<{abs(hash((sender, to, date, subject)))}@example.test>"
    message.set_content("Bonjour.")
    for data, maintype, subtype, filename in files:
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return message.as_bytes()


@pytest.fixture
def index(tmp_path):
    return MailIndex(tmp_path / "index.enc", [os.urandom(32)])


@pytest.fixture
def box(account):
    return replace(account, index=True)


@pytest.fixture
def mailbox(imap_server):
    """Old and new mail, mail sent, and spam."""
    folders = imap_server.state.folders
    folders["Junk"] = Mailbox("Junk", "\\HasNoChildren \\Junk")
    inbox, sent, junk = folders["INBOX"], folders["Sent"], folders["Junk"]
    inbox.add(_mail("Notaire <etude@notaires.test>", "ada@example.test",
                    date="Mon, 03 Mar 2014 10:00:00 +0000", subject="Acte",
                    files=[(b"%PDF-1.4 acte", "application", "pdf", "acte.pdf")]), set())
    inbox.add(_mail("Carol <carol@example.test>", "ada@example.test",
                    files=[(PNG, "image", "png", "plage.png"),
                           (b"%PDF-1.4 billet", "application", "pdf", "billet.pdf")]), set())
    sent.add(_mail("ada@example.test", "Bob <bob@example.test>", subject="One"), {"\\Seen"})
    sent.add(_mail("ada@example.test", "bob@example.test", cc="Carol <carol@Other.test>",
                   date="Fri, 06 Jun 2014 09:00:00 +0000", subject="Two",
                   files=[(b"a;b\n", "text", "csv", "comptes.csv")]), {"\\Seen"})
    for count, sender in ((2, "Prize <win@spam.test>"), (1, "x@worse.test")):
        for number in range(count):
            junk.add(_mail(sender, "ada@example.test", subject=f"Spam {number}",
                           files=[(b"MZ", "application", "octet-stream", "gift.exe")]), set())
    return imap_server


async def test_the_whole_indexed_mail_is_counted(index, box, mailbox):
    await Indexer(index, lambda: [box]).run_once()
    found = index.totals([box.account_id])

    assert found.has_sent and found.has_junk
    # Each recipient once per message, To and Cc alike, whatever the year.
    assert found.recipients == {"bob@example.test": 2, "carol@other.test": 1}
    assert found.recipient_domains == {"example.test": 2, "other.test": 1}
    assert found.spam == 3
    assert found.spam_senders == {"win@spam.test": 2, "x@worse.test": 1}
    assert found.spam_domains == {"spam.test": 2, "worse.test": 1}
    # Files received since 2014: two PDF and a picture, in two messages.
    assert found.files_in.files == 3 and found.files_in.messages == 2
    kinds = {kind: files for kind, files, _ in found.files_in.by_kind()}
    assert kinds == {"PDF": 2, "Images": 1}
    assert found.files_in.largest >= len(PNG)
    assert found.files_out.files == 1
    assert found.files_out.by_kind()[0][0] == "Spreadsheets"
    # Spam files are neither counted nor looked at.
    assert found.counted == found.messages


async def test_without_people_no_address_is_read(index, box, mailbox):
    await Indexer(index, lambda: [box]).run_once()
    found = index.totals([box.account_id], people=False)
    assert not found.recipients and not found.spam_senders and not found.spam_domains
    assert found.spam == 3 and found.files_in.files == 3


async def test_junk_is_never_asked_for_its_structure(index, box, mailbox):
    await Indexer(index, lambda: [box]).run_once()
    junk = [spec for folder, _, spec in mailbox.state.fetches if folder == "Junk"]
    assert junk and not any("BODYSTRUCTURE" in spec for spec in junk)


async def test_mail_indexed_before_the_files_were_kept_is_counted_from_its_structure(
    index, box, mailbox
):
    await Indexer(index, lambda: [box]).run_once()
    index.db.execute("DELETE FROM attached")  # as an index written by an older release
    assert index.totals([box.account_id]).counted == 0

    mailbox.state.fetches.clear()
    assert await Indexer(index, lambda: [box]).run_once() is False
    found = index.totals([box.account_id])
    assert found.counted == found.messages > 0
    assert found.files_in.files == 3 and found.files_out.files == 1
    # Only the structure is fetched again, never the messages.
    specs = {spec for _, _, spec in mailbox.state.fetches}
    assert specs == {"(UID BODYSTRUCTURE)"}


async def test_the_files_of_a_deleted_message_go_with_it(index, box, mailbox):
    await Indexer(index, lambda: [box]).run_once()
    inbox = mailbox.state.folders["INBOX"]
    newest = max(inbox.messages)
    del inbox.messages[newest]
    await Indexer(index, lambda: [box]).run_once()
    assert index.totals([box.account_id]).files_in.files == 1
    orphans = index.db.execute(
        "SELECT count(*) FROM attached WHERE doc_id NOT IN (SELECT id FROM docs)"
    ).fetchone()[0]
    assert orphans == 0


async def test_the_counts_are_sealed_with_the_index(tmp_path, box, mailbox):
    key = os.urandom(32)
    index = MailIndex(tmp_path / "index.enc", [key])
    await Indexer(index, lambda: [box]).run_once()
    before = index.totals([box.account_id])
    await index.save(force=True)

    again = MailIndex(tmp_path / "index.enc", [key])
    assert await again.load() == "loaded"
    assert again.totals([box.account_id]) == before


async def test_an_index_from_before_the_files_table_still_loads(tmp_path, box, mailbox):
    key = os.urandom(32)
    index = MailIndex(tmp_path / "index.enc", [key])
    await Indexer(index, lambda: [box]).run_once()
    index.db.execute("DROP TABLE attached")
    index.dirty = True
    await index.save(force=True)

    again = MailIndex(tmp_path / "index.enc", [key])
    assert await again.load() == "loaded"
    assert again.totals([box.account_id]).counted == 0
    await Indexer(again, lambda: [box]).run_once()
    assert again.totals([box.account_id]).files_in.files == 3


# --- the pages -------------------------------------------------------------------


def _totals() -> mailstats.AllMail:
    found = mailstats.AllMail(messages=10, received=8, spam=4, counted=10, has_sent=True,
                              has_junk=True)
    found.recipients.update({"bob@example.test": 5})
    found.recipient_domains.update({"example.test": 5})
    found.spam_senders.update({"win@spam.test": 4})
    found.spam_domains.update({"spam.test": 4})
    found.files_in.add([("PDF", 120_000), ("Images", 40_000)])
    found.files_out.add([("Spreadsheets", 3_000)])
    return found


def _html(blocks) -> str:
    return "".join(html for _, _, html in blocks)


def test_the_mail_view_shows_the_whole_duration():
    page = _html(ui.mail_blocks(None, junk=4, junk_unseen=1, people=True, zone="CET", curve="",
                                totals=_totals()))
    assert "Top recipients" in page and "bob@example.test" in page
    assert "Top recipient domains" in page
    assert '<h2 id="people">' in page and 'name="recipients-by"' in page
    assert "Top spam senders" in page and "win@spam.test" in page
    assert "Everything in Junk" in page and "Files received" in page and "Files sent" in page
    assert "All indexed mail" in page
    assert "30 days" not in page and "Last 30 days" not in page
    assert "Files counted in" not in page  # every message is counted


def test_a_count_under_way_says_so():
    totals = _totals()
    totals.counted = 4
    page = _html(ui.mail_blocks(None, junk=None, junk_unseen=None, people=True, zone="CET",
                                curve="", totals=totals))
    assert "Files counted in 4 of 10 messages so far." in page


def test_someone_elses_mailbox_shows_no_address():
    page = _html(ui.mail_blocks(None, junk=4, junk_unseen=1, people=False, zone="CET", curve="",
                                totals=_totals()))
    assert "bob@example.test" not in page and "win@spam.test" not in page
    assert "Files received" in page


def test_senders_and_recipients_have_a_panel_each_with_buttons():
    recent = mailstats.RecentMail(days=["2026-12-08"], received=[3], spam=[0], sent=[2],
                                  has_sent=True)
    recent.senders.update({"ann@example.test": 3})
    recent.domains.update({"example.test": 3})
    recent.recipients.update({"dan@recent.test": 2})
    recent.recipient_domains.update({"recent.test": 2})
    page = _html(ui.mail_blocks(recent, junk=None, junk_unseen=None, people=True, zone="CET",
                                curve="", totals=_totals()))
    senders = page[page.index('name="senders-by"'):page.index('name="recipients-by"')]
    recipients = page[page.index('name="recipients-by"'):]
    assert "ann@example.test" in senders and "dan@recent.test" not in senders
    assert "bob@example.test" not in senders
    # One panel each: the buttons pick the addresses or the domains, the
    # last 30 days (shown first) or all the indexed mail.
    for part in (senders, recipients):
        assert 'value="address" checked' in part and 'value="domain"' in part
    assert 'name="recipients-p" value="30" checked' in recipients
    assert 'name="recipients-p" value="all"' in recipients
    assert recipients.index("dan@recent.test") < recipients.index("bob@example.test")
    assert recipients.count(">Top recipients<") == 2
    assert recipients.count(">Top recipient domains<") == 2
    assert "recent.test" in recipients and "All indexed mail" in recipients
    assert 'class="sw-view v-by-domain v-p-all"' in recipients


def test_without_sent_mail_there_is_no_recipient_section():
    recent = mailstats.RecentMail(days=["2026-12-08"], received=[3], spam=[0], sent=[0])
    recent.senders.update({"ann@example.test": 3})
    page = _html(ui.mail_blocks(recent, junk=None, junk_unseen=None, people=True, zone="CET",
                                curve=""))
    assert 'name="senders-by"' in page and 'name="recipients-by"' not in page
    assert "Top recipients" not in page
