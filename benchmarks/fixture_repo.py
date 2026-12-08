"""Deterministic 210-file Python fixture repository generator for benchmarks."""

from __future__ import annotations

from pathlib import Path


def _padding_block(module_tag: str, count: int = 120) -> str:
    """Generate realistic typed helper functions to pad modules to ~1,000 lines."""
    chunks: list[str] = []
    for idx in range(count):
        chunks.append(
            f"def _{module_tag}_helper_{idx:03d}(value: int, scale: int = 1) -> int:\n"
            f'    """Compute deterministic telemetry metric {idx} for {module_tag}."""\n'
            f"    baseline = value + {idx}\n"
            f"    if scale <= 0:\n"
            f"        return baseline\n"
            f"    return (baseline * scale) % 100_000\n"
        )
    return "\n\n".join(chunks) + "\n"


def _decoy_module(idx: int) -> str:
    return (
        f'"""Plugin module {idx:03d} providing isolated domain telemetry utilities."""\n\n'
        f"from __future__ import annotations\n\n\n"
        f"class PluginMetric{idx:03d}:\n"
        f'    """Tracks metric counters for plugin {idx:03d}."""\n\n'
        f"    def __init__(self, seed: int = {idx}) -> None:\n"
        f"        self.seed = seed\n\n"
        f"    def compute(self, factor: int) -> int:\n"
        f"        return (self.seed + 1) * factor\n\n\n"
        f"def summarize_plugin_{idx:03d}(values: list[int]) -> dict[str, int]:\n"
        f'    """Return count and sum for plugin {idx:03d}."""\n'
        f'    return {{"count": len(values), "total": sum(values) + {idx}}}\n'
    )


def build_fixture_repo(root: Path) -> list[Path]:
    """Create a 210-file Python repository with 5 multi-file bugs and pytest suites."""
    root.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []

    def _write(rel_path: str, content: str) -> None:
        target = root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        created.append(target)

    for pkg in ("pkg_core", "pkg_api", "pkg_storage", "pkg_workers", "pkg_plugins"):
        _write(f"{pkg}/__init__.py", f'"""Package {pkg}."""\n')

    # Task 1: pagination_off_by_one (pkg_core/paginator.py [1000+ lines] + pkg_api/router.py)
    _write(
        "pkg_core/paginator.py",
        '"""Deterministic slice pagination utilities."""\n\n'
        "from __future__ import annotations\n\n"
        "from typing import TypeVar\n\n"
        'T = TypeVar("T")\n\n\n'
        "def paginate_items(items: list[T], page: int, page_size: int) -> list[T]:\n"
        '    """Return 1-indexed page slice from items."""\n'
        "    if page < 1 or page_size < 1:\n"
        '        raise ValueError("page and page_size must be >= 1")\n'
        "    start = page * page_size\n"
        "    end = start + page_size\n"
        "    return items[start:end]\n\n\n" + _padding_block("paginator", 145),
    )
    _write(
        "pkg_api/router.py",
        '"""API route handlers."""\n\n'
        "from __future__ import annotations\n\n"
        "from typing import Any\n\n"
        "from pkg_core.paginator import paginate_items\n\n\n"
        "def handle_list_route(items: list[Any], page: int, page_size: int) -> dict[str, Any]:\n"
        '    """Return paginated payload and total_pages metadata."""\n'
        "    sliced = paginate_items(items, page=page, page_size=page_size)\n"
        "    total_pages = len(items) // page_size if items else 0\n"
        "    return {\n"
        '        "items": sliced,\n'
        '        "page": page,\n'
        '        "page_size": page_size,\n'
        '        "total_pages": total_pages,\n'
        "    }\n\n\n" + _padding_block("router", 30),
    )
    _write(
        "tests/test_pagination.py",
        "from pkg_api.router import handle_list_route\n"
        "from pkg_core.paginator import paginate_items\n\n\n"
        "def test_paginate_items_first_and_second_page() -> None:\n"
        "    data = [10, 20, 30, 40, 50]\n"
        "    assert paginate_items(data, page=1, page_size=2) == [10, 20]\n"
        "    assert paginate_items(data, page=2, page_size=2) == [30, 40]\n\n\n"
        "def test_handle_list_route_total_pages_rounds_up() -> None:\n"
        "    res = handle_list_route([1, 2, 3, 4, 5], page=3, page_size=2)\n"
        '    assert res["items"] == [5]\n'
        '    assert res["total_pages"] == 3\n',
    )

    # Task 2: config_override_precedence (pkg_core/config_loader.py + pkg_api/server.py)
    _write(
        "pkg_core/config_loader.py",
        '"""Layered configuration loader."""\n\n'
        "from __future__ import annotations\n\n"
        "from typing import Any\n\n\n"
        "def merge_config(\n"
        "    defaults: dict[str, Any],\n"
        "    file_cfg: dict[str, Any],\n"
        "    env_cfg: dict[str, Any],\n"
        ") -> dict[str, Any]:\n"
        '    """Merge defaults < file_cfg < env_cfg with highest precedence for env_cfg."""\n'
        "    return {**env_cfg, **file_cfg, **defaults}\n\n\n"
        + _padding_block("config_loader", 145),
    )
    _write(
        "pkg_api/server.py",
        '"""Server configuration builder."""\n\n'
        "from __future__ import annotations\n\n"
        "from typing import Any\n\n"
        "from pkg_core.config_loader import merge_config\n\n\n"
        "def build_server_settings(\n"
        "    file_cfg: dict[str, Any],\n"
        "    env: dict[str, str],\n"
        ") -> dict[str, Any]:\n"
        '    """Build validated runtime settings dictionary."""\n'
        '    defaults: dict[str, Any] = {"host": "127.0.0.1", "port": 8000}\n'
        "    env_cfg: dict[str, Any] = {}\n"
        '    if "APP_HOST" in env:\n'
        '        env_cfg["host"] = env["APP_HOST"]\n'
        '    if "APP_PORT" in env:\n'
        '        env_cfg["port"] = env["APP_PORT"]\n'
        "    return merge_config(defaults, file_cfg, env_cfg)\n\n\n" + _padding_block("server", 30),
    )
    _write(
        "tests/test_config.py",
        "from pkg_api.server import build_server_settings\n"
        "from pkg_core.config_loader import merge_config\n\n\n"
        "def test_merge_config_precedence() -> None:\n"
        '    merged = merge_config({"port": 8000}, {"port": 8080}, {"port": 9090})\n'
        '    assert merged["port"] == 9090\n\n\n'
        "def test_build_server_settings_parses_port_int() -> None:\n"
        '    cfg = build_server_settings({"host": "0.0.0.0"}, {"APP_PORT": "9001"})\n'
        '    assert cfg["host"] == "0.0.0.0"\n'
        '    assert cfg["port"] == 9001\n'
        '    assert isinstance(cfg["port"], int)\n',
    )

    # Task 3: cache_invalidation_key (pkg_storage/cache.py + pkg_workers/sync.py)
    _write(
        "pkg_storage/cache.py",
        '"""Tenant-scoped in-memory key-value cache."""\n\n'
        "from __future__ import annotations\n\n"
        "from typing import Any\n\n\n"
        "def make_cache_key(tenant_id: str, resource_id: str) -> str:\n"
        '    """Build canonical cache key."""\n'
        '    return f"{tenant_id}:{resource_id}"\n\n\n'
        "class TenantCache:\n"
        '    """Simple tenant-aware cache."""\n\n'
        "    def __init__(self) -> None:\n"
        "        self._data: dict[str, Any] = {}\n\n"
        "    def get(self, key: str) -> Any | None:\n"
        "        return self._data.get(key)\n\n"
        "    def set(self, key: str, value: Any) -> None:\n"
        "        self._data[key] = value\n\n"
        "    def invalidate(self, key: str) -> None:\n"
        "        self._data.pop(key, None)\n\n"
        "    def invalidate_tenant(self, tenant_id: str) -> int:\n"
        '        prefix = f"{tenant_id}/"\n'
        "        victim_keys = [k for k in self._data if k.startswith(prefix)]\n"
        "        for k in victim_keys:\n"
        "            del self._data[k]\n"
        "        return len(victim_keys)\n\n\n" + _padding_block("cache", 30),
    )
    _write(
        "pkg_workers/sync.py",
        '"""Record synchronization worker."""\n\n'
        "from __future__ import annotations\n\n"
        "from typing import Any\n\n"
        "from pkg_storage.cache import TenantCache, make_cache_key\n\n\n"
        "def sync_record(\n"
        "    cache: TenantCache,\n"
        "    store: dict[str, Any],\n"
        "    tenant_id: str,\n"
        "    resource_id: str,\n"
        "    value: Any,\n"
        ") -> str:\n"
        '    """Persist updated record in store and invalidate stale cache entry."""\n'
        "    key = make_cache_key(tenant_id, resource_id)\n"
        "    store[key] = value\n"
        "    return key\n\n\n" + _padding_block("sync", 30),
    )
    _write(
        "tests/test_cache.py",
        "from pkg_storage.cache import TenantCache, make_cache_key\n"
        "from pkg_workers.sync import sync_record\n\n\n"
        "def test_sync_record_invalidates_stale_cache_entry() -> None:\n"
        "    cache = TenantCache()\n"
        "    store: dict[str, str] = {}\n"
        '    key = make_cache_key("acme", "r1")\n'
        '    cache.set(key, "stale")\n'
        '    sync_record(cache, store, "acme", "r1", "fresh")\n'
        '    assert store[key] == "fresh"\n'
        "    assert cache.get(key) is None\n\n\n"
        "def test_invalidate_tenant_clears_all_tenant_keys() -> None:\n"
        "    cache = TenantCache()\n"
        '    cache.set(make_cache_key("acme", "1"), "a")\n'
        '    cache.set(make_cache_key("acme", "2"), "b")\n'
        '    cache.set(make_cache_key("other", "1"), "c")\n'
        '    removed = cache.invalidate_tenant("acme")\n'
        "    assert removed == 2\n"
        '    assert cache.get(make_cache_key("other", "1")) == "c"\n',
    )

    # Task 4: validation_contract_drift (pkg_api/validators.py + pkg_storage/repository.py)
    _write(
        "pkg_api/validators.py",
        '"""Order request validation."""\n\n'
        "from __future__ import annotations\n\n"
        "from typing import Any\n\n\n"
        "def validate_order_payload(payload: dict[str, Any]) -> dict[str, Any]:\n"
        '    """Validate order payload and return normalized copy."""\n'
        '    sku = str(payload.get("sku") or "").strip()\n'
        "    if not sku:\n"
        '        raise ValueError("sku must be non-empty")\n'
        '    quantity = int(payload.get("quantity", 0))\n'
        "    if quantity < 0:\n"
        '        raise ValueError("quantity must be > 0")\n'
        '    unit_price_cents = int(payload.get("unit_price_cents", 0))\n'
        '    return {"sku": sku, "quantity": quantity, "unit_price_cents": unit_price_cents}\n\n\n'
        + _padding_block("validators", 30),
    )
    _write(
        "pkg_storage/repository.py",
        '"""Order persistence repository."""\n\n'
        "from __future__ import annotations\n\n"
        "from typing import Any\n\n\n"
        "class OrderRepository:\n"
        '    """In-memory order repository."""\n\n'
        "    def __init__(self) -> None:\n"
        "        self.orders: list[dict[str, Any]] = []\n\n"
        "    def save_order(self, order: dict[str, Any]) -> dict[str, Any]:\n"
        '        """Compute total_cents and store normalized order record."""\n'
        '        qty = int(order["quantity"])\n'
        '        price = int(order["unit_price_cents"])\n'
        "        record = {\n"
        '            "sku": order["sku"],\n'
        '            "quantity": qty,\n'
        '            "unit_price_cents": price,\n'
        '            "total_cents": qty * price,\n'
        '            "status": "pending",\n'
        "        }\n"
        "        self.orders.append(record)\n"
        "        return record\n\n\n" + _padding_block("repository", 145),
    )
    _write(
        "tests/test_validation.py",
        "import pytest\n\n"
        "from pkg_api.validators import validate_order_payload\n"
        "from pkg_storage.repository import OrderRepository\n\n\n"
        "def test_validate_order_rejects_zero_quantity() -> None:\n"
        "    with pytest.raises(ValueError):\n"
        '        validate_order_payload({"sku": "ABC", "quantity": 0, '
        '"unit_price_cents": 100})\n\n\n'
        "def test_repository_rejects_negative_unit_price() -> None:\n"
        "    repo = OrderRepository()\n"
        "    with pytest.raises(ValueError):\n"
        '        repo.save_order({"sku": "ABC", "quantity": 2, "unit_price_cents": -5})\n',
    )

    # Task 5: retry_backoff_cap (pkg_core/backoff.py + pkg_workers/dispatcher.py [1000+ lines])
    _write(
        "pkg_core/backoff.py",
        '"""Exponential backoff calculation."""\n\n'
        "from __future__ import annotations\n\n\n"
        "def compute_backoff_seconds(attempt: int, base: float = 0.5, "
        "cap: float = 10.0) -> float:\n"
        '    """Compute bounded exponential backoff in seconds for 0-based attempt."""\n'
        "    if attempt < 0:\n"
        '        raise ValueError("attempt must be >= 0")\n'
        "    return base * attempt\n\n\n" + _padding_block("backoff", 30),
    )
    _write(
        "pkg_workers/dispatcher.py",
        '"""Task retry dispatcher."""\n\n'
        "from __future__ import annotations\n\n"
        "from collections.abc import Callable\n"
        "from typing import TypeVar\n\n"
        "from pkg_core.backoff import compute_backoff_seconds\n\n"
        'T = TypeVar("T")\n\n\n'
        "def dispatch_with_retries(\n"
        "    fn: Callable[[], T],\n"
        "    *,\n"
        "    max_attempts: int = 3,\n"
        "    delays: list[float] | None = None,\n"
        ") -> T | None:\n"
        '    """Invoke fn up to max_attempts times, recording delays and raising on failure."""\n'
        "    if max_attempts < 1:\n"
        '        raise ValueError("max_attempts must be >= 1")\n'
        "    for attempt in range(max_attempts - 1):\n"
        "        try:\n"
        "            return fn()\n"
        "        except RuntimeError:\n"
        "            if delays is not None:\n"
        "                delays.append(compute_backoff_seconds(attempt))\n"
        "    return None\n\n\n" + _padding_block("dispatcher", 145),
    )
    _write(
        "tests/test_retry_backoff.py",
        "import pytest\n\n"
        "from pkg_core.backoff import compute_backoff_seconds\n"
        "from pkg_workers.dispatcher import dispatch_with_retries\n\n\n"
        "def test_compute_backoff_exponential_and_capped() -> None:\n"
        "    assert compute_backoff_seconds(0, base=0.5, cap=4.0) == 0.5\n"
        "    assert compute_backoff_seconds(2, base=0.5, cap=4.0) == 2.0\n"
        "    assert compute_backoff_seconds(5, base=0.5, cap=4.0) == 4.0\n\n\n"
        "def test_dispatch_with_retries_attempts_and_raises() -> None:\n"
        "    calls = 0\n"
        "    delays: list[float] = []\n\n"
        "    def always_fail() -> str:\n"
        "        nonlocal calls\n"
        "        calls += 1\n"
        '        raise RuntimeError("boom")\n\n'
        '    with pytest.raises(RuntimeError, match="boom"):\n'
        "        dispatch_with_retries(always_fail, max_attempts=3, delays=delays)\n"
        "    assert calls == 3\n"
        "    assert delays == [0.5, 1.0]\n",
    )

    # 190 supporting plugin modules -> total >= 210 Python files
    for idx in range(190):
        _write(f"pkg_plugins/mod_{idx:03d}.py", _decoy_module(idx))

    return created
