import io

from rich.console import Console

from agentstack.consent import confirm


def _console() -> Console:
    return Console(file=io.StringIO())


def _never_ask(question: str) -> bool:
    raise AssertionError("must not prompt")


def test_yes_consents_without_prompting() -> None:
    assert confirm("pull image", "12 GB", yes=True, ask=_never_ask, console=_console())


def test_non_interactive_without_yes_refuses() -> None:
    assert not confirm(
        "pull image", "12 GB", yes=False, interactive=False, ask=_never_ask, console=_console()
    )


def test_interactive_uses_answer() -> None:
    questions: list[str] = []

    def ask(question: str) -> bool:
        questions.append(question)
        return False

    assert not confirm(
        "call claude", "~$0.40", yes=False, interactive=True, ask=ask, console=_console()
    )
    assert questions == ["call claude (~$0.40). Proceed?"]
