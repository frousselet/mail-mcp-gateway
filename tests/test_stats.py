"""The last 30 days of a mailbox, and the events of a calendar account."""

from __future__ import annotations

import dataclasses
import datetime
import json
import time
from collections import Counter

import httpx
import pytest
from fake_imap import Mailbox, _message

from mail_mcp import admin, calstats, mailstats
from mail_mcp.calendars import CalendarAccount
from mail_mcp.events import Attendee, EventRecord
from mail_mcp.imap_client import ImapClient, _internaldate

NOW = time.time()
TODAY = datetime.date.fromtimestamp(NOW)


def _days_ago(days: int, hour: int = 10) -> datetime.datetime:
    day = TODAY - datetime.timedelta(days=days)
    return datetime.datetime(day.year, day.month, day.day, hour, 0).astimezone()


def _with_files(sender: str, to: str, message_id: str, files: list[tuple[str, str, str]],
                cc: str = "") -> bytes:
    """A message carrying files, each ``(filename, content type, disposition)``."""
    from email.message import EmailMessage

    message = EmailMessage()
    message["Subject"] = "Files"
    message["From"] = sender
    message["To"] = to
    if cc:
        message["Cc"] = cc
    message["Date"] = "Mon, 21 Sep 2026 09:15:00 +0000"
    message["Message-ID"] = message_id
    message.set_content("See attached.")
    for filename, content_type, disposition in files:
        maintype, subtype = content_type.split("/")
        message.add_attachment(b"x" * 300, maintype=maintype, subtype=subtype,
                               filename=filename, disposition=disposition)
    return message.as_bytes()


@pytest.fixture
def mailbox_month(imap_server):
    """A mailbox with mail inside and outside the window, spam, sent mail and files."""
    state = imap_server.state
    inbox = state.folders["INBOX"]
    inbox.received.update({1: _days_ago(40), 2: _days_ago(1), 3: _days_ago(2)})
    inbox.messages[1][1].add("\\Seen")  # outside the window: not counted as read
    inbox.messages[2][1].add("\\Answered")
    inbox.add(
        _with_files("Billing <billing@acme.test>", "ada@example.test", "<files1@acme.test>",
                    [("invoice.pdf", "application/pdf", "attachment")]),
        {"\\Seen"}, received=_days_ago(0, hour=8),
    )
    inbox.add(
        _with_files("Bob <bob@example.test>", "ada@example.test", "<files2@example.test>",
                    [("photo.png", "image/png", "inline"),
                     ("smime.p7s", "application/pkcs7-signature", "attachment")]),
        set(), received=_days_ago(3),
    )
    # The same message under a second folder (a Gmail label): counted once.
    archive = state.folders["Archives/&AMk-t&AOk- 2024"]
    archive.add(inbox.messages[3][0], set(), received=_days_ago(2))
    junk = state.folders["Junk"] = Mailbox("Junk", "\\HasNoChildren \\Junk")
    for day in (0, 5):
        junk.add(_message(90 + day, "WIN", "Prize <prize@spam.test>", "ada@example.test",
                          "Mon, 21 Sep 2026 09:15:00 +0000", "Click"), set(),
                 received=_days_ago(day))
    junk.add(_message(99, "Old", "Prize <prize@spam.test>", "ada@example.test",
                      "Mon, 21 Sep 2026 09:15:00 +0000", "Old"), set(),
             received=_days_ago(45))
    state.folders["Sent"].add(
        _with_files("ada@example.test", "Bob <bob@example.test>", "<sent1@example.test>",
                    [("notes.docx", "application/vnd.openxmlformats-officedocument."
                      "wordprocessingml.document", "attachment")],
                    cc="carol@other.test"),
        {"\\Seen"}, received=_days_ago(1),
    )
    return imap_server


# --- reading what the server says ---------------------------------------------


def test_internaldate_reads_the_offset():
    assert _internaldate(b"22-Sep-2026 10:00:00 +0200") == datetime.datetime(
        2026, 9, 22, 8, 0, tzinfo=datetime.UTC
    ).timestamp()
    assert _internaldate(b" 2-Sep-2026 10:00:00 -0130") == datetime.datetime(
        2026, 9, 2, 11, 30, tzinfo=datetime.UTC
    ).timestamp()
    assert _internaldate(b"yesterday") is None
    assert _internaldate(None) is None


async def test_arrivals_since_reads_envelopes_without_bodies(account, mailbox_month):
    client = ImapClient(account)
    try:
        since = TODAY - datetime.timedelta(days=29)
        messages, total = await client.arrivals_since("INBOX", since)
        assert total == 4 and len(messages) == 4  # the 40-day-old one is left out
        by_uid = {message["uid"]: message for message in messages}
        assert set(by_uid) == {2, 3, 4, 5}
        assert by_uid[2]["envelope"][2][0][2:] == [b"bob", b"example.test"]
        assert "\\Answered" in by_uid[2]["flags"]
        assert by_uid[4]["size"] > 300
        assert by_uid[4]["received"] == pytest.approx(_days_ago(0, hour=8).timestamp())
        # Only envelopes and structures went over the wire, never a body.
        assert all("BODY[" not in items.upper() for _, _, items in mailbox_month.state.fetches)

        newest, total = await client.arrivals_since("INBOX", since, limit=2)
        assert total == 4 and [message["uid"] for message in newest] == [4, 5]
    finally:
        await client.close()


# --- the figures --------------------------------------------------------------


def test_kinds_of_files():
    assert mailstats.kind_of("application/octet-stream", "Report.PDF") == "PDF"
    assert mailstats.kind_of("image/heic", "") == "Images"
    assert mailstats.kind_of("application/x-whatever", "backup.zip") == "Archives"
    assert mailstats.kind_of("text/calendar", "") == "Calendar invitations"
    assert mailstats.kind_of("video/mp4", "clip") == "Audio and video"
    assert mailstats.kind_of("application/x-unknown", "data.bin") == "Other"


def test_files_of_skips_the_text_and_signatures():
    structure = [
        [b"TEXT", b"PLAIN", [b"CHARSET", b"utf-8"], None, None, b"7BIT", b"20", b"1",
         None, None, None, None],
        [b"APPLICATION", b"PDF", [b"NAME", b"a.pdf"], None, None, b"BASE64", b"400",
         None, [b"ATTACHMENT", [b"FILENAME", b"a.pdf"]], None, None],
        [b"APPLICATION", b"PKCS7-SIGNATURE", [b"NAME", b"smime.p7s"], None, None, b"BASE64",
         b"40", None, [b"ATTACHMENT", None], None, None],
        [b"APPLICATION", b"OCTET-STREAM", None, None, None, b"7BIT", b"10", None,
         [b"ATTACHMENT", None], None, None],
        b"MIXED", None, None, None,
    ]
    assert mailstats.files_of(structure) == [("PDF", 300), ("Other", 10)]


async def test_the_last_30_days_of_a_mailbox(account, mailbox_month):
    client = ImapClient(account)
    try:
        stats = await mailstats.collect(client, await client.list_folders(), now=NOW)
    finally:
        await client.close()
    assert len(stats.days) == 30 and stats.days[-1] == TODAY.isoformat()
    assert stats.total_received == 4  # the copy in the archive is not counted again
    assert stats.received[-1] == 1 and stats.received[-2] == 1 and stats.received[-3] == 1
    assert stats.read == 1 and stats.answered == 1
    assert sum(sum(row) for row in stats.grid) == 4
    assert stats.senders == Counter({"billing@acme.test": 2, "bob@example.test": 2})
    assert stats.domains["acme.test"] == 2

    assert stats.has_junk and stats.total_spam == 2  # the 45-day-old one is left out
    assert stats.spam_senders == Counter({"prize@spam.test": 2})
    assert stats.spam_share == pytest.approx(2 / 6)

    assert stats.has_sent and stats.total_sent == 1
    assert stats.recipients == Counter({"bob@example.test": 1, "carol@other.test": 1})
    assert stats.recipient_domains == Counter({"example.test": 1, "other.test": 1})

    assert stats.files_in.files == 2 and stats.files_in.messages == 2
    assert {kind for kind, _, _ in stats.files_in.by_kind()} == {"PDF", "Images"}
    assert stats.files_out.by_kind()[0][:2] == ("Documents", 1)
    assert stats.files_in.largest > 0 and stats.bytes_received > 0
    assert stats.folders_read == 2


async def test_a_mailbox_without_junk_has_no_spam_share(account, imap_server):
    client = ImapClient(account)
    try:
        stats = await mailstats.collect(client, await client.list_folders(), now=NOW)
    finally:
        await client.close()
    assert not stats.has_junk and stats.spam_share is None


def test_mailboxes_add_up_on_the_newest_days():
    first = mailstats.RecentMail(
        days=["2026-12-05", "2026-12-06"], received=[1, 2], spam=[0, 1], sent=[0, 0],
        senders=Counter({"a@x.test": 3}), has_junk=True,
    )
    second = mailstats.RecentMail(
        days=["2026-12-06", "2026-12-07"], received=[5, 7], spam=[0, 0], sent=[1, 0],
        senders=Counter({"a@x.test": 1, "b@y.test": 4}), has_sent=True,
    )
    both = mailstats.combine([first, None, second])
    assert both.days == ["2026-12-06", "2026-12-07"]
    assert both.received == [7, 7] and both.spam == [1, 0] and both.sent == [1, 0]
    assert both.mailboxes == 2 and both.has_junk and both.has_sent
    assert mailstats.top(both.senders) == [("a@x.test", 4), ("b@y.test", 4)]
    assert mailstats.combine([None]) is None


# --- the counter --------------------------------------------------------------


async def test_the_counter_reads_the_special_folders_and_the_month(account, mailbox_month, tmp_path):
    counter = admin.MailCounter(history=admin.MailHistory(tmp_path / "counts.json"))
    counter.refresh([account])
    await counter.wait()
    count = counter.result(account)
    assert not count.error and not count.recent_error
    assert count.junk == 3 and count.junk_unseen == 3
    assert count.sent == 1 and count.trash == 0
    assert count.recent.total_received == 4 and count.recent.total_spam == 2
    assert counter.history.points(account)[-1].junk == 3


async def test_the_counts_stand_when_the_month_cannot_be_read(account, imap_server, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("no SEARCH SINCE here")

    monkeypatch.setattr(mailstats, "collect", broken)
    counter = admin.MailCounter()
    counter.refresh([account])
    await counter.wait()
    count = counter.result(account)
    assert count.total == 3 and not count.error
    assert count.recent is None and "no SEARCH SINCE" in count.recent_error


def test_points_written_before_junk_was_counted_still_read(tmp_path):
    path = tmp_path / "counts.json"
    account = dataclasses.make_dataclass("A", [("account_id", str), ("address", str),
                                               ("imap_host", str), ("imap_port", int),
                                               ("imap_username", str)])(
        "box", "a@x.test", "imap.x.test", 993, "a@x.test")
    record = {"box": {"identity": admin._identity(account),
                      "points": [["2026-12-01", 10, 5, 1, None]]}}
    path.write_text(json.dumps(record))
    points = admin.MailHistory(path).points(account)
    assert points == [admin.HistoryPoint("2026-12-01", 10, 5, 1, None, None)]


def test_index_figures_add_up():
    grid = [[0] * 24 for _ in range(7)]
    grid[0][9] = 2
    one = {"months": [("2026-10", 3), ("2026-11", 1)], "week_grid": grid,
           "roles": [("inbox", 4)], "median_size": 10, "largest_size": 50}
    two = {"months": [("2026-11", 2)], "week_grid": grid, "roles": [("inbox", 1), ("sent", 1)],
           "median_size": 5, "largest_size": 80}
    both = admin.combine_figures([one, None, two])
    assert both["months"] == [("2026-10", 3), ("2026-11", 3)]
    assert both["week_grid"][0][9] == 4
    assert both["roles"] == [("inbox", 5), ("sent", 1)]
    assert both["largest_size"] == 80 and both["median_size"] is None
    assert admin.combine_figures([None]) is None


# --- calendars ----------------------------------------------------------------

PARIS = "Europe/Paris"


def _event(start, end=None, **fields) -> EventRecord:
    return EventRecord(start=start, end=end, calendar=fields.pop("calendar", "Work"), **fields)


def test_events_are_counted_in_the_account_time_zone():
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(PARIS)
    now = datetime.datetime(2026, 12, 7, 15, 0, tzinfo=tz)
    me = {"ada@example.test"}
    records = [
        # Past, timed, with two other people.
        _event(datetime.datetime(2026, 12, 1, 9, 0, tzinfo=tz),
               datetime.datetime(2026, 12, 1, 10, 30, tzinfo=tz),
               attendees=[Attendee("ada@example.test"), Attendee("Bob@Example.test"),
                          Attendee("carol@example.test")]),
        # Earlier today: today counts as "next 7 days", the hour as past.
        _event(datetime.datetime(2026, 12, 7, 8, 0, tzinfo=datetime.UTC),
               datetime.datetime(2026, 12, 7, 9, 0, tzinfo=datetime.UTC),
               recurrence="FREQ=DAILY", calendar="Personal"),
        # Coming, waiting for my answer.
        _event(datetime.datetime(2026, 12, 9, 14, 0, tzinfo=tz),
               datetime.datetime(2026, 12, 9, 16, 0, tzinfo=tz),
               attendees=[Attendee("ada@example.test", status="NEEDS-ACTION"),
                          Attendee("bob@example.test", status="ACCEPTED")]),
        # All day, in 20 days.
        _event(datetime.date(2026, 12, 27), datetime.date(2026, 12, 28), all_day=True),
        # Cancelled: counted apart.
        _event(datetime.datetime(2026, 12, 2, 9, 0, tzinfo=tz), status="CANCELLED"),
        # A week-long timed event counts 24 hours at most.
        _event(datetime.datetime(2026, 11, 20, 0, 0, tzinfo=tz),
               datetime.datetime(2026, 11, 27, 0, 0, tzinfo=tz)),
    ]
    stats = calstats.CalendarStats(zone=PARIS)
    calstats.add_records(stats, records, own=me, now=now)
    assert stats.events == 5 and stats.cancelled == 1
    assert stats.timed == 4 and stats.all_day == 1 and stats.recurring == 1
    assert stats.past_30 == 2 and stats.next_7 == 2 and stats.next_30 == 3
    assert stats.hours_past_30 == pytest.approx(1.5 + 24)
    assert stats.hours_next_7 == pytest.approx(1 + 2)
    assert stats.invitations == 1
    assert stats.people == Counter({"bob@example.test": 1, "carol@example.test": 1})
    assert stats.by_calendar == Counter({"Work": 4, "Personal": 1})
    assert stats.months["2026-12"] == 4 and stats.months["2026-11"] == 1
    assert stats.weeks["2026-11-30"] == pytest.approx(1.5)
    assert stats.weeks["2026-12-07"] == pytest.approx(3)
    assert stats.grid[0][9] == 1  # Monday 1 December, 09:00 in Paris
    assert stats.grid[0][8] == 0
    assert stats.median_minutes == 120  # 60, 90, 120 and 1,440 minutes: the upper middle
    assert stats.busiest_day is not None


def test_the_next_events_and_the_open_tasks_are_kept_for_the_dashboard():
    from zoneinfo import ZoneInfo

    from mail_mcp import sealed
    from mail_mcp.tasks import TaskRecord

    tz = ZoneInfo(PARIS)
    now = datetime.datetime(2026, 12, 7, 15, 0, tzinfo=tz)
    me = {"ada@example.test"}
    invited = datetime.datetime(2026, 12, 9, 14, 0, tzinfo=tz)
    first = datetime.datetime(2026, 12, 8, 9, 0, tzinfo=tz)
    records = [
        _event(invited, invited + datetime.timedelta(hours=2), summary="Board",
               attendees=[Attendee("ada@example.test", status="NEEDS-ACTION")]),
        _event(first, first + datetime.timedelta(hours=1), summary="Dentist"),
        _event(datetime.datetime(2026, 12, 1, 9, 0, tzinfo=tz), summary="Past"),
        _event(datetime.datetime(2026, 12, 10, 9, 0, tzinfo=tz), summary="Off",
               status="CANCELLED"),
    ] + [_event(datetime.datetime(2026, 12, 20, hour, 0, tzinfo=tz), summary=f"At {hour}")
         for hour in range(8, 18)]
    stats = calstats.CalendarStats(zone=PARIS)
    calstats.add_records(stats, records, own=me, now=now)
    # The soonest occurrences only, the past and the cancelled left out.
    assert len(stats.coming) == calstats.COMING_KEPT
    assert [item.summary for item in stats.coming[:3]] == ["Dentist", "Board", "At 8"]
    assert stats.coming[0].start == first.timestamp() and not stats.coming[0].invitation
    assert stats.coming[1].invitation and stats.coming[1].calendar == "Work"

    calstats.add_tasks(stats, [
        TaskRecord(summary="Someday"),
        TaskRecord(summary="Done", due=datetime.date(2026, 12, 1), status="COMPLETED"),
        TaskRecord(summary="Soon", due=datetime.datetime(2026, 12, 8, 12, 0, tzinfo=tz)),
        TaskRecord(summary="Late", due=datetime.date(2026, 12, 5)),
    ], tz=tz)
    # Open tasks, the soonest due first, those without a date last.
    assert [task.summary for task in stats.todo] == ["Late", "Soon", "Someday"]
    assert stats.todo[0].due_day == "2026-12-05" and stats.todo[1].due_day == ""

    both = calstats.combine([stats, stats])
    assert len(both.coming) == calstats.COMING_KEPT and len(both.todo) == 6
    assert both.coming[0].summary == both.coming[1].summary == "Dentist"

    # Counts kept before these lists existed are read with none.
    plain = sealed.to_plain(stats)
    del plain["coming"], plain["todo"]
    assert sealed.from_plain(calstats.CalendarStats, plain).coming == []
    assert sealed.from_plain(calstats.CalendarStats, sealed.to_plain(stats)) == stats


def _ics(uid: str, start: str, end: str, extra: str = "") -> bytes:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\nBEGIN:VEVENT\r\n"
        f"UID:{uid}\r\nDTSTAMP:20261201T000000Z\r\nDTSTART:{start}\r\nDTEND:{end}\r\n"
        f"SUMMARY:{uid}\r\n{extra}END:VEVENT\r\nEND:VCALENDAR\r\n"
    ).encode()


@pytest.fixture
def calendars_month():
    from fake_caldav import HOME, FakeCalDAVState, build_app

    state = FakeCalDAVState()
    soon = (TODAY + datetime.timedelta(days=2)).strftime("%Y%m%d")
    past = (TODAY - datetime.timedelta(days=10)).strftime("%Y%m%d")
    state.seed(f"{HOME}work/", _ics("standup", f"{past}T090000Z", f"{past}T091500Z",
                                    "RRULE:FREQ=DAILY;COUNT=5\r\n"), "standup")
    state.seed(f"{HOME}personal/", _ics("dentist", f"{soon}T140000Z", f"{soon}T150000Z"),
               "dentist")
    app = build_app(state)

    def factory(account):
        from mail_mcp.caldav_client import CalDavClient

        return CalDavClient(account, transport=httpx.ASGITransport(app=app))

    account = CalendarAccount(address=state.username, account_id="cal_stats",
                              url="https://caldav.test", secret=state.password, timezone=PARIS)
    return factory, account


async def test_a_calendar_account_is_read_whole(calendars_month):
    factory, account = calendars_month
    counter = calstats.CalendarCounter(factory)
    counter.refresh([account])
    await counter.wait()
    stats = counter.result(account)
    assert not stats.error
    assert stats.calendars == 3  # the to-do list is not a calendar of events
    assert stats.by_calendar == Counter({"Work": 5, "Personal": 1})
    assert stats.recurring == 5 and stats.next_7 == 1 and stats.past_30 == 5
    assert counter.result(dataclasses.replace(account, url="https://elsewhere.test")) is None


async def test_a_calendar_server_that_refuses_is_kept_as_an_error(calendars_month):
    factory, account = calendars_month
    counter = calstats.CalendarCounter(factory)
    wrong = dataclasses.replace(account, secret="wrong")
    counter.refresh([wrong])
    await counter.wait()
    assert counter.result(wrong).error


def test_calendar_accounts_add_up():
    one = calstats.CalendarStats(zone=PARIS, timed=2, next_7=1, people=Counter({"a@x.test": 2}),
                                 counted_at=10)
    two = calstats.CalendarStats(zone="UTC", timed=1, next_7=2, people=Counter({"a@x.test": 1}),
                                 counted_at=5)
    failed = calstats.CalendarStats(error="refused")
    both = calstats.combine([one, None, failed, two])
    assert both.timed == 3 and both.next_7 == 3 and both.accounts == 2
    assert both.people == Counter({"a@x.test": 3})
    assert both.zone == "each calendar's own time zone" and both.counted_at == 5
    assert calstats.combine([failed]) is None
