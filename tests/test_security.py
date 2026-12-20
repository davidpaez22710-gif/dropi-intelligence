from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db.database import Database
from app.security.allowlist import ALLOWED_MCP_TOOLS, MCPAllowlistGuard, ToolNotAllowedError


def test_allowlist_blocks_create_order_and_logs_audit(temp_db: Database) -> None:
    """Cualquier intento de invocar create_order debe rechazarse localmente y quedar en audit_log."""
    guard = MCPAllowlistGuard(temp_db)

    with pytest.raises(ToolNotAllowedError) as exc_info:
        guard.assert_allowed("create_order", actor="agent_test")

    assert "BLOCKED_WRITE_TOOL" in exc_info.value.reason

    with temp_db.connection() as conn:
        row = conn.execute(
            "SELECT actor, tool_name, decision, reason FROM audit_log ORDER BY audit_id DESC LIMIT 1"
        ).fetchone()
        assert row["actor"] == "agent_test"
        assert row["tool_name"] == "create_order"
        assert row["decision"] == "DENIED"
        assert "BLOCKED_WRITE_TOOL" in row["reason"]


def test_allowlist_blocks_customer_fingerprint_and_logs_audit(temp_db: Database) -> None:
    """get_customer_fingerprint_profile debe rechazarse localmente (Zero-PII / LOPDP) y quedar en audit_log."""
    guard = MCPAllowlistGuard(temp_db)

    with pytest.raises(ToolNotAllowedError) as exc_info:
        guard.assert_allowed("get_customer_fingerprint_profile", actor="agent_test")

    assert "BLOCKED_PRIVACY_TOOL" in exc_info.value.reason

    with temp_db.connection() as conn:
        row = conn.execute(
            "SELECT actor, tool_name, decision, reason FROM audit_log ORDER BY audit_id DESC LIMIT 1"
        ).fetchone()
        assert row["tool_name"] == "get_customer_fingerprint_profile"
        assert row["decision"] == "DENIED"
        assert "BLOCKED_PRIVACY_TOOL" in row["reason"]


def test_allowlist_allows_exact_8_readonly_tools_and_blocks_others(temp_db: Database) -> None:
    guard = MCPAllowlistGuard(temp_db)
    assert len(ALLOWED_MCP_TOOLS) == 8

    for tool in sorted(ALLOWED_MCP_TOOLS):
        guard.assert_allowed(tool, actor="phase1_worker")

    for forbidden in ("get_order", "cancel_order", "update_price"):
        with pytest.raises(ToolNotAllowedError):
            guard.assert_allowed(forbidden, actor="phase1_worker")

    with temp_db.connection() as conn:
        allowed_count = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE decision = 'ALLOWED'"
        ).fetchone()[0]
        denied_count = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE decision = 'DENIED'"
        ).fetchone()[0]
        assert allowed_count == 8
        assert denied_count == 3


def test_execute_guarded_never_invokes_transport_on_denied_tool(temp_db: Database) -> None:
    """Demuestra que la validación ocurre localmente ANTES de cualquier transporte MCP."""
    guard = MCPAllowlistGuard(temp_db)
    transport_called = False

    def fake_transport(tool: str, args: dict) -> dict:
        nonlocal transport_called
        transport_called = True
        return {"tool": tool, "args": args}

    with pytest.raises(ToolNotAllowedError):
        guard.execute_guarded("create_order", fake_transport, {"phone": "0999999999"}, actor="audit_test")

    assert transport_called is False

    with temp_db.connection() as conn:
        row = conn.execute(
            "SELECT tool_name, decision, reason FROM audit_log ORDER BY audit_id DESC LIMIT 1"
        ).fetchone()
        assert row["tool_name"] == "create_order"
        assert row["decision"] == "DENIED"
        # Confirmar que el log de auditoría no guarda argumentos, tokens ni PII
        assert "0999999999" not in row["reason"]


def test_zero_pii_rejects_buyer_phone_in_ingest_payload(client: TestClient) -> None:
    """Arquitectura Zero-PII: rechaza cualquier intento de ingestar teléfonos o emails de compradores."""
    res = client.post(
        "/api/v1/ingest/snapshot",
        json={
            "source": "dropi_mcp",
            "products": [
                {
                    "id": 100,
                    "name": "Producto con PII colado",
                    "sale_price": "10.00",
                    "stock": 50,
                    "customer_phone": "+593999999999",
                }
            ],
        },
    )
    assert res.status_code == 422
    assert "Zero-PII" in res.text
