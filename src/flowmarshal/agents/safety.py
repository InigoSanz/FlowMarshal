"""Flags FlowMarshal will not pass, and the policy behind that.

Every provider ships an escape hatch: a single flag that turns off permission
prompts, sandboxing, or both. They exist for environments that are isolated by
something else - a disposable container, a VM with no network. FlowMarshal is
not that: it runs on the user's own machine, against their own repository, with
their own credentials in the environment.

So FlowMarshal never passes one. When a CLI can only write with its guard down,
the adapter reports ``INTERACTIVE_REQUIRED`` and the work waits for the
interactive mode of phase 6. A tool that quietly disables your protections to
make a feature work has made a decision that was not its to make (ADR-0016).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

__all__ = [
    "FORBIDDEN_FLAGS",
    "UNBOUNDED_WRITE_FLAGS",
    "assert_no_forbidden_flags",
    "contains_forbidden_flag",
    "find_forbidden_flags",
]

#: Flags whose purpose is to disable a protection wholesale. FlowMarshal never
#: emits one, and a test asserts that no builder ever does.
FORBIDDEN_FLAGS: tuple[str, ...] = (
    "--dangerously-skip-permissions",
    "--allow-dangerously-skip-permissions",
    "--dangerously-bypass-approvals-and-sandbox",
    "--dangerously-bypass-hook-trust",
    "--danger-full-access",
    "--yolo",
    "--no-sandbox",
    "--disable-sandbox",
    "--skip-permissions",
    "--bypass-permissions",
    "--auto-approve-all",
)

#: Sandbox values that mean "no boundary at all". Passing one is equivalent to
#: passing a forbidden flag, so they are treated the same way.
UNBOUNDED_WRITE_FLAGS: tuple[str, ...] = (
    "danger-full-access",
    "bypassPermissions",
)


def find_forbidden_flags(arguments: Sequence[str]) -> tuple[str, ...]:
    """Every forbidden flag or unbounded value present in ``arguments``.

    Matches ``--flag`` and ``--flag=value`` alike, and catches an unbounded
    sandbox value wherever it appears.
    """
    found: list[str] = []
    forbidden = {flag.lower() for flag in FORBIDDEN_FLAGS}
    unbounded = {value.lower() for value in UNBOUNDED_WRITE_FLAGS}

    for argument in arguments:
        name = argument.split("=", 1)[0].lower()
        if name in forbidden or argument.lower() in unbounded:
            found.append(argument)

    return tuple(found)


def contains_forbidden_flag(arguments: Sequence[str]) -> bool:
    """True when an argument list would lower a provider's protections."""
    return bool(find_forbidden_flags(arguments))


def assert_no_forbidden_flags(agent_id: str, arguments: Sequence[str]) -> None:
    """Last line of defence before an invocation is handed to the OS.

    A belt-and-braces check: the builders are written not to produce these, and
    this makes a regression fail loudly instead of silently disarming a CLI.

    Raises:
        AssertionError: A forbidden flag reached the argument list. Deliberately
            an assertion and not a domain error - reaching this is a FlowMarshal
            bug, not a situation a user can be in.
    """
    found = find_forbidden_flags(arguments)
    if found:
        listed = ", ".join(found)
        msg = (
            f"the invocation built for agent {agent_id!r} contains flags that disable "
            f"provider protections ({listed}); FlowMarshal never passes these"
        )
        raise AssertionError(msg)


def describe_policy(flags: Iterable[str] = FORBIDDEN_FLAGS) -> str:
    """One-line explanation for help text and probe output."""
    return (
        "FlowMarshal never passes flags that disable a provider's permission checks "
        f"or sandbox ({', '.join(sorted(flags))})."
    )
