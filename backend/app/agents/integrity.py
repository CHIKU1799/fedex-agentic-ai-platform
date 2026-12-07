"""
Integrity guard: a claim of change must be backed by a tool call.

Tools verify every mutation by re-reading state, but a model can still *say*
"Done!" without calling any tool. This guard catches that. When the customer
asked for a change, no mutating tool succeeded in this turn, and the reply
claims completion, the model gets exactly one correction round (call the
tool, or answer honestly). If it still claims, the reply is replaced with an
honest one. Policy lives in code, not in the prompt.
"""
import re

from app.agents.agent_tools import MUTATING_TOOLS

_CHANGE_REQUEST_RE = re.compile(
    r"\b(reschedul|re-schedul|move|change|hold|pick ?up|redirect|cancel|deliver it|send it|"
    r"ship it|bring it|set (it|that) (to|for)|before (mon|tue|wed|thu|fri|sat|sun)|remember)",
    re.I,
)
_COMPLETION_CLAIM_RE = re.compile(
    r"\b(done|all set|is now (held|scheduled|set|on hold|going|headed)|now (held|scheduled|set)|"
    r"has been (rescheduled|re-scheduled|held|redirected|cancell?ed|updated|changed|moved|set)|"
    r"(i've|i have|i) (rescheduled|re-scheduled|held|redirected|cancell?ed|updated|changed|moved|set up|opened|saved)|"
    r"(rescheduled|redirected|cancell?ed|held) (it|that|your|the)\b|successfully)",
    re.I,
)

# Sent to the model as the one correction round.
NUDGE = (
    "[Integrity check from the FedE platform, not from the customer] Your last reply "
    "claims that a change was made, but no tool ran in this turn, so nothing has changed "
    "in FedEx systems. Either call the correct tool now to make the change, or rewrite "
    "your reply to say plainly that the change has not been made yet and ask whether to "
    "proceed. Never claim an action you did not perform. Do not mention this check."
)

# Shown to the customer when the claim survives the correction round.
HONEST_REPLY = (
    "I have not made that change yet. If you want me to go ahead, say so and I will do it "
    "now and confirm once FedEx systems show the new state."
)


def made_a_change(actions: list) -> bool:
    """True when at least one mutating tool succeeded in this turn."""
    return any(a.get("ok") and a.get("tool") in MUTATING_TOOLS for a in actions)


def unbacked_claim(query: str, reply: str, actions: list) -> bool:
    """True when the reply claims a change that no successful mutating tool backs."""
    if not reply or not _CHANGE_REQUEST_RE.search(query or ""):
        return False
    if made_a_change(actions):
        return False
    return bool(_COMPLETION_CLAIM_RE.search(reply))
