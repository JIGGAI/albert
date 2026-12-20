"""Exact host control replies are transport signals, not durable knowledge."""


def is_control_marker(content: str) -> bool:
    """Only trim surrounding whitespace; preserve quotes, prose and variants."""
    return content.strip() in {"NO_REPLY", "HEARTBEAT_OK"}
