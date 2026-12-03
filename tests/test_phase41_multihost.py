"""Many NASes, one share each: you pick the box, then the folder.

This replaces the one-host-many-shares model from v1.5.0. A share is still only
a prefix on a UNC path -- so two entries pointing at the same box behind the
same login still share one SMB session, and editing a label or a share name
must not drop it. What is new is that the entries are otherwise independent:
different hosts, different credentials, and one being asleep says nothing about
the others.

Two invariants are load-bearing and tested here: an unknown host is refused
rather than passed into a UNC path, and two overlapping requests cannot answer
each other's NAS.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.models import KVSetting
from app.services import files as files_svc
from app.services import nas
from tests.fake_nas import DIR, MemoryBackend

PANE = Path("app/templates/partials/files_pane.html").read_text()
FILES_JS = Path("app/static/files.js").read_text()
SETTINGS = Path("app/templates/settings.html").read_text()
# The comments explain what was REMOVED and why, so a test that greps the raw
# file finds the very thing it is checking is gone.
SETTINGS_MARKUP = re.sub(r"\{#.*?#\}", "", SETTINGS, flags=re.S)


def _clear(session):
    for key in (files_svc.CONFIG_KEY, files_svc.SECRET_KEY, files_svc.SHORTCUTS_KEY):
        row = session.get(KVSetting, key)
        if row is not None:
            session.delete(row)
    session.commit()


@pytest.fixture
def two_nas(client, session):
    """Two boxes. Different hosts, so they are genuinely two connections."""
    first = MemoryBackend({"Photos": DIR, "Photos/a.jpg": b"x"})
    second = MemoryBackend({"Backups": DIR, "Backups/db.sql": b"y"})
    files_svc.save_host(
        session, name="nas1", host="nas1.test", share="media",
        username="lifedash", password="hunter2",
    )
    files_svc.save_host(
        session, name="Attic", host="attic.test", share="cold",
        username="lifedash", password="hunter2",
    )
    session.commit()

    cfgs = files_svc.load_config(session)
    nas.set_backend(first, cfgs[0])
    nas.add_test_backend(second, cfgs[1])
    yield first, second
    nas.use_host(None)
    nas.set_backend(None)
    _clear(session)


# --------------------------------------------------------------- the config


def test_a_host_is_saved_and_read_back(client, session):
    entry_id = files_svc.save_host(
        session, name="nas1", host="nas1.test", share="media", username="u",
        password="p",
    )
    session.commit()
    cfgs = files_svc.load_config(session)
    assert len(cfgs) == 1
    assert (cfgs[0].entry_id, cfgs[0].host, cfgs[0].share) == (entry_id, "nas1.test", "media")
    assert cfgs[0].password == "p"
    _clear(session)


def test_ids_are_not_reused_after_a_delete(client, session):
    """An id in a pinned folder must never come to mean a different box."""
    first = files_svc.save_host(session, name="A", host="a", share="s")
    second = files_svc.save_host(session, name="B", host="b", share="s")
    session.commit()
    files_svc.delete_host(session, first)
    session.commit()
    third = files_svc.save_host(session, name="C", host="c", share="s")
    session.commit()
    assert third not in (second,)
    assert {c.entry_id for c in files_svc.load_config(session)} == {second, third}
    _clear(session)


def test_two_hosts_cannot_share_a_name(client, session):
    files_svc.save_host(session, name="nas1", host="a", share="s")
    session.commit()
    with pytest.raises(ValueError, match="already a NAS called"):
        files_svc.save_host(session, name="nas1", host="b", share="s")
    _clear(session)


def test_a_blank_name_falls_back_to_the_hostname(client, session):
    files_svc.save_host(session, name="", host="nas1.test", share="s")
    session.commit()
    assert files_svc.load_config(session)[0].label == "nas1.test"
    _clear(session)


def test_each_host_keeps_its_own_password(client, session):
    a = files_svc.save_host(session, name="A", host="a", share="s", password="pass-a")
    b = files_svc.save_host(session, name="B", host="b", share="s", password="pass-b")
    session.commit()
    got = {c.entry_id: c.password for c in files_svc.load_config(session)}
    assert got == {a: "pass-a", b: "pass-b"}

    # Editing one must not touch the other's.
    files_svc.save_host(session, entry_id=a, name="A", host="a", share="s",
                        password=None, clear_password=True)
    session.commit()
    got = {c.entry_id: c.password for c in files_svc.load_config(session)}
    assert got == {a: "", b: "pass-b"}
    _clear(session)


def test_deleting_a_host_takes_its_password_with_it(client, session):
    a = files_svc.save_host(session, name="A", host="a", share="s", password="pass-a")
    files_svc.save_host(session, name="B", host="b", share="s", password="pass-b")
    session.commit()
    files_svc.delete_host(session, a)
    session.commit()
    assert files_svc.has_password(session, a) is False
    assert json.dumps(session.get(KVSetting, files_svc.SECRET_KEY).value).count("gAAAA") == 1
    _clear(session)


def test_settings_never_sees_a_token(client, session):
    files_svc.save_host(session, name="A", host="a", share="s", password="secret-here")
    session.commit()
    view = files_svc.settings_view(session)
    assert view["hosts"][0]["password_set"] is True
    assert "secret-here" not in json.dumps(view)
    assert "token" not in json.dumps(view)
    _clear(session)


# ------------------------------------------------------------- the migration


def test_v18_turns_one_host_with_shares_into_several_hosts(client, session):
    """The old shape, exactly as v1.5.0 wrote it."""
    from app.migrations.versions import _v18_nas_multi_host

    session.add(KVSetting(key=files_svc.CONFIG_KEY, value={
        "host": "nas1", "share": "Shared",
        "shares": ["Shared", "Media"], "root": "", "username": "lifedash",
        "domain": "", "port": 445, "default_path": "Docs",
    }))
    session.add(KVSetting(key=files_svc.SECRET_KEY, value={"v": 1, "token": "tok"}))
    session.commit()

    _v18_nas_multi_host(session.connection())
    session.commit()
    session.expire_all()

    hosts = session.get(KVSetting, files_svc.CONFIG_KEY).value["hosts"]
    assert [h["share"] for h in hosts] == ["Shared", "Media"]
    assert all(h["host"] == "nas1" for h in hosts)
    assert all(h["username"] == "lifedash" for h in hosts)
    assert all(h["default_path"] == "Docs" for h in hosts)
    # One credential today, now stored per entry -- which is what lets the
    # second box have a different one tomorrow.
    tokens = session.get(KVSetting, files_svc.SECRET_KEY).value["tokens"]
    assert set(tokens) == {h["id"] for h in hosts}
    assert set(tokens.values()) == {"tok"}
    _clear(session)


def test_v18_names_a_lone_share_after_its_box(client, session):
    from app.migrations.versions import _v18_nas_multi_host

    session.add(KVSetting(key=files_svc.CONFIG_KEY, value={
        "host": "nas1", "share": "Shared", "shares": ["Shared"],
        "username": "lifedash", "port": 445,
    }))
    session.commit()
    _v18_nas_multi_host(session.connection())
    session.commit()
    session.expire_all()

    hosts = session.get(KVSetting, files_svc.CONFIG_KEY).value["hosts"]
    assert len(hosts) == 1
    assert hosts[0]["name"] == "nas1"
    _clear(session)


def test_v18_leaves_an_already_converted_config_alone(client, session):
    from app.migrations.versions import _v18_nas_multi_host

    already = {"v": 2, "hosts": [{"id": "h1", "name": "A", "host": "a", "share": "s"}]}
    session.add(KVSetting(key=files_svc.CONFIG_KEY, value=already))
    session.commit()
    _v18_nas_multi_host(session.connection())
    session.commit()
    session.expire_all()
    assert session.get(KVSetting, files_svc.CONFIG_KEY).value == already
    _clear(session)


def test_v18_does_nothing_without_a_nas(client, session):
    from app.migrations.versions import _v18_nas_multi_host

    _clear(session)
    _v18_nas_multi_host(session.connection())   # must not raise
    assert session.get(KVSetting, files_svc.CONFIG_KEY) is None


# ------------------------------------------------------------- choosing one


def test_choosing_a_host_sticks_for_the_request(client, session, two_nas):
    cfgs = files_svc.load_config(session)
    files_svc.apply_host(session, cfgs[1].entry_id)
    assert nas.active_config().host == "attic.test"


def test_naming_no_host_means_the_first(client, session, two_nas):
    files_svc.apply_host(session, None)
    assert nas.active_config().host == "nas1.test"


def test_a_host_can_be_named_by_its_label(client, session, two_nas):
    files_svc.apply_host(session, "Attic")
    assert nas.active_config().host == "attic.test"


def test_an_old_share_link_still_resolves(client, session, two_nas):
    """Every link this app wrote before today said ?share=<name>. A bookmark
    that suddenly means a different box is worse than one that 404s."""
    files_svc.apply_host(session, "cold")
    assert nas.active_config().host == "attic.test"


def test_a_host_that_is_not_configured_is_refused(client, session, two_nas):
    with pytest.raises(nas.NasPathError, match="isn't one of the configured"):
        files_svc.apply_host(session, "../../etc")


def test_a_removed_host_stops_being_selectable(client, session, two_nas):
    cfgs = files_svc.load_config(session)
    gone = cfgs[1].entry_id
    files_svc.delete_host(session, gone)
    session.commit()
    files_svc.apply_config(session)
    with pytest.raises(nas.NasPathError):
        files_svc.apply_host(session, gone)


def test_two_requests_cannot_answer_each_others_nas(client, session, two_nas):
    """The selection is a ContextVar, not a module global. Sync routes run in a
    threadpool, so two requests genuinely overlap -- and a global would let one
    be answered from the other's box, which reads as the NAS misbehaving."""
    import threading

    cfgs = files_svc.load_config(session)
    seen: dict[str, str] = {}

    def pick(ident: str, key: str) -> None:
        nas.use_host(ident)
        seen[key] = nas.active_config().host

    threads = [
        threading.Thread(target=pick, args=(cfgs[0].entry_id, "first")),
        threading.Thread(target=pick, args=(cfgs[1].entry_id, "second")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert seen == {"first": "nas1.test", "second": "attic.test"}


# ------------------------------------------------------------ session reuse


def test_editing_a_share_keeps_the_session(client, session, two_nas):
    """A share is a path prefix, not a login. Reconnecting because someone
    fixed a typo in a label would be a stall with nothing behind it."""
    cfgs = files_svc.load_config(session)
    before = nas._backends[cfgs[0].entry_id]

    files_svc.save_host(
        session, entry_id=cfgs[0].entry_id, name="nas1", host="nas1.test",
        share="pictures", username="lifedash", password=None,
    )
    session.commit()
    files_svc.apply_config(session)

    assert nas._backends[cfgs[0].entry_id] is before
    assert nas._backends[cfgs[0].entry_id]._cfg.share == "pictures"


def test_changing_a_password_drops_only_that_session(client, session, two_nas):
    cfgs = files_svc.load_config(session)
    kept = nas._backends[cfgs[1].entry_id]

    files_svc.save_host(
        session, entry_id=cfgs[0].entry_id, name="nas1", host="nas1.test",
        share="media", username="lifedash", password="a-new-password",
    )
    session.commit()
    files_svc.apply_config(session)

    assert cfgs[0].entry_id not in nas._backends
    assert nas._backends[cfgs[1].entry_id] is kept


# ------------------------------------------------------------------ the page


def test_the_files_page_takes_a_host(client, session, two_nas):
    cfgs = files_svc.load_config(session)
    r = client.get("/files", params={"host": cfgs[1].entry_id})
    assert r.status_code == 200
    assert "Backups" in r.text


def test_an_unknown_host_is_an_error_state_not_a_crash(client, two_nas):
    r = client.get("/files", params={"host": "nope"})
    assert r.status_code == 200
    assert "isn&#39;t one of the configured NAS hosts" in r.text or \
           "isn't one of the configured NAS hosts" in r.text


def test_the_picker_appears_only_with_more_than_one(client, session, two_nas):
    assert 'class="files-shares"' in client.get("/files").text

    cfgs = files_svc.load_config(session)
    files_svc.delete_host(session, cfgs[1].entry_id)
    session.commit()
    assert 'class="files-shares"' not in client.get("/files").text


# ------------------------------------------------------------------ pinning


def test_a_pin_belongs_to_the_nas_it_was_made_on(client, session, two_nas):
    """/Photos on two boxes are two different folders."""
    cfgs = files_svc.load_config(session)
    client.post("/ui/files/shortcut",
                data={"path": "Photos", "label": "Pics", "host": cfgs[0].entry_id},
                headers={"HX-Request": "true"})
    client.post("/ui/files/shortcut",
                data={"path": "Photos", "label": "Other pics", "host": cfgs[1].entry_id},
                headers={"HX-Request": "true"})
    pinned = files_svc.shortcuts(session)
    assert len(pinned) == 2
    assert {p["host"] for p in pinned} == {cfgs[0].entry_id, cfgs[1].entry_id}

    # And only the current box's pins are on the page.
    html = client.get("/files", params={"host": cfgs[1].entry_id}).text
    assert "Other pics" in html
    assert ">Pics<" not in html


def test_a_pin_written_before_hosts_existed_reads_as_the_default(client, session, two_nas):
    """No `host` key at all -- the shape v1.5.0 wrote."""
    session.add(KVSetting(key=files_svc.SHORTCUTS_KEY,
                          value=[{"label": "Old", "path": "Photos"}]))
    session.commit()
    files_svc.apply_config(session)
    assert files_svc.shortcuts(session)[0]["host"] == files_svc.load_config(session)[0].entry_id


# ----------------------------------------------------------- every link says


def test_every_files_link_carries_the_host():
    """A link that forgets it is answered from the default NAS, which looks
    like the folder losing its contents."""
    assert "{% set host_q =" in PANE
    assert "data-host=" in PANE
    assert "share_q" not in PANE


def test_the_client_sends_the_host_it_is_looking_at():
    assert "function currentHost()" in FILES_JS
    assert "dataset.host" in FILES_JS
    assert "currentShare" not in FILES_JS


def test_an_upload_keeps_the_nas_it_started_on():
    """A long upload can outlive the folder it started from; a queue that read
    the current NAS would move the rest of the batch to wherever you browsed."""
    assert "var destHost = currentHost();" in FILES_JS
    assert 'body.append("host", destHost || "");' in FILES_JS


# --------------------------------------------------------------- settings UI


def test_settings_lists_hosts_with_an_add_button():
    assert "data-nas-add" in SETTINGS_MARKUP
    assert "data-nas-edit=" in SETTINGS_MARKUP
    assert "data-nas-del=" in SETTINGS_MARKUP
    # The textarea of share names is gone; a share is one field on one entry.
    assert "<textarea" not in SETTINGS_MARKUP


def test_removing_a_nas_asks_on_the_page_not_in_a_dialog():
    """Two clicks on one button, in line with the others -- not a confirm()
    dialog, which is the browser's rather than ours, and not a panel that opens
    underneath, which is what this was until the panel turned out never to hide
    (see the [hidden] rule in app.css)."""
    assert "data-nas-del-go=" in SETTINGS_MARKUP
    assert "confirm(" not in SETTINGS_MARKUP
    assert "attach-confirm" not in SETTINGS_MARKUP


def test_hidden_beats_any_display_this_app_sets():
    """Four separate bugs in this codebase have been an element with `hidden`
    set and a display rule that quietly outranked it -- most recently a delete
    confirmation sitting open on every fileshare row with a live button in it."""
    css = Path("app/static/app.css").read_text()
    assert "[hidden] { display: none !important; }" in css
