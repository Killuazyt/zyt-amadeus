"""Local clock labels for the chat selector and history inspector."""

from datetime import datetime


def conversation_time(value: object, *, compact: bool = False) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        timestamp = value
    else:
        text = str(value).strip()
        try:
            timestamp = datetime.fromisoformat(text)
        except ValueError:
            return text
        # Older view data can already contain formatted wall time without an offset.
        if timestamp.tzinfo is None:
            return text
    if timestamp.tzinfo is not None:
        timestamp = timestamp.astimezone()
    if compact:
        return timestamp.strftime("%m-%d %H:%M")
    return timestamp.isoformat(sep=" ", timespec="seconds")
