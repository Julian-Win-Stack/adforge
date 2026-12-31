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
    for other in every_link(text):
        if other != link:
            text = text.replace(other, "").replace(other.removeprefix("https://"), "")
    words = "\n".join(" ".join(line.split()) for line in text.splitlines()).strip()
    if link in words:
        return words
    typed = link.removeprefix("https://")
    if typed in words:
        return words.replace(typed, link, 1)
    return f"{words}\n{link}" if words else link


def _unpunctuated_link(link: str) -> str:
    """Leave balanced parentheses inside URLs while stripping surrounding prose."""
    link = link.rstrip(".,;:!?")
    for opening, closing in (("(", ")"), ("[", "]"), ("{", "}")):
        while link.endswith(closing) and link.count(closing) > link.count(opening):
            link = link[:-1].rstrip(".,;:!?")
    return link
