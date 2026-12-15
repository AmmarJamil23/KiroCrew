"""Which programs a command line can run as git, tar or an ssh-family program.

The git/tar self-target floor (``argv_floor_git_tar``) reads a line twice, lowered and
as typed, and refuses it when the two readings split it into different payload frames
and the line carries a self-dial signal.  When only the payload walk's reading of an
``||`` list as a pipe splits them, the floor counts the line itself only when
``_runs_git_tar_unseen`` says the line could run git, tar or an ssh-family program
other than a git command that opens no transport.  The verb test (``_git_tar_verbs``)
and the word cut (``_FRAME_VERB_WORD_RE``) that read and the floor's frame test share
live here too.

``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through
it reaches this module (:mod:`kiro_crew._facade_mirror`).
"""

from __future__ import annotations

import re

from . import shell_normalizer as _shell_normalizer
from .argv_floor_git_grammar import _git_may_dial, _git_verb_at
from .argv_floor_git_tar_parallel import _unmasked
from .argv_floor_self import _SELF_FLOOR_QUOTE_JUNK_RE
from .argv_floor_ssh_gate import _SSH_FAMILY_VERBS, _gate_words, _glob_can_name_ssh_verb
from .shell_normalizer import _glob_could_expand_to

#: A word, cut at anything not a path or glob character, that could name git/tar.
_FRAME_VERB_WORD_RE = re.compile(r"[a-z0-9_./*?\[\]+-]*(?:git|tar|[*?\[])[a-z0-9_./*?\[\]+-]*")


def _git_tar_verbs(word: str) -> "tuple[bool, bool]":
    """Whether program *word* runs ``git`` and ``tar`` (``gtar`` is GNU tar); a glob
    (``g*t``) is read as every verb it CAN name, as the self floor reads ``pkill``."""
    verb = _unmasked(_shell_normalizer._program_basename(word)).removesuffix(".exe")
    return (
        verb == "git" or _glob_could_expand_to(verb, ("git",)),
        verb in ("tar", "gtar") or _glob_could_expand_to(verb, ("tar", "gtar")),
    )


def _runs_git_tar_unseen(text: str) -> bool:
    """False only when *text*, read as the shell reads it with no value filled in,
    names git, tar or an ssh-family program nowhere but as the program of a git
    command that opens no transport (``_git_may_dial``) and sets no environment,
    config or expansion of its own, and no command takes a redirection or
    here-document or runs a program held in an expansion, and no word is built at
    run time (``$'...'``, a brace not opened by ``$``). Fail closed on a read error."""
    from .argv_rules import _program_index
    from .shell_commands import read_commands

    try:
        commands = read_commands(text)
    except Exception:
        return True
    local: "set[int]" = set()
    for command in commands:
        if command.redirects or command.separator == "<<":
            return True
        words = [text[word.start : word.end] for word in command.argv]
        found = _program_index([w.lower() for w in words], words)
        if found is None:
            continue
        if "$" in words[found] or "`" in words[found]:
            return True
        if _git_tar_verbs(words[found].lower())[0]:
            args = words[found + 1 :]
            if (
                any("=" in w or "$" in w or "`" in w for w in words[:found])
                or any("$" in w or "`" in w for w in args)
                or _git_verb_at(args)[2]
                or _git_may_dial(args)
            ):
                return True
            local.add(command.argv[found].start)
    probe = _SELF_FLOOR_QUOTE_JUNK_RE.sub("", text.lower())
    if (
        "$'" in text
        or any(ch == "{" and text[i - 1 : i] != "$" for i, ch in enumerate(text))
        or _glob_can_name_ssh_verb(probe)
        or any(
            _shell_normalizer._program_basename(word) in _SSH_FAMILY_VERBS
            for word in _gate_words(probe, group_brackets=False)
        )
    ):
        return True
    named = [w for w in _FRAME_VERB_WORD_RE.findall(probe) if "git" in w or any(_git_tar_verbs(w))]
    return len(named) > len(local)
