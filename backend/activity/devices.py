"""Phone, tablet or computer, which browser and which system, from a request's User-Agent and
the screen width the page reports. Our own few lines: no new dependency, and close enough for a
timeline (an iPad asking for desktop sites looks like a Mac)."""

PHONE_WIDTH = 500  # A computer's window is rarely narrower; a phone's screen never wider.


def device(user_agent: str, width: int | None = None) -> str:
    said = user_agent.lower()
    if "ipad" in said or "tablet" in said or ("android" in said and "mobile" not in said):
        return "tablet"
    if any(word in said for word in ("iphone", "ipod", "mobi", "android")):
        return "phone"
    if width is not None and 0 < width < PHONE_WIDTH:
        return "phone"
    return "computer"


def browser(user_agent: str) -> str:
    # Order matters: Edge also says Chrome and Safari, Chrome also says Safari.
    for name, marks in (
        ("Edge", ("edg/", "edgios/", "edga/")),
        ("Firefox", ("firefox/", "fxios/")),
        ("Chrome", ("chrome/", "crios/")),
        ("Safari", ("safari/",)),
    ):
        if any(mark in user_agent.lower() for mark in marks):
            return name
    return "other"


def system(user_agent: str) -> str:
    # Order matters: an iPhone also says Mac OS X, Android also says Linux.
    for name, marks in (
        ("iPhone", ("iphone", "ipod")),
        ("iPad", ("ipad",)),
        ("Android", ("android",)),
        ("Windows", ("windows",)),
        ("Mac", ("macintosh", "mac os x")),
        ("Linux", ("linux",)),
    ):
        if any(mark in user_agent.lower() for mark in marks):
            return name
    return "other"
