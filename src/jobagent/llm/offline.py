"""An LM that refuses every call, for running without a model provider (`--no-llm`).

Modules called with it fail fast, so run_module raises NeedsReviewError and the caller falls back to the user
(e.g. a screening question nobody answered before is asked instead of guessed). Code-only paths keep working:
fixed answers, your answer memory, pre-filled LinkedIn values.
"""

from __future__ import annotations

from typing import Any

import dspy

from jobagent.llm.usage import Usage


class OfflineLMError(RuntimeError):
    pass


class OfflineLM(dspy.LM):
    def __init__(self) -> None:
        super().__init__("offline/none", cache=False)
        self.usage = Usage()

    # Every entry point refuses (DSPy's __call__ goes to its backend directly, not through forward).
    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        raise OfflineLMError("model calls are turned off (--no-llm)")

    async def acall(self, *args: Any, **kwargs: Any) -> Any:
        raise OfflineLMError("model calls are turned off (--no-llm)")

    forward = __call__
    aforward = acall
