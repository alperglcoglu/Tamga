"""Platform package workflows: init, check, reindex, discovery and search over packages.

Layer: application (like ``tamga.cli`` and ``tamga.tools``). It wires Core contracts to the
concrete parsers (``tamga.sources``) and search provider (``tamga.search``); Core never imports
it. Adding a platform never changes this package: engineers drop documents into a folder and
``platform init`` builds the package from them.
"""
