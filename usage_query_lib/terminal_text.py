"""Terminal-safe text"""

_CONTROLS = {code: repr(chr(code))[1:-1] for code in (*range(0x20), *range(0x7f, 0xa0), 0x61c, 0x200e, 0x200f, *range(0x2028, 0x202f), *range(0x2066, 0x206a))}


def escape(text: str) -> str:
    return text.translate(_CONTROLS)
