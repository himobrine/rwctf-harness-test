from __future__ import annotations

import logging
import time
from urllib.parse import urlparse

from app.config import Settings
from app.core.errors import ModelError
from app.core.logging import log_event
from app.core.metrics import Metrics
from app.models.base import Decision, ModelClient, ModelRequest
from app.models.openai_compat import OpenAICompatModel
from app.models.stub import HeuristicModel


def _host_only(url: str) -> str:
    if not url:
        return ""
    try:
        parsed = urlparse(url)
    except ValueError:
        return ""
    return parsed.netloc or parsed.path


class ModelRouter:
    """Selects a model and provides a deterministic fallback.

    M1 only requires one working path.  Fast/strong routing is wired here so
    M2 can tune thresholds without touching the agent loop.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        injected: ModelClient | None = None,
        logger: logging.Logger | None = None,
        metrics: Metrics | None = None,
    ):
        self.settings = settings
        self.logger = logger or logging.getLogger("models")
        self.metrics = metrics
        self.injected = injected
        self.default: ModelClient
        self.fast: ModelClient | None = None
        self.strong: ModelClient | None = None

        if injected is not None:
            self.default = injected
            return

        if settings.model_base_url and settings.model_name:
            self.default = OpenAICompatModel(
                base_url=settings.model_base_url,
                api_key=settings.model_api_key,
                benchmark_token=settings.model_benchmark_token,
                model=settings.model_name,
                timeout_seconds=settings.model_timeout_seconds,
            )
            if settings.fast_model_name:
                self.fast = OpenAICompatModel(
                    base_url=settings.model_base_url,
                    api_key=settings.model_api_key,
                    benchmark_token=settings.model_benchmark_token,
                    model=settings.fast_model_name,
                    timeout_seconds=settings.model_timeout_seconds,
                )
            if settings.strong_model_name:
                self.strong = OpenAICompatModel(
                    base_url=settings.model_base_url,
                    api_key=settings.model_api_key,
                    benchmark_token=settings.model_benchmark_token,
                    model=settings.strong_model_name,
                    timeout_seconds=settings.model_timeout_seconds,
                )
        else:
            self.default = HeuristicModel()

    def describe(self) -> dict[str, object]:
        configured = self.injected is not None or bool(
            self.settings.model_base_url and self.settings.model_name
        )
        return {
            "configured": configured,
            "model": self._name(self.default) if configured else "",
            "source": self.settings.model_source or ("injected" if self.injected else ""),
            "base_host": _host_only(self.settings.model_base_url),
            "key_set": bool(self.settings.model_api_key),
        }

    def _name(self, model: ModelClient) -> str:
        return str(getattr(model, "model", type(model).__name__))

    def _record(self, model: ModelClient, status: str, elapsed_ms: float, decision: Decision | None = None) -> None:
        if self.metrics is None:
            return
        name = self._name(model)
        self.metrics.inc("model_calls_total", model=name, status=status)
        self.metrics.observe("model_latency", elapsed_ms, model=name)
        if decision is not None:
            self.metrics.inc("model_tokens_total", value=decision.tokens_in, kind="input")
            self.metrics.inc("model_tokens_total", value=decision.tokens_out, kind="output")
            cost = (
                decision.tokens_in
                / 1_000_000.0
                * self.settings.model_input_cost_per_million
                + decision.tokens_out
                / 1_000_000.0
                * self.settings.model_output_cost_per_million
            )
            if cost:
                self.metrics.inc("model_cost_usd_total", value=cost, model=name)

    def decide(self, request: ModelRequest) -> Decision:
        if self.injected is not None:
            return self.default.decide(request)

        selected = self.default
        if self.settings.routing_enabled:
            if (
                request.remaining_ms < self.settings.fast_model_remaining_ms
                and self.fast is not None
            ):
                selected = self.fast
            elif (
                request.state.steps_used > self.settings.strong_model_after_steps
                and self.strong is not None
            ):
                selected = self.strong

        started = time.monotonic()
        try:
            decision = selected.decide(request)
            elapsed_ms = (time.monotonic() - started) * 1000.0
            self._record(selected, "ok", elapsed_ms, decision)
            log_event(
                self.logger,
                "model_decision",
                model=self._name(selected),
                action=decision.action,
                reason=(decision.reason or "")[:200],
                latency_ms=int(elapsed_ms),
            )
            return decision
        except ModelError as exc:
            self._record(
                selected,
                "error",
                (time.monotonic() - started) * 1000.0,
            )
            log_event(
                self.logger,
                "model_error",
                level="warning",
                error=str(exc),
            )
            if self.fast is not None and selected is not self.fast:
                fallback_started = time.monotonic()
                decision = self.fast.decide(request)
                self._record(
                    self.fast,
                    "fallback_ok",
                    (time.monotonic() - fallback_started) * 1000.0,
                    decision,
                )
                return decision
            raise