import pytest
from twinforge.reply_plugins.material_forward.history_index import DAY_MS, SentMaterialIndex
from twinforge.storage import Audit, now_ms


def test_account_scoped_fts_metadata_only_and_opt_in(tmp_path):
    audit = Audit(tmp_path, "unit")
    first, second = (SentMaterialIndex(audit, account) for account in ("account-a", "account-b"))
    args = {"conversation_id": "room", "owner_open_id": "alice"}
    row = {
        "senderOpenDingTalkId": "alice",
        "conversationId": "room",
        "messageId": "source-a",
        "fileName": "Q4 Product Overview.pdf",
        "msgType": "file",
        "sentAtMs": now_ms(),
        "text": "synthetic body",
        "url": "https://example.invalid/temp",
    }
    with pytest.raises(ValueError):
        first.sync([row], **args)
    audit.register_outbound_fingerprint("test", "dingtalk", "room", "text", now_ms())
    audit.bind_outbound_remote_id("test", "echo")
    skipped = [
        {"senderOpenDingTalkId": "bob", "senderUserId": "alice"},
        {"isTwinForge": True},
        {"messageId": "echo"},
        {"sentAtMs": now_ms() - 31 * DAY_MS},
        {"conversationId": "other"},
        {"fileName": "人事资料.pdf"},
        {"fileName": "../path"},
        {"msgType": "text"},
    ]
    rows = [row, *[{**row, "messageId": f"skip{i}", **changes} for i, changes in enumerate(skipped)]]
    assert first.sync(rows, opt_in=True, **args) == 1
    assert first.sync(rows, opt_in=True, **args) == 1
    assert first.stats()["total"] == 1 and second.stats()["total"] == 0
    assert not first.search("Q4", "other") and not second.search("Product", "room")
    (record,) = first.search("Product", "room")
    assert record["title"] == row["fileName"]
    for field in ("text", "url", "messageId", "senderOpenDingTalkId", "conversationId"):
        assert row[field] not in str(record)
    second.sync([row], opt_in=True, **args)
    assert first.clear() == 1 and not first.search("Product", "room")
    assert second.stats()["total"] == 1
    second.sync([{**row, "recalled": True}], opt_in=True, **args)
    assert second.stats()["total"] == 0
