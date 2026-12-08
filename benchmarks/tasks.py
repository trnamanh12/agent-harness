"""Five multi-file bug-fix benchmark task definitions for the 210-file fixture repo."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FilePatchSpec:
    """Deterministic edit specification for offline benchmark policy runs."""

    path: str
    start_line: int
    end_line: int
    expected_text: str
    new_text: str
    symbol_name: str


@dataclass(frozen=True)
class BenchmarkTask:
    """Single multi-file bug-fix benchmark task with verification test path."""

    task_id: str
    goal: str
    test_file: str
    patches: tuple[FilePatchSpec, ...]


BENCHMARK_TASKS: tuple[BenchmarkTask, ...] = (
    BenchmarkTask(
        task_id="pagination_off_by_one",
        goal=(
            "Fix the 1-indexed pagination slice off-by-one bug and total_pages rounding "
            "bug causing tests/test_pagination.py to fail."
        ),
        test_file="tests/test_pagination.py",
        patches=(
            FilePatchSpec(
                path="pkg_core/paginator.py",
                start_line=10,
                end_line=16,
                expected_text=(
                    "def paginate_items(items: list[T], page: int, page_size: int) -> list[T]:\n"
                    '    """Return 1-indexed page slice from items."""\n'
                    "    if page < 1 or page_size < 1:\n"
                    '        raise ValueError("page and page_size must be >= 1")\n'
                    "    start = page * page_size\n"
                    "    end = start + page_size\n"
                    "    return items[start:end]"
                ),
                new_text=(
                    "def paginate_items(items: list[T], page: int, page_size: int) -> list[T]:\n"
                    '    """Return 1-indexed page slice from items."""\n'
                    "    if page < 1 or page_size < 1:\n"
                    '        raise ValueError("page and page_size must be >= 1")\n'
                    "    start = (page - 1) * page_size\n"
                    "    end = start + page_size\n"
                    "    return items[start:end]"
                ),
                symbol_name="paginate_items",
            ),
            FilePatchSpec(
                path="pkg_api/router.py",
                start_line=10,
                end_line=19,
                expected_text=(
                    "def handle_list_route(items: list[Any], page: int, page_size: int) "
                    "-> dict[str, Any]:\n"
                    '    """Return paginated payload and total_pages metadata."""\n'
                    "    sliced = paginate_items(items, page=page, page_size=page_size)\n"
                    "    total_pages = len(items) // page_size if items else 0\n"
                    "    return {\n"
                    '        "items": sliced,\n'
                    '        "page": page,\n'
                    '        "page_size": page_size,\n'
                    '        "total_pages": total_pages,\n'
                    "    }"
                ),
                new_text=(
                    "def handle_list_route(items: list[Any], page: int, page_size: int) "
                    "-> dict[str, Any]:\n"
                    '    """Return paginated payload and total_pages metadata."""\n'
                    "    sliced = paginate_items(items, page=page, page_size=page_size)\n"
                    "    total_pages = (len(items) + page_size - 1) // page_size if items else 0\n"
                    "    return {\n"
                    '        "items": sliced,\n'
                    '        "page": page,\n'
                    '        "page_size": page_size,\n'
                    '        "total_pages": total_pages,\n'
                    "    }"
                ),
                symbol_name="handle_list_route",
            ),
        ),
    ),
    BenchmarkTask(
        task_id="config_override_precedence",
        goal=(
            "Fix config override precedence (env > file > defaults) and APP_PORT integer "
            "parsing causing tests/test_config.py to fail."
        ),
        test_file="tests/test_config.py",
        patches=(
            FilePatchSpec(
                path="pkg_core/config_loader.py",
                start_line=8,
                end_line=14,
                expected_text=(
                    "def merge_config(\n"
                    "    defaults: dict[str, Any],\n"
                    "    file_cfg: dict[str, Any],\n"
                    "    env_cfg: dict[str, Any],\n"
                    ") -> dict[str, Any]:\n"
                    '    """Merge defaults < file_cfg < env_cfg with highest precedence for '
                    'env_cfg."""\n'
                    "    return {**env_cfg, **file_cfg, **defaults}"
                ),
                new_text=(
                    "def merge_config(\n"
                    "    defaults: dict[str, Any],\n"
                    "    file_cfg: dict[str, Any],\n"
                    "    env_cfg: dict[str, Any],\n"
                    ") -> dict[str, Any]:\n"
                    '    """Merge defaults < file_cfg < env_cfg with highest precedence for '
                    'env_cfg."""\n'
                    "    return {**defaults, **file_cfg, **env_cfg}"
                ),
                symbol_name="merge_config",
            ),
            FilePatchSpec(
                path="pkg_api/server.py",
                start_line=10,
                end_line=21,
                expected_text=(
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
                    "    return merge_config(defaults, file_cfg, env_cfg)"
                ),
                new_text=(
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
                    '        env_cfg["port"] = int(env["APP_PORT"])\n'
                    "    return merge_config(defaults, file_cfg, env_cfg)"
                ),
                symbol_name="build_server_settings",
            ),
        ),
    ),
    BenchmarkTask(
        task_id="cache_invalidation_key",
        goal=(
            "Fix tenant cache key prefix mismatch in TenantCache.invalidate_tenant and "
            "missing cache invalidation in sync_record causing tests/test_cache.py to fail."
        ),
        test_file="tests/test_cache.py",
        patches=(
            FilePatchSpec(
                path="pkg_storage/cache.py",
                start_line=28,
                end_line=33,
                expected_text=(
                    "    def invalidate_tenant(self, tenant_id: str) -> int:\n"
                    '        prefix = f"{tenant_id}/"\n'
                    "        victim_keys = [k for k in self._data if k.startswith(prefix)]\n"
                    "        for k in victim_keys:\n"
                    "            del self._data[k]\n"
                    "        return len(victim_keys)"
                ),
                new_text=(
                    "    def invalidate_tenant(self, tenant_id: str) -> int:\n"
                    '        prefix = f"{tenant_id}:"\n'
                    "        victim_keys = [k for k in self._data if k.startswith(prefix)]\n"
                    "        for k in victim_keys:\n"
                    "            del self._data[k]\n"
                    "        return len(victim_keys)"
                ),
                symbol_name="invalidate_tenant",
            ),
            FilePatchSpec(
                path="pkg_workers/sync.py",
                start_line=10,
                end_line=20,
                expected_text=(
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
                    "    return key"
                ),
                new_text=(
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
                    "    cache.invalidate(key)\n"
                    "    return key"
                ),
                symbol_name="sync_record",
            ),
        ),
    ),
    BenchmarkTask(
        task_id="validation_contract_drift",
        goal=(
            "Fix zero-quantity validation in validate_order_payload and negative unit_price_cents "
            "validation in OrderRepository.save_order causing tests/test_validation.py to fail."
        ),
        test_file="tests/test_validation.py",
        patches=(
            FilePatchSpec(
                path="pkg_api/validators.py",
                start_line=8,
                end_line=17,
                expected_text=(
                    "def validate_order_payload(payload: dict[str, Any]) -> dict[str, Any]:\n"
                    '    """Validate order payload and return normalized copy."""\n'
                    '    sku = str(payload.get("sku") or "").strip()\n'
                    "    if not sku:\n"
                    '        raise ValueError("sku must be non-empty")\n'
                    '    quantity = int(payload.get("quantity", 0))\n'
                    "    if quantity < 0:\n"
                    '        raise ValueError("quantity must be > 0")\n'
                    '    unit_price_cents = int(payload.get("unit_price_cents", 0))\n'
                    '    return {"sku": sku, "quantity": quantity, "unit_price_cents": '
                    "unit_price_cents}"
                ),
                new_text=(
                    "def validate_order_payload(payload: dict[str, Any]) -> dict[str, Any]:\n"
                    '    """Validate order payload and return normalized copy."""\n'
                    '    sku = str(payload.get("sku") or "").strip()\n'
                    "    if not sku:\n"
                    '        raise ValueError("sku must be non-empty")\n'
                    '    quantity = int(payload.get("quantity", 0))\n'
                    "    if quantity <= 0:\n"
                    '        raise ValueError("quantity must be > 0")\n'
                    '    unit_price_cents = int(payload.get("unit_price_cents", 0))\n'
                    '    return {"sku": sku, "quantity": quantity, "unit_price_cents": '
                    "unit_price_cents}"
                ),
                symbol_name="validate_order_payload",
            ),
            FilePatchSpec(
                path="pkg_storage/repository.py",
                start_line=14,
                end_line=26,
                expected_text=(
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
                    "        return record"
                ),
                new_text=(
                    "    def save_order(self, order: dict[str, Any]) -> dict[str, Any]:\n"
                    '        """Compute total_cents and store normalized order record."""\n'
                    '        qty = int(order["quantity"])\n'
                    '        price = int(order["unit_price_cents"])\n'
                    "        if price < 0:\n"
                    '            raise ValueError("unit_price_cents must be >= 0")\n'
                    "        record = {\n"
                    '            "sku": order["sku"],\n'
                    '            "quantity": qty,\n'
                    '            "unit_price_cents": price,\n'
                    '            "total_cents": qty * price,\n'
                    '            "status": "pending",\n'
                    "        }\n"
                    "        self.orders.append(record)\n"
                    "        return record"
                ),
                symbol_name="save_order",
            ),
        ),
    ),
    BenchmarkTask(
        task_id="retry_backoff_cap",
        goal=(
            "Fix linear backoff formula in compute_backoff_seconds and off-by-one retry loop "
            "plus swallowed exception in dispatch_with_retries causing tests/test_retry_backoff.py "
            "to fail."
        ),
        test_file="tests/test_retry_backoff.py",
        patches=(
            FilePatchSpec(
                path="pkg_core/backoff.py",
                start_line=6,
                end_line=10,
                expected_text=(
                    "def compute_backoff_seconds(attempt: int, base: float = 0.5, "
                    "cap: float = 10.0) -> float:\n"
                    '    """Compute bounded exponential backoff in seconds for 0-based '
                    'attempt."""\n'
                    "    if attempt < 0:\n"
                    '        raise ValueError("attempt must be >= 0")\n'
                    "    return base * attempt"
                ),
                new_text=(
                    "def compute_backoff_seconds(attempt: int, base: float = 0.5, "
                    "cap: float = 10.0) -> float:\n"
                    '    """Compute bounded exponential backoff in seconds for 0-based '
                    'attempt."""\n'
                    "    if attempt < 0:\n"
                    '        raise ValueError("attempt must be >= 0")\n'
                    "    return min(cap, base * (2**attempt))"
                ),
                symbol_name="compute_backoff_seconds",
            ),
            FilePatchSpec(
                path="pkg_workers/dispatcher.py",
                start_line=13,
                end_line=28,
                expected_text=(
                    "def dispatch_with_retries(\n"
                    "    fn: Callable[[], T],\n"
                    "    *,\n"
                    "    max_attempts: int = 3,\n"
                    "    delays: list[float] | None = None,\n"
                    ") -> T | None:\n"
                    '    """Invoke fn up to max_attempts times, recording delays and raising '
                    'on failure."""\n'
                    "    if max_attempts < 1:\n"
                    '        raise ValueError("max_attempts must be >= 1")\n'
                    "    for attempt in range(max_attempts - 1):\n"
                    "        try:\n"
                    "            return fn()\n"
                    "        except RuntimeError:\n"
                    "            if delays is not None:\n"
                    "                delays.append(compute_backoff_seconds(attempt))\n"
                    "    return None"
                ),
                new_text=(
                    "def dispatch_with_retries(\n"
                    "    fn: Callable[[], T],\n"
                    "    *,\n"
                    "    max_attempts: int = 3,\n"
                    "    delays: list[float] | None = None,\n"
                    ") -> T:\n"
                    '    """Invoke fn up to max_attempts times, recording delays and raising '
                    'on failure."""\n'
                    "    if max_attempts < 1:\n"
                    '        raise ValueError("max_attempts must be >= 1")\n'
                    "    for attempt in range(max_attempts):\n"
                    "        try:\n"
                    "            return fn()\n"
                    "        except RuntimeError:\n"
                    "            if attempt == max_attempts - 1:\n"
                    "                raise\n"
                    "            if delays is not None:\n"
                    "                delays.append(compute_backoff_seconds(attempt))\n"
                    '    raise RuntimeError("unreachable")'
                ),
                symbol_name="dispatch_with_retries",
            ),
        ),
    ),
)
