"""Server-rendered charts.

No charting library and no script: the page ships finished markup, which keeps
the strict Content-Security-Policy intact and works with scripting off.

The bars are HTML, not SVG. A scaled SVG shrinks its own labels, so on a phone
an SVG chart turns into an unreadable thumbnail; HTML bars reflow while the
text keeps its size. Since a strict CSP also forbids inline ``style``
attributes, the magnitudes ride on pre-generated utility classes (``v0``-``v100``)
that :mod:`mail_mcp.assets` emits once.

The marks follow a fixed spec: a bar never fills its slot, the data end is
rounded and the baseline square, 2px of surface separates touching segments
instead of a stroke, gridlines are recessive, values are labelled selectively
rather than on every mark, and text wears text tokens rather than the series
colour. Every chart names its series in words and carries a description for
screen readers; the exact value of every mark is in its tooltip.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from html import escape

from mail_mcp.i18n import full_date, num, pct, short_month, tr, trn, weekdays


def _esc(value: object) -> str:
    return escape(str(value), quote=True)


# How a count reads with its unit, by unit; any other unit is written as given.
_UNITS = {
    "messages": lambda n: trn("{count} message", "{count} messages", n),
    "calls": lambda n: trn("{count} call", "{count} calls", n),
    "events": lambda n: trn("{count} event", "{count} events", n),
    "hours": lambda n: trn("{count} hour", "{count} hours", n),
    "files": lambda n: trn("{count} file", "{count} files", n),
    "articles": lambda n: trn("{count} article", "{count} articles", n),
}
# How many columns a chart has, by what a column is.
_SPANS = {
    "hour": lambda n: trn("{count} hour", "{count} hours", n),
    "day": lambda n: trn("{count} day", "{count} days", n),
    "week": lambda n: trn("{count} week", "{count} weeks", n),
    "month": lambda n: trn("{count} month", "{count} months", n),
    "year": lambda n: trn("{count} year", "{count} years", n),
}


def _count(value: int, unit: str) -> str:
    """A count and its unit, in the language of the page: "3 messages"."""
    words = _UNITS.get(unit)
    return words(value) if words else f"{num(value)} {unit}"


def _span(value: int, column: str) -> str:
    """How many columns: "30 days"."""
    words = _SPANS.get(column.lower())
    return words(value) if words else num(value)


def _pct(value: float, total: float) -> int:
    """A percentage snapped to the utility-class grid."""
    if total <= 0:
        return 0
    return max(0, min(100, round(value / total * 100)))


def _caption(title: str, sub: str) -> str:
    """The title of a chart, and what it covers (a period, a time zone) beside it."""
    extra = f'<span class="sub">{_esc(sub)}</span>' if sub else ""
    return f"<figcaption><span>{_esc(title)}</span>{extra}</figcaption>"


def _nice_ceiling(value: int) -> int:
    """A clean axis top: 1, 2, 5, 10, 20, 50, 100..."""
    if value <= 5:
        return max(1, value)
    step = 1
    while step * 10 < value:
        step *= 10
    for factor in (1, 2, 5, 10):
        if step * factor >= value:
            return step * factor
    return value


def _round_top(value: int) -> int:
    """A round axis top for any size: 80,000 rather than 79,069."""
    if value <= 10:
        return max(1, value)
    step = 1
    while step * 10 < value:
        step *= 10
    for factor in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if step * factor >= value:
            return int(step * factor)
    return value


@dataclass
class DayPoint:
    label: str  # axis label, e.g. "22"
    full: str  # accessible label, e.g. "2026-09-22"
    ok: int
    failed: int

    @property
    def total(self) -> int:
        return self.ok + self.failed


def daily_activity_chart(
    days: Sequence[DayPoint],
    *,
    title: str,
    unit: str = "day",
    names: tuple[str, str] | None = None,
    empty: str = "",
    sub: str = "",
    stacked: bool = True,
) -> str:
    """Calls per day (or hour, week, month), successes and failures stacked.

    Two series, so the legend is always there and both are named; colour only
    reinforces what the words already say. ``names`` renames them (mail
    received and spam use the same chart), the second being the alert one.

    ``stacked=False`` draws one series, the total: the failures are only in
    each column's tooltip, for a chart where they are not the point.
    """
    if not days or not any(day.total for day in days):
        message = empty or tr("No call in this period.")
        return (f'<figure class="chart">{_caption(title, sub)}'
                f'<p class="panel-empty">{_esc(message)}</p></figure>')
    ok_name, alert_name = names or (tr("Succeeded"), tr("Failed or refused"))
    unit_name = "calls"

    top = _nice_ceiling(max(day.total for day in days))
    peak = max(range(len(days)), key=lambda index: days[index].total)
    label_every = max(1, len(days) // 7)

    midpoint = top // 2
    scale = (
        f"<span>{num(top)}</span><span>{num(midpoint)}</span><span>0</span>"
        if 0 < midpoint < top
        else f"<span>{num(top)}</span><span>0</span>"
    )

    columns = []
    for index, day in enumerate(days):
        # Two levels: the column's height is the day against the axis, and each
        # segment's height is its share of that column.
        column_height = _pct(day.total, top)
        segments = []
        # A floor keeps a lone failure from rounding away; the exact count is in
        # the tooltip and the table, so it costs a little area, not the truth.
        # Whatever it takes comes out of the success segment, so the two always
        # add up to the column.
        alert_share = max(6, _pct(day.failed, day.total)) if day.failed and stacked else 0
        if not stacked:
            if day.total:
                segments.append('<span class="seg seg-ok v100 capped"></span>')
        elif day.failed:
            gap = " gapped" if day.ok else ""
            segments.append(f'<span class="seg seg-alert v{alert_share}{gap}"></span>')
        if day.ok and stacked:
            share = 100 - alert_share
            segments.append(
                f'<span class="seg seg-ok v{share}{"" if day.failed else " capped"}"></span>'
            )
        value = (
            f'<span class="col-value">{num(day.total)}</span>'
            if index == peak and day.total
            else ""
        )
        if stacked:
            tip = (f"{_esc(day.full)}: {num(day.ok)} {_esc(ok_name.lower())}, "
                   f"{num(day.failed)} {_esc(alert_name.lower())}")
        else:
            tip = f"{_esc(day.full)}: {_esc(_count(day.total, unit_name))}" + (
                f", {num(day.failed)} {_esc(alert_name.lower())}" if day.failed else "")
        columns.append(
            f'<div class="slot" title="{tip}">'
            f'<span class="col v{column_height}">{value}{"".join(segments)}</span></div>'
        )

    axis = "".join(
        f'<span class="tick">{_esc(day.label) if index % label_every == 0 else ""}</span>'
        for index, day in enumerate(days)
    )
    total_ok = sum(day.ok for day in days)
    total_failed = sum(day.failed for day in days)
    span, peak_value, peak_when = _span(len(days), unit), num(days[peak].total), days[peak].full
    if not stacked:
        label = tr("{title}: {total} over {span}, peaking at {peak} on {when}.", title=title,
                   total=_count(total_ok + total_failed, unit_name), span=span,
                   peak=peak_value, when=peak_when)
        return f"""
<figure class="chart">
  {_caption(title, sub)}
  <div class="plot" role="img" aria-label="{_esc(label)}">
    <div class="scale" aria-hidden="true">{scale}</div>
    <div class="cols">{"".join(columns)}</div>
    <div class="axis" aria-hidden="true">{axis}</div>
  </div>
</figure>"""

    label = tr("{title}: {ok} and {failed} over {span}, peaking at {peak} on {when}.",
               title=title, ok=f"{num(total_ok)} {ok_name.lower()}",
               failed=f"{num(total_failed)} {alert_name.lower()}", span=span,
               peak=peak_value, when=peak_when)
    return f"""
<figure class="chart">
  {_caption(title, sub)}
  <p class="legend">
    <span><span class="key key-ok"></span>{_esc(ok_name)}</span>
    <span><span class="key key-alert"></span>{_esc(alert_name)}</span>
  </p>
  <div class="plot" role="img" aria-label="{_esc(label)}">
    <div class="scale" aria-hidden="true">{scale}</div>
    <div class="cols">{"".join(columns)}</div>
    <div class="axis" aria-hidden="true">{axis}</div>
  </div>
</figure>"""


def tool_usage_chart(
    counts: Sequence[tuple[str, int]],
    *,
    title: str,
    unit: str = "calls",
    sub: str = "",
    notes: Sequence[str] | None = None,
    marks: Sequence[str] | None = None,
    shown: Sequence[str] | None = None,
    top: int | None = None,
) -> str:
    """A ranking (tools, senders, domains...): the name and its count on one
    line, a bar under them. One series, so no legend. ``notes`` adds a short
    word after each count, a size for instance; ``marks`` puts markup before
    each name (a face, an icon), already escaped; ``shown`` writes each value
    in place of its count (a size in bytes, for instance); ``top`` is the
    value of a full bar (100 for percentages), the biggest count otherwise.
    """
    if not counts:
        return ""
    top = top or max(count for _, count in counts)

    def said(index: int, count: int) -> str:
        return shown[index] if shown else _count(count, unit)

    rows = "".join(
        f'<li class="rank{" with-mark" if marks else ""}"'
        f' title="{_esc(name)}: {_esc(said(index, count))}">'
        + (f'<span class="rank-mark">{marks[index]}</span>' if marks else "")
        + f'<span class="rank-label">{_esc(name)}</span>'
        f'<span class="rank-value">{_esc(shown[index]) if shown else num(count)}'
        + (f'<span class="rank-note">{_esc(notes[index])}</span>' if notes else "")
        + "</span>"
        f'<span class="rank-track" aria-hidden="true">'
        f'<span class="bar w{max(1, _pct(count, top))}"></span></span>'
        f"</li>"
        for index, (name, count) in enumerate(counts)
    )
    return f"""
<figure class="chart">
  {_caption(title, sub)}
  <ol class="ranks" aria-label="{_esc(title)}">{rows}</ol>
</figure>"""


def sparkline(values: Sequence[int], *, label: str) -> str:
    """A connector's last fortnight, small enough to sit in a card header.

    This one stays SVG: it carries no text, so scaling it costs nothing.
    """
    if not values or not any(values):
        return ""
    width, height = 110, 22
    top = max(values)
    slot = width / len(values)
    bar_w = max(2.0, slot - 2)
    marks = []
    for index, value in enumerate(values):
        if not value:
            continue
        bar_h = max(2.0, (value / top) * (height - 2))
        x = index * slot
        marks.append(
            f'<rect class="c-ok" x="{x:.2f}" y="{height - bar_h:.2f}" '
            f'width="{bar_w:.2f}" height="{bar_h:.2f}" rx="1.5"/>'
        )
    return (
        f'<svg class="c-spark" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{_esc(label)}">{"".join(marks)}</svg>'
    )


@dataclass
class Point:
    label: str  # short, under the axis
    full: str  # in the tooltip and the table
    value: int


def column_chart(
    points: Sequence[Point],
    *,
    title: str,
    value_name: str,
    unit: str,
    column: str,
    label_every: int | None = None,
    sub: str = "",
) -> str:
    """One series in columns (mail received per month). No legend: the title names it.

    ``label_every=1`` prints every label as given, for points whose labels were
    already thinned (a year at each January, a month at each quarter).
    """
    if not points or not any(point.value for point in points):
        return ""
    top = _nice_ceiling(max(point.value for point in points))
    peak = max(range(len(points)), key=lambda index: points[index].value)
    label_every = label_every or max(1, len(points) // 8)
    midpoint = top // 2
    scale = (
        f"<span>{num(top)}</span><span>{num(midpoint)}</span><span>0</span>"
        if 0 < midpoint < top
        else f"<span>{num(top)}</span><span>0</span>"
    )
    columns = []
    for index, point in enumerate(points):
        value = (
            f'<span class="col-value">{num(point.value)}</span>' if index == peak else ""
        )
        segment = (
            '<span class="seg seg-ok capped v100"></span>' if point.value else ""
        )
        columns.append(
            f'<div class="slot" title="{_esc(point.full)}: {_esc(_count(point.value, unit))}">'
            f'<span class="col v{_pct(point.value, top)}">{value}{segment}</span></div>'
        )
    axis = "".join(
        f'<span class="tick">{_esc(point.label) if index % label_every == 0 else ""}</span>'
        for index, point in enumerate(points)
    )
    label = tr("{title}: {total} over {span}, the most in {when} with {peak}.", title=title,
               total=_count(sum(p.value for p in points), unit), span=_span(len(points), column),
               when=points[peak].full, peak=num(points[peak].value))
    return f"""
<figure class="chart">
  {_caption(title, sub)}
  <div class="plot" role="img" aria-label="{_esc(label)}">
    <div class="scale" aria-hidden="true">{scale}</div>
    <div class="cols">{"".join(columns)}</div>
    <div class="axis" aria-hidden="true">{axis}</div>
  </div>
</figure>"""


def line_chart(
    points: Sequence[Point], *, title: str, value_name: str, unit: str, note: str = "",
    sub: str = "",
) -> str:
    """A count over time, as a line. The scale fits the values and does not start
    at zero: a mailbox of 48,000 messages gaining 300 would otherwise be flat.
    ``note`` says, under the plot, how the values were worked out.
    """
    if len(points) < 2:
        return ""
    values = [point.value for point in points]
    low, high = min(values), max(values)
    if low <= high * 0.2:
        # A curve that starts near nothing reads best from zero, to a round top.
        low, high = 0, _round_top(high)
    else:
        pad = max(1, round((high - low) * 0.1))
        low, high = max(0, low - pad), high + pad
    width, height = 600.0, 160.0
    step = width / (len(points) - 1)

    def y(value: int) -> float:
        return height - (value - low) / (high - low) * height

    coords = " ".join(
        f"{index * step:.1f},{y(point.value):.1f}" for index, point in enumerate(points)
    )
    area = f"0,{height:.0f} {coords} {width:.0f},{height:.0f}"
    hits = "".join(
        f'<rect class="hit" x="{max(0.0, index * step - step / 2):.1f}" y="0" '
        f'width="{step:.1f}" height="{height:.0f}">'
        f"<title>{_esc(point.full)}: {_esc(_count(point.value, unit))}</title></rect>"
        for index, point in enumerate(points)
    )
    middle = (low + high) // 2
    first, last = points[0], points[-1]
    change = last.value - first.value
    label = tr("{title}: from {first} on {first_when} to {last} on {last_when}, {change}.",
               title=title, first=num(first.value), first_when=first.full,
               last=num(last.value), last_when=last.full,
               change=("+" if change >= 0 else "\u2212") + _count(abs(change), unit))
    return f"""
<figure class="chart">
  {_caption(title, sub)}
  <div class="plot line-plot" role="img" aria-label="{_esc(label)}">
    <div class="scale" aria-hidden="true">
      <span>{num(high)}</span><span>{num(middle)}</span><span>{num(low)}</span></div>
    <svg class="line-svg" viewBox="0 0 {width:.0f} {height:.0f}" preserveAspectRatio="none"
      aria-hidden="true">
      <polygon class="c-area" points="{area}"/>
      <polyline class="c-line" points="{coords}"/>
      {hits}
    </svg>
    <div class="axis axis-ends" aria-hidden="true">
      <span>{_esc(first.label)}</span><span>{_esc(last.label)}</span></div>
  </div>
  {f'<p class="chart-note">{_esc(note)}</p>' if note else ""}
</figure>"""


def week_heatmap(
    grid: Sequence[Sequence[int]], *, title: str, unit: str, zone: str, sub: str = ""
) -> str:
    """Weekday by hour, darker where there is more. Counts are in every cell for
    screen readers and in the tooltips; the shade only orders them.
    """
    top = max((value for row in grid for value in row), default=0)
    if not top:
        return ""
    head = "".join(
        f'<th scope="col">{hour if hour % 6 == 0 else ""}'
        f'{"" if hour % 6 == 0 else f"<span class=sr-only>{hour}</span>"}</th>'
        for hour in range(24)
    )
    body = []
    days = weekdays()
    for day, row in zip(days, grid, strict=False):
        cells = "".join(
            f'<td class="h{0 if not value else max(1, -(-5 * value // top))}" '
            f'title="{_esc(day)} {hour:02d}:00: {_esc(_count(value, unit))}">'
            f'<span class="sr-only">{num(value)}</span></td>'
            for hour, value in enumerate(row)
        )
        body.append(f'<tr><th scope="row">{_esc(day)}</th>{cells}</tr>')
    shades = "".join(f'<span class="h{level}"></span>' for level in range(1, 6))
    # The darkest cell says when it is busiest: no sentence for it.
    return f"""
<figure class="chart">
  {_caption(title, sub or tr("Hours in {zone}", zone=zone))}
  <p class="legend">
    <span class="heat-key" aria-hidden="true">{_esc(tr("Fewer"))}{shades}{_esc(tr("More"))}</span>
  </p>
  <div class="table-wrap"><table class="heat">
    <caption class="sr-only">{_esc(tr("{title}, by weekday and hour", title=title))}</caption>
    <thead><tr><th scope="col"><span class="sr-only">{tr('Day')}</span></th>{head}</tr></thead>
    <tbody>{"".join(body)}</tbody>
  </table></div>
</figure>"""


YEAR_WEEKS = 53  # columns of the year grid: this week and the 52 before


def year_heatmap(
    days: dict[int, int], today: date, *, title: str, unit: str = "messages"
) -> str:
    """A year day by day, a week a column and a day a cell, as on GitHub.

    ``days`` holds a count by ``date.toordinal()``. The grid ends on today and
    starts on the Monday 52 weeks before this week's. Five shades split the
    days that have mail into fifths, so one very busy day does not leave every
    other day pale; the count of each day is in its tooltip and, for screen
    readers, in the cell.
    """
    last = today.toordinal()
    first = last - today.weekday() - (YEAR_WEEKS - 1) * 7
    counts = [days.get(ordinal, 0) for ordinal in range(first, last + 1)]
    total = sum(counts)
    busy = sorted(value for value in counts if value)
    cuts = [busy[int(len(busy) * share)] for share in (0.2, 0.4, 0.6, 0.8)] if busy else []

    def level(value: int) -> int:
        return 1 + sum(1 for cut in cuts if value > cut) if value else 0

    names = weekdays()
    # The months over the columns: one heading per run of weeks whose Monday
    # falls in the same month, left blank when the run is too short to hold it.
    runs: list[list[int]] = []
    for week in range(YEAR_WEEKS):
        month = date.fromordinal(first + week * 7).month
        if runs and runs[-1][0] == month:
            runs[-1][1] += 1
        else:
            runs.append([month, 1])
    head = "".join(
        f'<th scope="colgroup" colspan="{span}">{_esc(short_month(month)) if span > 1 else ""}</th>'
        for month, span in runs
    )
    rows = []
    for weekday in range(7):
        cells = []
        for week in range(YEAR_WEEKS):
            ordinal = first + week * 7 + weekday
            if ordinal > last:
                cells.append('<td class="later"></td>')
                continue
            day = date.fromordinal(ordinal)
            value = counts[ordinal - first]
            said = tr("{day}: {count}", day=full_date(day.day, day.month, day.year, weekday),
                      count=_count(value, unit))
            cells.append(
                f'<td title="{_esc(said)}"><span class="h{level(value)}"></span>'
                f'<span class="sr-only">{_esc(said)}</span></td>'
            )
        label = _esc(names[weekday])
        if weekday % 2 or weekday == 6:  # Mon, Wed, Fri are named, as on GitHub
            label = f'<span class="sr-only">{label}</span>'
        rows.append(f'<tr><th scope="row">{label}</th>{"".join(cells)}</tr>')
    shades = "".join(f'<span class="h{n}"></span>' for n in range(1, 6))
    if unit == "files":
        sub = trn("{count} file in the last year", "{count} files in the last year", total)
    elif unit == "articles":
        sub = trn("{count} article in the last year", "{count} articles in the last year", total)
    else:
        sub = trn("{count} message in the last year", "{count} messages in the last year",
                  total)
    return f"""
<figure class="chart year-chart">
  {_caption(title, sub)}
  <p class="legend">
    <span class="heat-key" aria-hidden="true">{_esc(tr("Fewer"))}{shades}{_esc(tr("More"))}</span>
  </p>
  <div class="table-wrap to-end"><table class="year">
    <caption class="sr-only">{_esc(tr("{title}, by day", title=title))}</caption>
    <thead><tr><th scope="col"><span class="sr-only">{_esc(tr("Day"))}</span></th>{head}</tr>
    </thead>
    <tbody>{"".join(rows)}</tbody>
  </table></div>
</figure>"""


def theme_cloud(
    labels: Sequence[str],
    counts: Sequence[int],
    *,
    title: str,
    sub: str,
    total: int,
    unit: str = "messages",
) -> str:
    """Themes as a cloud: the more messages a theme has, the bigger its name
    (six sizes, by the square root of its share of the biggest, so that the
    area of a name follows its count), the biggest in the middle. The count
    and share of each theme of ``total`` are in its tooltip and for screen
    readers.
    """
    themes = [(label, count) for label, count in zip(labels, counts, strict=True) if count > 0]
    if not themes:
        return ""
    top = max(count for _, count in themes)
    ranked = sorted(themes, key=lambda theme: -theme[1])
    # Biggest first in the middle, then one to each side, and so on.
    before, after = ranked[1::2], ranked[0::2]
    words = []
    for label, count in [*reversed(before), *after]:
        size = max(1, min(6, math.ceil(6 * math.sqrt(count / top))))
        said = _count(count, unit)
        share = f", {pct(count / total)}" if total else ""
        # The dots between the words of a name lighter than the words, so
        # that two names side by side read as two.
        name = ' <span class="sep">·</span> '.join(_esc(word) for word in label.split(" · "))
        words.append(
            f'<li class="size{size}" title="{_esc(label)}: {_esc(said)}{share}">{name}'
            f'<span class="sr-only">: {_esc(said)}</span></li>'
        )
    return f"""
<figure class="chart">
  {_caption(title, sub)}
  <ul class="cloud" aria-label="{_esc(title)}">{"".join(words)}</ul>
</figure>"""
