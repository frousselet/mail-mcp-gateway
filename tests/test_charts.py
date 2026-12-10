"""The charts: structure, honesty of the marks, and accessibility."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import pytest

from mail_mcp import charts
from mail_mcp.charts import DayPoint, daily_activity_chart, sparkline, tool_usage_chart


def _days(pattern: list[tuple[int, int]]) -> list[DayPoint]:
    return [
        DayPoint(label=f"{i + 1:02d}", full=f"2026-09-{i + 1:02d}", ok=ok, failed=failed)
        for i, (ok, failed) in enumerate(pattern)
    ]


SAMPLE = _days([(3, 0), (12, 1), (0, 0), (24, 3), (18, 0), (7, 2), (31, 0)])
TOOLS = [("search_messages", 60), ("get_message", 57), ("list_messages", 39)]


def _columns(html: str) -> list[int]:
    """Each column's height against the axis, in percent."""
    return [int(value) for value in re.findall(r'class="col v(\d+)"', html)]


def _segments(html: str) -> list[tuple[str, int]]:
    """Each segment's share of its own column."""
    return [
        (kind, int(value))
        for kind, value in re.findall(r'class="seg seg-(\w+) v(\d+)', html)
    ]


# ---------------------------------------------------------------------------
# The marks must not lie, and must not need a stylesheet exception
# ---------------------------------------------------------------------------


def test_charts_carry_no_inline_style_or_script():
    """They render under a strict CSP: magnitudes ride on classes, not style."""
    for html in (
        daily_activity_chart(SAMPLE, title="Calls per day"),
        tool_usage_chart(TOOLS, title="Tools"),
        sparkline([1, 2, 3], label="x"),
    ):
        assert " style=" not in html
        assert "<script" not in html
        assert "onclick" not in html


def test_every_magnitude_class_exists_in_the_stylesheet():
    """A class the sheet does not define would silently render a flat bar."""
    from mail_mcp.assets import APP_CSS

    html = daily_activity_chart(SAMPLE, title="x") + tool_usage_chart(TOOLS, title="y")
    for name in set(re.findall(r'class="[^"]*\b([vw]\d+)\b', html)):
        assert f".{name}{{" in APP_CSS, f"{name} is used but never defined"


def test_column_heights_are_proportional_to_the_axis_top():
    html = daily_activity_chart(_days([(25, 0), (50, 0)]), title="x")
    # Axis tops out at 50, so the columns are half and full height.
    assert _columns(html) == [50, 100]


def test_segments_always_add_up_to_their_column():
    """Otherwise a stack overflows its slot and the chart overstates the day."""
    for pattern in ([(24, 3)], [(199, 1)], [(0, 9)], [(48, 0)], [(1, 1)]):
        html = daily_activity_chart(_days(pattern), title="x")
        total = sum(share for _, share in _segments(html))
        assert total == 100, pattern


def test_a_single_failure_stays_visible_without_being_inflated():
    html = daily_activity_chart(_days([(199, 1)]), title="x")
    segments = dict(_segments(html))
    assert segments["alert"] == 6, "a lone failure gets a small floor, not a fat segment"
    assert segments["ok"] == 94, "and the floor comes out of the success segment"
    assert "199 succeeded, 1 failed or refused" in html  # the truth is one hover away


def test_stacked_segments_are_separated_by_surface_not_a_stroke():
    html = daily_activity_chart(_days([(10, 10)]), title="x")
    assert "seg-alert" in html and "gapped" in html
    assert "border:" not in html and "stroke" not in html


def test_a_column_with_no_failures_is_rounded_on_top():
    html = daily_activity_chart(_days([(10, 0)]), title="x")
    assert "seg-ok v100 capped" in html
    stacked = daily_activity_chart(_days([(10, 10)]), title="x")
    assert "capped" not in stacked  # the failure segment carries the rounding


def test_the_axis_tops_out_on_a_round_number():
    html = daily_activity_chart(_days([(37, 0)]), title="x")
    assert "<span>50</span><span>25</span><span>0</span>" in html


def test_the_axis_does_not_print_zero_twice_when_the_top_is_one():
    html = daily_activity_chart(_days([(1, 0)]), title="x")
    assert "<span>1</span><span>0</span>" in html
    assert "<span>0</span><span>0</span>" not in html


@pytest.mark.parametrize("value, expected", [(1, 1), (4, 4), (7, 10), (37, 50), (120, 200)])
def test_nice_ceiling(value, expected):
    assert charts._nice_ceiling(value) == expected


# ---------------------------------------------------------------------------
# Labels, legends and the table
# ---------------------------------------------------------------------------


def test_values_are_labelled_selectively_not_everywhere():
    html = daily_activity_chart(SAMPLE, title="x")
    labels = re.findall(r'class="col-value">(\d+)<', html)
    assert labels == ["31"], "only the peak is labelled; the axis carries the rest"


def test_axis_labels_are_thinned_so_they_cannot_collide():
    html = daily_activity_chart(_days([(1, 0)] * 30), title="x")
    ticks = re.findall(r'class="tick">([^<]*)</span>', html)
    assert len(ticks) == 30
    assert len([tick for tick in ticks if tick]) <= 8


def test_two_series_always_carry_a_legend_in_words():
    html = daily_activity_chart(SAMPLE, title="x")
    assert "Succeeded" in html and "Failed or refused" in html
    assert 'class="key key-ok"' in html


def test_a_single_series_gets_no_legend_box():
    assert 'class="legend"' not in tool_usage_chart(TOOLS, title="Tools")


def test_every_mark_has_a_native_tooltip():
    html = daily_activity_chart(SAMPLE, title="x")
    assert len(re.findall(r'class="slot" title="', html)) == len(SAMPLE)
    assert "24 succeeded, 3 failed or refused" in html
    assert 'title="search_messages: 60 calls"' in tool_usage_chart(TOOLS, title="x")


def test_charts_are_described_and_carry_no_table():
    html = daily_activity_chart(SAMPLE, title="Calls per day", sub="Last 7 days")
    assert 'role="img"' in html
    assert "aria-label=" in html
    assert "peaking at" in html
    assert '<span class="sub">Last 7 days</span>' in html
    # The exact numbers are in the tooltips, not in a table under the chart.
    assert "<table" not in html and "<details" not in html
    for day in SAMPLE:
        assert day.full in html

    tools = tool_usage_chart(TOOLS, title="Tools")
    assert '<ol class="ranks" aria-label="Tools">' in tools
    assert "<table" not in tools
    for name, count in TOOLS:
        assert name in tools and str(count) in tools


def test_a_ranking_can_carry_a_note_after_each_count():
    html = tool_usage_chart([("PDF", 3), ("Images", 1)], title="Files", unit="files",
                            notes=["2.0 MiB", "1.0 KiB"])
    assert '3<span class="rank-note">2.0 MiB</span>' in html
    assert 'title="Images: 1 file"' in html


def test_values_are_escaped():
    html = tool_usage_chart([("<script>alert(1)</script>", 3)], title="x")
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


# ---------------------------------------------------------------------------
# Empty states and the sparkline
# ---------------------------------------------------------------------------


def test_an_empty_period_says_so_instead_of_drawing_nothing():
    html = daily_activity_chart(_days([(0, 0)] * 7), title="x")
    assert 'class="plot"' not in html
    assert "No call in this period." in html
    assert tool_usage_chart([], title="x") == ""
    assert sparkline([0, 0, 0], label="x") == ""


def test_a_sparkline_is_small_well_formed_and_described():
    svg = sparkline([1, 4, 2, 8], label="15 calls over the last 4 days")
    root = ET.fromstring(svg)
    assert root.get("role") == "img"
    assert root.get("aria-label") == "15 calls over the last 4 days"
    assert root.get("viewBox") == "0 0 110 22"
    bars = root.findall("{http://www.w3.org/2000/svg}rect") or root.findall("rect")
    assert len(bars) == 4
    for bar in bars:
        assert 0 <= float(bar.get("x")) <= 110
        assert 0 <= float(bar.get("y")) <= 22
        assert float(bar.get("height")) >= 2


# ---------------------------------------------------------------------------
# A count over time, one series in columns, the week grid
# ---------------------------------------------------------------------------

POINTS = [charts.Point(f"11/{d:02d}", f"2026-11-{d:02d}", 48000 + d * 7) for d in range(1, 11)]


def test_the_new_charts_need_no_inline_style_or_script():
    grid = [[(d + h) % 4 for h in range(24)] for d in range(7)]
    for html in (
        charts.line_chart(POINTS, title="Messages", value_name="Messages", unit="messages"),
        charts.column_chart(POINTS, title="Per month", value_name="Messages",
                            unit="messages", column="Month"),
        charts.week_heatmap(grid, title="When", unit="calls", zone="UTC"),
    ):
        assert " style=" not in html and "<script" not in html


def test_the_line_fits_the_values_instead_of_starting_at_zero():
    html = charts.line_chart(POINTS, title="Messages", value_name="Messages", unit="messages")
    scale = re.findall(r"<span>([\d,]+)</span>", html.split('class="scale"')[1])[:3]
    low = int(scale[-1].replace(",", ""))
    assert 47000 < low < 48007  # close under the smallest value, not 0
    ET.fromstring(re.search(r"<svg.*?</svg>", html, re.S).group(0))  # well-formed
    assert "from 48,007 on" in html and "+63 messages" in html
    assert "2026-11-10: 48,070 messages" in html  # in a tooltip


def test_a_line_needs_two_points():
    assert charts.line_chart(POINTS[:1], title="x", value_name="y", unit="z") == ""


def test_columns_of_one_series_have_no_legend_and_skip_an_empty_chart():
    html = charts.column_chart(POINTS, title="Per month", value_name="Messages",
                               unit="messages", column="Month")
    assert 'class="legend"' not in html
    assert _columns(html)[-1] == max(_columns(html))
    empty = [charts.Point("a", "a", 0)]
    assert charts.column_chart(empty, title="x", value_name="y", unit="z", column="w") == ""


def test_the_week_grid_shades_by_count():
    grid = [[0] * 24 for _ in range(7)]
    grid[2][14] = 10
    grid[0][9] = 1
    html = charts.week_heatmap(grid, title="When", unit="calls", zone="CET")
    assert 'title="Wed 14:00: 10 calls"' in html and 'class="h5"' in html
    assert 'title="Mon 09:00: 1 call"' in html and 'class="h1"' in html
    assert "Hours in CET" in html and "Busiest" not in html  # the darkest cell says it
    assert html.count("<tr>") == 8  # the hours, then a row per weekday
    assert charts.week_heatmap([[0] * 24] * 7, title="x", unit="y", zone="z") == ""


def test_the_stacked_chart_names_its_two_series():
    days = [charts.DayPoint("1", "2026-12-01", 1200, 30), charts.DayPoint("2", "2026-12-02", 4, 0)]
    html = charts.daily_activity_chart(days, title="Mail received per day",
                                       names=("Received", "Spam"))
    assert "Received</span>" in html and "Spam</span>" in html
    assert "1,200 received, 30 spam" in html
    assert "Succeeded" not in html
    empty = charts.daily_activity_chart([], title="t", empty="Nothing arrived.")
    assert '<p class="panel-empty">Nothing arrived.</p>' in empty and "<figcaption>" in empty


def test_a_curve_from_nothing_starts_at_zero_and_ends_on_a_round_top():
    points = [charts.Point(str(day), str(day), value)
              for day, value in enumerate([0, 10_000, 40_000, 79_069])]
    html = charts.line_chart(points, title="t", value_name="Messages", unit="messages")
    assert "<span>80,000</span><span>40,000</span><span>0</span>" in html


# --- the year, day by day ----------------------------------------------------

def test_the_year_grid_is_a_week_a_column_and_ends_today():
    import datetime

    today = datetime.date(2026, 12, 9)  # a Wednesday
    days = {today.toordinal(): 4, (today - datetime.timedelta(days=364)).toordinal(): 2}
    html = charts.year_heatmap(days, today, title="Mail activity")
    rows = html.split("<tbody>", 1)[1].split("<tr>")[1:]
    assert len(rows) == 7
    assert all(row.count("<td") == charts.YEAR_WEEKS for row in rows)
    # This week: Monday to today drawn, Thursday to Sunday left out.
    assert sum(row.count('<td class="later">') for row in rows) == 4
    # The first column is the Monday 52 weeks before this week's.
    assert 'title="Mon 8 Dec 2025: 0 messages"' in rows[0].split("</td>", 1)[0]
    assert 'title="Wed 9 Dec 2026: 4 messages"' in html
    assert 'title="Wed 10 Dec 2025: 2 messages"' in html
    assert "6 messages in the last year" in html
    assert "Busiest" not in html  # the darkest cell says it
    # Mon, Wed and Fri are named; the other days only for screen readers.
    assert [row.split("</th>", 1)[0] for row in rows][:3] == [
        '<th scope="row">Mon', '<th scope="row"><span class="sr-only">Tue</span>',
        '<th scope="row">Wed',
    ]
    spans = [int(n) for n in re.findall(r'colspan="(\d+)"', html)]
    assert sum(spans) == charts.YEAR_WEEKS
    assert '<th scope="colgroup" colspan="4">Dec</th>' in html  # December 2025
    assert " style=" not in html and "<script" not in html


def test_the_year_grid_shades_by_fifths_of_the_busy_days():
    import datetime

    today = datetime.date(2026, 12, 9)
    days = {today.toordinal() - n: n + 1 for n in range(10)}
    days[today.toordinal() - 20] = 5000  # one flood does not wash the others out
    html = charts.year_heatmap(days, today, title="t")
    shades = re.findall(r'<span class="h(\d)"></span><span class="sr-only">', html)
    assert {int(s) for s in shades} == {0, 1, 2, 3, 4, 5}
    assert shades.count("5") <= 3
    assert 'title="Sun 6 Dec 2026: 4 messages"><span class="h2">' in html
    empty = charts.year_heatmap({}, today, title="t")
    assert "0 messages in the last year" in empty and "Busiest" not in empty
    assert 'class="h1"></span><span class="sr-only">' not in empty


def test_every_shade_of_the_year_grid_is_in_the_stylesheet():
    from mail_mcp.assets import APP_CSS

    for level in range(6):
        assert f".year .h{level}" in APP_CSS


def test_the_year_grid_speaks_the_language():
    import datetime

    from mail_mcp import i18n

    token = i18n.LANGUAGE.set("fr")
    try:
        html = charts.year_heatmap({}, datetime.date(2026, 12, 9), title="Activité")
    finally:
        i18n.LANGUAGE.reset(token)
    assert 'title="mer. 9 d\u00e9c. 2026\u00a0: 0 message"' in html
    assert 'title="lun. 8 d\u00e9c. 2025\u00a0: 0 message"' in html
    assert "0 message en un an" in html and ">d\u00e9c.</th>" in html
