"""Vendored Solidity templates used for deterministic generation."""
from .registry import (
    REENTRANCY_GUARD_HEADER,
    TemplateMatch,
    apply_reentrancy_template,
    proxy_template_info,
)

__all__ = [
    "REENTRANCY_GUARD_HEADER",
    "TemplateMatch",
    "apply_reentrancy_template",
    "proxy_template_info",
]
