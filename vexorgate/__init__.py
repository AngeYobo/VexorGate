"""VexorGate: semantic intent checks for AI agent tool calls on System One decision models."""
__version__ = "0.7.0"

from .gate import Gate, SystemOneClient, Verdict  # noqa: E402

__all__ = ["Gate", "SystemOneClient", "Verdict"]
