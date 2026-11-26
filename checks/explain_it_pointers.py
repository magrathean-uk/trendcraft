# Pointer check: fails when a "file lines A-B (`name`)" pointer in docs/explain-it.md no longer lands on what it names.
# Run by check.sh and by hand as "python -m checks.explain_it_pointers" (or with another Markdown file to check that instead).
# Without it the line numbers in explain-it.md drift as the code changes, and a reader who opens them finds unrelated code.
"""The rule, kept simple on purpose:

- Every bullet that starts with a file in backticks must name a file that exists.
- Every "line N" or "lines A-B" in such a bullet must be followed by a bracket that opens
  with a name in backticks, for example: lines 60-69 (`reset_connection_on_return`).
- The range must lie inside the file, and the named text must appear on one of its lines.

So a function that moves, a file that shrinks or a range typed wrongly all fail, naming the bullet.
A bullet may point at a section instead: `README.md`, section "Known limits" needs a heading with that text.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
BULLET = re.compile(r"^- `([^`]+)`(.*)$")
RANGE_WITH_NAME = re.compile(r"\blines? (\d+)(?:-(\d+))? \(`([^`]+)`")
ANY_RANGE = re.compile(r"\blines? \d+")
SECTION = re.compile(r'section "([^"]+)"')


def problems_in_bullet(path_text, rest):
    """Every problem with one bullet's pointers, as readable lines."""
    path = ROOT / path_text
    if not path.is_file():
        return [f"{path_text}: file not found"]
    lines = path.read_text(encoding="utf-8").split("\n")
    problems = []
    pointers = RANGE_WITH_NAME.findall(rest)
    if len(pointers) != len(ANY_RANGE.findall(rest)):
        problems.append(f"{path_text}: every line range must be followed by (`name`)")
    for start_text, end_text, name in pointers:
        start, end = int(start_text), int(end_text or start_text)
        if start < 1 or end < start or end > len(lines):
            problems.append(f"{path_text} lines {start}-{end}: outside the file's {len(lines)} lines")
        elif not any(name in line for line in lines[start - 1:end]):
            problems.append(f"{path_text} lines {start}-{end}: `{name}` is not there")
    for section in SECTION.findall(rest):
        if not any(line.startswith("#") and section in line for line in lines):
            problems.append(f'{path_text}: no heading "{section}"')
    return problems


def check(markdown_path):
    problems = []
    for line in pathlib.Path(markdown_path).read_text(encoding="utf-8").splitlines():
        found = BULLET.match(line)
        if found:
            problems += problems_in_bullet(found.group(1), found.group(2))
    return problems


def main():
    markdown_path = sys.argv[1] if len(sys.argv) > 1 else ROOT / "docs" / "explain-it.md"
    problems = check(markdown_path)
    for problem in problems:
        print(problem)
    print(f"explain-it pointers: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
