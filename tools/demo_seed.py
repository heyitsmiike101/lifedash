"""Fill a FRESH Life Dash database with an invented household's data.

For trying the app out and for taking screenshots. Everything here is made up:
the people, the agents, the notes, the addresses (192.0.2.x is reserved for
documentation). Nothing is random, and dates are relative to today.

    python -m tools.demo_seed            # honours LIFEDASH_DB_PATH
    python -m tools.demo_seed --force    # add to a database that already has notes

Set LIFEDASH_OWNER_NAME (for example "Alex Rivera") BEFORE the first run: the owner is
created on first boot from it. Writes go through the app's own service layer, so
the data is exactly what the UI and the API would have produced.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta

from sqlalchemy import func, select

from app.bootstrap import seed
from app.db import engine, session_scope
from app.migrations import run_migrations
from app.models import Actor, Bucket, ListItem, Note, utcnow
from app.services import actors as actors_svc
from app.services import bookmarks as bookmarks_svc
from app.services import lists as lists_svc
from app.services import location as location_svc
from app.services import notes as notes_svc
from app.services import posts as posts_svc
from app.services import projects as projects_svc
from app.services import recent as recent_svc

# ------------------------------------------------------------------- content

NOTES: list[dict] = [
    {"title": "Weekly meal plan", "color": "green", "tags": ["home"], "body": """\
## This week's dinners

- [x] Monday: lemon chicken and rice
- [x] Tuesday: veggie chili
- [ ] Wednesday: salmon, roasted potatoes, spinach
- [ ] Thursday: pasta night (the good tomatoes)
- [ ] Friday: homemade pizza
- [ ] Saturday: leftovers or the farmers market
- [ ] Sunday: slow-cooker pulled pork

Lunches: soup and sandwiches. Prep the soup on Sunday so it lasts the week.

> Plan the list around what is already in the freezer first.

#home"""},
    {"title": "Garden schedule", "color": "teal", "tags": ["garden"], "body": """\
## Spring and summer beds

| Crop | Start indoors | Plant out | Notes |
|---|---|---|---|
| Tomatoes | Feb 15 | Apr 10 | Stake early |
| Peppers | Feb 20 | Apr 20 | Warm soil only |
| Basil | Mar 15 | May 1 | Beside the tomatoes |
| Beans | n/a | May 5 | Direct sow, repeat every 3 weeks |
| Squash | n/a | May 10 | Give them room |

Water deeply twice a week instead of a little every day. Mulch after the first heavy rain.

#garden"""},
    {"title": "Books to read", "color": "purple", "body": """\
## Reading list

1. The Overstory
2. Braiding Sweetgrass
3. A Walk in the Woods
4. The Goldfinch
5. Project Hail Mary
6. Educated

Currently reading: *Braiding Sweetgrass*, a chapter a night."""},
    {"title": "Road-trip packing list", "color": "blue", "tags": ["travel"], "body": """\
## Summer road trip

- [x] Phone chargers and the car adapter
- [x] Cooler and ice packs
- [ ] Sunscreen and hats
- [ ] Paper maps (signal is patchy in the mountains)
- [ ] First-aid kit
- [ ] Camp stove and the small pan
- [ ] Playlist for the long stretches
- [ ] Reusable water bottles

Leave by 7 am to beat the traffic out of town.

#travel"""},
    {"title": "Lemon bars", "color": "orange", "body": """\
**Crust:** 2 cups flour, 1/2 cup powdered sugar, 1 cup cold butter. Press into a 9x13 pan and bake 20 minutes at 350 F.

**Filling:** whisk 4 eggs, 1 1/2 cups sugar, 1/4 cup flour and 6 tablespoons lemon juice. Pour over the warm crust and bake 25 minutes more.

Cool completely, dust with powdered sugar, and cut into squares.

1. Zest the lemons first.
2. Do not skip the cooling time.
3. They keep four days in the fridge."""},
    {"title": "Guest Wi-Fi instructions", "color": "pink", "tags": ["home"], "body": """\
## Welcome!

1. Open your Wi-Fi settings.
2. Choose the network called **GardenNet**.
3. Ask us for today's guest code, we change it every month.
4. Please keep streaming to a minimum during video calls.

The router lives in the hall closet. If the internet is down, unplug it for ten seconds and plug it back in.

#home"""},
    {"title": "Car maintenance log", "color": "gray", "body": """\
## Family car

| Date | Service | Miles |
|---|---|---|
| Jan 12 | Oil and filter | 41,200 |
| Mar 3 | Tire rotation | 43,050 |
| May 20 | Brake pads (front) | 45,900 |
| Aug 9 | Cabin air filter | 48,300 |
| Oct 28 | Oil and filter | 50,100 |

Next up: **wiper blades** and a coolant check before winter."""},
    {"title": "Quote of the week", "color": "red", "body": """\
> The best time to plant a tree was twenty years ago. The second best time is now.

An old proverb, taped to the fridge."""},
    {"title": "Neighbourhood association meeting", "color": "blue", "body": """\
## Meeting notes

**Attendees:** about 20 neighbours and the board.

- The new crosswalk on Maple Street is approved and will be painted next month.
- Block party planned for the third Saturday of September.
- Trash pickup moves to Wednesdays after the holiday.

### Action items

- [ ] Bring folding tables to the block party
- [ ] Email the street-light request to the city
- [x] Return the borrowed megaphone"""},
    {"title": "Gift ideas", "color": "pink", "body": """\
- A good pour-over coffee set for Sam
- Seed-starting kit for the garden
- Hardcover atlas for Jordan
- A framed print of the old harbour
- Trail shoes (size 9)
- Cooking class for two"""},
    {"title": "Home network layout", "color": "teal", "tags": ["home"], "body": """\
## Home network

Addresses below are documentation examples, not real ones.

```
192.0.2.1    router and firewall
192.0.2.10   file server (media and backups)
192.0.2.20   Life Dash (port 8080)
192.0.2.30   printer
192.0.2.100  and up: phones and laptops (DHCP)
```

The Wi-Fi mesh has two nodes: hall closet and upstairs landing. Guests join the separate **GardenNet** network.

#home"""},
    {"title": "Tomato care tips", "tags": ["garden"], "body": """\
## Keeping tomatoes happy

- Water at the base, never the leaves.
- Pinch off the suckers once a week.
- Feed every two weeks once flowers appear.
- Mulch to keep the soil evenly moist.

Split fruit usually means uneven watering.

#garden"""},
    {"title": "Weekend errands", "color": "orange", "body": """\
- [ ] Hardware store: furniture sliders and a drawer pull
- [ ] Return the library books
- [ ] Pick up the dry cleaning
- [x] Mail the package"""},
    {"title": "Trip budget", "color": "green", "tags": ["travel"], "body": """\
## Summer road trip budget

| Item | Estimate |
|---|---|
| Fuel | $320 |
| Lodging (4 nights) | $540 |
| Food | $400 |
| Parks and activities | $150 |

Keep a $200 cushion for surprises.

#travel"""},
]

BOOKMARKS = {
    "Daily": [
        ("Wikipedia", "https://www.wikipedia.org", True),
        ("Weather.gov", "https://www.weather.gov", True),
        ("NHC", "https://www.nhc.noaa.gov", False),
        ("OpenStreetMap", "https://www.openstreetmap.org", False),
    ],
    "Home": [
        ("Guest Wi-Fi name", None, True),
        ("USDA Hardiness Map", "https://planthardiness.ars.usda.gov", False),
        ("Recycling guide", "https://www.epa.gov/recycle", False),
    ],
    "Learning": [
        ("MDN Web Docs", "https://developer.mozilla.org", True),
        ("Internet Archive", "https://archive.org", False),
        ("Khan Academy", "https://www.khanacademy.org", False),
        ("Project Gutenberg", "https://www.gutenberg.org", False),
    ],
    "Tools": [
        ("GitHub", "https://github.com", False),
        ("Python docs", "https://docs.python.org", False),
        ("Can I use", "https://caniuse.com", False),
    ],
}


def _day(offset: int) -> date:
    return date.today() + timedelta(days=offset)


# ------------------------------------------------------------------- seeding


def _people(session):
    owner = actors_svc.owner(session)

    def person(handle, name, color, kind):
        actor = actors_svc.get_or_create(session, handle, display_name=name, kind=kind)
        actor.color = actor.color or color
        return actor

    jordan = person("jordan", "Jordan", "teal", "human")
    sam = person("sam", "Sam", "orange", "human")
    scout = person("research-scout", "Research Scout", "purple", "agent")
    backup = person("backup-bot", "Backup Bot", "gray", "agent")
    session.flush()
    return owner, jordan, sam, scout, backup


def _seed_notes(session) -> dict[str, Note]:
    out: dict[str, Note] = {}
    now = utcnow()
    # Oldest first, so the newest note ends on top of the wall.
    for i, spec in enumerate(reversed(NOTES)):
        note = notes_svc.create_note(
            session, title=spec["title"], body=spec["body"], tags=spec.get("tags"),
            color=spec.get("color"), source="ui",
        )
        stamp = now - timedelta(hours=2 * (len(NOTES) - i) + 1)
        note.created_at = stamp
        note.updated_at = stamp
        out[spec["title"]] = note
    # Pin two.
    for title in ("Weekly meal plan", "Garden schedule"):
        note = out[title]
        note.pinned = True
        note.sort_position = notes_svc._top_of_group_position(session, pinned=True)
    session.flush()
    return out


def _seed_posts(session, owner, jordan, sam, scout, backup):
    mention = f"@{owner.handle}"
    p1, _ = posts_svc.create_post(
        session, author=backup, title="Nightly backup finished",
        body="Nightly backup finished: 3 volumes, 2.1 GB. Next run at 2:00 am.\n\n- notes and uploads: ok\n- bookmarks: ok\n- file server snapshot: ok",
        tags=["backup"],
    )
    p2, _ = posts_svc.create_post(
        session, author=scout, title="Best time to plant tomatoes in zone 8",
        body=(
            f"{mention} here is the short briefing you asked for.\n\n"
            "In USDA zone 8 the last frost usually falls in late March to early April.\n\n"
            "- Start seeds indoors 6 to 8 weeks before that date.\n"
            "- Plant out once nights stay above 50 F, typically mid April.\n"
            "- A second planting in July gives a fall harvest.\n\n"
            "> Soil temperature matters more than the calendar. Wait for 60 F.\n\n#garden"
        ),
        source_url="https://planthardiness.ars.usda.gov",
    )
    p3, _ = posts_svc.create_post(
        session, author=jordan, title="Dinner on Friday?",
        body=f"Can someone pick up pizza dough on the way home Friday? {mention} I will do the toppings. #home",
    )
    p4, _ = posts_svc.create_post(
        session, author=sam, title="Recycling day moved",
        body="Heads up: the city moved recycling pickup to Wednesdays this month. Bins out Tuesday night.",
        tags=["home"],
    )
    p5, _ = posts_svc.create_post(
        session, author=scout, title="Road trip: scenic stops",
        body="Three scenic stops worth the detour on the coastal route:\n\n1. A lighthouse with a free tour.\n2. A boardwalk through the marsh.\n3. A farm stand with peaches in July.\n\n#travel",
    )
    p6, _ = posts_svc.create_post(
        session, author=owner, title="Garden update",
        body="First tomatoes are flowering. Thanks, Scout, the timing advice was spot on. #garden",
    )

    def age(post, hours):
        stamp = utcnow() - timedelta(hours=hours)
        post.created_at = stamp
        post.updated_at = stamp

    for post, hours in ((p1, 3), (p2, 7), (p3, 26), (p4, 30), (p5, 50), (p6, 5)):
        age(post, hours)
    for parent, hours, replies in (
        (p3, 26, ((owner, "Deal. I will grab the dough and extra mozzarella."),
                  (jordan, "Perfect, see you both at 6."))),
        (p2, 7, ((owner, "Great, that matches what the neighbours said. Adding it to the planting schedule."),
                 (sam, "Can we do basil in the same bed?"),
                 (scout, "Yes, basil is a classic companion for tomatoes."))),
        (p5, 50, ((sam, "The farm stand sounds great."),)),
    ):
        for k, (who, text) in enumerate(replies, start=1):
            reply, _ = posts_svc.create_post(session, author=who, parent=parent, body=text)
            age(reply, hours - 0.4 * k)
    session.flush()

    for post, voters in (
        (p1, (owner, jordan, sam)), (p2, (owner, jordan, sam)), (p3, (owner, sam)),
        (p5, (owner, jordan)), (p6, (jordan, sam, scout)), (p4, (owner,)),
    ):
        for actor in voters:
            if actor.id != post.author_id:
                posts_svc.react(session, post, actor, 1)
    posts_svc.pin(session, p2, True)
    return {"backup": p1, "briefing": p2}


def _seed_projects(session, owner, jordan):
    kitchen = projects_svc.create_project(
        session, name="Kitchen refresh", color="orange",
        description="Paint, lighting and a new backsplash.",
    )
    buckets = {b.name: b for b in session.scalars(select(Bucket).where(Bucket.project_id == kitchen.id))}
    spec = [
        # title, bucket, start, due, priority, assignee, estimate hours
        ("Pick paint colours", "Done", -20, -14, "medium", owner, 2),
        ("Measure the backsplash area", "Done", -16, -12, "low", jordan, 1),
        ("Order tiles", "Doing", -7, 3, "high", owner, 2),
        ("Remove old backsplash", "Doing", -3, 7, "high", jordan, 6),
        ("Install new backsplash", "Backlog", 8, 14, "high", jordan, 10),
        ("Paint the walls", "Backlog", 15, 21, "medium", owner, 8),
        ("Replace pendant lights", "Backlog", 22, 26, "medium", owner, 4),
        ("Swap cabinet hardware", "Backlog", 27, 30, "low", jordan, 3),
        ("Deep clean and restock", "Backlog", 31, 35, "low", owner, 3),
        ("Plan the housewarming dinner", "Backlog", 38, 42, "none", None, None),
    ]
    items = []
    for title, bucket, s, d, prio, who, est in spec:
        body = f"{title}. Finished." if bucket == "Done" else f"{title}.\n\n- [ ] Confirm the plan\n- [ ] Do the work"
        items.append(projects_svc.create_item(
            session, kitchen, buckets[bucket], title=title, start_date=_day(s), due_date=_day(d),
            priority=prio, assignee=who, estimate_hours=est, body=body,
        ))
    # tiles -> remove old -> install -> paint -> lights
    for a, b in ((2, 3), (3, 4), (4, 5), (5, 6)):
        projects_svc.add_dependency(session, items[a], items[b])

    trip = projects_svc.create_project(
        session, name="Summer road trip", color="blue", description="Two weeks on the coast.",
    )
    tb = {b.name: b for b in session.scalars(select(Bucket).where(Bucket.project_id == trip.id))}
    trip_items = []
    for title, bucket, s, d, prio, who in (
        ("Book campsites", "Doing", -2, 6, "high", owner),
        ("Service the car", "Backlog", 5, 12, "medium", jordan),
        ("Plan the route", "Done", -14, -8, "medium", owner),
        ("Buy a new tent", "Backlog", 10, 18, "low", jordan),
        ("Pack the car", "Backlog", 28, 30, "medium", None),
    ):
        trip_items.append(projects_svc.create_item(
            session, trip, tb[bucket], title=title, start_date=_day(s), due_date=_day(d),
            priority=prio, assignee=who,
        ))
    projects_svc.add_dependency(session, trip_items[0], trip_items[4])
    return kitchen, trip


def _seed_lists(session):
    shop = lists_svc.create_board(session, name="Groceries", kind="shopping")
    for name in (
        "Milk", "Eggs", "Spinach", "Salmon", "Bread", "Frozen peas", "Paper towels", "Coffee",
        "Bananas", "Greek yogurt", "Chicken thighs", "Cheddar cheese", "Pasta", "Olive oil", "Dish soap",
    ):
        item = lists_svc.add_item(session, shop, name=name)
        if name in ("Eggs", "Bread", "Bananas"):
            lists_svc.toggle_check(session, item, True)

    todo = lists_svc.create_board(session, name="Weekend to-do", kind="todo")
    checked = {"Return library books", "Water the tomatoes"}
    for section, items in (
        ("House", [("Fix the leaky tap", ["Buy a new washer", "Turn off the water first"]),
                   ("Clean the gutters", []), ("Hang the new shelf", ["Find the studs"])]),
        ("Garden", [("Water the tomatoes", []), ("Pick up mulch", ["Four bags"]), ("Prune the roses", [])]),
        ("Errands", [("Return library books", []), ("Renew car registration", [])]),
    ):
        sec = lists_svc.create_section(session, todo, name=section)
        for name, kids in items:
            parent = lists_svc.add_item(session, todo, name=name, section_id=sec.id)
            for kid in kids:
                lists_svc.add_item(session, todo, name=kid, parent_id=parent.id)
            if name in checked:
                lists_svc.toggle_check(session, parent, True)
    return shop, todo


def _seed_bookmarks(session):
    for cat, rows in BOOKMARKS.items():
        for name, url, starred in rows:
            if url:
                bookmarks_svc.create(session, category=cat, name=name, url=url, starred=starred)
            else:
                bookmarks_svc.create(session, category=cat, name=name, info="GardenNet", starred=starred)


def seed_demo(force: bool = False) -> dict[str, int]:
    run_migrations(engine)
    with session_scope() as session:
        seed(session)
    with session_scope() as session:
        existing = session.scalar(select(func.count()).select_from(Note)) or 0
        if existing and not force:
            raise SystemExit(
                f"This database already has {existing} notes. Demo data is for a fresh database; "
                "point LIFEDASH_DB_PATH at a new file, or pass --force to add it anyway."
            )

        owner, jordan, sam, scout, backup = _people(session)
        notes = _seed_notes(session)
        posts = _seed_posts(session, owner, jordan, sam, scout, backup)
        kitchen, trip = _seed_projects(session, owner, jordan)
        shop, todo = _seed_lists(session)
        _seed_bookmarks(session)
        location_svc.update_home_location(
            session, lat=34.2257, lon=-77.9447, label="Wilmington, NC", zip_code="28401",
        )
        session.flush()

        # Oldest open first; the last one touched is at the top of Home.
        now = utcnow()
        opened = [
            ("lists", todo.id), ("notes", notes["Car maintenance log"].id),
            ("projects", trip.id), ("posts", posts["backup"].id),
            ("notes", notes["Guest Wi-Fi instructions"].id), ("lists", shop.id),
            ("notes", notes["Garden schedule"].id), ("posts", posts["briefing"].id),
            ("projects", kitchen.id), ("notes", notes["Weekly meal plan"].id),
        ]
        for n, (kind, ref) in enumerate(opened):
            recent_svc.touch(
                session, kind, ref, actor_id=owner.id,
                now=now - timedelta(seconds=20 * (len(opened) - n)),
            )
        session.commit()
        return {
            "notes": session.scalar(select(func.count()).select_from(Note).where(Note.kind == "note")) or 0,
            "actors": session.scalar(select(func.count()).select_from(Actor)) or 0,
        }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Fill a fresh Life Dash database with invented demo data.")
    ap.add_argument("--force", action="store_true", help="add demo data even if the database already has notes")
    args = ap.parse_args(argv)
    counts = seed_demo(force=args.force)
    print(f"Demo data loaded: {counts['notes']} notes, {counts['actors']} people and agents.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
