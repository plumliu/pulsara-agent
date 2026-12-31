"""Strict bridge values shared by Code Mode transport and computer admission."""

import math
import re

from .contracts import CodeModeError

_SAFE_INTEGER = 9_007_199_254_740_991
_INVALID_ARGUMENT_TEXT = re.compile(r"[\x00\ud800-\udfff]")


def check_json(item: object, *, computer: bool = False) -> None:
    """Check before serialization. Computer inputs also cross the native bridge."""
    if item is None or type(item) is bool:
        return
    if type(item) is str:
        if computer and _INVALID_ARGUMENT_TEXT.search(item):
            raise CodeModeError(
                "invalid_json",
                "Computer arguments require valid Unicode without U+0000",
            )
        return
    if type(item) is int:
        if abs(item) > _SAFE_INTEGER:
            raise CodeModeError(
                "unsafe_integer",
                "Bridge JSON integer exceeds JavaScript's safe range",
            )
        return
    if type(item) is float:
        if not math.isfinite(item) or (item.is_integer() and abs(item) > _SAFE_INTEGER):
            raise CodeModeError(
                "unsafe_number",
                "Bridge requires finite, safely representable JSON numbers",
            )
        return
    if type(item) is list:
        for child in item:
            check_json(child, computer=computer)
        return
    if type(item) is dict and all(type(key) is str for key in item):
        for key, child in item.items():
            if computer:
                check_json(key, computer=True)
                if key in ("__proto__", "constructor", "prototype"):
                    raise CodeModeError(
                        "invalid_json", "Computer arguments reject prototype keys"
                    )
            check_json(child, computer=computer)
        return
    raise CodeModeError("invalid_json", "Bridge value is not a strict JSON value")
