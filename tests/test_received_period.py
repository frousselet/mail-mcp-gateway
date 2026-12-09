"""The chart of the mail received over a period picked on the page: from the
last 24 hours to all the indexed mail, in columns that grow with the period."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, datetime
from email.message import EmailMessage

import pytest
from fake_imap import Mailbox

from mail_mcp import activity, admin, ui
from mail_mcp.fulltext import Indexer, MailIndex


def _at(*parts: int) -> float:
    return datetime(*parts, tzinfo=UTC).timestamp()


def _mail(sender: str, date: str, subject: str) -> bytes:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = "ada@example.test"
    message["Date"] = date
    message["Message-ID"] = f"<{abs(hash((sender, date, subject)))}@example.test>"
    message.set_content("Bonjour.")
    return message.as_bytes()


@pytest.fixture
def index(tmp_path):
    return MailIndex(tmp_path / "index.enc", [os.urandom(32)])


@pytest.fixture
def box(account):
    return replace(account, index=True)


@pytest.fixture
def mailbox(imap_server):
    """Mail received in 2014 and in 2026, spam, mail sent and mail thrown away."""
    folders = imap_server.state.folders
    folders["INBOX"] = Mailbox("INBOX")
    folders["Junk"] = Mailbox("Junk", "\\HasNoChildren \\Junk")
    folders["INBOX"].add(_mail("a@old.test", "Mon, 03 Mar 2014 10:00:00 +0000", "Old"), set())
    folders["INBOX"].add(_mail("b@new.test", "Wed, 23 Sep 2026 08:00:00 +0000", "New"), set())
    folders["INBOX"].add(_mail("c@new.test", "Wed, 23 Sep 2026 09:30:00 +0000", "Newer"), set())
    folders["INBOX"].add(_mail("d@bad.test", "Mon, 01 Jan 1979 00:00:00 +0000", "Broken"), set())
    for number in range(3):
        folders["Junk"].add(
            _mail("win@spam.test", "Wed, 23 Sep 2026 09:00:00 +0000", f"Spam {number}"), set()
        )
    folders["Sent"].add(_mail("ada@example.test", "Wed, 23 Sep 2026 10:00:00 +0000", "Out"),
                        {"\\Seen"})
    folders["Trash"].add(_mail("e@gone.test", "Wed, 23 Sep 2026 07:00:00 +0000", "Gone"), set())
    return imap_server


async def test_the_index_dates_the_mail_received_and_its_spam(index, box, mailbox):
    await Indexer(index, lambda: [box]).run_once()
    ids = [box.account_id]

    marks = index.arrival_marks(ids, 0, _at(2027, 1, 1))
    # The inbox and Junk; neither Sent nor Trash, nor a date before 1990.
    assert [received for _, received in marks] == [True, True, False, False, False, True]
    assert marks[0][0] == _at(2014, 3, 3, 10)
    assert index.oldest_arrival(ids) == _at(2014, 3, 3, 10)
    assert index.arrival_marks(ids, _at(2026, 9, 23, 9), _at(2026, 9, 23, 9, 30)) == [
        (_at(2026, 9, 23, 9), False)] * 3
    assert index.arrival_marks([], 0, _at(2027, 1, 1)) == []
    assert index.oldest_arrival([]) is None


async def test_each_period_has_columns_of_its_size(index, box, mailbox):
    await Indexer(index, lambda: [box]).run_once()
    ids = [box.account_id]
    now = _at(2026, 9, 23, 12)

    def chart(key):
        return admin.received_chart(index, ids, key, now=now)

    def counted(found):
        return (sum(bucket.ok for bucket in found["buckets"]),
                sum(bucket.failed for bucket in found["buckets"]))

    day = chart("24h")
    assert day["unit"] == "hour" and len(day["buckets"]) in (24, 25)
    assert counted(day) == (2, 3)
    assert chart("7d")["unit"] == "day" and len(chart("7d")["buckets"]) in (7, 8)
    assert chart("90d")["unit"] == "week"
    assert chart("1y")["unit"] == "week" and counted(chart("1y")) == (2, 3)
    everything = chart("all")
    # Twelve years and a half: a column a year, from the oldest mail.
    assert everything["unit"] == "year"
    assert everything["buckets"][0].full == "2014" and everything["buckets"][-1].full == "2026"
    assert counted(everything) == (3, 3)
    # The last 30 days come from the mail server, as before.
    assert chart("30d") is None and chart("") is None and chart("nonsense") is None
    assert admin.received_chart(index, [], "7d", now=now) is None
    assert admin.received_chart(None, ids, "7d", now=now) is None


def test_five_years_or_less_stay_in_months():
    period = activity.Period("all", _at(2022, 1, 1), _at(2026, 9, 23), "")
    unit, buckets = activity.columns([(_at(2023, 5, 2), True)], period, years=True)
    assert unit == "month" and sum(bucket.ok for bucket in buckets) == 1
    # The activity page keeps its months whatever the length.
    period = activity.Period("all", _at(2014, 1, 1), _at(2026, 9, 23), "")
    assert activity.columns([], period)[0] == "month"


def test_the_period_form_keeps_the_page_and_loads_it_again():
    form = ui.received_period_form(
        "/mailboxes/stats", {"connection_id": "c1", "account_id": "a1"}, "1y"
    )
    assert 'action="/mailboxes/stats#volume"' in form and "data-auto" in form
    assert '<input type="hidden" name="connection_id" value="c1">' in form
    assert '<input type="hidden" name="account_id" value="a1">' in form
    assert 'value="1y" checked' in form
    for key in admin.RECEIVED_PERIODS:
        assert f'name="received" value="{key}"' in form
    assert ">24 h<" in form and ">All<" in form


def _received(unit: str, key: str) -> dict:
    buckets = [activity.Bucket("2025", "2025", ok=4, failed=1),
               activity.Bucket("2026", "2026", ok=6, failed=0)]
    return {"key": key, "unit": unit, "buckets": buckets, "label": "Everything recorded"}


def test_another_period_replaces_the_last_30_days():
    form = ui.received_period_form("/", {"view": "mail"}, "all")
    page = "".join(html for _, _, html in ui.mail_blocks(
        None, junk=None, junk_unseen=None, people=False, zone="CET", curve="",
        received=_received("year", "all"), period_form=form,
    ))
    assert "Mail received per year" in page and "All indexed mail" in page
    assert "Spam: only what Junk still holds." in page
    assert page.index('name="received"') < page.index("Mail received per year")
    assert "Mail received per day" not in page and "Not read yet." not in page

    week = "".join(html for _, _, html in ui.mail_blocks(
        None, junk=None, junk_unseen=None, people=False, zone="CET", curve="",
        received=_received("week", "7d") | {"label": "Last 7 days"}, period_form=form,
    ))
    assert "Mail received per week" in week and "Last 7 days" in week
    assert "Spam: only what Junk still holds." not in week


def test_the_last_30_days_keep_their_chart_and_get_the_form():
    from mail_mcp import mailstats

    recent = mailstats.RecentMail(days=["2026-12-08"], received=[3], spam=[1], sent=[0])
    form = ui.received_period_form("/", {"view": "mail"}, "30d")
    page = "".join(html for _, _, html in ui.mail_blocks(
        recent, junk=None, junk_unseen=None, people=False, zone="CET", curve="",
        period_form=form,
    ))
    assert "Mail received per day" in page and 'value="30d" checked' in page
    # Without the index, no form: only the last 30 days can be shown.
    bare = "".join(html for _, _, html in ui.mail_blocks(
        recent, junk=None, junk_unseen=None, people=False, zone="CET", curve="",
    ))
    assert 'name="received"' not in bare
