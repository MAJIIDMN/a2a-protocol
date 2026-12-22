"""Shell completion scripts made from an argparse parser, so they list exactly what --help lists."""

import argparse
from collections.abc import Iterator

SHELLS = ("bash", "zsh", "fish")


def _walk(
    p: argparse.ArgumentParser, path: str
) -> Iterator[tuple[str, list[str], list[str], dict[str, str]]]:
    """(command path, words after it, its flags, option -> its choices or "-" for a free value)."""
    words: list[str] = []
    flags: list[str] = []
    values: dict[str, str] = {}
    children: list[tuple[str, argparse.ArgumentParser]] = []
    for a in p._actions:
        if isinstance(a, argparse._SubParsersAction):
            children += a.choices.items()
            words += a.choices
        elif not a.option_strings:
            words += a.choices or []
        else:
            flags += a.option_strings
            if a.nargs != 0:
                for opt in a.option_strings:
                    values[opt] = " ".join(a.choices) if a.choices else "-"
    yield path, words, flags, values
    for name, child in children:
        yield from _walk(child, f"{path} {name}")


def _case(cases: dict[str, str], shell: str) -> str:
    if shell == "fish":
        body = "".join(f"    case '{k}'\n        echo '{v}'\n" for k, v in cases.items() if v)
        return f"    switch $argv[1]\n{body}    end\n"
    body = "".join(f"    '{k}') echo '{v}' ;;\n" for k, v in cases.items() if v)
    return f'  case "$1" in\n{body}  esac\n'


def script(p: argparse.ArgumentParser, shell: str) -> str:
    prog = p.prog
    fn = "_" + prog.replace("-", "_")
    subs: dict[str, str] = {}
    flags: dict[str, str] = {}
    values: dict[str, str] = {}
    for path, w, f, v in _walk(p, prog):
        subs[path], flags[path] = " ".join(w), " ".join(f)
        values |= {f"{path} {opt}": choices for opt, choices in v.items()}
    if shell == "fish":
        return f"""function {fn}_words
{_case(subs, "fish")}end
function {fn}_flags
{_case(flags, "fish")}end
function {fn}_values
{_case(values, "fish")}end
function {fn}_complete
    set -l tokens (commandline -opc)
    set -l cur (commandline -ct)
    set -l path {prog}
    for w in $tokens[2..-1]
        if contains -- $w (string split ' ' -- ({fn}_words "$path"))
            set path "$path $w"
        end
    end
    set -l vals ({fn}_values "$path $tokens[-1]")
    if test "$vals" = "-"
        __fish_complete_path $cur
    else if test -n "$vals"
        string split ' ' -- $vals
    else if string match -q -- '-*' $cur
        string split ' ' -- ({fn}_flags "$path")
    else
        string split ' ' -- ({fn}_words "$path")
    end
end
complete -c {prog} -f -a '({fn}_complete)'
"""
    body = f"""{fn}_words() {{
{_case(subs, shell)}}}
{fn}_flags() {{
{_case(flags, shell)}}}
{fn}_values() {{
{_case(values, shell)}}}
{fn}_complete() {{
  local cur="${{COMP_WORDS[COMP_CWORD]}}" prev="${{COMP_WORDS[COMP_CWORD-1]}}" path="{prog}" i w vals
  for ((i = 1; i < COMP_CWORD; i++)); do
    w="${{COMP_WORDS[i]}}"
    case " $({fn}_words "$path") " in *" $w "*) path="$path $w" ;; esac
  done
  vals="$({fn}_values "$path $prev")"
  if [ "$vals" = "-" ]; then
    COMPREPLY=()
  elif [ -n "$vals" ]; then
    COMPREPLY=($(compgen -W "$vals" -- "$cur"))
  elif [[ "$cur" == -* ]]; then
    COMPREPLY=($(compgen -W "$({fn}_flags "$path")" -- "$cur"))
  else
    COMPREPLY=($(compgen -W "$({fn}_words "$path")" -- "$cur"))
  fi
}}
complete -o default -F {fn}_complete {prog}
"""
    if shell == "zsh":
        # zsh runs the bash function through bashcompinit, which needs compinit first.
        return (
            "(( $+functions[compdef] )) || { autoload -U +X compinit && compinit }\n"
            "autoload -U +X bashcompinit && bashcompinit\n" + body
        )
    return body
