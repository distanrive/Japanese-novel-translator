"""Shared exceptions."""

from __future__ import annotations


class PipelineCancelled(RuntimeError):
    pass


class MissingApiKeyError(RuntimeError):
    pass


class StageError(RuntimeError):
    """A requested pipeline stage cannot run with the available artifacts."""


class ModelPreparationError(RuntimeError):
    """A local OCR environment/model could not be prepared or verified."""


class TranslationError(RuntimeError):
    pass


class ResponseTruncated(TranslationError):
    pass


class ApiError(TranslationError):
    """An API request failure with a stable, user-facing classification.

    ``kind`` is one of the short identifiers used by the GUI/CLI to explain
    what went wrong (auth, quota, rate_limit, model_not_found, network, ...).
    ``status`` is the HTTP status code when the server answered at all.
    ``retryable`` tells the client whether another attempt can reasonably help.
    """

    def __init__(
        self,
        message: str,
        *,
        kind: str = "api",
        status: int | None = None,
        retryable: bool = False,
        provider: str = "",
        protocol: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.retryable = retryable
        self.provider = provider
        self.protocol = protocol
        self.headers = dict(headers or {})
