"""Industry-neutral quality engineering platform.

The core (orchestrator, event store, tracing, agents, dashboard) knows nothing about any
industry. Everything that changes by industry (which data is sensitive, which compliance rules
apply, which gates block a release) comes from a domain pack in ``qecore/packs/``.
"""

__version__ = "0.1.0"
