"""ASR exceptions shared by the web layer and the reloadable speech service."""


class ASRUnavailableError(RuntimeError):
    """Raised when real ASR initialization failed and inference is unavailable."""


class ASRInputError(ValueError):
    """Raised when the uploaded file does not contain usable audio."""
