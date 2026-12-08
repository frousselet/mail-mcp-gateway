"""The growth curve, drawn from the date each message carries."""

from __future__ import annotations

import datetime
import itertools

from mail_mcp import admin, growth, imap_client

NOW = datetime.datetime(2026, 12, 8, 12, 0, tzinfo=datetime.UTC).timestamp()
RECEIVED = datetime.datetime(2026, 11, 20, 9, 0, tzinfo=datetime.UTC).timestamp()


def _day(stamp: float) -> int:
    return datetime.date.fromtimestamp(stamp).toordinal()


def _utc(*parts: int) -> float:
    return datetime.datetime(*parts, tzinfo=datetime.UTC).timestamp()


# --- the day of one message ---------------------------------------------------------


def test_the_date_header_wins_over_the_day_it_was_received():
    # Mail moved to a new server keeps its own date, not the day of the move.
    day = growth.message_day("Mon, 03 Mar 2008 10:00:00 +0000", RECEIVED, NOW)
    assert day == _day(_utc(2008, 3, 3, 10))


def test_without_a_usable_date_header_the_reception_date_counts():
    for header in (None, "", "not a date", "Sat, 01 Jan 1972 00:00:00 +0000",
                   "Fri, 01 Jan 2038 00:00:00 +0000"):
        assert growth.message_day(header, RECEIVED, NOW) == _day(RECEIVED), header


def test_a_message_with_no_date_at_all_counts_today():
    assert growth.message_day(None, None, NOW) == _day(NOW)
    # A reception date from a wrong clock is no better.
    assert growth.message_day(None, _utc(1970, 1, 2), NOW) == _day(NOW)


def test_a_date_a_little_ahead_of_the_clock_counts_today():
    header = "Tue, 08 Dec 2026 20:00:00 +0000"  # later today, in a time zone ahead
    assert growth.message_day(header, NOW, NOW) == _day(NOW)


# --- the curve ----------------------------------------------------------------------


TODAY = datetime.date(2026, 12, 8)


def _o(day: datetime.date) -> int:
    return day.toordinal()


def test_no_message_no_curve():
    assert growth.curve({}, TODAY) == []


def test_a_short_history_has_a_point_a_day():
    days = {_o(TODAY) - 2: 1, _o(TODAY): 2}
    assert growth.curve(days, TODAY) == [
        ("2026-12-06", 1), ("2026-12-07", 1), ("2026-12-08", 3),
    ]


def test_mail_from_today_only_starts_from_none():
    assert growth.curve({_o(TODAY): 4}, TODAY) == [("2026-12-07", 0), ("2026-12-08", 4)]


def test_a_longer_history_has_a_point_a_week_ending_today():
    first = TODAY - datetime.timedelta(days=200)
    days = {_o(first): 5, _o(TODAY) - 10: 3, _o(TODAY): 1}
    points = growth.curve(days, TODAY)
    steps = {
        (datetime.date.fromisoformat(b[0]) - datetime.date.fromisoformat(a[0])).days
        for a, b in itertools.pairwise(points)
    }
    assert steps == {7}
    assert points[-1] == ("2026-12-08", 9)
    assert datetime.date.fromisoformat(points[0][0]) >= first
    assert points[0][1] == 5


def test_years_of_mail_have_a_point_a_month():
    days = {_o(datetime.date(2010, 5, 17)): 2, _o(datetime.date(2019, 1, 1)): 10,
            _o(TODAY): 1}
    points = growth.curve(days, TODAY)
    assert points[0] == ("2010-05-31", 2)
    assert points[1] == ("2010-06-30", 2)
    assert ("2018-12-31", 2) in points and ("2019-01-31", 12) in points
    assert points[-2] == ("2026-11-30", 12)
    assert points[-1] == ("2026-12-08", 13)
    assert len(points) == 12 * 16 + 7 + 1


def test_mail_dated_after_today_still_counts_in_the_total():
    points = growth.curve({_o(TODAY) - 1: 1, _o(TODAY) + 3: 2}, TODAY)
    assert points[-1] == ("2026-12-08", 3)


def test_mailboxes_add_up():
    assert growth.combine([None, None]) is None
    assert growth.combine([{1: 2}, None, {1: 1, 5: 4}]) == {1: 3, 5: 4}
    assert growth.histogram([{10: 7, 11: 7}, {12: 8}]) == {7: 2, 8: 1}


# --- reading the dates over IMAP ----------------------------------------------------


def test_runs_of_uids_are_sent_as_ranges():
    assert imap_client._uid_ranges([7, 1, 2, 3, 5, 8, 3]) == "1:3,5,7:8"
    assert imap_client._uid_ranges([4]) == "4"


def test_a_reply_of_dates_is_read_whatever_the_order_of_its_items():
    data = [
        (b'1 FETCH (UID 7 INTERNALDATE "22-Sep-2026 10:00:00 +0000" '
         b'BODY[HEADER.FIELDS (DATE)] {40}', b"Date: Mon, 21 Sep 2026 12:00:00 +0000\r\n\r\n"),
        b")",
        (b'2 FETCH (INTERNALDATE "23-Sep-2026 10:00:00 +0000" BODY[HEADER.FIELDS (DATE)] {2}',
         b"\r\n"),
        b" UID 9)",
        b'3 FETCH (UID 11 INTERNALDATE "24-Sep-2026 10:00:00 +0000" '
        b'BODY[HEADER.FIELDS (DATE)] "")',
    ]
    found = imap_client._dates_reply(data)
    assert found[7] == ("Mon, 21 Sep 2026 12:00:00 +0000", _utc(2026, 9, 22, 10))
    assert found[9] == (None, _utc(2026, 9, 23, 10))
    assert found[11] == (None, _utc(2026, 9, 24, 10))


def _raw(subject: str, date: str) -> bytes:
    return (f"From: a@example.test\r\nTo: ada@example.test\r\nSubject: {subject}\r\n"
            f"Date: {date}\r\n\r\nBody\r\n").encode()


def _date_fetches(imap_server) -> list[str]:
    return [uids for _, uids, spec in imap_server.state.fetches if "(DATE)" in spec.upper()]


async def test_the_counter_reads_each_date_once(imap_server, account):
    inbox = imap_server.state.folders["INBOX"]
    old = inbox.add(_raw("Old", "Mon, 03 Mar 2008 10:00:00 +0000"))
    counter = admin.MailCounter(recent=False)

    first = await counter.count(account)
    assert first.days_error == ""
    assert sum(first.days.values()) == first.total  # every message has its day
    assert first.days[_day(_utc(2008, 3, 3, 10))] == 1
    asked = len(_date_fetches(imap_server))
    assert asked >= 1

    # Nothing new: nothing asked again.
    again = await counter.count(account)
    assert again.days == first.days
    assert len(_date_fetches(imap_server)) == asked

    # One message in, one out: only the new one is asked for.
    new = inbox.add(_raw("New", "Tue, 01 Dec 2026 08:00:00 +0000"))
    del inbox.messages[old]
    third = await counter.count(account)
    assert _date_fetches(imap_server)[asked:] == [str(new)]
    assert _day(_utc(2008, 3, 3, 10)) not in third.days
    assert third.days[_day(_utc(2026, 12, 1, 8))] == 1
    assert sum(third.days.values()) == third.total


async def test_a_renumbered_folder_is_read_again(imap_server, account):
    inbox = imap_server.state.folders["INBOX"]
    inbox.add(_raw("One", "Mon, 03 Mar 2008 10:00:00 +0000"))
    counter = admin.MailCounter(recent=False)
    await counter.count(account)
    asked = len(_date_fetches(imap_server))
    inbox.uidvalidity += 1
    result = await counter.count(account)
    assert len(_date_fetches(imap_server)) > asked
    assert sum(result.days.values()) == result.total


async def test_dates_cut_short_keep_what_was_read(imap_server, account, monkeypatch):
    inbox = imap_server.state.folders["INBOX"]
    for number in range(5):
        inbox.add(_raw(f"M{number}", f"Mon, 0{number + 1} Mar 2010 10:00:00 +0000"))
    monkeypatch.setattr(admin, "DATES_CHUNK", 2)
    counter = admin.MailCounter(recent=False, dates_timeout=0.000001)
    cut = await counter.count(account)
    assert cut.days is None
    assert "the next count goes on from there" in cut.days_error
    counter.dates_timeout = 60
    whole = await counter.count(account)
    assert sum(whole.days.values()) == whole.total
