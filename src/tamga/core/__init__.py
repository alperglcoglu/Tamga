"""Core layer: provider-independent contracts, models and the config loader.

Import rule: nothing in ``tamga.core`` imports from ``tamga.sources``, ``tamga.search``,
``tamga.tools``, ``tamga.hooks``, ``tamga.skills``, ``tamga.cli`` or any platform package.
Concrete parsers and providers are found at runtime through :mod:`tamga.core.registry`.
"""
