from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.schemas.dropi import DropiProductIn

ALLOWED_REJECTION_KEYS = frozenset(
    {"product_id", "category", "invalid_field", "timestamp_utc", "reason"}
)


def log_validation_rejection(
    log_path: Path | str,
    *,
    product_id: int | None,
    category: str | None,
    invalid_field: str,
    reason: str,
) -> dict[str, Any]:
    """Escribe un evento técnico sanitizado en JSONL sin payload completo ni PII."""
    event: dict[str, Any] = {
        "product_id": product_id,
        "category": category or "UNKNOWN",
        "invalid_field": invalid_field,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "reason": reason[:240],
    }
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    return event


def validate_and_filter_products(
    raw_products: list[dict[str, Any]],
    *,
    rejection_log_path: Path | str,
    default_category: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Valida productos con Pydantic v2, deduplica por product_id y registra rechazos en JSONL."""
    valid_by_id: dict[int, dict[str, Any]] = {}
    rejected_events: list[dict[str, Any]] = []

    for raw in raw_products:
        try:
            validated = DropiProductIn.model_validate(raw)
            valid_by_id[validated.id] = raw
        except ValidationError as exc:
            cats = raw.get("categories") if isinstance(raw, dict) else None
            cat_label = (
                str(cats[0])
                if isinstance(cats, list) and len(cats) > 0
                else (default_category or "UNKNOWN")
            )
            pid = raw.get("id") if isinstance(raw, dict) else None
            first_err = exc.errors()[0]
            invalid_field = ".".join(str(part) for part in first_err.get("loc", ())) or "unknown"
            reason = str(first_err.get("msg", "validation_error"))
            ev = log_validation_rejection(
                rejection_log_path,
                product_id=int(pid) if isinstance(pid, int) else None,
                category=cat_label,
                invalid_field=invalid_field,
                reason=reason,
            )
            rejected_events.append(ev)

    return list(valid_by_id.values()), rejected_events
