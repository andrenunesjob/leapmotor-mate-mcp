"""Check the MCP planning docs against each other and against Mate's source.

Usage: python3 mcp/scripts/check_docs.py <repo root>

Checks:
1. Every PR in the spec's phase tables matches its phase plan (branch and dependencies),
   and no PR depends on a later one.
2. Every PR number mentioned in the docs exists.
3. The tool catalog has as many tools as it says, every tool's PR exists, and every
   `mate_*` name used anywhere in the docs is in the catalog.
4. Every backticked code symbol that the MCP does not define itself exists in Mate's source.
5. Every relative link and anchor resolves.
Exits 1 when any check fails.
"""
import os
import pathlib
import re
import subprocess
import sys

repo = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
spec_path = repo / "docs/mcp/DEVELOPMENT-SPEC.md"
phases = sorted((repo / "docs/mcp/phases").glob("*.md"))
docs = [repo / "AGENTS.md", spec_path, *phases]
spec = spec_path.read_text()
problems = []

# 1. Dependency tables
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

# 2. PR numbers mentioned in prose
known = set(spec_deps) | {"01b"}
for p in docs:
    for n in re.findall(r"\bPRs? (\d\db?)\b", p.read_text()):
        if n not in known:
            problems.append(f"{p.name}: mentions PR {n}, which no table defines")

# 3. Tool catalog
catalog_block = spec.split("### Tool catalog", 1)[1].split("### Errors and outcomes", 1)[0]
catalog = {m[0]: m[1] for m in re.findall(r"^\| `(mate_\w+)` \|[^|]+\|[^|]+\| (\d\d) \|", catalog_block, re.M)}
stated = re.search(r"fixed at (\d+) tools", catalog_block)
if not stated or int(stated.group(1)) != len(catalog):
    problems.append(f"catalog: states {stated and stated.group(1)} tools, table has {len(catalog)}")
for tool, pr in catalog.items():
    if pr not in spec_deps:
        problems.append(f"catalog: {tool} is owned by PR {pr}, which no table defines")
for p in docs:
    for name in set(re.findall(r"`(mate_[a-z_]+)`", p.read_text())):
        if name not in catalog and name not in ("mate_mcp",) and not name.endswith("_"):
            problems.append(f"{p.name}: uses {name}, which is not in the catalog")

# 4. Code symbols. Terms the MCP defines itself are taken from the spec's contract sections.
defined_block = spec.split("### Tool catalog", 1)[1].split("## Access and confirmation", 1)[0]
defined = set(re.findall(r"`([\w.]+)`", defined_block)) | set(re.findall(r"^(\w+) =", defined_block, re.M))
defined |= {"agent_id", "request_id", "vehicle_id", "as_of", "next_cursor", "confirmation_token",
            "dry_run", "retry_in", "isError", "readOnlyHint", "destructiveHint", "openWorldHint",
            "structuredContent", "outputSchema", "MATE_MCP_DIR", "check_after_seconds"}
skip = re.compile(r"^(mate_|mcp|tag:|autogroup|CF-|Cf-|feature/|upstream/|tcp:|https?:)")
roots = " ".join(str(repo / d) for d in ("web", "poller", "tests", "run.sh", "Dockerfile"))
symbols = set()
for p in docs:
    for s in re.findall(r"`([A-Za-z_][\w.]*)(?:\(\))?`", p.read_text()):
        if skip.search(s) or s in defined or s.split(".")[-1] in defined:
            continue
        if "_" in s or "." in s:  # identifiers and dotted paths, not plain words
            symbols.add(s)
for s in sorted(symbols):
    leaf = s.split(".")[-1]
    if subprocess.run(["grep", "-rqw", "--", leaf, *roots.split()]).returncode != 0:
        problems.append(f"symbol not found in Mate source: {s}")


# 5. Links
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

print(f"checked {len(spec_deps)} PRs, {len(catalog)} tools, {len(symbols)} code symbols, {len(docs)} docs")
print("\n".join(problems) if problems else "no problems")
sys.exit(1 if problems else 0)
