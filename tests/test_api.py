from __future__ import annotations

from tests.conftest import balanced_entry


def post_and_get_balance(client, headers, account_id, as_of=None):
    params = {"as_of": as_of} if as_of else {}
    resp = client.get(f"/accounts/{account_id}/balance", headers=headers, params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_health_is_public(client):
    assert client.get("/health").status_code == 200


def test_requires_api_key(client):
    resp = client.post(
        "/accounts", json={"code": "1000", "name": "Cash", "type": "asset"}
    )
    assert resp.status_code == 401


def test_create_account_and_duplicate_conflict(client, auth_headers):
    payload = {"code": "1000", "name": "Cash", "type": "asset"}
    created = client.post("/accounts", headers=auth_headers, json=payload)
    assert created.status_code == 201
    dup = client.post("/accounts", headers=auth_headers, json=payload)
    assert dup.status_code == 409


def test_create_account_same_code_different_currency_ok(client, auth_headers):
    base = {"code": "1000", "name": "Cash", "type": "asset"}
    assert client.post(
        "/accounts", headers=auth_headers, json={**base, "currency": "BRL"}
    ).status_code == 201
    assert client.post(
        "/accounts", headers=auth_headers, json={**base, "currency": "USD"}
    ).status_code == 201


def test_posted_entry_updates_balances(client, auth_headers, accounts):
    resp = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(accounts)
    )
    assert resp.status_code == 201, resp.text
    entry_id = resp.json()["id"]
    assert resp.json()["status"] == "draft"

    posted = client.post(f"/entries/{entry_id}/post", headers=auth_headers)
    assert posted.status_code == 200, posted.text
    assert posted.json()["status"] == "posted"

    cash = post_and_get_balance(client, auth_headers, accounts["1000"])
    assert cash["balance_cents"] == 10_000
    assert cash["normal_balance"] == "debit"

    revenue = post_and_get_balance(client, auth_headers, accounts["4000"])
    assert revenue["balance_cents"] == 10_000
    assert revenue["normal_balance"] == "credit"


def test_draft_excluded_from_balance(client, auth_headers, accounts):
    client.post("/entries", headers=auth_headers, json=balanced_entry(accounts))
    cash = post_and_get_balance(client, auth_headers, accounts["1000"])
    assert cash["balance_cents"] == 0
    assert cash["total_debit_cents"] == 0


def test_unbalanced_entry_rejected(client, auth_headers, accounts):
    payload = balanced_entry(accounts, amount=10_000)
    payload["lines"][1]["credit_cents"] = 9_999
    resp = client.post("/entries", headers=auth_headers, json=payload)
    assert resp.status_code == 422
    assert "not balanced" in resp.json()["detail"]


def test_line_with_both_sides_rejected(client, auth_headers, accounts):
    payload = balanced_entry(accounts)
    payload["lines"][0]["credit_cents"] = 5
    resp = client.post("/entries", headers=auth_headers, json=payload)
    assert resp.status_code == 422


def test_line_with_zero_both_sides_rejected(client, auth_headers, accounts):
    payload = balanced_entry(accounts)
    payload["lines"][0] = {"account_id": accounts["1000"]}
    resp = client.post("/entries", headers=auth_headers, json=payload)
    assert resp.status_code == 422


def test_single_line_entry_rejected(client, auth_headers, accounts):
    payload = balanced_entry(accounts)
    payload["lines"] = payload["lines"][:1]
    resp = client.post("/entries", headers=auth_headers, json=payload)
    assert resp.status_code == 422


def test_unknown_account_rejected(client, auth_headers, accounts):
    payload = balanced_entry(accounts)
    payload["lines"][0]["account_id"] = "does-not-exist"
    resp = client.post("/entries", headers=auth_headers, json=payload)
    assert resp.status_code == 422


def test_inactive_account_rejected(client, auth_headers, accounts):
    patch = client.patch(
        f"/accounts/{accounts['1000']}",
        headers=auth_headers,
        json={"is_active": False},
    )
    assert patch.status_code == 200
    resp = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(accounts)
    )
    assert resp.status_code == 422
    assert "inactive" in resp.json()["detail"]


def test_idempotent_replay_returns_same_entry(client, auth_headers, accounts):
    headers = {**auth_headers, "Idempotency-Key": "sale-2026-12-01-1"}
    first = client.post("/entries", headers=headers, json=balanced_entry(accounts))
    second = client.post("/entries", headers=headers, json=balanced_entry(accounts))
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]

    entries = client.get("/entries", headers=auth_headers).json()
    assert len(entries) == 1


def test_idempotency_key_conflict_on_different_payload(client, auth_headers, accounts):
    headers = {**auth_headers, "Idempotency-Key": "sale-2026-12-01-2"}
    assert client.post(
        "/entries", headers=headers, json=balanced_entry(accounts)
    ).status_code == 201
    conflict = client.post(
        "/entries",
        headers=headers,
        json=balanced_entry(accounts, amount=5_000),
    )
    assert conflict.status_code == 409


def test_post_twice_conflicts(client, auth_headers, accounts):
    entry_id = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(accounts)
    ).json()["id"]
    posted = client.post(f"/entries/{entry_id}/post", headers=auth_headers)
    assert posted.status_code == 200
    again = client.post(f"/entries/{entry_id}/post", headers=auth_headers)
    assert again.status_code == 409


def test_reverse_nets_balance_to_zero(client, auth_headers, accounts):
    entry_id = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(accounts)
    ).json()["id"]
    client.post(f"/entries/{entry_id}/post", headers=auth_headers)

    reversal = client.post(
        f"/entries/{entry_id}/reverse",
        headers=auth_headers,
        json={"entry_date": "2026-12-02"},
    )
    assert reversal.status_code == 201, reversal.text
    assert reversal.json()["status"] == "posted"
    assert reversal.json()["reversal_of_id"] == entry_id
    # Mirror lines: cash credited, revenue debited.
    lines = {line["account_id"]: line for line in reversal.json()["lines"]}
    assert lines[accounts["1000"]]["credit_cents"] == 10_000
    assert lines[accounts["4000"]]["debit_cents"] == 10_000

    original = client.get(f"/entries/{entry_id}", headers=auth_headers).json()
    assert original["status"] == "reversed"

    cash = post_and_get_balance(client, auth_headers, accounts["1000"])
    revenue = post_and_get_balance(client, auth_headers, accounts["4000"])
    assert cash["balance_cents"] == 0
    assert revenue["balance_cents"] == 0


def test_reverse_draft_conflicts(client, auth_headers, accounts):
    entry_id = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(accounts)
    ).json()["id"]
    resp = client.post(
        f"/entries/{entry_id}/reverse",
        headers=auth_headers,
        json={"entry_date": "2026-12-02"},
    )
    assert resp.status_code == 409


def test_double_reverse_conflicts(client, auth_headers, accounts):
    entry_id = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(accounts)
    ).json()["id"]
    client.post(f"/entries/{entry_id}/post", headers=auth_headers)
    payload = {"entry_date": "2026-12-02"}
    assert client.post(
        f"/entries/{entry_id}/reverse", headers=auth_headers, json=payload
    ).status_code == 201
    assert client.post(
        f"/entries/{entry_id}/reverse", headers=auth_headers, json=payload
    ).status_code == 409


def test_get_entry_404(client, auth_headers):
    assert client.get("/entries/nope", headers=auth_headers).status_code == 404


def test_balance_as_of_filters_by_entry_date(client, auth_headers, accounts):
    first_id = client.post(
        "/entries",
        headers=auth_headers,
        json=balanced_entry(accounts, amount=10_000, entry_date="2026-12-01"),
    ).json()["id"]
    second_id = client.post(
        "/entries",
        headers=auth_headers,
        json=balanced_entry(
            accounts, amount=3_000, entry_date="2026-12-15", memo="Second sale"
        ),
    ).json()["id"]
    client.post(f"/entries/{first_id}/post", headers=auth_headers)
    client.post(f"/entries/{second_id}/post", headers=auth_headers)

    mid = post_and_get_balance(
        client, auth_headers, accounts["1000"], as_of="2026-12-10"
    )
    assert mid["balance_cents"] == 10_000
    full = post_and_get_balance(client, auth_headers, accounts["1000"])
    assert full["balance_cents"] == 13_000


def test_trial_balance_totals_balance(client, auth_headers, accounts):
    entry_id = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(accounts)
    ).json()["id"]
    client.post(f"/entries/{entry_id}/post", headers=auth_headers)

    resp = client.get("/trial-balance", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["balanced"] is True
    assert body["currencies"] == [
        {
            "currency": "BRL",
            "total_debit_cents": 10_000,
            "total_credit_cents": 10_000,
            "balanced": True,
        }
    ]
    assert "total_debit_cents" not in body
    assert len(body["accounts"]) == 4


def test_multi_line_entry(client, auth_headers, accounts):
    # Split: debit cash 7000 + rent 3000, credit revenue 10000.
    payload = {
        "memo": "Split entry",
        "entry_date": "2026-12-01",
        "lines": [
            {"account_id": accounts["1000"], "debit_cents": 7_000},
            {"account_id": accounts["5000"], "debit_cents": 3_000},
            {"account_id": accounts["4000"], "credit_cents": 10_000},
        ],
    }
    entry_id = client.post("/entries", headers=auth_headers, json=payload).json()["id"]
    client.post(f"/entries/{entry_id}/post", headers=auth_headers)
    rent = post_and_get_balance(client, auth_headers, accounts["5000"])
    assert rent["balance_cents"] == 3_000
