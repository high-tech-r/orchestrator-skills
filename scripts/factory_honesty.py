#!/usr/bin/env python3
"""Check a finished worker's files for swallowed errors before they are imported.

Workers cannot run this repository's hooks. The coordinator therefore applies the
same detectors from its own trusted copy, outside the container. Only problems a
worker added count. This is a syntax check, not proof that code is honest.
"""
from collections import Counter
import importlib.util
import io
import json
from pathlib import Path
import re
import resource
import signal
import subprocess
import sys
import time
import tokenize

from factory_worktree import FactoryError

DETECTOR = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "honesty_check.py"
TIMEOUT = 60
MEMORY = 1024 * 1024 * 1024
MAX_SOURCE = 2 * 1024 * 1024
MAX_PROBLEMS = 200
MAX_REPORT = 8 * 1024 * 1024
UNAVAILABLE = "honesty_check_unavailable"
REVIEW = "honesty_review_required"

# Only languages whose error handling is really recognised. Go and templates are
# reported as not covered, although the hook accepts the .go extension.
CATCH_BLOCKS = {".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs", ".php", ".java", ".kt", ".cs"}
COVERED = CATCH_BLOCKS | {".py", ".dart", ".rb"}
TEST_FILE = re.compile(r"(^|/)(tests?|spec|__tests__)/|(_test|\.test|\.spec|_spec)\.[a-z]+$")
# Strings are recognised together with comments, so neither hides the other.
STRINGS = r"""'''.*?'''|\"\"\".*?\"\"\"|(?<!\w)r'[^'\n]*'|(?<!\w)r"[^"\n]*"|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'"""
C_TOKENS = re.compile(r"(?P<comment>//[^\n]*|/\*.*?\*/)|`(?:\\.|[^`\\])*`|" + STRINGS, re.DOTALL)
RUBY_TOKENS = re.compile(r"""(?P<comment>(?m:^|(?<=\s))\#[^\n]*)|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""", re.DOTALL)


def parens(other, depth=4):
    """Balanced parentheses around `other` characters, nested up to `depth`."""
    inner = r"\(" + other + r"{0,2000}\)"
    for _ in range(depth):
        inner = r"\((?:" + other + "|" + inner + r"){0,2000}\)"
    return inner


# `body`: forms whose own braces or parameters would hide the block from the detector.
# `handler`: `.catch(report)` has no block; the next brace in the file is unrelated.
# Any other form is left alone, so that an unknown one is still looked at.
PARENS = parens(r"[^()]")
CATCH = re.compile(
    r"(?P<body>(?<!\.)\bcatch\b\s*(?:" + PARENS + r"\s*(?:when\s*" + PARENS + r"\s*)?)?\{"
    r"|\bcatch\b\s*(?:<[^<>()]*>\s*)?\(\s*(?:(?:async|static)\b\s*)?(?:function\b\s*[\w$]*\s*" + PARENS + r"|" + PARENS + r"|[\w$]+)"
    r"\s*(?:use\s*" + PARENS + r"\s*)?(?::[^={}]*)?(?:=>\s*)?\{)"
    r"|(?P<handler>(?<=[.>])catch\b\s*(?:<[^<>()]*>\s*)?" + parens(r"[^(){}]") + r"(?!\s*\{))")


class HonestyRejected(FactoryError):
    """Problems were found, or the check itself could not be completed."""

    def __init__(self, message, outcome):
        super().__init__(message)
        self.outcome = outcome


def load_detector(path=DETECTOR):
    spec = importlib.util.spec_from_file_location("factory_honesty_detector", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def blank(tokens, content, strings):
    """Replace comments, and on request string contents, keeping separation and line numbers."""
    def replace(match):
        lines = "\n" * match.group().count("\n")
        if match.group("comment") is not None:
            return " " + lines
        return '""' + lines if strings else match.group()
    return tokens.sub(replace, content)


def catch_bodies(code):
    """Show the detector every catch body and no call without one; keep line numbers."""
    return CATCH.sub(lambda m: ("handled" if m.group("body") is None else "catch {") + "\n" * m.group().count("\n"), code)


def python_lines(content):
    """Lines without comments, and with an `except` clause over several lines joined into one."""
    lines = content.split("\n")
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(content).readline))
    except (tokenize.TokenError, SyntaxError):  # not valid Python 3: still check what is visible
        return [re.sub(r"\s#.*$", "", line) for line in lines]
    for token in tokens:
        if token.type == tokenize.COMMENT:
            row, column = token.start
            lines[row - 1] = lines[row - 1][:column].rstrip()
    for index, token in enumerate(tokens):
        if token.type != tokenize.NAME or token.string != "except":
            continue
        end = next((t.start[0] for t in tokens[index:] if t.string == ":"), token.start[0])
        first = token.start[0]
        if end > first:
            lines[first - 1] = " ".join([lines[first - 1]] + [x.strip() for x in lines[first:end]])
            lines[first:end] = [""] * (end - first)
    return lines


def dart_silent_catch(detector, code):
    """Rewrite Dart's `on Type {` and `.catchError((e) {` to the form the hook knows."""
    def keep(new):
        return lambda match: new + "\n" * match.group().count("\n")
    code = re.sub(r"(?m)^(\s*(?:base\s+)?(?:extension|mixin)\b[^{\n]*)\bon\b", r"\1of", code)
    code = re.sub(r"\bon\s+[\w.<>?, ]+?\s*\{", keep("catch {"), code)
    code = re.sub(r"\.catchError\(\s*\([^)]*\)\s*(?:async\s*)?\{", keep(".catch {"), code)
    code = re.sub(r"\.catchError\(\s*\([^)]*\)\s*=>\s*(?:null|false)\s*[,)]", keep(".catch {}"), code)
    return detector.check_brace_silent_catch(code, code.splitlines())


def ruby_silent_rescue(detector, lines):
    """Clauses are separated by line or `;`. Expects comments and strings to be blanked."""
    clauses = [(number, len(line) - len(line.lstrip()), part.strip())
               for number, line in enumerate(lines, 1) for part in re.split(r";|\bthen\b", line)]
    found = []
    for index, (number, indent, text) in enumerate(clauses):
        if re.search(r"\S\s+rescue\s+(nil|false)\b", text):
            found.append((number, "rescue nil/false（例外を握り潰している）"))
            continue
        if not re.match(r"rescue\b", text):
            continue
        body = []
        for position in range(index + 1, len(clauses)):
            line, depth, clause = clauses[position]
            if not clause:
                continue
            if re.match(r"(end|ensure|else|rescue)\b", clause) and (line == number or depth <= indent):
                break
            body.append(clause)
            if not re.fullmatch(r"(return\s*)?(nil|false)?|next|break", clause):
                break  # a real statement: not silent, no need to read further
        else:
            position = len(clauses)
        if all(re.fullmatch(r"(return\s*)?(nil|false)?|next|break", b) for b in body):
            found.append((number, "rescue 節が握り潰しになっている（ログも再送出も無い）"))
    return found


def findings(detector, path, test_file=False):
    if path.stat().st_size > MAX_SOURCE:
        raise ValueError("source file too large to check")
    content = path.read_text(encoding="utf-8")  # undecodable source is an error, not a pass
    source = content.split("\n")
    suffix = path.suffix.lower()
    text = content
    if suffix == ".py":
        found = detector.check_python_silent_except(python_lines(content))
    else:
        tokens = RUBY_TOKENS if suffix == ".rb" else C_TOKENS
        text, code = blank(tokens, content, strings=False), blank(tokens, content, strings=True)
        found = (dart_silent_catch(detector, code) if suffix == ".dart"
                 else ruby_silent_rescue(detector, code.split("\n")) if suffix == ".rb"
                 else detector.check_brace_silent_catch(catch_bodies(code), code.split("\n")))
    if not test_file:  # tests send invalid headers on purpose
        # `if (token != null)` is the guard, not the mistake.
        found = found + detector.check_bearer_nullish(
            [re.sub(r"[!=]==?\s*(null|undefined)\b", "", line) for line in text.split("\n")])
    return [(line, message, source[line - 1].strip()) for line, message in found]


def examine(after, before, names, detector):
    """Compare each present source file with its version before the worker ran."""
    report = {"checked": [], "not_covered": [], "problems": [], "truncated": False}
    for name in names:
        if (after / name).suffix.lower() not in COVERED:
            report["not_covered"].append(name)
            continue
        test_file = bool(TEST_FILE.search(name))
        old = before / name
        known = Counter((m, text) for _, m, text in findings(detector, old, test_file)) if old.exists() else Counter()
        for line, message, text in sorted(findings(detector, after / name, test_file)):
            if known[(message, text)]:
                known[(message, text)] -= 1
            elif len(report["problems"]) < MAX_PROBLEMS:
                report["problems"].append({"file": name, "line": line, "problem": message})
            else:
                report["truncated"] = True
        report["checked"].append(name)
    return report


def validate(report, names):
    """Every present file is accounted for exactly once, in the group its type requires."""
    checked = [n for n in names if Path(n).suffix.lower() in COVERED]
    known = set(checked)
    if (not isinstance(report, dict) or set(report) != {"checked", "not_covered", "problems", "truncated"}
            or report["checked"] != checked or report["not_covered"] != [n for n in names if n not in known]
            or type(report["truncated"]) is not bool or not isinstance(report["problems"], list)
            or len(report["problems"]) > MAX_PROBLEMS or (report["truncated"] and not report["problems"])):
        raise ValueError("incomplete honesty report")
    for problem in report["problems"]:
        if (not isinstance(problem, dict) or set(problem) != {"file", "line", "problem"} or problem["file"] not in known
                or type(problem["line"]) is not int or not isinstance(problem["problem"], str)):
            raise ValueError("invalid honesty problem")
    return report


class Check:
    """A separate, limited process: worker-written text must not stall or exhaust the coordinator."""

    def __init__(self, after, before, names, folder):
        self.names, self.output, self.report = list(names), folder / "honesty-output.json", None
        request = folder / "honesty-request.json"
        request.write_text(json.dumps(self.names), encoding="utf-8")
        self.deadline = time.monotonic() + TIMEOUT
        try:
            with request.open("rb") as inp, self.output.open("xb") as out:
                self.process = subprocess.Popen(
                    [sys.executable, "-B", str(Path(__file__).resolve()), str(after), str(before), str(TIMEOUT)],
                    stdin=inp, stdout=out, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            raise HonestyRejected("Honesty check could not start.", UNAVAILABLE) from exc

    def poll(self):
        """None while running, then `checked` or the reason why nothing may be imported."""
        code = self.process.poll()
        if code is None:
            if time.monotonic() < self.deadline:
                return None
            self.stop()
            return UNAVAILABLE
        try:
            if code != 0 or self.output.stat().st_size > MAX_REPORT:
                return UNAVAILABLE
            self.report = validate(json.loads(self.output.read_text(encoding="utf-8")), self.names)
        except (OSError, ValueError, RecursionError):
            return UNAVAILABLE
        return REVIEW if self.report["problems"] else "checked"

    def stop(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=5)

    def note(self):
        """Honest about reach: file types without a detector are named in the report."""
        count = len(self.report["checked"])
        return ((f"Swallowed-error check: {count} source files passed, " if count else "Swallowed-error check: no source file to check, ")
                + f"{len(self.report['not_covered'])} changed files not covered.")


def main(argv=None):
    after, before, seconds = argv or sys.argv[1:]
    # Ends this process on time even if the coordinator is busy and looks late.
    signal.setitimer(signal.ITIMER_REAL, float(seconds))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_REPORT, MAX_REPORT))
    print(json.dumps(examine(Path(after), Path(before), json.load(sys.stdin), load_detector()), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
