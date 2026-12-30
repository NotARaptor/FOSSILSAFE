"""Shared dynamic dependency resolution for extracted blueprints.

Preserves both `lto_backend_main.<attr>` monkeypatches and explicit
`app.<attr>` overrides relative to `initialize_app()` bindings.
"""

import sys
from flask import current_app


_SENTINEL = object()


def resolve_runtime_dep(attr: str, default=None):
    """Resolve a mutable runtime dependency honoring test monkeypatches."""
    main_mod = sys.modules.get("backend.lto_backend_main")
    app_val = getattr(current_app, attr, _SENTINEL)
    snapshots = getattr(current_app, "_initial_runtime_bindings", None)
    if isinstance(snapshots, dict) and attr in snapshots:
        if app_val is not _SENTINEL and app_val is not snapshots[attr]:
            return app_val
        if main_mod is not None and hasattr(main_mod, attr):
            return getattr(main_mod, attr)
        return app_val if app_val is not _SENTINEL else default
    if app_val is not _SENTINEL:
        return app_val
    if main_mod is not None and hasattr(main_mod, attr):
        return getattr(main_mod, attr)
    return default


def resolve_main_attr(attr: str, default=None):
    """Resolve a symbol or helper from backend.lto_backend_main with current_app fallback."""
    main_mod = sys.modules.get("backend.lto_backend_main")
    if main_mod is not None and hasattr(main_mod, attr):
        return getattr(main_mod, attr)
    return getattr(current_app, attr, default)
