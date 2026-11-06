"""Tamga top-level package.

Layer: package root. Re-exports nothing on purpose; every layer is imported explicitly
(``tamga.core``, ``tamga.tools``, ``tamga.cli``). Version and product names live in
:mod:`tamga.constants`.
"""

from tamga.constants import PACKAGE_VERSION

__version__ = PACKAGE_VERSION
