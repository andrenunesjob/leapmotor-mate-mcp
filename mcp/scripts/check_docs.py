"""Check the MCP planning docs against each other and against Mate's source.

Usage: python3 mcp/scripts/check_docs.py <repo root>

Checks:
1. Every PR in the spec's phase tables matches its phase plan (branch and dependencies),
   and no PR depends on a later one.
2. Every PR number mentioned in the docs exists.
3. The tool catalog has as many tools as it says, every tool's PR exists, every `mate_*`
   name is in the catalog, and every operation ID (`tool.action`, including the `[confirm]`
   keys) names a real action of that tool.
4. Every backticked Mate name exists in Mate's code: `module.symbol` in that module,
   `Class.member` in the class's file, a plain identifier in a non-comment line, and a file
   name or path on disk. Names the MCP defines itself are recognized from the catalog, the
   error and outcome tables, the config example, and MCP_TERMS below.
5. Every relative link and anchor resolves.
Exits 1 when any check fails. Pure Python, no grep, so it behaves the same everywhere.
"""
import os
import pathlib
import re
import sys

repo = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
spec_path = repo / "docs/mcp/DEVELOPMENT-SPEC.md"
phases = sorted((repo / "docs/mcp/phases").glob("*.md"))
others = sorted(p for p in (repo / "docs/mcp").glob("*.md") if p != spec_path)
docs = [repo / "AGENTS.md", spec_path, *others, *phases]
spec = spec_path.read_text()
problems = []

# Names the MCP introduces that are not tool actions, error codes, outcomes, or config keys.
MCP_TERMS = {
    "agent_id", "request_id", "vehicle_id", "as_of", "next_cursor", "command_id", "fingerprint",
    "confirmation_token", "dry_run", "retry_in", "check_after_seconds", "implemented", "commands",
    "Preview", "isError", "readOnlyHint", "destructiveHint", "openWorldHint", "structuredContent",
    "outputSchema", "MATE_MCP_DIR", "mate_mcp", "probe_size", "probe_export", "probe_secret",
    "probe_confirm", "mate-mcp-probe", "docker", "test", "code", "action", "view", "null",
    "TestClient",  # Starlette, not Mate
    "elicitation/create", "localhost", "cloudflared", "windows_pct",
    "no_pin",  # a not_sent reason; cooldown, driving and contract are plain words
}
MCP_FILES = {"catalog.py", "results.py", "fingerprint.py", "audit.py", "auth.py", "tokens.py",
             "confirm.py", "commands.py", "operations.py", "cloudflare.py", "mcp.db",
             "config.toml", "update-upstream.sh"}

# ---- source index (followlinks so a symlinked checkout behaves like a real one)
SRC_ROOTS = ("web", "poller")
ROOT_FILES = ("run.sh", "Dockerfile", "docker-compose.yml")
code_lines = {}   # path -> text without full-line comments
all_basenames = set()
for root in (*SRC_ROOTS, "tests", ".github"):
    for dirpath, _, files in os.walk(repo / root, followlinks=True):
        for f in files:
            all_basenames.add(f)
            path = pathlib.Path(dirpath) / f
            if root in SRC_ROOTS and f.endswith((".py", ".sh", ".html")):
                text = path.read_text(errors="ignore")
                code_lines[path] = "\n".join(l for l in text.splitlines()
                                             if not l.lstrip().startswith("#"))
for f in ROOT_FILES:
    if (repo / f).exists():
        all_basenames.add(f)
        code_lines[repo / f] = (repo / f).read_text(errors="ignore")
all_code = "\n".join(code_lines.values())
modules = {}
for path in code_lines:
    modules.setdefault(path.stem, []).append(path)


def occurs(word, text, member=False):
    before = r"(?<!\w)" if member else r"(?<![\w.])"
    return re.search(before + re.escape(word) + r"\b", text) is not None


def class_files(name):
    return [p for p, t in code_lines.items() if re.search(r"^\s*class\s+" + re.escape(name) + r"\b", t, re.M)]


# ---- 1. Dependency tables
spec_deps = {m[0]: (m[1], m[2].strip())
             for m in re.findall(r"^\| \*\*(\d\d)\*\* `([^`]+)` \| ([^|]+) \|", spec, re.M)}
phase_deps = {}
for p in phases:
    for m in re.findall(r"^\| (\d\d) \| `([^`]+)` \| ([^|]+) \|", p.read_text(), re.M):
        phase_deps[m[0]] = (m[1], m[2].strip(), p.name)


def deps(text):
    return ["baseline"] if "aseline" in text else sorted(re.findall(r"\d\d", text))


for pr in sorted(set(spec_deps) | set(phase_deps)):
    s, ph = spec_deps.get(pr), phase_deps.get(pr)
    if not s or not ph:
        problems.append(f"PR {pr}: in spec table={bool(s)}, in phase table={bool(ph)}")
        continue
    if s[0] != ph[0]:
        problems.append(f"PR {pr}: branch differs, spec={s[0]} phase={ph[0]}")
    if deps(s[1]) != deps(ph[1]):
        problems.append(f"PR {pr}: dependencies differ, spec={s[1]!r} {ph[2]}={ph[1]!r}")
    for d in re.findall(r"\d\d", s[1]):
        if int(d) >= int(pr):
            problems.append(f"PR {pr}: depends on PR {d}, which is not earlier")

# ---- 2. PR numbers mentioned in prose
known = set(spec_deps) | {"01b"}
for p in docs:
    for n in re.findall(r"\bPRs? (\d\db?)\b", p.read_text()):
        if n not in known:
            problems.append(f"{p.name}: mentions PR {n}, which no table defines")

# ---- 3. Tool catalog and operation IDs
catalog_block = spec.split("### Tool catalog", 1)[1].split("### Errors and outcomes", 1)[0]
catalog, actions = {}, {}
for tool, cell, pr in re.findall(r"^\| `(mate_\w+)` \|[^|]+\|([^|]+)\| (\d\d) \|", catalog_block, re.M):
    catalog[tool] = pr
    actions[tool[len("mate_"):]] = set(re.findall(r"`(\w+)`", cell))
stated = re.search(r"fixed at (\d+) tools", catalog_block)
if not stated or int(stated.group(1)) != len(catalog):
    problems.append(f"catalog: states {stated and stated.group(1)} tools, table has {len(catalog)}")
for tool, pr in catalog.items():
    if pr not in spec_deps:
        problems.append(f"catalog: {tool} is owned by PR {pr}, which no table defines")

contract_block = spec.split("### Errors and outcomes", 1)[1].split("### Shared operation boundaries", 1)[0]
vocabulary = set(MCP_TERMS)
for acts in actions.values():
    vocabulary |= acts
vocabulary |= set(re.findall(r"^\| `(\w+)` \|", contract_block, re.M))          # error codes, outcomes
vocabulary |= set(re.findall(r"^\[?(\w+)\]? *=", contract_block, re.M))         # config keys
vocabulary |= set(re.findall(r"^\[(\w+)\]", contract_block, re.M))               # config tables
scopes_block = spec.split("### Scopes", 1)[1].split("###", 1)[0]
vocabulary |= set(re.findall(r"^\| `(\w+)` \|", scopes_block, re.M))                # scopes

op_ids = set(re.findall(r"`((?:mate_)?[a-z_]+\.[a-z_]+)`", "\n".join(p.read_text() for p in docs)))
op_ids |= set(re.findall(r'^"([a-z_]+\.[a-z_]+)" *=', spec, re.M))              # [confirm] keys
for op in sorted(op_ids):
    tool, act = op.split(".", 1)
    bare = tool[len("mate_"):] if tool.startswith("mate_") else tool
    if bare in actions and act not in actions[bare]:
        problems.append(f"operation {op}: {act} is not an action of mate_{bare}")
for p in docs:
    for name in set(re.findall(r"`(mate_[a-z_]+)`", p.read_text())):
        if name not in catalog and name != "mate_mcp":
            problems.append(f"{p.name}: uses {name}, which is not in the catalog")

# ---- 4. Mate names
checked = 0
for p in docs:
    for name in sorted(set(re.findall(r"`([A-Za-z_][\w./<>-]*)(?:\(\))?`", p.read_text()))):
        if name in vocabulary or name.startswith(("mate_", "feature/", "upstream/", "tag:", "autogroup")):
            continue
        if name.split(".")[0] in actions:          # an operation ID, checked above
            continue
        base = name.rstrip("/").split("/")[-1]
        if name.startswith(("text/", "application/", "image/")):    # MIME types
            continue
        if "/" in name or re.search(r"\.(py|md|sh|ya?ml|toml|db|json|txt)$", name):
            if "<" in name or name.startswith(("mcp/", "MATE_MCP_DIR", "docs/mcp")) or base in MCP_FILES:
                continue
            checked += 1
            if not ((repo / name.rstrip("/")).exists() or base in all_basenames):
                problems.append(f"{p.name}: file not found: {name}")
            continue
        if "-" in name:                             # HTTP headers and similar
            continue
        parts = name.split(".")
        if len(parts) == 1:
            if "_" not in name and not re.search(r"[a-z][A-Z]", name) and not name.isupper():
                continue                            # a plain word
            checked += 1
            if not occurs(name, all_code):
                problems.append(f"{p.name}: not found in Mate's code: {name}")
            continue
        checked += 1
        owner, member = parts[0], parts[-1]
        files = modules.get(owner) or class_files(owner)
        text = "\n".join(code_lines[f] for f in files) if files else all_code
        found = occurs(member, text, member=True) if files else (name in all_code)
        if not found:
            where = f"{owner}'s file" if files else "Mate's code"
            problems.append(f"{p.name}: {member} not found in {where}: {name}")


# ---- 5. Links
def anchors(path):
    return {re.sub(r"[^\w\- ]", "", line.lstrip("#").strip().lower()).replace(" ", "-")
            for line in open(path) if line.startswith("#")}


for p in docs:
    for url in re.findall(r"\]\(([^)]+)\)", p.read_text()):
        if url.startswith("http"):
            continue
        target, _, anchor = url.partition("#")
        full = os.path.normpath(os.path.join(p.parent, target)) if target else str(p)
        if not os.path.exists(full):
            problems.append(f"{p.name}: link target missing: {url}")
        elif anchor and full.endswith(".md") and anchor not in anchors(full):
            problems.append(f"{p.name}: anchor missing: {url}")

print(f"checked {len(spec_deps)} PRs, {len(catalog)} tools, {len(op_ids)} operation IDs, "
      f"{checked} Mate names, {len(docs)} docs")
print("\n".join(problems) if problems else "no problems")
sys.exit(1 if problems else 0)
