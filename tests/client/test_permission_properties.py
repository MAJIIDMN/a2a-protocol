"""Properties of the laptop hook's action names and secret masking, over generated input.

A grant is given for an action name, so a name that hides part of what a command runs is a hole:
these tests generate commands rather than list them.
"""

import shlex

from hypothesis import given
from hypothesis import strategies as st

from a2a_protocol.cli.permission import MAX_ACTION, action_for, mask
from a2a_protocol.worker.acp import action_of

WORD = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_./", min_size=1, max_size=12)
PROGRAM = st.sampled_from(["ls", "cat", "git", "echo", "grep", "npm", "/usr/bin/ls", "make"])
# Each runs a second command, or sends output somewhere, when the shell reads it unquoted.
JOIN = st.sampled_from(
    [";", "&&", "||", "|", "&", "\n", "\r\n", " > ", " >> ", " < ", "$(", "`", "${", " <(", " 2>&1 "]
)


@given(PROGRAM, st.lists(WORD, max_size=4), JOIN, st.lists(WORD, min_size=1, max_size=3))
def test_a_chained_command_never_takes_the_name_of_its_first_program(
    program: str, args: list[str], join: str, tail: list[str]
) -> None:
    command = " ".join([program, *args]) + join + " ".join(tail)
    assert action_for("Bash", {"command": command}).startswith("shell.compound.")
    assert action_of({"kind": "execute", "rawInput": {"command": command}}).startswith("shell.compound.")


@given(PROGRAM, st.lists(WORD, max_size=4), JOIN)
def test_an_operator_inside_single_quotes_is_only_an_argument(
    program: str, args: list[str], join: str
) -> None:
    command = " ".join([program, *args, shlex.quote("a" + join.strip("\r\n") + "b")])
    if program == "git":
        return  # git's own rules decide its name
    assert action_for("Bash", {"command": command}) == "bash." + program.rsplit("/", 1)[-1]


@given(st.text(max_size=300))
def test_any_text_gets_a_bounded_name_and_never_an_error(command: str) -> None:
    action = action_for("Bash", {"command": command})
    assert 0 < len(action) <= MAX_ACTION
    assert action.startswith(("bash", "git.", "shell.compound."))


TOKEN = st.one_of(
    st.from_regex(r"ghp_[A-Za-z0-9]{36}", fullmatch=True),
    st.from_regex(r"github_pat_[A-Za-z0-9_]{40}", fullmatch=True),
    st.from_regex(r"sk-[A-Za-z0-9]{24}", fullmatch=True),
    st.from_regex(r"AKIA[0-9A-Z]{16}", fullmatch=True),
    st.from_regex(r"xoxb-[A-Za-z0-9]{24}", fullmatch=True),
)
FILLER = st.text(alphabet="abc XYZ 012 .,:/", max_size=40)


@given(FILLER, TOKEN, FILLER)
def test_a_token_anywhere_in_a_summary_is_masked(before: str, token: str, after: str) -> None:
    assert token not in mask(f"{before} {token} {after}")


@given(st.sampled_from(["API_KEY", "token", "DB_PASSWORD", "secret", "aws_secret_access_key"]),
       st.sampled_from(["=", ": ", " = "]),
       st.text(alphabet="abcdefXYZ0123456789+/_-", min_size=6, max_size=40))  # fmt: skip
def test_an_assigned_secret_is_masked(name: str, sep: str, value: str) -> None:
    masked = mask(f"export {name}{sep}{value} && run")
    assert value not in masked.split(name, 1)[1]
