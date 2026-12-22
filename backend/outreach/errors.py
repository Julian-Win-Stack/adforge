"""What can go wrong with a mailbox, whichever kind it is."""


class NotSent(Exception):
    """A reply didn't go out. With `may_have_gone`, it possibly did all the same: look in the
    mailbox before sending it again. The words are ours and never hold a key or password."""

    def __init__(self, words: str, *, may_have_gone: bool) -> None:
        super().__init__(words)
        self.may_have_gone = may_have_gone
