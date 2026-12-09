from __future__ import annotations

from tests.conftest import balanced_entry


def make_period(client, headers, label="2026-12", start="2026-12-01", end="2026-12-31"):
    resp = client.post(
        "/periods",
        headers=headers,
        json={"label": label, "start_date": start, "end_date": end},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def close(client, headers, period_id):
    return client.post(f"/periods/{period_id}/close", headers=headers)


def test_create_and_close_period(client, auth_headers):
    period = make_period(client, auth_headers)
    assert period["closed_at"] is None
    closed = close(client, auth_headers, period["id"])
    assert closed.status_code == 200
    assert closed.json()["closed_at"] is not None


def test_close_twice_conflicts(client, auth_headers):
    period = make_period(client, auth_headers)
    assert close(client, auth_headers, period["id"]).status_code == 200
    assert close(client, auth_headers, period["id"]).status_code == 409


def test_overlapping_period_rejected(client, auth_headers):
    make_period(client, auth_headers)
    resp = client.post(
        "/periods",
        headers=auth_headers,
        json={
            "label": "2026-12-extra",
            "start_date": "2026-12-15",
            "end_date": "2027-01-15",
        },
    )
    assert resp.status_code == 409
    assert "overlaps" in resp.json()["detail"]


def test_adjacent_period_ok(client, auth_headers):
    make_period(client, auth_headers)
    resp = client.post(
        "/periods",
        headers=auth_headers,
        json={
            "label": "2027-01",
            "start_date": "2027-01-01",
            "end_date": "2027-01-31",
        },
    )
    assert resp.status_code == 201


def test_period_end_before_start_rejected(client, auth_headers):
    resp = client.post(
        "/periods",
        headers=auth_headers,
        json={
            "label": "bad",
            "start_date": "2026-12-31",
            "end_date": "2026-12-01",
        },
    )
    assert resp.status_code == 422


def test_closed_period_blocks_posting(client, auth_headers, accounts):
    period = make_period(client, auth_headers)
    entry_id = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(accounts)
    ).json()["id"]
    close(client, auth_headers, period["id"])

    resp = client.post(f"/entries/{entry_id}/post", headers=auth_headers)
    assert resp.status_code == 409
    assert "closed" in resp.json()["detail"]


def test_open_period_allows_posting(client, auth_headers, accounts):
    make_period(client, auth_headers)
    entry_id = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(accounts)
    ).json()["id"]
    resp = client.post(f"/entries/{entry_id}/post", headers=auth_headers)
    assert resp.status_code == 200


def test_closed_period_blocks_reversal_dated_inside(client, auth_headers, accounts):
    period = make_period(client, auth_headers)
    entry_id = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(accounts)
    ).json()["id"]
    client.post(f"/entries/{entry_id}/post", headers=auth_headers)
    close(client, auth_headers, period["id"])

    resp = client.post(
        f"/entries/{entry_id}/reverse",
        headers=auth_headers,
        json={"entry_date": "2026-12-20"},
    )
    assert resp.status_code == 409
    assert "closed" in resp.json()["detail"]


def test_reversal_in_later_open_period_ok(client, auth_headers, accounts):
    december = make_period(client, auth_headers)
    make_period(
        client, auth_headers, label="2027-01", start="2027-01-01", end="2027-01-31"
    )
    entry_id = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(accounts)
    ).json()["id"]
    client.post(f"/entries/{entry_id}/post", headers=auth_headers)
    close(client, auth_headers, december["id"])

    resp = client.post(
        f"/entries/{entry_id}/reverse",
        headers=auth_headers,
        json={"entry_date": "2027-01-05"},
    )
    assert resp.status_code == 201, resp.text


def test_draft_creation_in_closed_period_allowed_but_post_blocked(
    client, auth_headers, accounts
):
    # Drafts are harmless; the guard is at posting time. This pins that choice.
    period = make_period(client, auth_headers)
    close(client, auth_headers, period["id"])
    resp = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(accounts)
    )
    assert resp.status_code == 201
    assert client.post(
        f"/entries/{resp.json()['id']}/post", headers=auth_headers
    ).status_code == 409
