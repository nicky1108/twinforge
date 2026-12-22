import pytest
from twinforge.agents import AgentResponse
from twinforge.storage import AUDIT_TABLES


def seed(client, count):
    r = client.app.state.runtimes["default"]
    for i in range(count):
        event = r.simulator.make(text="synthetic inbound")
        if i == 0:
            first = event
        r.audit.inbound(event)
        batch = f"batch-{i}"
        r.audit.decision(event, "deliver", "SENT", "OK", batch)
        oid = r.audit.reserve(
            event,
            batch,
            batch,
            AgentResponse(backend="mock", model_used="demo", reply_text="synthetic reply"),
        )
        r.audit.finish(batch, "SENT")
        r.audit.rate(oid, "thumbs_up")
    return first


def test_audit_compat_and_joins(client):
    assert client.get("/api/health").json()["version"] == "1.7.0"
    assert client.get("/api/audit?tab=events").json()["total_pages"] == 0
    first = seed(client, 23)
    audit = client.app.state.runtimes["default"].audit
    with pytest.raises(ValueError):
        audit.query_page("other", limit=1, offset=0)
    old = client.get("/api/audit?offset=20&limit=20").json()
    assert old == client.get("/api/audit?page=2&page_size=20").json()
    assert old["total"] == 23 and old["total_pages"] == 2 and not old["has_more"]
    for table in AUDIT_TABLES:
        path = f"/api/audit?tab={table}"
        assert client.get(path + "&page=1").json()["has_more"]
        last = client.get(path + "&page=2").json()
        meta = old["pagination"][table]
        assert last == {**meta, "items": old[table], "tab": table, table: old[table]}
        assert [row["id"] for row in last["items"]] == [3, 2, 1]
        assert all(
            row["connector_id"] == "simulator" and row["conv_type"] == "dm" for row in old[table]
        )
        assert client.get(path + "&page=3").json()["items"] == []
    assert old["feedback"][0]["model_used"] == "demo"
    audit.decision(first, "followup", "SKIPPED", "TEST")
    row = client.get("/api/audit?tab=events&page=2").json()["items"][-1]
    assert row["latest_outcome"] == "SKIPPED" and row["latest_reason_code"] == "TEST"
    assert client.get("/api/audit?tab=unknown").status_code == 422
    for query in (
        "page=0",
        "limit=501",
        "offset=-1",
        "page_size=201",
        "page_size=10&limit=11",
        "page=1&offset=0",
    ):
        for path in ("audit", "events"):
            assert client.get(f"/api/{path}?{query}").status_code == 422


def test_events_legacy_and_headers(client):
    seed(client, 4)
    result = client.get("/api/events?limit=3")
    assert len(result.json()) == 3 and result.headers["X-Total-Count"] == "4"
    assert result.headers["X-Page-Size"] == "3" and result.headers["X-Total-Pages"] == "2"
    assert result.headers["X-Has-More"] == "true" and result.headers["X-Page"] == "1"
    assert client.get("/api/events?limit=3&envelope=true").json()["items"] == result.json()
    assert client.get("/api/events?offset=1&page_size=2").json()["items"] == result.json()[1:]
    assert client.get("/api/events?page=1").json()["page_size"] == 20


def test_merged_trace(client, tmp_path):
    first = seed(client, 1)
    path = "/api/traces/" + first.trace_id
    detail = client.get(path).json()
    assert detail["events"] == [detail["event"]]
    assert detail["summary"]["current_rating"] == "thumbs_up"
    r = client.app.state.runtimes["default"]
    second = r.simulator.make(text=str(tmp_path))
    r.audit.inbound(second)
    r.audit.decision(first, "wait", "WAITING", "OK", "shared")
    r.audit.decision(second, "deliver", "SENT", "OK", "shared")
    oid = r.audit.reserve(second, "shared", "second", AgentResponse(reply_text="synthetic second"))
    r.audit.finish("second", "SENT")
    response = client.get(path)
    assert str(tmp_path) not in response.text and "synthetic" not in response.text
    chain = response.json()
    assert [e["trace_id"] for e in chain["events"]] == [first.trace_id, second.trace_id]
    assert chain["summary"]["ratable_outbound_id"] == oid and chain["summary"]["can_rate"]
    assert chain["summary"]["current_rating"] is None
    assert chain["summary"]["latest_status"] == "SENT"
    assert [d["id"] for d in chain["decisions"]] == [1, 2, 3]
    assert len(chain["feedback"]) == 1 and len(chain["outbound"]) == 2
    missing = client.get("/api/traces/unknown")
    assert missing.status_code == 404 and missing.json()["code"] == "TRACE_NOT_FOUND"
    assert client.get("/api/traces/invalid.name").status_code == 422


def test_cursor_history(client):
    sim = client.app.state.runtimes["default"].simulator
    for i in range(503):
        sim.observe(sim.make(conversation_id="other" if i % 5 == 0 else "demo-dm"))
    path = "/api/simulator/history"
    all_rows = client.get(path).json()
    assert all_rows["total"] == len(all_rows["items"]) == 400
    assert not all_rows["has_more"] and all_rows["next_before_seq"] is None
    latest = client.get(path + "?limit=40").json()
    assert latest["items"] == all_rows["items"][-40:] and latest["has_more"]
    earlier = client.get(path + f"?limit=500&before_seq={latest['next_before_seq']}").json()
    assert earlier["items"] + latest["items"] == all_rows["items"]
    assert earlier["total"] == 400 and not earlier["has_more"]


def test_ledger_pages(client, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (tmp_path / "ledger.md").write_text("## 待办\n" + "\n".join(f"- 样例事项{i}" for i in range(31)))
    client.put(
        "/api/graph/config",
        json={
            "vault_path": str(vault),
            "readonly_ledger_file": "~/ledger.md",
            "ledger_max_items_per_bucket": 10,
        },
    ).raise_for_status()
    board = client.get("/api/context/workbench").json()
    assert len(board["ledger"]["todo"]) == 10
    for bucket in ("todo", "watch", "done"):
        path = f"/api/context/ledger?bucket={bucket}"
        first = client.get(path).json()
        assert first["bucket_totals"] == board["ledger_meta"]["bucket_totals"]
        assert first["total"] == first["bucket_totals"][bucket]
        second = client.get(path + "&page=2").json()
        assert len(first["items"] + second["items"]) == first["total"]
        assert first["items"][:10] == board["ledger"][bucket]
        assert not second["has_more"]
