"""A shop's name and website, worked out from its email when nothing better says them."""

import re

# Addresses here say nothing about the shop's own website.
PUBLIC_MAIL_DOMAINS = frozenset(
    "gmail.com googlemail.com yahoo.com yahoo.co.uk ymail.com hotmail.com hotmail.co.uk "
    "outlook.com live.com msn.com aol.com icloud.com me.com mac.com proton.me protonmail.com "
    "gmx.com gmx.de mail.com zoho.com naver.com qq.com 163.com 126.com yandex.com "
    "pm.me rocketmail.com "
    "web.de t-online.de freenet.de orange.fr wanadoo.fr free.fr sfr.fr laposte.net libero.it "
    "virgilio.it telenet.be skynet.be ziggo.nl kpnmail.nl btinternet.com btopenworld.com sky.com "
    "talktalk.net virginmedia.com ntlworld.com blueyonder.co.uk comcast.net att.net verizon.net "
    "sbcglobal.net bellsouth.net cox.net charter.net earthlink.net optonline.net frontier.com "
    "rogers.com shaw.ca telus.net sympatico.ca bell.net videotron.ca bigpond.com bigpond.net.au "
    "optusnet.com.au iinet.net.au xtra.co.nz fastmail.com hey.com duck.com tutanota.com "
    "privaterelay.appleid.com rediffmail.com mail.ru yandex.ru hanmail.net daum.net".split()
)

# These have an address ending for nearly every country ("yahoo.com.br").
_WORLD_MAIL = re.compile(
    r"(yahoo|ymail|hotmail|outlook|live|msn|aol|gmx)\.(com|net|((com?|net)\.)?[a-z]{2})"
)

# Many shops share these sites, whatever the ending or what stands before the name: a page
# there doesn't say which shop it is.
_MARKETPLACES = frozenset(
    "etsy amazon amzn ebay faire walmart aliexpress alibaba temu tiktok instagram facebook fb "
    "pinterest youtube twitter linktr beacons depop poshmark mercari redbubble zazzle shopee "
    "lazada wish bol kickstarter indiegogo google".split()
)
# On these a shop has a site of its own in front of the name, and only that one is the shop's.
_SHOP_BUILDERS = frozenset(
    "myshopify.com shopify.com shop.app square.site squarespace.com wixsite.com wix.com "
    "bigcartel.com mybigcommerce.com weebly.com wordpress.com godaddysites.com webflow.io "
    "company.site carrd.co".split()
)


def is_public_mail(domain: str) -> bool:
    """Whether anyone can have an address here, so it says nothing about the shop's own site."""
    return domain in PUBLIC_MAIL_DOMAINS or _WORLD_MAIL.fullmatch(domain) is not None


def is_shared_site(site: str) -> bool:
    """Whether this site ("etsy.com") is home to many shops, so it stands for none."""
    return (
        is_public_mail(site)
        or site in _SHOP_BUILDERS
        or not _MARKETPLACES.isdisjoint(site.split(".")[:-1])
    )


def shop_domain(address: str) -> str:
    """The domain of a shop's email address (or a domain as it is); blank for a public mail
    service's."""
    domain = address.rpartition("@")[2].lower()
    return "" if is_public_mail(domain) else domain


def shop_name(sender_name: str, email: str, website: str) -> str:
    """What to call the shop. People sign as "Shop Support", "Anne from Shop" or only
    themselves, so the words of the sender's name that spell the website's name are taken:
    "Lois from Two red kites" at tworedkites.example is "Two red kites". With none,
    the website's own name; with no website, the sender's name as it is."""
    if not website:
        return sender_name.strip() or email.partition("@")[0]
    site = website.lower().removeprefix("www.").partition(".")[0]
    letters = _letters(site)
    words = sender_name.split()
    best = ""
    for start in range(len(words)):
        for end in range(start + 1, len(words) + 1):
            run = " ".join(words[start:end])
            # Half of the website's name at least, so "Shop" alone never stands for shoporbello.
            if _letters(run) in letters and len(_letters(run)) * 2 >= max(
                len(letters), 2 * len(_letters(best)) + 1
            ):
                best = run
    return best.strip(" -–—|,.~@") or site.replace("-", " ").title()


def _letters(words: str) -> str:
    return re.sub(r"[^a-z0-9]", "", words.lower().replace("&", "and"))
