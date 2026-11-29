"""Wrap untrusted text (logs, transcripts, OCR'd screen text) before it reaches a prompt."""

MAX_CHARS = 4000


def fence_untrusted(text: str, kind: str, max_chars: int = MAX_CHARS) -> str:
    cleaned = text.replace("<untrusted", "&lt;untrusted").replace("</untrusted", "&lt;/untrusted")[:max_chars]
    return f'<untrusted kind="{kind}">\n{cleaned}\n</untrusted>'
