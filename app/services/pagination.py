from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Literal


@dataclass
class CategoryPaginationResult:
    category: str
    order_by: str
    order_type: str
    page_size: int
    pages_requested: int
    raw_items_received: int
    unique_items: list[dict[str, Any]] = field(default_factory=list)
    duplicate_ids_across_pages: list[int] = field(default_factory=list)
    stop_reason: Literal["EMPTY_PAGE", "MAX_PAGES_CAP"] = "EMPTY_PAGE"


def collect_deterministic_pages(
    fetch_page_fn: Callable[[dict[str, Any]], list[dict[str, Any]]],
    *,
    category: str,
    page_size: int = 25,
    max_pages: int = 4,
    order_by: str = "id",
    order_type: str = "asc",
) -> CategoryPaginationResult:
    """Recorre múltiples páginas con ordenación determinista sin detenerse por páginas parciales (< page_size)."""
    seen_ids: set[int] = set()
    unique_items: list[dict[str, Any]] = []
    duplicates: list[int] = []
    pages_requested = 0
    raw_received = 0
    stop_reason: Literal["EMPTY_PAGE", "MAX_PAGES_CAP"] = "MAX_PAGES_CAP"

    for page_idx in range(max_pages):
        start_data = page_idx * page_size
        params = {
            "category": category,
            "get_stock": True,
            "order_by": order_by,
            "order_type": order_type,
            "page_size": page_size,
            "start_data": start_data,
        }
        items = fetch_page_fn(params)
        pages_requested += 1
        if not items:
            stop_reason = "EMPTY_PAGE"
            break

        raw_received += len(items)
        for item in items:
            pid = int(item["id"])
            if pid in seen_ids:
                duplicates.append(pid)
                continue
            seen_ids.add(pid)
            unique_items.append(item)

    return CategoryPaginationResult(
        category=category,
        order_by=order_by,
        order_type=order_type,
        page_size=page_size,
        pages_requested=pages_requested,
        raw_items_received=raw_received,
        unique_items=unique_items,
        duplicate_ids_across_pages=duplicates,
        stop_reason=stop_reason,
    )
