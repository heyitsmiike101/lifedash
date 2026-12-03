"""Nothing in this app grows without a bound.

Three tables and one directory could only ever get bigger. None of them are
bugs you would notice for a year, which is exactly why they need tests: the
symptom is a volume that fills up long after the code that filled it shipped.

Everything here sweeps opportunistically, on the way into the page that
produced the rows -- this app runs no cron.
"""

from __future__ import annotations

import io
from datetime import timedelta

from app.models import StormSnapshot, WeatherCache, utcnow
from app.services import notes as notes_svc
from app.services import weather as weather_svc


def _upload(client, name="stray.pdf", content_type="application/pdf"):
    r = client.post(
        "/ui/notes/upload",
        files={"file": (name, io.BytesIO(b"%PDF-1.4"), content_type)},
    )
    return r.json()["url"].rsplit("/", 1)[-1]


def _age(session, filename, hours):
    from app.models import NoteAsset

    row = session.query(NoteAsset).filter_by(filename=filename).one()
    row.created_at = utcnow() - timedelta(hours=hours)
    session.commit()


# ------------------------------------------------------ abandoned editor uploads


def test_an_upload_no_note_was_ever_saved_around_is_binned(client, session):
    """Drop a file into the editor, close the tab without it ever landing in a
    saved body, and the bytes stayed on the volume forever. The existing
    sweep never saw it: that one compares a body against its previous
    version, and this file was never in any body at all."""
    filename = _upload(client)
    _age(session, filename, hours=48)

    assert notes_svc.trash_orphaned_uploads(session) == 1
    session.commit()
    assert notes_svc.asset_path(filename) is None
    assert notes_svc.trashed_asset_path(filename) is not None


def test_an_upload_still_being_composed_is_left_alone(client, session):
    """The file is written before the note exists -- that is what makes the
    preview appear. Sweeping on sight would delete the attachment out from
    under someone mid-sentence."""
    filename = _upload(client)
    assert notes_svc.trash_orphaned_uploads(session) == 0
    assert notes_svc.asset_path(filename) is not None


def test_an_upload_a_note_links_to_survives(client, session):
    filename = _upload(client)
    notes_svc.create_note(session, body=f"[keep.pdf](/media/{filename})")
    session.commit()
    _age(session, filename, hours=48)

    assert notes_svc.trash_orphaned_uploads(session) == 0
    assert notes_svc.asset_path(filename) is not None


def test_a_post_body_counts_as_a_reference(client, session):
    """Posts render the same markdown and can carry the same /media links.
    Reading only note bodies would bin a live attachment on the posts wall."""
    from app.services import posts as posts_svc

    filename = _upload(client)
    posts_svc.create_post(session, body=f"chart: ![](/media/{filename})")
    session.commit()
    _age(session, filename, hours=48)

    assert notes_svc.trash_orphaned_uploads(session) == 0


def test_a_post_body_counts_as_a_reference(client, session):
    """The other table holding agent-written markdown.

    It was three until a retired section went away -- its item body was one
    of them, so the same sweep has to keep reading the posts those briefings
    became or it would bin the files they link to.
    """
    from app.models import Post

    filename = _upload(client)
    session.add(Post(
        title="a briefing",
        body=f"see [the pdf](/media/{filename})",
    ))
    session.commit()
    _age(session, filename, hours=48)

    assert notes_svc.trash_orphaned_uploads(session) == 0


def test_an_already_trashed_upload_is_not_swept_twice(client, session):
    """It has a trashed_at that starts its retention clock; re-binning would
    reset that clock every time anyone opened Notes, and the file would never
    actually expire."""
    filename = _upload(client)
    note = notes_svc.create_note(session, body=f"[x](/media/{filename})")
    session.commit()
    notes_svc.update_note(session, note, body="")
    session.commit()

    before = session.query(notes_svc.NoteAsset).filter_by(filename=filename).one().trashed_at
    assert notes_svc.trash_orphaned_uploads(session) == 0
    after = session.query(notes_svc.NoteAsset).filter_by(filename=filename).one().trashed_at
    assert before == after


def test_the_sweep_runs_on_the_way_into_notes(client, session):
    filename = _upload(client)
    _age(session, filename, hours=48)

    client.get("/notes")
    session.expire_all()
    assert notes_svc.asset_path(filename) is None


# ------------------------------------------------------------- weather cache


def test_dead_per_storm_cache_rows_are_aged_out(client, session):
    """`advisory:<url>` and `graphics:<url>` embed a storm-specific URL, so
    every storm of every season leaves a row nothing ever reads or overwrites
    again. The fixed keys overwrite in place and were never the problem."""
    session.add(WeatherCache(
        key="advisory:https://nhc.noaa.gov/al012020.shtml",
        payload="last decade's storm", ttl_s=900,
        fetched_at=utcnow() - timedelta(days=200),
    ))
    session.commit()

    assert weather_svc.purge_weather_history(session) >= 1
    session.commit()
    assert session.get(WeatherCache, "advisory:https://nhc.noaa.gov/al012020.shtml") is None


def test_a_current_cache_row_is_never_touched(client, session):
    """The cache is also the stale-while-error fallback -- the dashboard must
    not 500 because NOAA hiccuped during a storm."""
    session.add(WeatherCache(key="nws_forecast:MFL/110,50", payload="{}", ttl_s=900))
    session.commit()

    weather_svc.purge_weather_history(session)
    session.commit()
    assert session.get(WeatherCache, "nws_forecast:MFL/110,50") is not None


def test_last_seasons_snapshots_are_aged_out(client, session):
    session.add(StormSnapshot(
        storm_id="al012020", name="Arthur", threat_level="none",
        captured_at=utcnow() - timedelta(days=400),
    ))
    session.add(StormSnapshot(
        storm_id="al032026", name="Cristobal", threat_level="watch",
        captured_at=utcnow() - timedelta(days=3),
    ))
    session.commit()

    weather_svc.purge_weather_history(session)
    session.commit()
    # Scoped to the two rows this test made: other tests leave snapshots behind
    # and the whole table is not this test's business.
    remaining = {
        s.name for s in session.query(StormSnapshot)
        .filter(StormSnapshot.storm_id.in_(["al012020", "al032026"])).all()
    }
    assert remaining == {"Cristobal"}


def test_the_purge_never_raises(client, session, monkeypatch):
    """A full table is a slow problem. A 500 on the weather page during a
    hurricane is a fast one."""
    def boom(*a, **kw):
        raise RuntimeError("db gone")

    monkeypatch.setattr(session, "scalars", boom)
    assert weather_svc.purge_weather_history(session) == 0
