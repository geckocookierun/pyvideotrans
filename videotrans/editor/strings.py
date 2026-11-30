"""Translation helper that always formats, even when a language file lacks the key."""
from videotrans.configure.config import tr


def trf(key: str, *args) -> str:
    text = tr(key)
    if not args:
        return text
    try:
        return text.format(*args)
    except (IndexError, KeyError, ValueError):
        return text
