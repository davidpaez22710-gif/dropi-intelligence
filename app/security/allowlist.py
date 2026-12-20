from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable
from app.db.database import Database

# Allowlist estricta de 8 herramientas de solo lectura aprobadas en Fase 0/1
ALLOWED_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "list_products",
        "list_categories",
        "list_carriers",
        "list_departments",
        "search_cities",
        "quote_shipping",
        "list_orders",
        "list_statuses",
    }
)

# Herramientas explícitamente bloqueadas con motivo auditable
EXPLICITLY_BLOCKED_REASONS: dict[str, str] = {
    "create_order": "BLOCKED_WRITE_TOOL: create_order es una capacidad de escritura prohibida en el MVP.",
    "get_customer_fingerprint_profile": (
        "BLOCKED_PRIVACY_TOOL: get_customer_fingerprint_profile está deshabilitada por defecto "
        "pendiente de revisión legal/LOPDP Ecuador (Zero-PII)."
    ),
    "get_order": "BLOCKED_CONDITIONAL_TOOL: get_order no está en la allowlist base de 8 herramientas.",
}


class ToolNotAllowedError(PermissionError):
    """Excepción lanzada cuando se intenta invocar una herramienta MCP fuera de la allowlist."""

    def __init__(self, tool_name: str, reason: str) -> None:
        self.tool_name = tool_name
        self.reason = reason
        super().__init__(f"Herramienta MCP rechazada localmente '{tool_name}': {reason}")


class MCPAllowlistGuard:
    """Guardia local que valida contra la allowlist y registra cada intento en audit_log."""

    def __init__(self, db: Database, allowlist: frozenset[str] = ALLOWED_MCP_TOOLS) -> None:
        self.db = db
        self.allowlist = allowlist

    def assert_allowed(self, tool_name: str, actor: str = "system") -> None:
        normalized = tool_name.strip()
        now_utc = datetime.now(timezone.utc).isoformat()

        if normalized in self.allowlist:
            self._log_audit(
                timestamp_utc=now_utc,
                actor=actor,
                tool_name=normalized,
                decision="ALLOWED",
                reason="Herramienta autorizada en allowlist de solo lectura.",
            )
            return

        reason = EXPLICITLY_BLOCKED_REASONS.get(
            normalized,
            f"BLOCKED_UNLISTED_TOOL: '{normalized}' no figura en la allowlist de solo lectura.",
        )
        self._log_audit(
            timestamp_utc=now_utc,
            actor=actor,
            tool_name=normalized,
            decision="DENIED",
            reason=reason,
        )
        raise ToolNotAllowedError(tool_name=normalized, reason=reason)

    def execute_guarded(
        self,
        tool_name: str,
        transport_fn: Callable[[str, dict[str, Any]], Any],
        arguments: dict[str, Any] | None = None,
        actor: str = "system",
    ) -> Any:
        """Único punto de despacho autorizado: valida localmente ANTES de invocar el transporte MCP."""
        self.assert_allowed(tool_name=tool_name, actor=actor)
        return transport_fn(tool_name.strip(), arguments or {})

    def _log_audit(
        self,
        *,
        timestamp_utc: str,
        actor: str,
        tool_name: str,
        decision: str,
        reason: str,
    ) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO audit_log (timestamp_utc, actor, tool_name, decision, reason)
                VALUES (?, ?, ?, ?, ?)
                """,
                (timestamp_utc, actor, tool_name, decision, reason),
            )
