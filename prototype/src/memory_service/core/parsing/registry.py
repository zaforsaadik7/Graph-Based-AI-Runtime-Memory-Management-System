"""Deterministic adapter registry for input-family parser routes."""

from __future__ import annotations

from importlib.util import find_spec

from memory_service.core.parsing.archive_adapters import ArchiveAdapter
from memory_service.core.parsing.code_adapters import CodeAdapter
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.document_adapters import DocumentAdapter
from memory_service.core.parsing.models import InputFamily, ParserAdapter, ParserLimits


class AdapterRegistry:
    def __init__(self, adapters: tuple[ParserAdapter, ...] = ()) -> None:
        self._adapters: dict[tuple[InputFamily, str], ParserAdapter] = {}
        for adapter in adapters:
            for route in adapter.supported_routes:
                if route in self._adapters:
                    raise ValueError(f"duplicate parser route for {route[0].value}/{route[1]}")
                self._adapters[route] = adapter

    def resolve(self, family: InputFamily, subtype: str) -> ParserAdapter | None:
        return self._adapters.get((family, subtype)) or self._adapters.get((family, "*"))

    def routes(self) -> dict[str, str]:
        return {
            f"{family.value}/{subtype}": adapter.name
            for (family, subtype), adapter in self._adapters.items()
        }

    @property
    def requires_pyav_media(self) -> bool:
        return any(
            getattr(adapter, "requires_pyav_media", False)
            or any(family in {InputFamily.AUDIO, InputFamily.VIDEO} for family, _ in routes)
            for adapter in set(self._adapters.values())
            for routes in (adapter.supported_routes,)
        )


def build_default_registry(
    *,
    include_archives: bool = True,
    include_pyav_media: bool = False,
    limits: ParserLimits | None = None,
) -> AdapterRegistry:
    """Register safe local routes; PyAV media requires an explicit license-reviewed opt-in."""
    limits = limits if limits is not None else ParserLimits()
    adapters: list[ParserAdapter] = [DeterministicAdapter(limits), CodeAdapter(limits)]
    document_modules = ("pdfplumber", "docx", "pptx", "openpyxl", "PIL")
    if all(find_spec(module) is not None for module in document_modules):
        adapters.append(DocumentAdapter(limits))
    if include_pyav_media and find_spec("av") is not None:
        from memory_service.core.parsing.media_adapters import MediaAdapter

        adapters.append(MediaAdapter(limits))
    if include_archives:
        adapters.append(ArchiveAdapter(limits, registry=AdapterRegistry(tuple(adapters))))
    return AdapterRegistry(tuple(adapters))
