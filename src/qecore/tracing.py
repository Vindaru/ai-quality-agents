"""Tracing: one trace per pipeline run, one span per agent task (and later, per model call).

Spans are always written to the local event store, so the dashboard works with no extra service.
When Langfuse is configured (``LANGFUSE_PUBLIC_KEY``, ``LANGFUSE_SECRET_KEY`` and optionally
``LANGFUSE_HOST``, with the ``langfuse`` package installed), each span is also sent there and the
dashboard links to it.

Every attribute goes through the domain pack's sensitive-data guard first. A trace store is one
more place for personal data to leak, so masking happens before the span leaves this module.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Protocol

from qecore.guard import SensitiveDataGuard
from qecore.store import Store

log = logging.getLogger(__name__)


def new_trace_id() -> str:
    return uuid.uuid4().hex  # 32 hex characters: the W3C / OpenTelemetry trace id format


class SpanHandle(Protocol):
    def finish(self, attributes: dict[str, Any], status: str) -> None: ...
    def url(self) -> str: ...


class Exporter(Protocol):
    def start(self, trace_id: str, name: str, attributes: dict[str, Any]) -> SpanHandle: ...
    def flush(self) -> None: ...


class LangfuseExporter:
    """Sends spans to Langfuse (SDK 3 or later). Spans of one run share one Langfuse trace."""

    def __init__(self, client: Any) -> None:
        self.client = client

    @classmethod
    def from_env(cls) -> LangfuseExporter | None:
        if not (os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY")):
            return None
        try:
            from langfuse import get_client
        except ImportError:
            log.warning(
                "LANGFUSE_* is set but the langfuse package is not installed; pip install langfuse"
            )
            return None
        return cls(get_client())

    def start(self, trace_id: str, name: str, attributes: dict[str, Any]) -> SpanHandle:
        context = {"trace_id": trace_id}
        if hasattr(self.client, "start_observation"):  # SDK 3.3+; start_span was removed in 4
            span = self.client.start_observation(
                name=name, as_type="agent", trace_context=context, metadata=attributes
            )
        else:
            span = self.client.start_span(name=name, trace_context=context, metadata=attributes)
        client = self.client

        class _Handle:
            def finish(self, attributes: dict[str, Any], status: str) -> None:
                span.update(output=attributes, level="ERROR" if status == "error" else "DEFAULT")
                span.end()

            def url(self) -> str:
                try:
                    return client.get_trace_url(trace_id=trace_id) or ""
                except Exception:  # noqa: BLE001 - a missing link must never fail a run
                    return ""

        return _Handle()

    def flush(self) -> None:
        self.client.flush()


class Tracer:
    def __init__(
        self, store: Store, guard: SensitiveDataGuard, exporter: Exporter | None = None
    ) -> None:
        self.store, self.guard, self.exporter = store, guard, exporter

    @contextmanager
    def span(
        self, run_id: str, trace_id: str, name: str, **attributes: Any
    ) -> Iterator[dict[str, Any]]:
        """Yields a dict the caller fills in; it is masked and recorded when the block ends."""
        attrs: dict[str, Any] = dict(attributes)
        started, status = time.time(), "ok"
        handle = self._start_export(trace_id, name, self.guard.mask(attrs))
        try:
            yield attrs
        except BaseException:
            status = "error"
            raise
        finally:
            masked = self.guard.mask(attrs)
            if handle:
                try:
                    handle.finish(masked, status)
                    masked["langfuse_url"] = handle.url()
                except Exception as exc:  # noqa: BLE001 - tracing must never fail a run
                    log.warning("Langfuse export failed: %s", exc)
            self.store.add_span(
                {
                    "id": uuid.uuid4().hex[:16],
                    "trace_id": trace_id,
                    "run_id": run_id,
                    "name": name,
                    "started_at": started,
                    "duration_ms": int((time.time() - started) * 1000),
                    "status": status,
                    "attributes": masked,
                }
            )

    def _start_export(self, trace_id: str, name: str, attrs: dict[str, Any]) -> SpanHandle | None:
        if not self.exporter:
            return None
        try:
            return self.exporter.start(trace_id, name, attrs)
        except Exception as exc:  # noqa: BLE001
            log.warning("Langfuse export failed: %s", exc)
            return None

    def flush(self) -> None:
        if self.exporter:
            try:
                self.exporter.flush()
            except Exception as exc:  # noqa: BLE001
                log.warning("Langfuse flush failed: %s", exc)
