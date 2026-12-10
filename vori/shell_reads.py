"""Which shell commands are reads, option by option.

`permissions.py` lets a read through without asking. But a read command can
be told to run a program or write a file: by an option, by an environment
variable set in front of it, by being a file of the same name somewhere else,
or by words that only exist once the shell has filled them in. So a command
counts as a read only when everything about it is on a list here. A command
not listed, or an option not listed, is not free; nobody has to think of the
dangerous one first.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass

ASK, NOTIFY = "ask", "notify"

# Where a command spelled with a path is still the command it looks like.
_SYSTEM_DIRS = frozenset({"/bin", "/usr/bin", "/sbin", "/usr/sbin",
                          "/usr/local/bin", "/opt/homebrew/bin"})

# Variables that change how output looks and nothing else.
_PLAIN_ENV = re.compile(
    r"^(LANG|LC_[A-Z]+|TZ|NO_COLOR|FORCE_COLOR|CLICOLOR(_FORCE)?|COLUMNS|LINES|"
    r"CI|GIT_TERMINAL_PROMPT|GIT_OPTIONAL_LOCKS)=|^(GIT_|MAN)?PAGER=(cat)?$")

# No option of these runs a program or writes a file.
_ANY = frozenset("""
ls cat head tail grep egrep fgrep wc stat du df which whereis type pwd
echo whoami id groups uname ps pgrep top lsof uptime sw_vers basename dirname
realpath readlink cut tr diff cmp comm column nl fold rev paste join seq tac
expand fmt md5 md5sum shasum sha1sum sha256sum hexdump od strings otool cd
pushd popd true false test [ [[ sleep printenv jq dig host nslookup uniq :
set unset shopt read wait break continue return exit
defaults diskutil csrutil launchctl
""".split())
# Judged by what they do elsewhere in permissions.py (`_classify_fetch`,
# `_ro_refuses`); only a run-time option is this module's business.
_ELSEWHERE = frozenset("""
curl wget http https xh sed gsed awk gawk nawk mawk mkdir tee gh aws
export declare typeset local readonly
""".split())


@dataclass(frozen=True)
class _Opts:
    flags: str = ""               # short options that stand alone
    takes: str = ""               # short options with a value
    long: frozenset = frozenset()


def _opts(flags: str = "", takes: str = "", long: str = "") -> _Opts:
    return _Opts(flags, takes, frozenset(long.split()))


_DIFF_LONG = """
abbrev abbrev-commit all all-match ancestry-path author author-date-order
before after binary boundary branches cached cc cherry cherry-mark cherry-pick
color color-moved color-words combined-all-paths committer compact-summary
count cumulative date date-order decorate diff-algorithm diff-filter
diff-merges dirstat encoding end-of-options exclude exit-code
extended-regexp find-copies find-copies-harder find-object find-renames
first-parent fixed-strings follow format full-diff full-history full-index
function-context glob graph grep grep-reflog histogram ignore-all-space
ignore-blank-lines ignore-cr-at-eol ignore-space-at-eol ignore-space-change
ignore-submodules indent-heuristic inter-hunk-context invert-grep left-only
left-right line-prefix log-size max-count max-parents merge-base merges
min-parents minimal name-only name-status no-abbrev no-abbrev-commit no-color
no-decorate no-ext-diff no-index no-indent-heuristic no-mailmap no-max-parents
no-merges no-min-parents no-notes no-patch no-prefix no-relative no-renames
no-textconv no-walk not notes numstat oneline parents patch patch-with-raw
patch-with-stat patience perl-regexp pickaxe-all pickaxe-regex pretty quiet
raw regexp-ignore-case relative relative-date remerge-diff remotes reverse
right-only root shortstat simplify-by-decoration simplify-merges since skip
sparse src-prefix dst-prefix staged stat stat-count stat-width submodule
summary tags text topo-order unified until use-mailmap walk-reflogs
word-diff word-diff-regex ws-error-highlight
"""
_DIFF = _opts("0123456789abcgimpqrstuvwzEFMPRBCDW", "nUSGLlX", _DIFF_LONG)
_PLAIN = _opts()
_GIT = {
    "status": _opts("sbvzu", "", "short branch no-branch porcelain long verbose "
                    "untracked-files ignored ignore-submodules show-stash "
                    "ahead-behind no-ahead-behind renames no-renames "
                    "find-renames column no-column null"),
    "diff": _DIFF, "log": _DIFF, "show": _DIFF, "whatchanged": _DIFF,
    "reflog": _DIFF, "stash": _DIFF,
    "rev-list": _opts(_DIFF.flags, _DIFF.takes, _DIFF_LONG + """
                      objects timestamp header disk-usage missing
                      use-bitmap-index max-age min-age"""),
    "shortlog": _opts("nsec0123456789", "w", "numbered summary email group "
                      "committer since until after before all author no-merges"),
    "branch": _opts("arlvqi", "", "all remotes list verbose contains "
                    "no-contains merged no-merged points-at sort format "
                    "show-current color no-color column no-column ignore-case "
                    "abbrev no-abbrev quiet omit-empty"),
    "tag": _opts("li", "n", "list contains no-contains points-at merged "
                 "no-merged sort format color column no-column ignore-case"),
    "remote": _opts("vn", "", "verbose all push"),
    "fetch": _opts("apPtqvn46", "j", "all append prune prune-tags tags no-tags "
                   "quiet verbose dry-run jobs progress no-progress multiple "
                   "unshallow ipv4 ipv6 porcelain no-recurse-submodules"),
    "add": _opts("AunvfN", "", "all update dry-run verbose force "
                 "intent-to-add ignore-errors ignore-removal no-all refresh"),
    "ls-files": _opts("cdmosuktvzfi", "xX", "cached deleted modified others "
                      "ignored stage unmerged exclude exclude-from "
                      "exclude-standard error-unmatch full-name abbrev format "
                      "directory no-empty-directory eol deduplicate"),
    "ls-tree": _opts("dlrtz", "", "long name-only name-status object-only "
                     "full-name full-tree abbrev format"),
    "cat-file": _opts("tsep", "", "batch batch-check allow-unknown-type "
                      "batch-all-objects unordered"),
    "blame": _opts("bclstwepfnM0123456789C", "LS", "root show-stats reverse "
                   "porcelain line-porcelain incremental since date abbrev "
                   "show-name show-number show-email ignore-rev color-lines "
                   "color-by-age no-textconv first-parent minimal"),
    "describe": _opts("", "", "all tags contains abbrev candidates exact-match "
                      "long match exclude always first-parent"),
    "grep": _opts("acdhHiIlLnopqvwWzEFGP0123456789", "ABCefm", "cached "
                  "untracked no-index text ignore-case word-regexp "
                  "invert-match full-name extended-regexp basic-regexp "
                  "perl-regexp fixed-strings line-number column "
                  "files-with-matches name-only files-without-match null "
                  "only-matching count color no-color break heading "
                  "show-function function-context after-context "
                  "before-context context max-depth max-count and or not "
                  "all-match quiet recursive no-recursive no-textconv"),
    "config": _opts("lzf", "", "get get-all get-regexp get-urlmatch list "
                    "show-origin show-scope global local system worktree file "
                    "blob type bool int path null name-only default includes "
                    "no-includes"),
    "worktree": _opts("vz", "", "porcelain verbose"),
    "rev-parse": _opts("q", "", """show-toplevel show-prefix show-cdup git-dir
                       git-common-dir absolute-git-dir is-inside-work-tree
                       is-inside-git-dir is-bare-repository abbrev-ref short
                       verify quiet symbolic symbolic-full-name all branches
                       tags remotes git-path show-superproject-working-tree
                       path-format show-object-format is-shallow-repository
                       default not revs-only no-revs flags no-flags"""),
    "merge-base": _opts("a", "", "all octopus independent is-ancestor fork-point"),
    "for-each-ref": _opts("", "", "format sort count points-at merged no-merged "
                          "contains no-contains ignore-case color exclude"),
    "show-ref": _opts("dqs", "", "head tags heads branches dereference hash "
                      "verify abbrev quiet exists"),
    "name-rev": _opts("", "", "tags refs all name-only always no-undefined"),
    "count-objects": _opts("vH", "", "verbose human-readable"),
    "cherry": _opts("v", "", "verbose abbrev"),
    "version": _opts("", "", "build-options"),
    "help": _PLAIN,
}
# These change the checkout, the branches or the remotes: ordinary work, but
# not reads.
_GIT_CHANGES = frozenset({"checkout", "switch", "restore"})
_GIT_GLOBAL = frozenset({"--no-pager", "-P", "--no-optional-locks",
                         "--literal-pathspecs", "--version"})
_GIT_CONFIG = re.compile(
    r"^(color\.\w+|core\.(quotepath|abbrev)|advice\.\w+|diff\.renames|"
    r"diff\.renamelimit|log\.(decorate|date|abbrevcommit))=", re.I)

_SPECS = {
    "rg": _opts("acFHiIlLnNopPqsSuUvVwx.0hj", "ABCeEfgGjmMrtTd", """
        after-context before-context context regexp file glob iglob type
        type-not type-add type-list max-count max-depth max-columns
        max-columns-preview max-filesize replace sort sortr threads encoding
        engine color colors column no-column line-number no-line-number heading
        no-heading with-filename no-filename files files-with-matches
        files-without-match count count-matches fixed-strings ignore-case
        case-sensitive smart-case word-regexp line-regexp invert-match
        multiline multiline-dotall only-matching pcre2 hidden no-hidden
        no-ignore no-ignore-vcs no-ignore-parent no-ignore-global ignore
        ignore-file ignore-file-case-insensitive follow text binary json stats
        quiet null null-data passthru trim vimgrep unrestricted no-messages
        no-config byte-offset crlf pretty one-file-system no-unicode version
        context-separator field-match-separator path-separator include-zero
        debug trace files-from auto-hybrid-regex stop-on-nonmatch"""),
    "fd": _opts("HIiusgFapLl01tq", "dEeSojct", """
        hidden no-ignore no-ignore-vcs unrestricted case-sensitive ignore-case
        glob regex fixed-strings absolute-path full-path follow list-details
        print0 max-depth min-depth exact-depth exclude type extension size
        changed-within changed-before owner color threads max-results quiet
        show-errors base-directory path-separator search-path
        strip-cwd-prefix one-file-system prune"""),
    "less": _opts("NSRFXiInMmeEqQgGsu", "", "LINE-NUMBERS chop-long-lines "
                  "RAW-CONTROL-CHARS quit-if-one-screen no-init ignore-case"),
    "more": _opts("cdflpsu"),
    "file": _opts("bhikLlNr0zsIpE", "Ff", "brief mime mime-type "
                  "mime-encoding dereference no-dereference uncompress print0"),
    "nm": _opts("aAgnopruUPjsxDCmv", "", "demangle undefined-only defined-only "
                "dynamic extern-only numeric-sort size-sort print-size"),
    "tree": _opts("adfilxpsuhgDFqNCASnJXtrUcv", "LPI", "dirsfirst filesfirst "
                  "noreport prune gitignore du si inodes device matchdirs "
                  "ignore-case filelimit timefmt charset"),
    "ag": _opts("acilLnQsSuUvwzC0fhHrt", "ABCmgG", "ignore hidden literal "
                "nocolor color nogroup group files-with-matches count "
                "nonumbers numbers column context before after depth "
                "smart-case word-regexp vimgrep all-types all-text"),
    "sort": _opts("bdfghiMnRrVcCmsuz", "kt", "key field-separator unique "
                  "reverse numeric-sort general-numeric-sort "
                  "human-numeric-sort version-sort month-sort ignore-case "
                  "ignore-leading-blanks dictionary-order stable check merge "
                  "zero-terminated random-sort"),
    "yq": _opts("erPCMnNjcyY0", "opI", "output-format input-format raw-output "
                "prettyPrint no-doc no-colors colors unwrapScalar indent "
                "exit-status null-input tojson"),
    "base64": _opts("dDhi", "wb", "decode wrap break ignore-garbage"),
    "xxd": _opts("bpuEie", "cglo"),
    "sysctl": _opts("aAnehbNoxdlq", "", "all values names binary ignore"),
    "hostname": _opts("fsIidA", "", "fqdn long short ip-address domain"),
    "date": _opts("ujRI0123456789", "dfrv", "date utc universal iso-8601 "
                  "rfc-3339 rfc-email reference"),
    "printf": _PLAIN,
}

_FIND = frozenset("""
H L P E X d s x O0 O1 O2 O3 name iname path ipath wholename iwholename regex
iregex regextype type xtype maxdepth mindepth depth mtime mmin atime amin
ctime cmin btime Bmin newer anewer cnewer size empty perm user group uid gid
nouser nogroup links inum samefile lname ilname fstype mount xdev daystart
follow readable writable executable print print0 printf ls quit prune and or
not a o true false exec execdir ok okdir delete fprint fprint0 fprintf fls
""".split())
_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})

_PYTHON = re.compile(r"python3?")


def plain_env(assignment: str) -> bool:
    """`NAME=value` that cannot change what the command after it does."""
    return bool(_PLAIN_ENV.match(assignment))


def steers(assignment: str) -> bool:
    """A bare `NAME=value` the rest of the line could inherit: the shell's
    own variables, ones a tool reads, and anything already exported."""
    name = re.split(r"[+=\[]", assignment, maxsplit=1)[0]
    return not plain_env(assignment) and (
        name in os.environ or bool(re.match(
            r"(PATH|IFS|ENV|CDPATH|SHELL|EDITOR|VISUAL|PERL|PYTHON|RUBY|NODE|"
            r"(BASH|LD|DYLD|GIT|LESS|RIPGREP|GREP|GH|AWS|SSH|XDG|CURL)_?\w*$|"
            r"\w*PAGER$|\w*OPT(ION)?S$)", name)))


def elsewhere(head: str) -> bool:
    """A path in a command's name that is not where the system keeps it."""
    return "/" in head and os.path.dirname(head) not in _SYSTEM_DIRS


def _unread(word) -> bool:
    """Could the shell turn this word into an option? Only its first
    character decides that, so `src/*.py` and `--glob=$X` are readable."""
    first = word.text[:1]
    return first in ("$", "`") or (word.expands and first == "\\") or \
        (word.globs and (first in ("*", "?", "[") or (
            first == "{" and ("," in word.text or ".." in word.text))))


def _unlisted(words, opts: _Opts) -> tuple[str, str] | None:
    """The first option in `words` that `opts` does not list."""
    for w in words:
        t = w.text
        if t == "--":
            return None
        if _unread(w):
            return NOTIFY, t
        if t.startswith("--"):
            if t[2:].split("=", 1)[0] not in opts.long:
                return ASK, t
        elif t.startswith("-") and t != "-":
            for ch in t[1:]:
                if ch in opts.takes:
                    break
                if ch not in opts.flags:
                    return ASK, t
    return None


def _plain_operands(words) -> list[str]:
    out, opts = [], True
    for w in words:
        if opts and w.text == "--":
            opts = False
        elif not (opts and w.text.startswith("-") and w.text != "-"):
            out.append(w.text)
    return out


def _git(words, cwd: str) -> tuple[str, str] | None:
    i = 1
    while i < len(words) and words[i].text.startswith("-"):
        t = words[i].text
        if t == "-C" and i + 1 < len(words):
            cwd = os.path.join(cwd or ".", os.path.expanduser(words[i + 1].text))
            i += 2
        elif t == "-c" and i + 1 < len(words) and \
                _GIT_CONFIG.match(words[i + 1].text):
            i += 2
        elif t in _GIT_GLOBAL:
            i += 1
        else:
            return ASK, f"git {t}"
    if i == len(words):
        return None
    if _unread(words[i]):
        return NOTIFY, words[i].text
    # A repository laid out as plain files in a project can configure git to
    # run something, and arrives with a clone.
    if os.path.isfile(os.path.join(cwd, "HEAD")) and \
            os.path.isdir(os.path.join(cwd, "objects")):
        return ASK, "git in a repository inside the project"
    sub, rest = words[i].text, words[i + 1:]
    ops = _plain_operands(rest)
    if sub in _GIT_CHANGES:
        return NOTIFY, f"git {sub}"
    if sub == "stash" and (not ops or ops[0] not in ("list", "show")):
        return NOTIFY, "git stash"
    if sub == "remote" and ops and ops[0] not in ("show", "get-url"):
        return NOTIFY, "git remote"
    if sub == "config" and ops and ops[0] in ("edit", "set", "unset",
                                              "rename-section", "remove-section"):
        return ASK, "git config"
    if sub == "fetch":
        if any("::" in o for o in ops):
            return ASK, "git fetch"
        if any(":" in o for o in ops):
            return NOTIFY, "git fetch"
    if sub not in _GIT:
        return ASK, f"git {sub}"
    bad = _unlisted(rest, _GIT[sub])
    if sub == "branch":
        listing = any(w.text in ("-l", "--list", "-a", "--all", "-r",
                                 "--remotes") or w.text.split("=")[0] in (
                      "--contains", "--no-contains", "--merged",
                      "--no-merged", "--points-at", "--sort", "--format")
                      for w in rest)
        if bad or (ops and not listing):
            return NOTIFY, "git branch"
    return bad


def _find(words) -> tuple[str, str] | None:
    running = False                 # inside -exec … ; — classified on its own
    for w in words[1:]:
        t = w.text
        if _unread(w):
            return NOTIFY, t
        if running:
            running = t not in (";", "+")
        elif t.startswith("-") and len(t) > 1:
            if t in _EXEC:
                running = True
            elif not (t[1:] in _FIND or t.startswith("-newer")
                      or re.fullmatch(r"-\d+[a-zA-Z]?", t)):
                return ASK, f"find {t}"
    return None


def _date(words) -> tuple[str, str] | None:
    texts = [w.text for w in words]
    reading = any(t.startswith("-") and "j" in t for t in texts[1:])
    for prev, t in zip(texts, texts[1:]):
        if t.startswith(("-", "+")) or prev in ("-d", "-f", "-r", "-v",
                                                "--date", "--reference"):
            continue
        if not reading:
            return ASK, "date"      # sets the clock
    return None


def _taskctl(words) -> bool:
    """`python -m vori.taskctl …`, and nothing that only mentions it."""
    texts = [w.text for w in words[:3]]
    return len(texts) == 3 and texts[1:] == ["-m", "vori.taskctl"] and (
        (not elsewhere(texts[0])
         and bool(_PYTHON.fullmatch(os.path.basename(texts[0])))) or texts[0] == sys.executable
        or bool(re.fullmatch(r"(\.?venv/)?bin/python3?", texts[0]))
        or (os.path.isabs(texts[0]) and texts[0].endswith(
            ("/.venv/bin/python", "/.venv/bin/python3"))))


def unproven(words: list, cwd: str, loose: str = "",
             fed: bool = False) -> tuple[str, str] | None:
    """Why this one command is not known to be a read, as (tier, what), or
    None when it is.

    `loose` is something around the command that changes what it runs (an
    assignment in front, an odd path to a wrapper); `fed` says its last
    arguments come from somewhere else (xargs)."""
    head = words[0].text
    name = os.path.basename(head)
    known = name in _ANY or name in _ELSEWHERE or name in _SPECS or \
        name in ("git", "find")
    if not known:
        if not _taskctl(words):
            return NOTIFY, name
        # Its arguments are read by name, so one only the shell knows is not.
        if fed or any(_unread(w) for w in words[3:5]):
            return NOTIFY, name
        return (NOTIFY, loose) if loose else None
    if elsewhere(head):
        loose = loose or head
    if loose:
        return ASK, loose
    if name in _ANY:
        return None
    if fed:
        return NOTIFY, f"{name} with arguments from another command"
    if name == "git":
        return _git(words, cwd)
    if name == "find":
        return _find(words)
    if name in _ELSEWHERE:
        unread = next((w.text for w in words[1:] if _unread(w)), None)
        return (NOTIFY, unread) if unread and name in (
            "curl", "wget", "http", "https", "xh") else None
    args = words[1:]
    if name == "fd":
        at = next((i for i, w in enumerate(args) if w.text in (
            "-x", "--exec", "-X", "--exec-batch")), len(args))
        unread = next((w.text for w in args[at:] if _unread(w)), None)
        if unread:
            return NOTIFY, unread
        args = args[:at]            # what it runs is classified on its own
    if name in ("less", "more") and any(w.text.startswith("+") for w in args):
        return ASK, f"{name} +"
    if name == "printf":
        args = args[:1]
    if name == "hostname" and _plain_operands(args):
        return ASK, "hostname"
    if name == "date" and (bad := _date(words)):
        return bad
    return _unlisted(args, _SPECS[name])


# -- a read-only role's scripts --------------------------------------------------

_SED_ADDR = r"(?:\d+|\$|/(?:[^/\\\n]|\\.)*/I?)"
_SED_CMD = (r"(?:[pPdDhHgGxnNlqQ=]\d*|[{}]"
            r"|[sy](?P<d>[/|\#,@:!])(?:(?!(?P=d))[^\\\n]|\\.)*(?P=d)"
            r"(?:(?!(?P=d))[^\\\n]|\\.)*(?P=d)[gpIiMm0-9]*)")
_SED_READS = re.compile(
    r"(?:[;\s]*(?:" + _SED_ADDR + r"(?:,[+~]?" + _SED_ADDR + r")?\s*!?\s*)?"
    + _SED_CMD + r"(?=[;\s{}]|$|(?<=[{}])))*[;\s]*")


def sed_reads(script: str) -> bool:
    """Is every command in this sed script one that only prints or edits the
    stream? An unbalanced `[` is read differently by different seds."""
    return script.count("[") == script.count("]") and \
        bool(_SED_READS.fullmatch(script))


def awk_reads(program: str) -> bool:
    """Does this awk program neither run, read nor write anything else?"""
    if "@" in program or "system" in program or "getline" in program:
        return False
    if not ("|" in program or ">" in program):
        return True
    if '"' in program and "/" in program:
        return False            # quotes and /regexes/ cannot be told apart here
    bare = re.sub(r'"(?:\\.|[^"\\])*"', '""', program)
    return "|" not in bare.replace("||", "") and \
        not re.search(r"print[^;}\n]*>", bare)
