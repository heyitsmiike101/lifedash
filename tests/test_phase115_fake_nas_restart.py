"""LIFEDASH_FAKE_NAS=1 survives a restart.

The fake NAS wrote a real host entry on first boot, and the second boot
called save_host again with the same label -- which save_host refuses, so the
container crash-looped with "there is already a NAS called 'Fake NAS'". Seen
on the first `docker compose up` after a rebuild on the dev box.
"""

from app.services import files as files_svc
from app.services.nas_memory import install_fake_nas


def test_installing_the_fake_nas_twice_keeps_one_entry(session):
    install_fake_nas(session)
    install_fake_nas(session)
    fakes = [c for c in files_svc.load_config(session) if c.name == "Fake NAS"]
    assert len(fakes) == 1
    session.rollback()
