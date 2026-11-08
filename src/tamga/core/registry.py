"""Plugin registries: discovery of parsers/providers via entry points or directory scan.

Layer: core infrastructure. Core never imports a concrete parser or provider; it asks a
:class:`PluginRegistry` instead. A plugin is found either through a Python entry point in
a known group (see :mod:`tamga.constants`) or by scanning a directory for modules that
expose a module-level list named ``TAMGA_PLUGINS``. Register parsers and document parsers
use separate registries.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Callable, Iterable
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any, Generic, Protocol, TypeVar, cast

from tamga.constants import (
    DIRECTORY_PLUGIN_ATTRIBUTE,
    ENTRY_POINT_DOCUMENT_PARSERS,
    ENTRY_POINT_PDF_BACKENDS,
    ENTRY_POINT_REGISTER_PARSERS,
    ENTRY_POINT_SEARCH_PROVIDERS,
)
from tamga.core.enums import SourceKind
from tamga.core.parsers import DocumentParser, RegisterSourceParser
from tamga.core.search import SearchProvider


class _Scorable(Protocol):
    def can_parse(self, path: Path) -> float: ...


PluginT = TypeVar("PluginT")
ScorableT = TypeVar("ScorableT", bound=_Scorable)


class PluginRegistry(Generic[PluginT]):
    """A typed registry for one plugin group.

    ``protocol`` is a runtime-checkable Protocol used to validate discovered objects (a
    structural attribute check); ``validator`` adds semantic checks, e.g. that a register
    parser only claims structural source kinds. Rejected objects raise ``TypeError``.
    """

    def __init__(self, group: str, protocol: type[Any], validator: Callable[[Any], str | None] | None = None) -> None:
        self.group = group
        self._protocol = protocol
        self._validator = validator
        self._plugins: dict[str, PluginT] = {}

    def register(self, plugin_id: str, plugin: object) -> None:
        """Register ``plugin`` under ``plugin_id`` after a protocol (and validator) check."""
        if not isinstance(plugin, self._protocol):
            raise TypeError(f"{plugin_id!r} does not implement {self._protocol.__name__}")
        problem = self._validator(plugin) if self._validator is not None else None
        if problem is not None:
            raise TypeError(f"{plugin_id!r} rejected by {self.group}: {problem}")
        if plugin_id in self._plugins:
            raise ValueError(f"duplicate plugin id {plugin_id!r} in {self.group}")
        self._plugins[plugin_id] = cast(PluginT, plugin)

    def get(self, plugin_id: str) -> PluginT | None:
        """Return the plugin with ``plugin_id`` or ``None``."""
        return self._plugins.get(plugin_id)

    def all(self) -> list[PluginT]:
        """All registered plugins in registration order."""
        return list(self._plugins.values())

    def ids(self) -> list[str]:
        """All registered plugin ids."""
        return list(self._plugins)

    def discover_entry_points(self) -> int:
        """Load every entry point of this group; each must resolve to an instance or factory."""
        count = 0
        for ep in entry_points(group=self.group):
            loaded = ep.load()
            self.register(ep.name, _instantiate(loaded))
            count += 1
        return count

    def discover_directory(self, directory: Path) -> int:
        """Import every ``*.py`` in ``directory`` and register objects in ``TAMGA_PLUGINS``."""
        count = 0
        for path in sorted(directory.glob("*.py")):
            spec = importlib.util.spec_from_file_location(f"_tamga_plugin_{path.stem}", path)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            for obj in cast(Iterable[object], getattr(module, DIRECTORY_PLUGIN_ATTRIBUTE, [])):
                plugin = _instantiate(obj)
                plugin_id = str(getattr(plugin, "parser_id", None) or getattr(plugin, "provider_id", None) or path.stem)
                self.register(plugin_id, plugin)
                count += 1
        return count


def _instantiate(obj: object) -> object:
    if isinstance(obj, type):
        factory = cast(Callable[[], object], obj)
        return factory()
    return obj


def best_parser(plugins: Iterable[ScorableT], path: Path) -> tuple[ScorableT, float] | None:
    """Return the plugin with the highest positive ``can_parse`` score, or ``None``."""
    best: tuple[ScorableT, float] | None = None
    for plugin in plugins:
        score = plugin.can_parse(path)
        if score > 0 and (best is None or score > best[1]):
            best = (plugin, score)
    return best


def _kinds_check(want_pdf: bool) -> Callable[[Any], str | None]:
    side = "document (pdf_*)" if want_pdf else "structural register"

    def check(plugin: Any) -> str | None:
        kinds: frozenset[str] = frozenset(getattr(plugin, "source_kinds", frozenset()))
        if not kinds or any(not (SourceKind(k).is_pdf if want_pdf else SourceKind(k).is_structural) for k in kinds):
            return f"source_kinds must be non-empty {side} kinds, got {sorted(map(str, kinds))}"
        return None

    return check


def register_parser_registry() -> PluginRegistry[RegisterSourceParser]:
    """Empty registry for register source parsers (structural kinds only)."""
    return PluginRegistry[RegisterSourceParser](
        ENTRY_POINT_REGISTER_PARSERS, RegisterSourceParser, _kinds_check(want_pdf=False)
    )


def document_parser_registry() -> PluginRegistry[DocumentParser]:
    """Empty registry for document parsers (PDF document kinds only)."""
    return PluginRegistry[DocumentParser](ENTRY_POINT_DOCUMENT_PARSERS, DocumentParser, _kinds_check(want_pdf=True))


def search_provider_registry() -> PluginRegistry[SearchProvider]:
    """Empty registry for search providers; an entry point must build a provider without arguments."""
    return PluginRegistry[SearchProvider](ENTRY_POINT_SEARCH_PROVIDERS, SearchProvider)


def discover_search_providers() -> dict[str, SearchProvider]:
    """Installed search providers by entry point name (used for capability checks)."""
    reg = search_provider_registry()
    reg.discover_entry_points()
    return dict(zip(reg.ids(), reg.all(), strict=True))


SEARCH_PROVIDER_GROUP = ENTRY_POINT_SEARCH_PROVIDERS
PDF_BACKEND_GROUP = ENTRY_POINT_PDF_BACKENDS
