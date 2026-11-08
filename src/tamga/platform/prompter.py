"""Questions ``platform init`` asks, answered interactively, by script or not at all.

Layer: application. :class:`Prompter` is the only way init talks to the user. Every answer is
recorded with the question, so the init report and the ``user_input`` provenance show exactly
what the user stated. :class:`NonInteractivePrompter` never asks: it returns the proposed
default and records it as an *assumption* (``None`` when there is no default, which init turns
into "required information not recognized").
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class Exchange:
    """One question and how it was settled."""

    question: str
    proposal: str | None
    answer: str | None
    assumed: bool
    """True when no user answered (non-interactive) and the proposal was kept."""


class Prompter(Protocol):
    """Asks the user; every exchange is recorded in ``log``."""

    interactive: bool
    log: list[Exchange]

    def ask(self, question: str, proposal: str | None, choices: Sequence[str] | None = None) -> str | None:
        """Free-text or multiple-choice answer; ``None`` when skipped."""
        ...

    def info(self, message: str) -> None:
        """Show a message."""
        ...


@dataclass
class NonInteractivePrompter:
    """Keeps every proposal as an assumption; never blocks."""

    interactive: bool = False
    log: list[Exchange] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)

    def ask(self, question: str, proposal: str | None, choices: Sequence[str] | None = None) -> str | None:
        """Return ``proposal`` unchanged and record it as an assumption."""
        self.log.append(Exchange(question, proposal, proposal, assumed=True))
        return proposal

    def info(self, message: str) -> None:
        """Collect the message."""
        self.messages.append(message)


@dataclass
class CallbackPrompter:
    """Interactive prompter over two callables (the CLI passes ``typer.prompt``/``typer.echo``)."""

    prompt: Callable[[str, str], str]
    echo: Callable[[str], None]
    interactive: bool = True
    log: list[Exchange] = field(default_factory=list)

    def ask(self, question: str, proposal: str | None, choices: Sequence[str] | None = None) -> str | None:
        """Ask until the answer is valid; empty input keeps the proposal, ``-`` skips."""
        text = question if not choices else f"{question} [{' | '.join(choices)}]"
        while True:
            raw = self.prompt(text, proposal or "").strip()
            answer: str | None = raw or proposal
            if raw == "-":
                answer = None
            if answer is None or not choices or answer in choices:
                self.log.append(Exchange(question, proposal, answer, assumed=False))
                return answer
            self.echo(f"please answer one of: {', '.join(choices)}")

    def info(self, message: str) -> None:
        """Print the message."""
        self.echo(message)


@dataclass
class ScriptedPrompter:
    """Answers from a mapping of question substrings (tests); unmatched questions keep the proposal."""

    answers: dict[str, str | None]
    interactive: bool = True
    log: list[Exchange] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)

    def ask(self, question: str, proposal: str | None, choices: Sequence[str] | None = None) -> str | None:
        """Answer from the script."""
        answer = proposal
        for key, value in self.answers.items():
            if key in question:
                answer = value
                break
        if choices and answer is not None and answer not in choices:
            raise ValueError(f"scripted answer {answer!r} not in {list(choices)} for {question!r}")
        self.log.append(Exchange(question, proposal, answer, assumed=False))
        return answer

    def info(self, message: str) -> None:
        """Collect the message."""
        self.messages.append(message)
