class LLMError(Exception):
    """The provider rejected the request (bad key, bad model, malformed request). Not worth retrying elsewhere."""


class LLMUnavailable(LLMError):
    """The provider could not be reached or is overloaded (network, timeout, 429, 5xx). Another provider may work."""
