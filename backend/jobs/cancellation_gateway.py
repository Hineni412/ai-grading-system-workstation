from __future__ import annotations

from collections.abc import Callable
from typing import Any

from question_bank.training_criteria import OpenAICombinedAnalysisGateway, gateway_parallel_limit

from .manager import JobContext


class CancellationAwareGateway:
    def __init__(self, gateway: Any, context: JobContext) -> None:
        self.gateway = gateway
        self.context = context

    @property
    def repair_budget(self) -> int:
        return int(getattr(self.gateway, 'repair_budget', 0))

    @property
    def max_parallel_requests(self) -> int:
        return gateway_parallel_limit(self.gateway)

    def should_stop(self) -> bool:
        return self.context.is_cancel_requested()

    @property
    def response_archive(self):
        return getattr(self.gateway, "response_archive", None)

    def analyze(self, *args: Any, should_stop: Callable[[], bool] | None = None, **kwargs: Any) -> Any:
        if isinstance(self.gateway, OpenAICombinedAnalysisGateway):
            return self.gateway.analyze(*args, **kwargs, should_stop=should_stop or self.should_stop)
        self.context.raise_if_cancelled()
        return self.gateway.analyze(*args, **kwargs)
