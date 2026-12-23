"""Ticket text helpers: HTML to text, language, masking before the LLM, quote checks."""

from __future__ import annotations

import html
import re
import unicodedata
from html.parser import HTMLParser

_BLOCKS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table"}


class _TextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in _BLOCKS:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(raw: str) -> str:
    """Readable text from the HTML that Boards stores. Plain text passes through unchanged."""
    if not raw:
        return ""
    if "<" not in raw:
        return html.unescape(raw).strip()
    parser = _TextParser()
    parser.feed(raw)
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def fold(text: str) -> str:
    """Lowercase, no accents, single spaces: used to compare quotes and aliases."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.replace("’", "'").replace("‘", "'").replace("«", '"').replace("»", '"')
    return re.sub(r"\s+", " ", text.casefold()).strip()


def quote_in_text(quote: str | None, text: str) -> bool:
    """The LLM must justify a value with words that really are in the ticket."""
    if not quote or len(quote.strip()) < 2:
        return False
    return fold(quote) in fold(text)


def slug(value: str, max_len: int = 40) -> str:
    """'Équipe RH' -> 'equipe-rh'. Used for team labels and to suggest an app name."""
    s = re.sub(r"[^a-z0-9]+", "-", fold(value)).strip("-")
    return s[:max_len].strip("-")


_FRENCH = re.compile(r"\b(bonjour|salut|merci|nous|besoin|application|équipe|equipe|région|region|nom|pour|avec|"
                     r"est|une|des|les|svp|cordialement|il nous faut|déployer|deployer)\b", re.I)
_ENGLISH = re.compile(r"\b(hello|hi|please|thanks|we|need|app|team|name|for|with|the|is|deploy|could|can)\b", re.I)


def language(text: str) -> str:
    """'fr' or 'en': the agent answers in the language of the ticket."""
    fr = len(_FRENCH.findall(text)) + 2 * len(re.findall(r"[éèêàçù]", text))
    en = len(_ENGLISH.findall(text))
    return "fr" if fr > en else "en"


_MASKS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[secret]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), "[secret]"),
    (re.compile(r"AccountKey=[A-Za-z0-9+/=]{20,}"), "AccountKey=[secret]"),
    (re.compile(r"\b[A-Za-z0-9]{52,}\b"), "[secret]"),
    (re.compile(r"(?i)\b(password|mot de passe|pwd|token|secret)\s*[:=]\s*\S+"), r"\1: [secret]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[email]"),
    (re.compile(r"(?<!\w)(?:\+\d{1,3}[ .-]?)?(?:\d[ .-]?){9,12}\d(?!\w)"), "[phone]"),
]


def mask_for_llm(text: str) -> str:
    """Personal data and secrets never reach the LLM."""
    for pattern, replacement in _MASKS:
        text = pattern.sub(replacement, text)
    return text
