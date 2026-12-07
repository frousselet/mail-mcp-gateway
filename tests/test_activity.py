"""The activity log: what it keeps, what it refuses to keep, how it is read."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from mail_mcp.activity import ActivityEntry, ActivityLog, redact


@pytest.fixture
def log(tmp_path) -> ActivityLog:
    return ActivityLog(str(tmp_path / "activity.jsonl"), retention="1y")


def _entry(**overrides) -> ActivityEntry:
    base = dict(
        ts=time.time(),
        tool="send_message",
        owner_id="usr_1",
        connection_id="con_1",
        connection_label="Work",
        account="ada@example.test",
    )
    base.update(overrides)
    return ActivityEntry(**base)


def test_content_and_secrets_are_never_written():
    safe = redact(
        {
            "to": "bob@example.test",
            "subject": "Invoice 42",
            "body": "Confidential payment details",
            "html": "<p>secret</p>",
            "attachments": [{"filename": "a.pdf", "content_base64": "AAAA"}],
            "secret": "hunter2",
        }
    )
    assert safe["to"] == "bob@example.test"
    assert safe["subject"] == "Invoice 42"
    for hidden in ("body", "html", "attachments", "secret"):
        assert "omitted" in safe[hidden]
    assert "hunter2" not in str(safe)
    assert "Confidential" not in str(safe)


def test_long_values_are_truncated():
    safe = redact({"subject": "x" * 500, "uids": list(range(100))})
    assert len(safe["subject"]) <= 170
    assert safe["subject"].endswith("...")
    assert len(safe["uids"]) == 20


def test_empty_content_fields_are_not_mentioned():
    assert redact({"body": "", "to": "bob@example.test"}) == {"to": "bob@example.test"}


def test_append_and_read_newest_first(log):
    for index in range(3):
        log.append(_entry(tool=f"tool_{index}", ts=time.time() + index))
    entries = log.read(owner_id="usr_1")
    assert [e.tool for e in entries] == ["tool_2", "tool_1", "tool_0"]


def test_filters(log):
    log.append(_entry(tool="send_message", account="ada@example.test"))
    log.append(_entry(tool="get_message", account="other@example.test", status="error"))
    log.append(_entry(tool="get_message", owner_id="usr_2"))

    assert len(log.read(owner_id="usr_1")) == 2
    assert len(log.read(owner_id="usr_2")) == 1
    assert log.read(owner_id="usr_1", tool="send_message")[0].tool == "send_message"
    assert log.read(owner_id="usr_1", status="error")[0].account == "other@example.test"
    assert log.read(owner_id="usr_1", account="ada@example.test")[0].tool == "send_message"
    assert log.read(owner_id="usr_1", connection_id="con_nope") == []


def test_limit(log):
    for index in range(10):
        log.append(_entry(ts=time.time() + index))
    assert len(log.read(owner_id="usr_1", limit=4)) == 4


def test_calls_older_than_the_retention_are_hidden_then_deleted(tmp_path):
    path = tmp_path / "activity.jsonl"
    log = ActivityLog(str(path), retention="7d")
    now = time.time()
    log.append(_entry(tool="old", ts=now - 8 * 86400))
    log.append(_entry(tool="recent", ts=now - 86400))
    # Hidden at once, whatever the file still holds.
    assert [e.tool for e in log.read(owner_id="usr_1")] == ["recent"]
    assert log.prune(force=True) == 1
    assert '"old"' not in path.read_text()
    assert [e.tool for e in log.read(owner_id="usr_1")] == ["recent"]


def test_pruning_waits_an_hour_unless_forced(tmp_path):
    log = ActivityLog(str(tmp_path / "activity.jsonl"), retention="24h")
    now = time.time()
    log.append(_entry(ts=now))
    log.append(_entry(ts=now - 2 * 86400))
    assert log.prune() == 0  # the file was just created: pruned a moment ago
    assert log.prune(now=now + 3700) == 1


def test_a_shorter_retention_deletes_at_once(tmp_path):
    path = tmp_path / "activity.jsonl"
    log = ActivityLog(str(path), retention="forever")
    now = time.time()
    for days in (400, 100, 40, 10, 0):
        log.append(_entry(tool=f"d{days}", ts=now - days * 86400))
    assert len(log.read(limit=None)) == 5
    assert log.set_retention("90d") == 2
    assert [e.tool for e in log.read(limit=None)] == ["d0", "d10", "d40"]
    assert log.set_retention("1y") == 0  # longer: nothing comes back, nothing goes
    assert log.set_retention("off") == 3
    assert not path.exists()
    log.append(_entry())
    assert not path.exists()  # "None" records nothing


def test_an_unknown_retention_is_refused(log):
    with pytest.raises(ValueError):
        log.set_retention("2y")


def test_the_old_entry_cap_only_survives_as_off(tmp_path, monkeypatch):
    from mail_mcp.activity import DEFAULT_RETENTION

    monkeypatch.setenv("MAIL_ACTIVITY_MAX_ENTRIES", "0")
    assert ActivityLog(str(tmp_path / "a.jsonl")).retention == "off"
    monkeypatch.setenv("MAIL_ACTIVITY_MAX_ENTRIES", "5000")
    assert ActivityLog(str(tmp_path / "b.jsonl")).retention == DEFAULT_RETENTION
    monkeypatch.delenv("MAIL_ACTIVITY_MAX_ENTRIES")
    assert ActivityLog(str(tmp_path / "c.jsonl")).retention == "30d"


def test_corrupt_lines_are_skipped(log):
    log.append(_entry(tool="good"))
    with Path(log.path).open("a") as handle:
        handle.write("not json at all\n")
        handle.write('{"unrelated": true}\n')
    log.append(_entry(tool="also_good"))
    assert [e.tool for e in log.read(owner_id="usr_1")] == ["also_good", "good"]


def test_stats(log):
    now = time.time()
    log.append(_entry(tool="a", ts=now))
    log.append(_entry(tool="b", ts=now, status="error"))
    log.append(_entry(tool="c", ts=now - 90000))
    stats = log.stats(owner_id="usr_1")
    assert stats["total"] == 3
    assert stats["errors"] == 1
    assert stats["last_24h"] == 2
    assert stats["tools"] == ["a", "b", "c"]
    assert stats["accounts"] == ["ada@example.test"]


def test_logging_can_be_switched_off(tmp_path):
    path = tmp_path / "off.jsonl"
    log = ActivityLog(str(path), retention="off")
    assert log.enabled is False
    log.append(_entry())
    assert not path.exists()
    assert log.read() == []


def test_a_broken_log_never_breaks_a_call(tmp_path):
    # A directory where the file should be: writing must fail quietly.
    path = tmp_path / "activity.jsonl"
    path.mkdir()
    log = ActivityLog(str(path))
    log.append(_entry())  # must not raise
    assert log.read() == []


# ---------------------------------------------------------------------------
# The aggregation behind the dashboard charts
# ---------------------------------------------------------------------------


def test_overview_buckets_by_day_and_ranks_tools(log):
    from mail_mcp.activity import overview

    now = time.time()
    for offset, tool, status in (
        (0, "search_messages", "ok"),
        (0, "search_messages", "ok"),
        (0, "send_message", "error"),
        (86400, "search_messages", "ok"),
        (86400 * 3, "get_message", "denied"),
    ):
        log.append(_entry(tool=tool, status=status, ts=now - offset))

    result = overview(log, "usr_1", days=14, now=now)
    assert result.total == 5
    assert result.failed == 2
    assert [day["ok"] for day in result.days][-1] == 2
    assert [day["failed"] for day in result.days][-1] == 1
    assert result.tools[0] == ("search_messages", 3)
    assert len(result.days) == 14
    assert result.accounts == ["ada@example.test"]


def test_overview_gives_each_connector_its_own_series(log):
    from mail_mcp.activity import overview

    now = time.time()
    log.append(_entry(connection_id="con_a", ts=now))
    log.append(_entry(connection_id="con_a", ts=now - 86400))
    log.append(_entry(connection_id="con_b", ts=now))

    result = overview(log, "usr_1", days=7, now=now)
    assert sum(result.by_connection["con_a"]["series"]) == 2
    assert sum(result.by_connection["con_b"]["series"]) == 1
    assert len(result.by_connection["con_a"]["series"]) == 7


def test_overview_ignores_entries_older_than_the_window_in_the_series(log):
    from mail_mcp.activity import overview

    now = time.time()
    log.append(_entry(ts=now - 86400 * 40))
    result = overview(log, "usr_1", days=14, now=now)
    assert result.total == 1  # still counted overall
    assert sum(day["ok"] + day["failed"] for day in result.days) == 0  # not plotted


def test_overview_of_another_owner_is_empty(log):
    from mail_mcp.activity import overview

    log.append(_entry())
    assert overview(log, "usr_other", days=7).total == 0


# ---------------------------------------------------------------------------
# The period on the activity page
# ---------------------------------------------------------------------------


def test_preset_periods_and_their_columns():
    from mail_mcp.activity import parse_period, timeline

    now = time.time()
    expected = {"24h": "hour", "7d": "day", "30d": "day", "90d": "week", "1y": "week"}
    for key, unit in expected.items():
        period = parse_period(key, "", "", now=now, oldest=None)
        assert period.key == key and period.end == now
        assert timeline([], period)[0] == unit
    unknown = parse_period("2y", "", "", now=now, oldest=None)
    assert unknown.key == "7d"
    everything = parse_period("all", "", "", now=now, oldest=now - 800 * 86400)
    assert everything.start == now - 800 * 86400
    assert timeline([], everything)[0] == "month"


def test_custom_dates_include_the_last_day():
    import datetime as dt

    from mail_mcp.activity import parse_period, timeline, within

    now = time.time()
    period = parse_period("custom", "2026-11-01", "2026-11-30", now=now, oldest=None)
    assert period.key == "custom" and not period.problem
    assert period.start == dt.datetime(2026, 11, 1).timestamp()
    assert period.end == dt.datetime(2026, 12, 1).timestamp()
    unit, buckets = timeline([], period)
    assert unit == "day" and len(buckets) == 30
    inside = _entry(ts=dt.datetime(2026, 11, 30, 23, 59).timestamp())
    outside = _entry(ts=dt.datetime(2026, 12, 1, 0, 1).timestamp())
    assert within([inside, outside], period) == [inside]


def test_a_preset_wins_over_dates_left_in_the_form():
    from mail_mcp.activity import parse_period

    now = time.time()
    assert parse_period("30d", "2026-01-01", "", now=now, oldest=None).key == "30d"
    assert parse_period("", "2026-01-01", "", now=now, oldest=None).key == "custom"


def test_wrong_dates_say_why_and_show_the_default():
    from mail_mcp.activity import parse_period

    now = time.time()
    typo = parse_period("custom", "01/11/2026", "", now=now, oldest=None)
    assert typo.key == "7d" and typo.problem == "Enter dates as YYYY-MM-DD."
    assert typo.since == "01/11/2026"  # given back to the form
    backwards = parse_period("custom", "2026-11-30", "2026-11-01", now=now, oldest=None)
    assert backwards.problem == "The end date comes before the start date."


def test_the_timeline_counts_successes_and_failures():
    from mail_mcp.activity import parse_period, timeline

    now = time.time()
    entries = [
        _entry(ts=now - 60),
        _entry(ts=now - 120, status="error"),
        _entry(ts=now - 2 * 86400),
        _entry(ts=now - 30 * 86400),  # outside the period
    ]
    unit, buckets = timeline(entries, parse_period("7d", "", "", now=now, oldest=None))
    assert unit == "day"
    assert (buckets[-1].ok, buckets[-1].failed) == (1, 1)
    assert sum(b.ok + b.failed for b in buckets) == 3


def test_time_per_tool_and_the_week_grid():
    import datetime as dt

    from mail_mcp.activity import tool_timings, week_grid

    monday_9 = dt.datetime(2026, 11, 30, 9, 15).timestamp()
    entries = [_entry(tool="search", duration_ms=ms, ts=monday_9) for ms in range(1, 101)]
    entries.append(_entry(tool="send", duration_ms=900, status="error", ts=monday_9 + 86400))
    rows = tool_timings(entries)
    assert rows[0] == {"tool": "search", "calls": 100, "failed": 0, "median_ms": 51,
                       "p95_ms": 95, "max_ms": 100}
    assert rows[1]["tool"] == "send" and rows[1]["failed"] == 1
    grid = week_grid(entries)
    assert grid[0][9] == 100 and grid[1][9] == 1
    assert sum(map(sum, grid)) == 101
