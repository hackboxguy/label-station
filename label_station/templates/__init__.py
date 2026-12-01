"""Template registry. Add a template by subclassing LabelTemplate and calling register()."""
from __future__ import annotations

from .base import Field, LabelTemplate
from .builtin import BUILTIN_TEMPLATES

_REGISTRY: dict[str, LabelTemplate] = {}


def register(template_cls: type[LabelTemplate]) -> type[LabelTemplate]:
    inst = template_cls()
    if not inst.id:
        raise ValueError(f"{template_cls.__name__} has no id")
    _REGISTRY[inst.id] = inst
    return template_cls


def get_template(template_id: str) -> LabelTemplate:
    try:
        return _REGISTRY[template_id]
    except KeyError:
        raise ValueError(f"unknown template '{template_id}'") from None


def all_templates() -> list[LabelTemplate]:
    return list(_REGISTRY.values())


for _cls in BUILTIN_TEMPLATES:
    register(_cls)

__all__ = ["Field", "LabelTemplate", "register", "get_template", "all_templates"]
