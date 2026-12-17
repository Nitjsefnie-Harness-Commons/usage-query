"""Terminal-safe text"""

_CONTROLS = {code: repr(chr(code))[1:-1] for code in (*range(0x20), *range(0x7f, 0xa0))}


def escape(text: str) -> str:
    return text.translate(_CONTROLS)
