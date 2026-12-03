"""Phase 124: humanised item dates across Projects (slice 6C).

The board card, list row, calendar chip tooltip and homepage square all used
to print an item's `due_date` as the bare ISO string SQLite hands back --
readable enough for a computer, but it made a person do date arithmetic
("is 2026-09-10 next week or already gone?") just to read a card. This module
tests the one filter that fixes that everywhere at once: `due_label()`
(app/templating.py), which every one of those templates now calls instead of
printing `it.due_date` directly. `today` is always passed in explicitly here
(never read off the real clock) so these are exact-day boundary checks, not
timing-dependent ones.
"""

from __future__ import annotations

from datetime import date

from app.templating import due_label


def test_none_renders_as_an_em_dash():
    assert due_label(None, date(2026, 9, 4)) == "—"


def test_today_is_named_rather_than_dated():
    assert due_label(date(2026, 9, 4), date(2026, 9, 4)) == "Today"


def test_tomorrow_is_named_rather_than_dated():
    assert due_label(date(2026, 9, 5), date(2026, 9, 4)) == "Tomorrow"


def test_yesterday_is_named_rather_than_a_generic_overdue_count():
    assert due_label(date(2026, 9, 3), date(2026, 9, 4)) == "Yesterday"


def test_two_or_more_days_overdue_counts_the_days_instead():
    """One day gone is "Yesterday" -- a reader still remembers what day that
    was. Three days gone is just "late", and the count is the useful part."""
    assert due_label(date(2026, 9, 1), date(2026, 9, 4)) == "3d overdue"


def test_a_future_date_in_the_current_year_omits_the_year():
    assert due_label(date(2026, 9, 10), date(2026, 9, 4)) == "Sep 10"


def test_a_date_in_a_different_year_carries_the_year():
    assert due_label(date(2027, 9, 10), date(2026, 9, 4)) == "Sep 10, 2027"


def test_a_long_overdue_date_still_counts_days_not_a_calendar_date():
    """No cap on the day count -- an item overdue since last year is still
    "overdue", and the count is exactly as informative at 611 days as it is
    at 3. (In practice `due_status` would have called this "overdue" for
    board/list colouring the whole time; the filter doesn't need its own
    separate threshold to agree.)"""
    assert due_label(date(2025, 1, 1), date(2026, 9, 4)) == "611d overdue"


def test_accepts_the_iso_string_shape_item_to_dict_hands_templates():
    """Board/list/calendar templates all read `it.due_date` off
    projects_svc.item_to_dict(), which is already `.isoformat()`-ed -- the
    filter has to take that string shape directly, not just a `date`."""
    assert due_label("2026-09-05", date(2026, 9, 4)) == "Tomorrow"


def test_an_unparseable_string_is_returned_unchanged_rather_than_raising():
    assert due_label("not-a-date", date(2026, 9, 4)) == "not-a-date"


def test_the_homepage_renders_with_a_due_item_even_though_overview_shadows_today(client, session):
    """overview.html does `{% set today = (df.days or [None])[0] %}` for the
    weather strip, which shadowed the date the projects card handed to the
    due_label filter -- the homepage 500'd with `date - dict` the moment any
    item had a due date. The projects card reads `today_date` now, and the
    filter falls back to the clock if it is ever handed a non-date again."""
    from datetime import timedelta
    from app.util import local_today
    from app.services import projects as projects_svc
    project = projects_svc.create_project(session, name="Home due check")
    bucket = project.buckets[0] if project.buckets else None
    if bucket is None:
        from sqlalchemy import select
        from app.models import Bucket
        bucket = session.scalar(select(Bucket).where(Bucket.project_id == project.id))
    item = projects_svc.create_item(session, project, bucket, title="Due soon", body="")
    projects_svc.update_item(session, item, due_date=local_today() + timedelta(days=1))
    session.commit()
    r = client.get("/")
    assert r.status_code == 200
    # The card lists what due_soon() returns; whether THIS item is among the
    # first few is not the point -- the point is the page rendered at all,
    # and if it did show the item, the label is the human one.
    # The homepage is a last-opened feed now: it lists the project, not the
    # card or its due label. The point stays that a due item cannot 500 it.
    assert "Home due check" in r.text
    projects_svc.delete_project(session, project) if hasattr(projects_svc, "delete_project") else None
    session.commit()
