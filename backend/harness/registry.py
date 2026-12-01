"""Part registry: @register(slot, name) on a class makes it pickable in a
setup file. Lookups that fail list the parts that do exist."""
from __future__ import annotations

import importlib
import pkgutil
from typing import Any

from pydantic import BaseModel, ConfigDict

from harness.slots import PROTOCOLS, SLOTS


class Part:
    """Optional base class. A part may declare a nested `Settings` pydantic
    model; the setup file's settings for that part are checked against it."""

    class Settings(BaseModel):
        model_config = ConfigDict(extra="forbid")

    slot: str = ""
    part_name: str = ""

    def __init__(self, settings: BaseModel | None = None):
        self.s = settings if settings is not None else self.Settings()


class UnknownPart(LookupError):
    pass


_REGISTRY: dict[str, dict[str, type]] = {slot: {} for slot in SLOTS}
_loaded = False


def register(slot: str, name: str):
    if slot not in SLOTS:
        raise ValueError(f"unknown slot {slot!r}; slots are {', '.join(SLOTS)}")

    def deco(cls: type) -> type:
        if name in _REGISTRY[slot] and _REGISTRY[slot][name] is not cls:
            raise ValueError(f"part {slot}/{name} registered twice")
        cls.slot = slot
        cls.part_name = name
        _REGISTRY[slot][name] = cls
        return cls
    return deco


def load_all() -> None:
    """Import every module under `parts` so their @register lines run."""
    global _loaded
    if _loaded:
        return
    import parts
    for mod in pkgutil.walk_packages(parts.__path__, prefix="parts."):
        importlib.import_module(mod.name)
    _loaded = True


def known(slot: str) -> dict[str, type]:
    load_all()
    return dict(sorted(_REGISTRY[slot].items()))


def get(slot: str, name: str) -> type:
    parts = known(slot)
    if name not in parts:
        raise UnknownPart(
            f"no part {name!r} in slot {slot!r}; known parts: "
            f"{', '.join(parts) or '(none yet)'}")
    return parts[name]


def settings_model(cls: type) -> type[BaseModel]:
    return getattr(cls, "Settings", Part.Settings)


def build(slot: str, name: str, settings: dict[str, Any]) -> Any:
    cls = get(slot, name)
    obj = cls(settings_model(cls)(**settings))
    proto = PROTOCOLS[slot]
    if not isinstance(obj, proto):
        raise TypeError(f"{slot}/{name} does not implement {proto.__name__}")
    return obj


def describe(cls: type) -> str:
    para = " ".join((cls.__doc__ or "").strip().split("\n\n")[0].split())
    return para.split(". ")[0].rstrip(".") + "." if para else ""
