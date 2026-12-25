"""Composable page packs for declarative mode page assembly.

Each ``PagePack`` groups cohesive ``PageSpec`` definitions (e.g. common overlays,
race & settlement pages, multiplayer navigation, or future mode-specific screens).
``compose_page_packs`` validates uniqueness and ``covers`` dependencies into a
``PageCatalog`` without hardcoding mode lists inside ``Host``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .evidence import PageCatalog, PageSpec


@dataclass(frozen=True)
class PagePack:
    """Named immutable bundle of ``PageSpec`` readers."""

    name: str
    pages: tuple[PageSpec, ...]
    description: str = ""

    def __post_init__(self):
        if not self.name or not isinstance(self.name, str):
            raise ValueError("PagePack requires a non-empty name")
        names = [spec.name for spec in self.pages]
        if len(names) != len(set(names)):
            dupes = sorted({n for n in names if names.count(n) > 1})
            raise ValueError(f"PagePack {self.name!r} defines duplicate pages: {dupes}")

    @property
    def page_names(self) -> frozenset[str]:
        return frozenset(spec.name for spec in self.pages)


def merge_page_specs(packs: Iterable[PagePack], *, allow_override: bool = False) -> tuple[PageSpec, ...]:
    """Flatten one or more ``PagePack`` bundles into an ordered ``PageSpec`` tuple."""
    ordered: dict[str, PageSpec] = {}
    owners: dict[str, str] = {}
    for pack in packs:
        for spec in pack.pages:
            if spec.name in ordered and not allow_override:
                if ordered[spec.name] != spec:
                    raise ValueError(
                        f"duplicate page {spec.name!r} across PagePacks {owners[spec.name]!r} and {pack.name!r}"
                    )
                continue
            ordered[spec.name] = spec
            owners[spec.name] = pack.name
    if not ordered:
        raise ValueError("cannot build PageCatalog from empty PagePack sequence")
    return tuple(ordered.values())


def compose_page_packs(*packs: PagePack, allow_override: bool = False) -> PageCatalog:
    """Compose ``PagePack`` bundles into a validated ``PageCatalog``."""
    return PageCatalog(merge_page_specs(packs, allow_override=allow_override))
