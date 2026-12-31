"""The web links in a shop owner's message."""

import re

_WEB_LINK = re.compile(
    r"https?://(?:(?!,https?://|\)\[[^\]\n]*\]\(https?://)[^\s<>\"'])+", re.IGNORECASE
)
# A link typed without its https://, such as shop.com/products/mug. It needs a path: a bare
# "shop.com" is a shop's name as often as a link.
_WITHOUT_SCHEME = re.compile(
    r"(?<![\w@./:-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}/[^\s<>\"']+", re.IGNORECASE
)
# Either, web links first, so a link is never read as the end of another.
_ANY_LINK = re.compile(f"{_WEB_LINK.pattern}|{_WITHOUT_SCHEME.pattern}", re.IGNORECASE)


def without_links(text: str) -> str:
    """The message's words, its web links taken out."""
    return _WEB_LINK.sub(" ", text)


def owner_web_links(text: str) -> list[str]:
    """Keep each web link in order, including links next to commas and Markdown links."""
    return [_unpunctuated_link(link) for link in _WEB_LINK.findall(text)]


def every_link(text: str) -> list[str]:
    """Each link in the message once, whole, those typed without https:// too, web links
    first."""
    typed = [
        f"https://{_unpunctuated_link(link)}"
        for link in _WITHOUT_SCHEME.findall(without_links(text))
    ]
    return list(dict.fromkeys([*owner_web_links(text), *typed]))


def with_only(text: str, link: str) -> str:
    """The message as `link`'s own chat starts with it: its words, without its other links,
    and `link` at the end when the words didn't hold it."""

    def kept(found: re.Match[str]) -> str:
        written = _unpunctuated_link(found.group())
        whole = written if _WEB_LINK.match(written) else f"https://{written}"
        return (link if whole == link else "") + found.group()[len(written) :]

    text = _ANY_LINK.sub(kept, text)
    words = "\n".join(" ".join(line.split()) for line in text.splitlines()).strip()
    if link in words:
        return words
    return f"{words}\n{link}" if words else link


def _unpunctuated_link(link: str) -> str:
    """Leave balanced parentheses inside URLs while stripping surrounding prose."""
    link = link.rstrip(".,;:!?")
    for opening, closing in (("(", ")"), ("[", "]"), ("{", "}")):
        while link.endswith(closing) and link.count(closing) > link.count(opening):
            link = link[:-1].rstrip(".,;:!?")
    return link
