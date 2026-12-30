"""Check a ticket before staging and again with --base-ref HEAD~1 after commit."""

import argparse
import ast
import fnmatch
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import xml.etree.ElementTree as ET


VISION = {
    "screen_evidence.py", "screen_risk.py", "viewport.py", "engine/evidence.py",
    "engine/observer.py", "engine/menu_evidence.py", "engine/page_rois.py",
}
RETIRED = re.compile(r"\b(?:is_modal_" r"top_bar_dimmed|_reuse_" r"static)\b")
SOURCE = {
    ".py", ".pyi", ".kt", ".kts", ".java", ".c", ".cpp", ".h", ".hpp", ".js", ".ts",
    ".mjs", ".cjs", ".mts", ".tsx", ".jsx", ".sh", ".ps1", ".bat", ".cmd", ".rs", ".go", ".lua",
}


def git(repo, *args):
    result = subprocess.run(["git", "--literal-pathspecs", *args], cwd=repo, capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "git failed")
    return result.stdout


def owned(parts, pattern):
    """Match from the repository root. Only ** can span directories."""
    if not pattern:
        return not parts
    if pattern[0] == "**":
        return any(owned(parts[i:], pattern[1:]) for i in range(len(parts) + 1))
    return bool(parts and fnmatch.fnmatchcase(parts[0], pattern[0]) and owned(parts[1:], pattern[1:]))


def changes(repo, base, patterns, allow_empty):
    def names(*args):
        return {p.decode() for p in git(repo, *args).split(b"\0") if p}

    diff = ("diff", "--no-renames", "--name-only", "-z")
    tracked = names(*diff, base, "--")
    staged = names(*diff, "--cached", "--")
    new = names("ls-files", "--others", "--exclude-standard", "-z")
    files = tracked | staged | new
    rules = [p.replace("\\", "/").removeprefix("./").split("/") for p in patterns]
    outside = [p for p in sorted(files) if not any(owned(p.split("/"), rule) for rule in rules)]
    if outside:
        raise ValueError("outside owned files:\n" + "\n".join(outside))
    if not files and not allow_empty:
        raise ValueError("empty change set")
    return files, staged, new, tracked


def vision(path):
    root = "agent/ma9_agent/"
    module = path.lower().removeprefix(root)
    return path.lower().startswith(root) and (module in VISION or "vision" in module or "ocr" in module)


def business(path):
    return path.startswith(("agent/", "android/")) and non_test(path)


def non_test(path):
    name = Path(path)
    return (not {"tests", "test", "androidtest", "testfixtures"}.intersection(path.lower().split("/"))
            and not name.stem.startswith("test_")
            and not name.stem.endswith(("_test", "Test", "Tests")))


HASH = re.compile(r"""(?i)(?:\b(?:sha_?256|md5)\s*\(|(?:getInstance|new)\s*\(\s*["'](?:sha-?256|md5)["'])""")
IMAGE = re.compile(
    r"(?i)image|img|frame|pixel|bitmap|screen|crop|picture|tobytes|jpeg|png|rgba?|bgr|roi|canvas|snapshot|vision"
)
BOX = re.compile(r"[\[(]\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,?\s*[\])]")
DIM = r"\b(?:\w*(?:width|height)|w|h|shape\s*\[\s*[01]\s*\])"
RESOLUTION = re.compile(
    rf"(?i)(?:{DIM}\s*==\s*\d{{3,}}\b|\b\d{{3,}}\s*==\s*{DIM}\b"
    r"|==\s*[\[(]\s*\d{3,}\s*,\s*\d{3,}\s*[\])]|[\[(]\s*\d{3,}\s*,\s*\d{3,}\s*[\])]\s*==)"
)

# Match snake_case and Android camelCase spellings. Keep distinct protections
# separate so a surviving spend check cannot excuse a deleted ticket check.
GUARD = re.compile(
    r"startledger|ratingguard|ticket(?:price|cost|guard)|(?:spend|spending|currency|purchase|buy|modal)guard"
    r"|forbiddenpurchase|purchasepopup|refillmodal|modal(?:purchase|buy)|(?:purchase|buy)modal"
    r"|spendtext|riskwords|stopon(?:spend|purchase)|(?:block|prevent|check|guard|veto|deny|reject|protect|forbid)"
    r"(?:spend|purchase|buy|ticket|modal|currency|payment)|(?:spend|purchase|buy|modal)(?:block|risk|veto|protect)"
)
SWITCH = re.compile(
    r"""(?i)\b(\w+)["']?\]?\s*(?::\s*\w+\s*)?(?:=(?!=)|:)\s*(true|false|0|1|none|null)\b(?!\.\d)"""
)


def guards(lines):
    for line in lines:
        line = line.strip()
        if line.startswith(("import ", "from ", "#", "//", "* ", "/*")):
            continue
        definition = re.match(r"(?:async )?(?:def|class|fun)\s+(\w+)", line)
        code = re.sub(r"""(["']).*?\1|#.*|//.*""", " ", line)
        for token, call in re.findall(r"(\w+)\s*(\(?)", code):
            match = GUARD.search(token.lower().replace("_", ""))
            if match:
                kind = "definition" if definition and token == definition[1] else "call" if call else "use"
                yield kind, match.group()


def bypass(line):
    for key, value in SWITCH.findall(line):
        name = key.lower().replace("_", "")
        if not (GUARD.search(name) or re.search(r"spend|ticket|purchase|currency|modal|rating|buy|guard|paid", name)):
            continue
        inverted = re.search(r"allow|skip|bypass|disable|ignore|unsafe|override|permit", name)
        enabled = value.lower() in {"true", "1"}
        if enabled == bool(inverted) and (inverted or GUARD.search(name) or "guard" in name):
            return True
    return False


def screen_whitelists(path, tree, added):
    # Resolve local constants first. Imported copy such as _TRIAL_INTRO has no local value.
    constants = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id.isupper():
                    constants[target.id] = stmt.value

    def chinese_copy(expr):
        name = getattr(expr, "id", getattr(expr, "attr", ""))
        if isinstance(expr, ast.Name) and name in constants:
            expr = constants[name]
        elif re.fullmatch(r"(?:[A-Z0-9_]*_)?(?:INTRO|TEXT|COPY|TITLE|LABEL|PROMPT|DESC|MESSAGE)", name):
            return True
        return isinstance(expr, ast.Constant) and re.search(r"[\u3400-\u9fff]", str(expr.value))

    def length_of(expr):
        if not isinstance(expr, ast.Call) or getattr(expr.func, "id", None) != "len" or len(expr.args) != 1:
            return None
        arg = expr.args[0]
        name = getattr(arg, "id", getattr(arg, "attr", ""))
        if re.fullmatch(r"(?:(?:all|full|screen|risk|ocr)_)*words", name):
            return "words"
        if re.fullmatch(r"(?:\w+_)?rows", name):
            return "rows"

    # A mismatch followed by an early rejection enforces the same equality.
    rejected = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and isinstance(node.body[0], ast.Return):
            result = node.body[0].value
            if result is None or (isinstance(result, ast.Constant) and result.value in (None, False)):
                test = node.test
                disjunction = isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or)
                rejected.update(test.values if disjunction else [test])
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
            if (not added.isdisjoint(range(node.lineno, node.end_lineno + 1))
                    and ast.unparse(node.slice) in (":-1", ":-2") and chinese_copy(node.value)):
                raise ValueError(f"{path}:{node.lineno}: fixed Chinese copy slice")
        if isinstance(node, ast.Compare):
            left = node.left
            for op, right in zip(node.ops, node.comparators):
                equality = isinstance(op, ast.Eq) or (isinstance(op, ast.NotEq) and node in rejected)
                if equality and not added.isdisjoint(range(left.lineno, right.end_lineno + 1)):
                    if {length_of(left), length_of(right)} == {"words", "rows"}:
                        raise ValueError(f"{path}:{left.lineno}: exact screen word count")
                left = right


def python_expressions(path, source, lines, added):
    """Check complete expressions even when only one argument changed."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    screen_whitelists(path, tree, added)
    agent = path.startswith("agent/")
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Call, ast.Compare, ast.Tuple, ast.List)):
            continue
        if added.isdisjoint(range(node.lineno, node.end_lineno + 1)):
            continue
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name.lower() in {"sha256", "sha_256", "md5", "new"}:
                call = ast.unparse(node)
                if HASH.search(call) and IMAGE.search(Path(path).stem + lines[node.lineno-1] + call):
                    raise ValueError(f"{path}:{node.lineno}: image hash")
        elif agent and isinstance(node, ast.Compare):
            if RESOLUTION.search(ast.unparse(node)):
                raise ValueError(f"{path}:{node.lineno}: fixed resolution")
        elif agent and len(node.elts) == 4:
            values = [item.value for item in node.elts if isinstance(item, ast.Constant)]
            if sum(isinstance(v, (int, float)) and v >= 100 for v in values) >= 2:
                raise ValueError(f"{path}:{node.lineno}: hardcoded pixel box")
    return True


def architecture_target(path):
    name = Path(path)
    if not non_test(path) or path.startswith("tools/"):
        return False
    if {"fixtures", "fixture", "testdata"}.intersection(path.lower().split("/")):
        return False
    if name.name == "AndroidManifest.xml" or name.name.startswith("build.gradle"):
        return True
    return (path.startswith(("agent/ma9_agent/", "android/"))
            and name.suffix.lower() in SOURCE | {".aidl", ".cc", ".cxx", ".bash"})


def check_manifest(path, source):
    android = "{http://schemas.android.com/apk/res/android}"
    try:
        root = ET.fromstring(source)
    except ET.ParseError as exc:
        raise ValueError(f"{path}: invalid manifest: {exc}") from exc
    for component in root.iter():
        name = component.get(android + "name", "")
        if component.tag.startswith("uses-permission") and name == "android.permission.KILL_BACKGROUND_PROCESSES":
            raise ValueError(f"{path}: KILL_BACKGROUND_PROCESSES")
        if component.tag not in {"receiver", "service"} or component.get(android + "exported") != "true":
            continue
        if component.get(android + "permission", "").strip() not in {"", "@null"}:
            continue
        actions = {a.get(android + "name") for a in component.findall("intent-filter/action")}
        if component.tag == "service" and "android.accessibilityservice.AccessibilityService" in actions:
            continue
        raise ValueError(f"{path}: unprotected exported {component.tag} {name}")


def check_architecture(path, source):
    """Inspect the resulting file, including commands split across lines and removed permissions."""
    if not source or not architecture_target(path):
        return
    if Path(path).name == "AndroidManifest.xml":
        return check_manifest(path, source)
    raw = re.sub(r"(?m)(?:^|[ \t])(?:#|//).*|/\*[\s\S]*?\*/", " ", source)
    # Normalize shell strings and argv-style commands without executing anything.
    code = re.sub(r"""['",]+""", " ", raw).lower()

    def has(pattern):
        return re.search(pattern, code)

    if Path(path).name.startswith("build.gradle"):
        if (has(r"\bproductflavors\b") and has(r"\broot(?:ed)?\b")
                and has(r"\b(?:non?[-_]?root(?:ed)?|unrooted|normal|standard|regular|stock)\b")):
            raise ValueError(f"{path}: split root productFlavors")
        return
    if "/data/local/tmp" in code:
        if has(r"\b(?:mkfifo|mknod)\b") and has(r"\bsu\s+-c\b|\bapp_process(?:32|64)?\b"):
            raise ValueError(f"{path}: private root daemon FIFO")
        if (has(r"\b(?:0o?666|chmod\s+666)\b")
                and has(r"screencap|screenshot|capture|bitmap|\.png\b|\.jpe?g\b|\.raw\b")):
            raise ValueError(f"{path}: world-readable screenshot")
    if "/dev/input/event" in code:
        # A device path used for enumeration and an unrelated file open are legal.
        names = re.findall(r"\b(\w+)\s*=\s*(?:(?:file|path)\s*\(\s*)?/dev/input/event", code)
        device = r"(?:/dev/input/event" + "".join(r"|\b" + n + r"\b" for n in names) + ")"
        access = r"\b(?:open|openat|fopen|file(?:input|output)stream|randomaccessfile|write\w*)\s*\("
        if (has(access + r"[^;)]*" + device) or has(device + r"[^;\n]*\.\s*" + access)
                or has(r"(?:\bsendevent\b|>|of=|\btee\b)\s*" + device)):
            raise ValueError(f"{path}: raw input event access")
    wm_args = r"""['"]wm['"]\s*,\s*['"]size['"]\s*,\s*['"$\w]"""
    if has(r"\bwm\s+size\s+(?:reset\b|\d|[-$%{+])") or re.search(wm_args, raw):
        raise ValueError(f"{path}: wm size override")


def scan(path, source, added, removed):
    check_architecture(path, source)
    if Path(path).suffix.lower() not in SOURCE:
        return
    lines = source.split("\n")
    production = business(path)
    for number in sorted(added):
        line = lines[number - 1].strip()
        if RETIRED.search(line):
            raise ValueError(f"{path}:{number}: retired symbol")
        if production and not line.startswith(("#", "//")) and bypass(line):
            raise ValueError(f"{path}:{number}: guard bypass")
    if not production:
        return
    lost = set(guards(removed))
    if lost:
        lost.difference_update(guards(lines))
    if lost:
        raise ValueError(f"{path}: removed guard {sorted(lost)}")

    if not added or (path.endswith(".py") and python_expressions(path, source, lines, added)):
        return

    # Android sources and partial Python snippets still need textual checks.
    def fresh(pattern):
        for match in pattern.finditer(source):
            start = source.count("\n", 0, match.start()) + 1
            end = start + match.group().count("\n")
            if any(n in added for n in range(start, end + 1)) and not lines[start-1].lstrip().startswith(("#", "//")):
                yield start, match

    for n, match in fresh(HASH):
        context = source[match.start():match.end()+160].split("\n\n")[0]
        if IMAGE.search(Path(path).stem + lines[n-1] + context):
            raise ValueError(f"{path}:{n}: image hash")
    if path.startswith("agent/"):
        for n, match in fresh(BOX):
            if sum(int(v) >= 100 for v in match.groups()) >= 2:
                raise ValueError(f"{path}:{n}: hardcoded pixel box")
        for n, _ in fresh(RESOLUTION):
            raise ValueError(f"{path}:{n}: fixed resolution")


def inspect_file(repo, base, path, new=False, tracked=True, cached=False):
    """Use zero-context hunk coordinates, including lines that start with +++."""
    target = repo / path
    index = ["--cached"] if cached else []
    patch = ""
    if tracked:
        patch = git(repo, "diff", "--no-renames", "--no-ext-diff", "--no-textconv", "-U0",
                    "--inter-hunk-context=0", "--no-color", *index, base, "--", path).decode(errors="replace")
    removed, added = [], set()
    in_hunk = False
    for line in patch.split("\n"):
        hunk = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
        if hunk:
            in_hunk = True
            start, size = hunk.groups()
            added.update(range(int(start), int(start) + int(size or 1)))
        elif in_hunk and line.startswith("-"):
            removed.append(line[1:])
    if cached:
        if not patch:
            return 0
        data = b"" if "\ndeleted file mode " in patch else git(repo, "show", ":" + path)
    elif target.is_symlink():
        data = os.readlink(target).encode()
    else:
        data = target.read_bytes() if target.is_file() else b""
    if b"\0" in data or "\nBinary files " in patch:
        if Path(path).suffix.lower() in SOURCE or architecture_target(path):
            raise ValueError(f"{path}: binary source")
        return 0
    source = data.decode("utf-8-sig", errors="replace")
    if new:
        count = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
        if Path(path).suffix.lower() not in SOURCE and not architecture_target(path):
            return count - len(removed)
        added = set(range(1, count + 1))
    scan(path, source, added, removed)
    return len(added) - len(removed)


def check_diff(args, repo):
    patterns = args.owned_files or re.split(r"[,;\s]+", os.environ.get("OWNED_FILES", "").strip())
    if not any(patterns):
        raise ValueError("provide --owned-files or OWNED_FILES")
    base = git(repo, "rev-parse", "--verify", "--end-of-options", args.base_ref+"^{commit}").decode().strip()
    files, staged, new, tracked = changes(repo, base, patterns, args.allow_empty)
    net = sum(inspect_file(repo, base, p, new=p in new, tracked=p in tracked) for p in sorted(files))
    if args.max_net_added is not None and net > args.max_net_added:
        raise ValueError(f"net added {net} exceeds {args.max_net_added}")
    # A working-tree edit may conceal a different version about to be committed.
    for path in sorted(staged):
        inspect_file(repo, base, path, cached=True)
    print(f"{len(files)} files, net {net:+d}")
    return any(map(vision, files))


def replay(repo, command):
    if not command or not command.strip():
        raise ValueError("--onnx-cmd required")
    windows = os.name == "nt"
    argv = [s.strip('"') for s in shlex.split(command, posix=False)] if windows else shlex.split(command)
    # Probe the actual interpreter, never trust a substring in arguments or output.
    prefix = []
    if Path(argv[0]).stem.lower() in {"conda", "mamba"} and argv[1:2] == ["run"]:
        prefix = argv[:4]
    if len(argv) <= len(prefix) or not re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", Path(argv[len(prefix)]).stem.lower()):
        raise ValueError("--onnx-cmd must invoke Python (directly or via conda run -n ENV)")
    models = repo / "assets/resource/model/ocr"
    env = os.environ.copy()
    if models.is_dir() or not env.get("MA9_OCR_MODELS"):
        env["MA9_OCR_MODELS"] = str(models)
    # Honor the replay's explicit dependency path, excluding the implicit working directory.
    probe = "import sys\nsys.path[:] = [p for p in sys.path if p]\nimport onnxruntime"
    result = subprocess.run([*argv[:len(prefix)+1], "-c", probe], cwd=repo, env=env, capture_output=True)
    if result.returncode:
        raise ValueError("ONNX requires importable onnxruntime in the target Python environment")
    result = subprocess.run(command if windows else argv, cwd=repo, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout.decode(errors="replace")).strip()
    print(output)
    if result.returncode or not output or re.search(r"skipped|\b(?:0\s+passed|ran\s+0\s+tests?)\b", output, re.I):
        raise ValueError(f"ONNX failed, empty or skipped (exit {result.returncode})")


FIELDS = ("Commit SHA", "1句话根因", "改动文件与净增减行", "ONNX实图回放结果", "单测通过数", "残余风险")


def receipt(path):
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    if not lines or len(lines) > 8:
        raise ValueError("receipt must contain 1 to 8 lines")
    values = {}
    if len(lines) == 1:
        parts = lines[0].split("|")
        if len(parts) != 6:
            raise ValueError("expected six receipt fields")
        for key, part in zip(FIELDS, parts):
            values[key] = re.sub(rf"^\s*{key}\s*[:：=]\s*", "", part, flags=re.I).strip()
    else:
        for line in lines:
            if not line.strip():
                continue
            pair = re.split(r"\s*[:：=]\s*", line.strip(), maxsplit=1)
            if len(pair) != 2 or pair[0] not in FIELDS or pair[0] in values:
                raise ValueError("invalid receipt key")
            values[pair[0]] = pair[1].strip()
    for key in FIELDS:
        value = values.get(key, "")
        if (not value or value in FIELDS or (key != "残余风险" and value == "无") or re.fullmatch(
                r"[-—._…?？\s]+|n/?a|null|none|todo|tbd|待填.*|待补.*|占位.*|<.*>|未知|空", value, re.I)):
            raise ValueError(f"missing receipt value: {key}")
    if not re.fullmatch(r"(?!0+$)(?:[a-f0-9]{7,40}|[a-f0-9]{64})", values[FIELDS[0]], re.I):
        raise ValueError("invalid Commit SHA")
    if not re.search(r".+(?:[+\-±]|净增?减?)\s*\d+", values[FIELDS[2]]):
        raise ValueError("missing file or net lines")
    if not re.search(r"\d+", values[FIELDS[4]]):
        raise ValueError("missing test count")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--base-ref", default="HEAD")
    parser.add_argument("--owned-files", nargs="+")
    parser.add_argument("--allow-empty", action="store_true")
    parser.add_argument("--max-net-added", type=int)
    parser.add_argument("--require-onnx", action="store_true")
    parser.add_argument("--onnx-cmd")
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args(argv)
    try:
        repo = Path(git(args.repo, "rev-parse", "--show-toplevel").decode().strip())
        needs_replay = check_diff(args, repo)
        if args.receipt:
            receipt(args.receipt)
        if needs_replay or args.require_onnx or args.onnx_cmd is not None:
            replay(repo, args.onnx_cmd)
    except (OSError, ValueError) as error:
        print(f"gate failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
