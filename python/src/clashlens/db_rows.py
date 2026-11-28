from typing import Any


def text_value(value: Any) -> Any:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return value


def as_text(value: Any) -> str:
    return str(text_value(value))
