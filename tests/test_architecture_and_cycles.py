# Copyright (c) 2026 Ameya Sanjay Chopade
# SPDX-License-Identifier: LicenseRef-Apache-2.0-with-Commons-Clause
"""Architecture analysis and opt-in import policy on repository snapshots."""

import pytest

from gitlytics.intelligence import risk_gate


def edge(source, target):
    return {"source": source, "target": target}


def test_deep_graph_and_directed_canonical_cycles():
    from gitlytics.intelligence.architecture import detect_import_cycles, diff_new_cycles

    chain = [edge(str(i), str(i + 1)) for i in range(2500)]
    assert detect_import_cycles(chain + [edge("1", "1")]) == []
    assert len(detect_import_cycles(chain + [edge("2500", "0")])[0]) == 2502
    triangle = [edge("b.py", "c.py"), edge("c.py", "a.py"), edge("a.py", "b.py")]
    cycles = detect_import_cycles(triangle + triangle)
    assert cycles == [["a.py", "b.py", "c.py", "a.py"]]
    base = [["c.py", "a.py", "b.py", "c.py"]]
    assert diff_new_cycles(base, cycles) == []
    reverse = ["a.py", "c.py", "b.py", "a.py"]
    assert diff_new_cycles(base, cycles + [reverse]) == [reverse]


def test_dense_graph_has_one_short_witness_per_component_and_hard_cap():
    from gitlytics.intelligence.architecture import detect_import_cycles

    dense = [edge(a, b) for a in "abcdefghijklmno" for b in "abcdefghijklmno"]
    assert detect_import_cycles(dense) == [["a", "b", "a"]]
    pairs = [edge(f"{i}{a}", f"{i}{b}") for i in range(40) for a, b in ("ab", "ba")]
    assert len(detect_import_cycles(pairs, max_cycles=100)) == 25
    assert detect_import_cycles(pairs, max_cycles=2) == detect_import_cycles(pairs[::-1])[:2]
    assert detect_import_cycles(pairs, max_cycles=0) == []


@pytest.mark.parametrize(("manifest", "text"), [
    ("pnpm-workspace.yaml", "packages:\n  - 'packages/*'\n  - '!packages/skip'\n"),
    ("package.json", '{"workspaces":{"packages":["packages/*","!packages/skip"]}}'),
    ("Cargo.toml", '[workspace]\nmembers = ["packages/*"]\nexclude = ["packages/skip"]'),
    ("go.work", "go 1.22\nuse (\n ./packages/web\n ./packages/core // internal\n)\n"),
    ("pyproject.toml", '[tool.uv.workspace]\nmembers=["packages/web", "packages/core"]'),
])
def test_workspace_boundaries_are_scoped_and_count_distinct_directed_imports(manifest, text):
    from gitlytics.intelligence.architecture import build_monorepo_package_graph

    paths = ["packages/" + name + "/src/index.ts" for name in ("web", "core", "skip")]
    web, core, skip = paths
    other = "packages/web/other.ts"
    edges = [edge(web, core), edge(web, core), edge(other, core), edge(core, web),
             edge(web, other), edge(skip, web), edge("packages2/core/a.ts", web)]
    graph = build_monorepo_package_graph(paths + [other, "packages2/core/a.ts"], edges, {manifest: text})
    assert graph["nodes"] == ["packages/core", "packages/web"]
    assert graph["edges"] == [
        {"source": "packages/core", "target": "packages/web", "count": 1},
        {"source": "packages/web", "target": "packages/core", "count": 2},
    ]
    assert graph["cycles"] == [["packages/core", "packages/web", "packages/core"]]


def test_no_implicit_package_boundaries_and_longest_explicit_member_wins():
    from gitlytics.intelligence.architecture import build_monorepo_package_graph

    paths = ["lib/a.py", "lib/plugin/x.py", "library/b.py", "src/a.py"]
    edges = [edge(path, paths[0]) for path in paths[1:]]
    graph = build_monorepo_package_graph(paths, edges, {"package.json": "{}", "Cargo.toml": "["})
    assert graph["nodes"] == []
    graph = build_monorepo_package_graph(
        paths, edges, {"package.json": '{"workspaces":["lib","lib/plugin"]}'}
    )
    assert graph["edges"] == [{"source": "lib/plugin", "target": "lib", "count": 1}]


def test_mermaid_sanitizes_labels_highlights_cycles_and_limits_nodes():
    from gitlytics.intelligence.architecture import render_architecture_mermaid

    nodes = ['a"]\nclick X <script>', "b", *[f"c{i}" for i in range(50)]]
    graph = {"nodes": nodes, "edges": [edge(nodes[0], node) for node in nodes[1:]]}
    chart = render_architecture_mermaid(graph, [[nodes[0], "b", nodes[0]]])
    assert chart.startswith("flowchart LR\n")
    assert chart.count('["') == 30
    assert "linkStyle" in chart and "<script>" not in chart and "\nclick" not in chart
    assert chart == render_architecture_mermaid(
        {"nodes": nodes[::-1], "edges": graph["edges"][::-1]}, [[nodes[0], "b", nodes[0]]]
    )


def test_god_modules_need_both_top_deciles_and_churn_evidence():
    from gitlytics.intelligence.architecture import detect_god_modules

    files = {str(i): {"incoming_importers": i, "outgoing_imports": i} for i in range(30)}
    files["29"]["outgoing_imports"] = 1
    hot = [{"file": "29", "touches": 100}, {"file": "28", "rework_14d_pct": 50},
           {"file": "9", "touches": 200}]
    assert [m["file"] for m in detect_god_modules(files, hot)] == ["28"]


def gate(targets, **kwargs):
    return risk_gate.evaluate_change_risk(
        targets, hotspots=[], coupling_pairs=[], ownership={}, **kwargs
    ).to_dict()


def test_gate_requires_opt_in_and_known_baseline_and_detects_new_edge_in_existing_scc():
    base = [edge("a", "b"), edge("b", "a"), edge("b", "c"), edge("c", "a")]
    head = base + [edge("c", "b")]
    assert gate(["c"], import_edges=head, base_import_edges=base)["new_cycles"] == []
    assert gate(["c"], import_edges=head, deny_new_cycles=True)["risk_level"] == "low"
    options = dict(deny_new_cycles=True, import_edges=head, base_import_edges=base)
    assert gate(["unrelated"], **options)["risk_level"] == "low"
    result = gate(["c"], **options)
    assert result["new_cycles"] == [["b", "c", "b"]]
    assert result["risk_level"] == "high"
    assert result["matched_rules"][0]["id"] == "deny_new_cycles"
    assert gate(["c"], **{**options, "base_import_edges": head})["new_cycles"] == []


@pytest.mark.parametrize("rule", [
    '\n  - from: "ui/*"\n    to: "db/*"',
    ' [{from: "ui/*", to: "db/*"}]',
])
def test_gate_config_combines_legacy_rules_and_directed_import_policy(tmp_path, rule):
    text = f"""rules:
  - id: legacy
    pattern: docs/*
deny_new_cycles: true
forbidden_imports:{rule}
"""
    (tmp_path / ".gitlytics.yml").write_text(text, encoding="utf-8")
    options = risk_gate.load_local_repo_config(tmp_path)
    assert options == risk_gate.parse_repo_config(text)
    assert options["repo_rules"] == risk_gate.load_local_repo_rules(tmp_path)
    assert options["deny_new_cycles"] is True
    edges = [edge("ui/a", "db/b"), edge("db/b", "ui/a")]
    result = gate(["ui/a"], import_edges=edges, **options)
    assert result["risk_level"] == "high"
    assert result["matched_rules"][0]["id"] == "forbidden_imports"
    assert result["matched_rules"][0]["matched_files"] == ["ui/a"]
    assert gate(["db/b"], import_edges=edges, **options)["risk_level"] == "low"
    assert gate(["docs/a"], **options)["matched_rules"][0]["id"] == "legacy"
    assert not risk_gate.parse_repo_config("deny_new_cycles: false")["deny_new_cycles"]
