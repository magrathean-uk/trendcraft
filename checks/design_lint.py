# Design lint: fails when a stylesheet, script or template uses a raw design value instead of a name from tokens.css.
# Run by check.sh and by hand as "python checks/design_lint.py" (or with a folder to scan a copy of the tree instead).
# Without it raw colours, sizes, speeds and stray hover rules creep in and the pages drift away from the design system.
"""Rules (from the design brief, "Enforcement"):

Outside app/static/css/tokens.css no stylesheet, inline style, script or template may contain a colour literal, or a
corner radius, font size, font family, duration, delay, timing function or opacity that is not a token. Rectangular data marks use square corners. Icon drawings keep their own geometry. Also banned
everywhere: the word `infinite`, `outline: none` with no focus-visible replacement, a `:hover` rule outside
`@media (hover: hover) and (pointer: fine)`, `100vh`, emoji, and an exclamation mark in visible template text.
Text is never cut: no `text-overflow: ellipsis`, no line clamp, and no ellipsis typed into a template, a script or
the Python that formats values for a page (the browser suite checks the rendered pages for the same thing).
tokens.css itself may only define custom properties (and color-scheme).
"""

import ast
import pathlib
import re
import sys

NAMED_COLOURS = (
    "black white red green blue yellow orange purple pink gray grey silver navy teal maroon olive lime aqua "
    "fuchsia gold brown beige ivory crimson indigo violet cyan magenta tan coral salmon khaki"
).split()
COLOUR_FUNCTIONS = re.compile(r"\b(rgba?|hsla?|hwb|lab|lch|oklab|oklch|color|color-mix|light-dark)\(", re.I)
HEX_COLOUR = re.compile(r"#[0-9a-f]{3,8}\b", re.I)
TIME_LITERAL = re.compile(r"(?<![\w-])\d*\.?\d+m?s\b", re.I)
TIMING_KEYWORD = re.compile(r"(?<![\w-])(ease|ease-in|ease-out|ease-in-out|linear|step-start|step-end)(?![\w(-])", re.I)
TIMING_FUNCTION = re.compile(r"\b(cubic-bezier|steps|linear)\(", re.I)
VAR_CALL = re.compile(r"var\([^()]*(\([^()]*\)[^()]*)*\)")
EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⭐-⭕️\U0001F1E6-\U0001F1FF]")
VISIBLE_ATTRIBUTES = re.compile(r'\b(?:title|alt|aria-label|placeholder|value)\s*=\s*"([^"]*)"', re.I)
POINTER_QUERY = "(hover:hover)and(pointer:fine)"
ELLIPSIS = re.compile("\u2026|\\.\\.\\.")  # the single character, or three full stops


def line_of(text, offset):
    return text.count("\n", 0, offset) + 1


def without_css_comments(text):
    return re.sub(r"/\*.*?\*/", lambda match: re.sub(r"[^\n]", " ", match.group(0)), text, flags=re.S)


def read_css_rules(text):
    """Walk a stylesheet and yield (enclosing preludes, declaration text, offset) for every declaration."""
    preludes, start = [], 0
    for index, character in enumerate(text):
        if character == "{":
            preludes.append(" ".join(text[start:index].split()))
            start = index + 1
        elif character in ";}":
            declaration = text[start:index]
            if ":" in declaration and preludes:
                yield list(preludes), declaration.strip(), start + len(declaration) - len(declaration.lstrip())
            if character == "}" and preludes:
                preludes.pop()
            start = index + 1


def value_without_vars(value):
    previous = None
    while previous != value:
        previous, value = value, VAR_CALL.sub("VAR", value)
    return value


def problems_in_declaration(property_name, value):
    """Return what is wrong with one declaration, as short messages."""
    found = []
    name = property_name.strip().lower()
    if name.startswith("--"):
        return found  # custom properties hold page data such as a stagger index, never design values
    bare = value_without_vars(value)
    lowered = bare.lower()
    if HEX_COLOUR.search(bare) or COLOUR_FUNCTIONS.search(bare):
        found.append("raw colour")
    elif name not in ("font-family", "font", "content", "view-transition-name", "transition-property", "will-change"):
        if any(re.search(rf"(?<![\w-]){colour}(?![\w-])", lowered) for colour in NAMED_COLOURS):
            found.append("named colour")
    if re.fullmatch(r"border(-[a-z]+)*-radius", name) and lowered.strip() not in ("var", "0", "inherit", "initial"):
        if re.search(r"\d", bare):
            found.append("raw corner radius")
    if name == "font-size" and re.search(r"\d", bare):
        found.append("raw font size")
    if name == "font" and re.search(r"\d", bare):
        found.append("raw font size in font shorthand")
    if name == "font-family" and lowered.strip() not in ("var", "inherit"):
        found.append("second font family")
    if TIME_LITERAL.search(bare):
        found.append("raw duration or delay")
    if name.startswith(("transition", "animation")) and (TIMING_KEYWORD.search(bare) or TIMING_FUNCTION.search(bare)):
        found.append("raw timing function")
    elif TIMING_FUNCTION.search(bare) and "gradient" not in lowered:
        found.append("raw timing function")
    if name in ("opacity", "fill-opacity", "stroke-opacity") and lowered.strip() not in ("var", "0", "1"):
        found.append("raw opacity")
    if name == "outline" and lowered.strip() in ("none", "0"):
        found.append("outline removed")
    if name == "text-overflow" and "ellipsis" in lowered:
        found.append("text cut with an ellipsis (wrap it or lay it out to fit)")
    if name in ("-webkit-line-clamp", "line-clamp") and lowered.strip() not in ("none", "initial", "unset"):
        found.append("text cut by a line clamp (wrap it or lay it out to fit)")
    return found


def check_stylesheet(text, report, has_focus_visible_outline):
    text = without_css_comments(text)
    for preludes, declaration, offset in read_css_rules(text):
        property_name, _, value = declaration.partition(":")
        selector = preludes[-1]
        for problem in problems_in_declaration(property_name, value):
            if problem == "outline removed" and ":not(:focus-visible)" in selector and has_focus_visible_outline:
                continue
            report(offset, problem)
    for preludes, declaration, offset in read_css_rules(text):
        selector = preludes[-1]
        if ":hover" in selector and not any(POINTER_QUERY in prelude.replace(" ", "") for prelude in preludes):
            report(offset, ":hover outside a (hover: hover) and (pointer: fine) media query")
    for match in re.finditer(r"\binfinite\b", text, re.I):
        report(match.start(), "infinite animation")
    for match in re.finditer(r"\b100vh\b", text, re.I):
        report(match.start(), "100vh (use dvh or svh)")


def check_tokens_file(text, report):
    text = without_css_comments(text)
    for preludes, declaration, offset in read_css_rules(text):
        property_name = declaration.partition(":")[0].strip()
        if not property_name.startswith("--") and property_name != "color-scheme":
            report(offset, f"tokens.css may only define tokens, found '{property_name}'")


def token_value(tokens_text, name):
    match = re.search(rf"{re.escape(name)}\s*:\s*([^;]+);", tokens_text)
    return match.group(1).strip().lower() if match else None


def visible_template_text(text):
    """Blank out everything a visitor never reads, keeping offsets so line numbers stay right."""
    blank = lambda match: re.sub(r"[^\n]", " ", match.group(0))
    for pattern in (r"\{#.*?#\}", r"\{%.*?%\}", r"\{\{.*?\}\}", r"<!--.*?-->", r"<script\b.*?</script>",
                    r"<style\b.*?</style>", r"<!doctype[^>]*>"):
        text = re.sub(pattern, blank, text, flags=re.S | re.I)
    attributes = [(match.start(1), match.group(1)) for match in VISIBLE_ATTRIBUTES.finditer(text)]
    text = re.sub(r"<[^>]*>", blank, text, flags=re.S)
    return text, attributes


def check_template(text, report, tokens_text):
    chrome = {token_value(tokens_text, name) for name in ("--chrome-light", "--chrome-dark", "--chrome-sign-in")}
    for match in re.finditer(r"<meta\b[^>]*>", text, re.I):
        tag = match.group(0)
        if "theme-color" in tag:
            content = re.search(r'content="([^"]*)"', tag)
            if not content or content.group(1).lower() not in chrome:
                report(match.start(), "theme-color must equal a --chrome- token in tokens.css")
    without_metas = re.sub(r"<meta\b[^>]*theme-color[^>]*>", lambda m: " " * len(m.group(0)), text, flags=re.I)
    for match in re.finditer(r'\sstyle="([^"]*)"', without_metas):
        for declaration in match.group(1).split(";"):
            if ":" in declaration:
                property_name, _, value = declaration.partition(":")
                for problem in problems_in_declaration(property_name, value):
                    report(match.start(), f"inline style: {problem}")
    for match in re.finditer(r"<style\b[^>]*>(.*?)</style>", without_metas, re.S | re.I):
        check_stylesheet(match.group(1), lambda offset, problem, base=match.start(1): report(base + offset, problem), False)
    for match in re.finditer(r'\s(fill|stroke|color|stop-color|flood-color|lighting-color)="([^"]*)"', without_metas, re.I):
        if HEX_COLOUR.search(match.group(2)) or COLOUR_FUNCTIONS.search(match.group(2)):
            report(match.start(), "raw colour in an SVG attribute")
    for match in re.finditer(r"\b100vh\b|\binfinite\b", without_metas, re.I):
        report(match.start(), f"banned: {match.group(0)}")
    drawings = re.sub(r"<symbol\b.*?</symbol>", lambda m: re.sub(r"[^\n]", " ", m.group(0)), without_metas, flags=re.S | re.I)
    for match in re.finditer(r'<(?:rect|svg)\b[^>]*\s(rx|ry)="([^"]*)"', drawings, re.I):  # icon drawings exempt
        if match.group(2).strip() != "0":
            report(match.start(), "rounded SVG data mark")
    visible, attributes = visible_template_text(text)
    for match in re.finditer("!", visible):
        report(match.start(), "exclamation mark in visible text")
    for offset, value in attributes:
        if "!" in value:
            report(offset, "exclamation mark in visible attribute text")
    for match in ELLIPSIS.finditer(visible):
        report(match.start(), "ellipsis in visible text (show the whole value)")


def check_script(text, report):
    for match in re.finditer(r"""(["'`])((?:(?!\1).)*)\1""", text):
        literal = match.group(2)
        if HEX_COLOUR.fullmatch(literal.strip()) or COLOUR_FUNCTIONS.search(literal):
            report(match.start(), "raw colour in a script")
        if TIME_LITERAL.search(literal) and not literal.strip().startswith(("/", "#", ".", "[")):
            report(match.start(), "raw duration in a script")
    for match in re.finditer(r"\.animate\(", text):
        report(match.start(), "script animation (keep all motion in motion.css)")
    for match in re.finditer(r"\binfinite\b|\b100vh\b", text, re.I):
        report(match.start(), f"banned: {match.group(0)}")
    for match in re.finditer(r"""(["'`])((?:(?!\1).)*)\1""", text):
        if ELLIPSIS.search(match.group(2)):
            report(match.start(), "ellipsis in a script's text (show the whole value)")


def check_page_formatting(text, report):
    """The page modules (app/main.py and app/web) format every value a page shows. An ellipsis in one of their strings means a value is being cut."""
    code = re.sub(r"#[^\n]*", lambda match: " " * len(match.group(0)), text)
    for match in re.finditer(r"""(?<![\"'])(["'])((?:(?!\1)[^\n\\]|\\.)*)\1(?![\"'])""", code):
        if ELLIPSIS.search(match.group(2)):
            report(match.start(), "ellipsis in a formatted value (show the whole value)")


def read_bundles(path):
    """The BUNDLES literal in app/web/stylesheets.py (read without importing the app): {bundle: [css file names]}."""
    if not path.exists():
        return {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "BUNDLES" for target in node.targets):
            return {name: list(sources) for name, sources in ast.literal_eval(node.value).items()}
    return {}


def check_bundles(root, css_dir, bundles_path, failures):
    """Every stylesheet under css/ is in exactly one bundle list (tokens.css opens every bundle, so it is in all of them)."""
    bundles = read_bundles(bundles_path)
    shown = bundles_path.relative_to(root)
    if not bundles:
        failures.append(f"{shown}: no BUNDLES list of stylesheets (the pages would load no styles)")
        return
    homes = {}
    for bundle, sources in bundles.items():
        for name in sources:
            homes.setdefault(name, []).append(bundle)
        if "tokens.css" in sources and sources[0] != "tokens.css":
            failures.append(f"{shown}: {bundle} must start with tokens.css (every other file reads its tokens)")
        if "tokens.css" not in sources:
            failures.append(f"{shown}: {bundle} does not include tokens.css")
    for name, in_bundles in sorted(homes.items()):
        if not (css_dir / name).exists():
            failures.append(f"{shown}: {name} is listed in {', '.join(in_bundles)} but app/static/css/{name} does not exist")
        elif len(in_bundles) != (len(bundles) if name == "tokens.css" else 1) or len(set(in_bundles)) != len(in_bundles):
            failures.append(f"{shown}: {name} must be in exactly one bundle list, found in {', '.join(in_bundles)}")
    for path in sorted(css_dir.glob("*.css")):
        if path.name not in homes:
            failures.append(f"{path.relative_to(root)}: in no bundle list in {shown} (a stylesheet nothing loads does nothing)")


def lint(root):
    root = pathlib.Path(root)
    static, templates = root / "app" / "static", root / "app" / "templates"
    tokens_path = static / "css" / "tokens.css"
    tokens_text = tokens_path.read_text(encoding="utf-8") if tokens_path.exists() else ""
    stylesheets = sorted(path for path in static.rglob("*.css") if path != tokens_path)
    all_css = "".join(path.read_text(encoding="utf-8") for path in stylesheets)
    has_focus_visible_outline = bool(re.search(r":focus-visible[^{]*\{[^}]*outline\s*:\s*(?!none)", all_css))
    failures = []

    def reporter(path, text):
        def report(offset, problem):
            failures.append(f"{path.relative_to(root)}:{line_of(text, offset)}: {problem}")
        return report

    if tokens_path.exists():
        check_tokens_file(tokens_text, reporter(tokens_path, tokens_text))
    for path in stylesheets:
        text = path.read_text(encoding="utf-8")
        check_stylesheet(text, reporter(path, text), has_focus_visible_outline)
    check_bundles(root, static / "css", root / "app" / "web" / "stylesheets.py", failures)
    for path in sorted(static.glob("*.js")):
        text = path.read_text(encoding="utf-8")
        check_script(text, reporter(path, text))
    for path in sorted(templates.rglob("*.html")):
        text = path.read_text(encoding="utf-8")
        check_template(text, reporter(path, text), tokens_text)
    for formatting in [root / "app" / "main.py", *sorted((root / "app" / "web").rglob("*.py"))]:
        if formatting.exists():
            text = formatting.read_text(encoding="utf-8")
            check_page_formatting(text, reporter(formatting, text))
    for path in [tokens_path, *stylesheets, *static.glob("*.js"), *templates.rglob("*.html")]:
        if path.exists():
            text = path.read_text(encoding="utf-8")
            for match in EMOJI.finditer(text):
                reporter(path, text)(match.start(), "emoji")
    return failures


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else pathlib.Path(__file__).resolve().parent.parent
    failures = lint(root)
    for failure in failures:
        print(failure)
    print(f"design lint: {len(failures)} problem(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
