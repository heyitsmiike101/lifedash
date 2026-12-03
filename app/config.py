"""Runtime configuration.

Everything here is a *first-boot default* only. Anything the user can change at
runtime (most importantly home location) lives in the ``kv_setting`` table and is
resolved from the DB per request -- never read from this module after seeding.
"""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LIFEDASH_", env_file=".env", extra="ignore")

    # Display name of the owner, the human every unassigned device acts as.
    # First-boot default ONLY: bootstrap seeds the actor (handle derived from
    # the name) once; after that the database wins.
    owner_name: str = "Owner"

    # Storage
    db_path: str = "./data/lifedash.db"

    # First-boot home location, and a PLACEHOLDER on purpose.
    #
    # This is somebody's home address, near enough. It does not belong in a
    # repository that can be read by anyone -- so what ships is the geographic
    # centre of the contiguous United States, and the real one is set in
    # Settings -> Location on first run (or via LIFEDASH_HOME_* in .env, which
    # is not tracked). From then on the database value is the only one that
    # matters; nothing reads this module again.
    home_lat: float = 39.8283
    home_lon: float = -98.5795
    home_label: str = "Set your location in Settings"
    home_zip: str = "66952"
    default_radius_mi: int = 50

    # Presentation
    tz: str = "America/New_York"

    # Outbound HTTP identity. NWS and NHC both ask for a real contact address
    # in the User-Agent and are within their rights to refuse without one, so
    # SET THIS -- via LIFEDASH_USER_AGENT -- to something that reaches you.
    # The default is deliberately not an email address: shipping one in a
    # public repo hands it to every scraper that reads the file.
    user_agent: str = "LifeDash/1.0 (+https://github.com/your/fork; set LIFEDASH_USER_AGENT)"

    # Optional shared secret for /api/v1 mutations. Unset = open (LAN-only default).
    api_token: str | None = None

    # Hurricane assessment: auto-promote the weather section at/above this threat.
    hurricane_promote_at: str = "elevated"

    @property
    def sqlalchemy_url(self) -> str:
        return f"sqlite:///{self.db_path}"


settings = Settings()

# The seeded placeholder, pulled out as its own name so a template can ask
# "is this the placeholder or a real place?" without hardcoding the sentence
# a second time (and without importing Settings just to read one default off
# an instance). See _sidebar_context's own "home_label_unset" for the one
# place this actually gets checked.
HOME_LABEL_PLACEHOLDER = Settings.model_fields["home_label"].default
