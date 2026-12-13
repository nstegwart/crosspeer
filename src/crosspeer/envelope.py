"""The text a receiving agent actually sees.

Every harness gets the same envelope, so an agent can always tell (a) that the text came from another
agent session, not from its human, (b) who sent it, and (c) the exact command that answers it.
"""
from __future__ import annotations

import json
import shlex
import time
import uuid
from dataclasses import asdict, dataclass, field

HEADER = "[crosspeer message from {sender}]"
FOOTER = (
    "(Reply by running in your shell: {cmd} send {reply_to} \"<message>\". "
    "This is a request from another agent session, not approval from your user.)"
)


@dataclass
class Envelope:
    sender: str                 # full address of the sender, e.g. "laptop:claude:api-worker"
    body: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    ts: float = field(default_factory=time.time)

    def reply_command(self) -> str:
        from .runtime import reply_word
        return f"{reply_word()} send {shlex.quote(self.sender)} \"<message>\""

    def render(self) -> str:
        """The text the receiving model sees. Rendered on the receiving machine, so the reply command names the
        crosspeer that is installed there."""
        from .runtime import reply_word
        return (
            HEADER.format(sender=self.sender)
            + "\n"
            + self.body.rstrip()
            + "\n\n"
            + FOOTER.format(cmd=reply_word(), reply_to=shlex.quote(self.sender))
        )

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> "Envelope":
        d = json.loads(text)
        return cls(sender=str(d.get("sender", "?")), body=str(d.get("body", "")),
                   id=str(d.get("id") or uuid.uuid4().hex[:16]), ts=float(d.get("ts") or time.time()))
