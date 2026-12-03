"""Note tiles show their IDs; typing one into the search finds the note.

The IDs are visible in the tile footer. Typing an id like "#47" or bare "47"
into the search box should find that note by its id number. The text search
still works because a bare number might also appear in a note's title or body.
"""

from __future__ import annotations


def _note(client, title="test note", body="test body"):
    """Create a note and return its full response."""
    r = client.post("/api/v1/notes", json={"title": title, "body": body})
    assert r.status_code == 201, r.text
    return r.json()


def _wall(client, q=None):
    """Fetch the notes wall with optional search parameter."""
    url = "/ui/notes/wall"
    params = {"q": q} if q is not None else {}
    r = client.get(url, headers={"HX-Request": "true"}, params=params)
    assert r.status_code == 200, r.text
    return r.text


def test_searching_hash_id_of_created_note_returns_that_note(client):
    """q="#<id>" should find the note by its ID."""
    note = _note(client, title="find me by hash id", body="content")
    wall = _wall(client, q=f"#{note['id']}")
    assert "find me by hash id" in wall
    client.delete(f"/api/v1/notes/{note['id']}")


def test_searching_bare_id_of_created_note_returns_that_note(client):
    """q="<id>" without the hash should also find the note by its ID."""
    note = _note(client, title="find me by bare id", body="content")
    wall = _wall(client, q=str(note['id']))
    assert "find me by bare id" in wall
    client.delete(f"/api/v1/notes/{note['id']}")


def test_a_note_with_id_in_body_still_matches_numeric_search(client):
    """Text search is still active: q="47" finds notes with 47 in body."""
    note = _note(client, title="number in content", body="Found reference to 47 in the documentation")
    wall = _wall(client, q="47")
    assert "number in content" in wall
    client.delete(f"/api/v1/notes/{note['id']}")


def test_id_search_does_not_leak_other_notes(client):
    """q="#<first id>" must contain the first title and NOT the second."""
    first = _note(client, title="first note", body="first")
    second = _note(client, title="second note", body="second")

    wall = _wall(client, q=f"#{first['id']}")
    assert "first note" in wall
    assert "second note" not in wall

    client.delete(f"/api/v1/notes/{first['id']}")
    client.delete(f"/api/v1/notes/{second['id']}")


def test_hash_alone_and_non_numeric_searches_behave_as_before(client):
    """q="#" alone and non-numeric q like "abc" should return 200 with no crash."""
    note = _note(client, title="hash test", body="should not match")

    # q="#" should work (match nothing from # search, nothing from text search)
    wall = _wall(client, q="#")
    assert wall is not None  # Just verify 200 response, no exception

    # q="abc" with non-existent search term should work
    wall = _wall(client, q="abc")
    assert wall is not None  # Just verify 200 response, no exception

    client.delete(f"/api/v1/notes/{note['id']}")


def test_non_existent_id_returns_empty_wall(client):
    """q="#<nonexistent>" should return a wall but without that note."""
    note = _note(client, title="keep me", body="content")

    # Use a very large ID that's unlikely to exist
    wall = _wall(client, q="999999")

    # The other note should not be in the results
    assert "keep me" not in wall

    client.delete(f"/api/v1/notes/{note['id']}")
