# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Deterministic architecture summaries for resolved, directed import graphs."""

from __future__ import annotations

import json
import re
import tomllib
from collections import Counter, defaultdict, deque
from collections.abc import Iterator, Mapping, Sequence
from fnmatch import fnmatchcase
from typing import Any

Edges = Sequence[Mapping[str, str]]
_MAX_CYCLES = 25


def _pairs(edges: Edges) -> set[tuple[str, str]]:
    return {
        (e["source"], e["target"]) for e in edges
        if e.get("source") and e.get("target") and e["source"] != e["target"]
    }


def _components(graph: dict[str, list[str]]) -> Iterator[set[str]]:
    """Iterative Tarjan traversal. A DFS frame retains the next unvisited edge."""
    indices: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    active: set[str] = set()

    def discover(node: str) -> tuple[str, Iterator[str]]:
        indices[node] = low[node] = len(indices)
        stack.append(node)
        active.add(node)
        return node, iter(graph.get(node, ()))

    for root in graph:
        if root in indices:
            continue
        frames = [discover(root)]
        while frames:
            node, neighbors = frames[-1]
            child = next(neighbors, None)
            if child is not None:
                if child not in indices:
                    frames.append(discover(child))
                elif child in active:
                    low[node] = min(low[node], indices[child])
                continue

            frames.pop()
            if frames:
                parent = frames[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == indices[node]:
                group = set()
                while node in active:
                    member = stack.pop()
                    active.remove(member)
                    group.add(member)
                if len(group) > 1:
                    yield group


def _canonical(path: Sequence[str]) -> tuple[str, ...]:
    nodes = list(path)
    if nodes and nodes[-1] == nodes[0]:
        nodes.pop()
    if len(nodes) < 2:
        return ()
    start = nodes.index(min(nodes))
    return tuple(nodes[start:] + nodes[:start + 1])


def _witness(graph: dict[str, list[str]], group: set[str], start: str,
             first_steps: list[str]) -> tuple[str, ...]:
    # An SCC's sorted members are not necessarily a path. One breadth-first
    # return path gives a shortest witness through the chosen entry, even in a clique.
    queue = deque(first_steps)
    previous = dict.fromkeys(first_steps, start)
    while queue:
        node = queue.popleft()
        for target in graph[node]:
            if target == start:
                path = [node]
                while path[-1] != start:
                    path.append(previous[path[-1]])
                return _canonical(path[::-1])
            if target in group and target not in previous:
                previous[target] = node
                queue.append(target)
    return ()


def _cycles(pairs: set[tuple[str, str]], limit: int,
            added: set[tuple[str, str]] | None = None) -> list[list[str]]:
    if limit <= 0:
        return []
    graph: dict[str, list[str]] = defaultdict(list)
    for source, target in sorted(pairs):
        graph[source].append(target)
    result = []
    for group in sorted(_components(graph), key=min):
        for source in sorted(group):
            first = [t for t in graph[source] if t in group and
                     (added is None or (source, t) in added)]
            if first:
                result.append(list(_witness(graph, group, source, first)))
                break
        if len(result) >= min(limit, _MAX_CYCLES):
            break
    return result


def detect_import_cycles(edges: Edges, *, max_cycles: int = 25) -> list[list[str]]:
    """Report one canonical directed witness per SCC, ignoring self references."""
    return _cycles(_pairs(edges), max_cycles)


def diff_new_cycles(base_cycles: Sequence[Sequence[str]],
                    head_cycles: Sequence[Sequence[str]]) -> list[list[str]]:
    """Ignore rotation and duplication, but preserve the direction of each path."""
    base = {_canonical(path) for path in base_cycles}
    head = {_canonical(path) for path in head_cycles}
    return [list(path) for path in sorted(head - base - {()})[:_MAX_CYCLES]]


def new_import_cycles(base_edges: Edges, head_edges: Edges, targets: set[str]) -> list[list[str]]:
    """Compare full snapshots before selecting witnesses, never two truncated reports."""
    head = _pairs(head_edges)
    added = {pair for pair in head - _pairs(base_edges) if pair[0] in targets}
    return _cycles(head, _MAX_CYCLES, added) if added else []


def detect_god_modules(by_file: Mapping[str, Mapping[str, Any]],
                       hotspots: Sequence[Mapping[str, Any]], *, limit: int = 10) -> list[dict[str, Any]]:
    """Intersect both fan deciles with repeated edits, large churn or heavy rework."""
    if not by_file or limit <= 0:
        return []
    rank = (len(by_file) - 1) // 10

    def threshold(key: str) -> int:
        values = sorted((int(m.get(key) or 0) for m in by_file.values()), reverse=True)
        return max(1, values[rank])

    fan_in = threshold("incoming_importers")
    fan_out = threshold("outgoing_imports")
    found = {}
    for hot in hotspots:
        path = hot.get("file") or hot.get("path")
        if path not in by_file:
            continue
        metrics = by_file[path]
        incoming = int(metrics.get("incoming_importers") or 0)
        outgoing = int(metrics.get("outgoing_imports") or 0)
        touches = int(hot.get("touches") or 0)
        changes = int(hot.get("changes") or hot.get("line_changes") or hot.get("churn") or 0)
        rework = float(hot.get("rework_14d_pct") or 0)
        if incoming < fan_in or outgoing < fan_out or (touches < 3 and changes < 100 and rework < 25):
            continue
        found[path] = {
            "file": path, "incoming_importers": incoming, "outgoing_imports": outgoing,
            "cyclomatic_complexity": int(metrics.get("cyclomatic_complexity") or 0),
            "touches": touches, "changes": changes, "rework_14d_pct": rework,
        }
    return sorted(found.values(), key=lambda m: (
        -m["incoming_importers"], -m["outgoing_imports"], -m["touches"], m["file"]
    ))[:limit]


def _workspace_members(name: str, text: str) -> list[str]:
    if name == "pnpm-workspace.yaml":
        members = []
        in_packages = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            if in_packages and line.startswith("-"):
                members.append(line[1:].strip().strip("'\""))
            elif not raw[0].isspace():
                in_packages = line.startswith("packages:")
                if in_packages and "[" in line:
                    members.extend(s.strip().strip("'\"") for s in line.partition("[")[2].rstrip("]").split(","))
        return members
    if name == "go.work":
        members = []
        block = False
        for raw in text.splitlines():
            line = raw.split("//", 1)[0].strip()
            if line == ")":
                block = False
            elif line.startswith("use ") or line.startswith("use\t"):
                path = line[3:].strip()
                block = path == "("
                if not block:
                    members.append(path.strip('"`'))
            elif line and block:
                members.append(line.strip('"`'))
        return members
    try:
        if name == "package.json":
            data = json.loads(text).get("workspaces", [])
            members = data.get("packages", []) if isinstance(data, dict) else data
            return members if isinstance(members, list) else []
        if name not in ("Cargo.toml", "pyproject.toml"):
            return []
        data = tomllib.loads(text)
        if name == "pyproject.toml":
            data = data.get("tool", {}).get("uv", {})
        workspace = data.get("workspace", {})
        members = workspace.get("members", [])
        exclude = workspace.get("exclude", [])
        if isinstance(members, list) and isinstance(exclude, list):
            return members + ["!" + item for item in exclude if isinstance(item, str)]
    except (ValueError, AttributeError, RecursionError):
        pass
    return []


def _package_roots(paths: Sequence[str], manifests: Mapping[str, str]) -> set[str]:
    roots: set[str] = set()
    for manifest, text in manifests.items():
        base, _, name = manifest.rpartition("/")
        prefix = base + "/" if base else ""
        patterns = _workspace_members(name, text)
        if not patterns:
            continue
        members, excluded = set(), set()
        for raw in patterns:
            if not isinstance(raw, str) or not raw or len(raw) > 256:
                continue
            pattern = raw.removeprefix("!").removeprefix("./").rstrip("/")
            parts = pattern.split("/")
            if any(p in ("", ".", "..") for p in parts):
                continue
            # Match whole directory segments, never a string prefix. Recursive
            # globs require a package marker to avoid treating src/ as a package.
            dest = excluded if raw.startswith("!") else members
            for path in paths:
                if not path.startswith(prefix):
                    continue
                segments = path[len(prefix):].split("/")
                if "**" in parts:
                    if segments[-1] not in {"package.json", "Cargo.toml", "go.mod", "pyproject.toml"}:
                        continue
                    from .risk_gate import glob_matches_path
                    directory = "/".join(segments[:-1])
                    if glob_matches_path(pattern, directory):
                        dest.add(prefix + directory)
                elif len(segments) > len(parts) and all(
                    fnmatchcase(seg, pat) for seg, pat in zip(segments, parts)
                ):
                    dest.add(prefix + "/".join(segments[:len(parts)]))
        roots.update(members - excluded)
    return roots


def build_monorepo_package_graph(file_paths: Sequence[str], edges: Edges,
                                 workspace_manifests: Mapping[str, str]) -> dict[str, Any]:
    """Aggregate unique file imports under their deepest declared workspace roots."""
    roots = _package_roots(file_paths, workspace_manifests)
    owners = {}
    if roots:
        for path in file_paths:
            parent = path.rpartition("/")[0]
            while parent and parent not in roots:
                parent = parent.rpartition("/")[0]
            if parent:
                owners[path] = parent
    counts = Counter(
        (owners[a], owners[b]) for a, b in _pairs(edges)
        if a in owners and b in owners and owners[a] != owners[b]
    )
    links = [{"source": a, "target": b, "count": n} for (a, b), n in sorted(counts.items())]
    return {"nodes": sorted(roots), "edges": links, "cycles": detect_import_cycles(links)}


def render_architecture_mermaid(package_graph: Mapping[str, Any], cycles: Sequence[Sequence[str]],
                                 *, max_nodes: int = 30) -> str:
    """Use generated IDs and plain labels so paths cannot introduce Mermaid directives."""
    highlighted = {(a, b) for cycle in cycles for a, b in zip(cycle, cycle[1:])}
    cyclic = {node for pair in highlighted for node in pair}
    nodes = sorted(set(package_graph.get("nodes", ())), key=lambda n: (n not in cyclic, n))
    ids = {node: f"n{i}" for i, node in enumerate(nodes[:max(0, min(30, max_nodes))])}
    lines = ["flowchart LR"]
    for node, ident in ids.items():
        label = re.sub(r"[^\w./ @+-]", "_", node[:120])
        lines.append(f'  {ident}["{label}"]')
    marked = []
    count = 0
    for a, b in sorted(_pairs(package_graph.get("edges", ()))):
        if a in ids and b in ids:
            lines.append(f"  {ids[a]} --> {ids[b]}")
            if (a, b) in highlighted:
                marked.append(str(count))
            count += 1
    if marked:
        lines.append(f"  linkStyle {','.join(marked)} stroke:#c2410c,stroke-width:3px")
    return "\n".join(lines)
