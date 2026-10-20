from __future__ import annotations

import importlib.util
import json
import random
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "report.py"

spec = importlib.util.spec_from_file_location("maintenance_report", SCRIPT)
assert spec is not None and spec.loader is not None
report = importlib.util.module_from_spec(spec)
sys.modules["maintenance_report"] = report
spec.loader.exec_module(report)

GIB = 1024**3
ALL_SCOPES = ["appdata", "app-residue", "docker", "report", "worktrees", "branches", "optimize"]


def make(cid="c1", **overrides):
    base = {
        "id": cid,
        "path": f"C:\\Caches\\{cid}",
        "kind": "cache",
        "rule": "catalog:cache-example",
        "signals": ["idle-30d", "no-owner-process"],
        "vetoes": [],
        "last_write": "2026-01-01T00:00:00Z",
        "allocated_bytes": GIB,
        "logical_bytes": GIB,
        "reversibility": "regenerable",
        "batch": "b1",
        "status": "candidate",
        "user_decision": None,
        "evidence_state": "ok",
        "result": None,
    }
    base.update(overrides)
    return base


def meas(**overrides):
    base = {"admin": True, "docker_available": True, "scopes_run": ALL_SCOPES}
    base.update(overrides)
    return base


def build(candidates, excluded=None, previous=None, measurements=None):
    return report.build_report(
        candidates, excluded or [], previous, measurements if measurements is not None else meas()
    )


def by_id(data, cid):
    return next(row for row in data["candidates"] if row["id"] == cid)


def test_candidate_row_carries_every_audit_field():
    markdown, data = build([make()])
    row = by_id(data, "c1")
    for field in (
        "id",
        "path",
        "kind",
        "rule",
        "signals",
        "vetoes",
        "last_write",
        "allocated_bytes",
        "logical_bytes",
        "reversibility",
        "batch",
        "status",
        "user_decision",
        "evidence_state",
        "result",
        "eligible",
    ):
        assert field in row
    assert row["eligible"] is True
    assert markdown.count("`C:\\Caches\\c1`") == 1
    assert "catalog:cache-example" in markdown


def test_one_markdown_row_per_candidate():
    candidates = [make(f"c{i}") for i in range(5)]
    markdown, _ = build(candidates)
    section = markdown.split("## Candidatos", 1)[1].split("## Pendências", 1)[0]
    rows = [line for line in section.splitlines() if line.startswith("| c")]
    assert len(rows) == 5


def test_irrecoverable_is_listed_but_never_eligible():
    markdown, data = build([make("irr", reversibility="irrecoverable", user_decision="approved")])
    row = by_id(data, "irr")
    assert row["reversibility"] == "irrecoverable"
    assert row["eligible"] is False
    assert any("irrecoverable" in blocker for blocker in row["blockers"])
    assert "`C:\\Caches\\irr`" in markdown
    assert data["units"][0]["recoverable_bytes"] == 0


def test_invalid_reversibility_falls_back_to_irrecoverable():
    _, data = build([make("bad", reversibility="whatever")])
    assert by_id(data, "bad")["reversibility"] == "irrecoverable"
    assert by_id(data, "bad")["eligible"] is False
    assert any("invalid reversibility" in warning for warning in data["warnings"])


def test_approved_with_unknown_evidence_is_blocked_until_evidence_closes():
    _, data = build([make("a", user_decision="approved", evidence_state="unknown", status="review")])
    row = by_id(data, "a")
    assert row["status"] == "approved_blocked_by_evidence"
    assert row["user_decision"] == "approved"
    assert row["evidence_state"] == "unknown"
    assert row["eligible"] is False
    assert "a" in data["pending"]
    _, closed = build([make("a", user_decision="approved", evidence_state="ok", status="review")])
    assert by_id(closed, "a")["status"] == "approved"
    assert by_id(closed, "a")["eligible"] is True


def test_user_decision_and_evidence_are_separate_states():
    markdown, data = build([make("a", user_decision="approved", evidence_state="unknown")])
    row = by_id(data, "a")
    assert (row["user_decision"], row["evidence_state"]) == ("approved", "unknown")
    assert "Decisão do usuário" in markdown and "Evidência técnica" in markdown
    assert "approved_blocked_by_evidence" in markdown


def test_status_approved_without_user_decision_is_downgraded():
    _, data = build([make("a", status="approved", user_decision=None)])
    assert by_id(data, "a")["status"] == "decision"
    assert by_id(data, "a")["eligible"] is False


def test_unknown_evidence_without_decision_is_unknown_and_pending():
    _, data = build([make("a", evidence_state="unknown")])
    assert by_id(data, "a")["status"] == "unknown"
    assert "a" in data["pending"]


def test_kept_decision_is_retained_and_not_eligible():
    _, data = build([make("a", user_decision="kept")])
    assert by_id(data, "a")["status"] == "retained"
    assert by_id(data, "a")["eligible"] is False


def test_fired_veto_blocks_eligibility():
    _, data = build([make("a", vetoes=["owner-running"])])
    assert by_id(data, "a")["eligible"] is False


def test_duplicate_and_malformed_candidates_are_rejected():
    with pytest.raises(ValueError):
        build([make("a"), make("a")])
    with pytest.raises(ValueError):
        build([{"path": "C:\\x"}])
    with pytest.raises(ValueError):
        build(["not a dict"])


def test_diff_lists_new_removed_and_changed():
    _, previous = build([make("keep"), make("gone"), make("moves", allocated_bytes=GIB)])
    _, data = build(
        [
            make("keep"),
            make("moves", allocated_bytes=2 * GIB, user_decision="approved"),
            make("fresh"),
        ],
        previous=previous,
    )
    diff = data["diff"]
    assert diff["new"] == ["fresh"]
    assert diff["removed"] == ["gone"]
    assert [item["id"] for item in diff["changed"]] == ["moves"]
    fields = diff["changed"][0]["fields"]
    assert fields["allocated_bytes"] == {"before": GIB, "after": 2 * GIB}
    assert fields["user_decision"] == {"before": None, "after": "approved"}
    assert "keep" not in [item["id"] for item in diff["changed"]]


def test_diff_accepts_a_plain_candidate_list_and_reports_none_without_previous():
    _, previous = build([make("a")])
    _, with_list = build([make("a")], previous=previous["candidates"])
    assert with_list["diff"] == {"new": [], "removed": [], "changed": []}
    markdown, without = build([make("a")])
    assert without["diff"] is None
    assert "Sem relatório anterior" in markdown
    with pytest.raises(ValueError):
        build([make("a")], previous={"candidates": "nope"})


def test_diff_markdown_names_the_changes():
    _, previous = build([make("gone"), make("moves")])
    markdown, _ = build([make("moves", batch="b2"), make("fresh")], previous=previous)
    section = markdown.split("## Diferenças contra o relatório anterior", 1)[1]
    assert "- novo: fresh" in section
    assert "- removido: gone" in section
    assert "- mudado: moves: batch: b1 para b2" in section


def deleted_candidate(cid, size, **overrides):
    return make(cid, allocated_bytes=size, result="deleted", **overrides)


def test_contaminated_alert_when_free_space_diverges():
    markdown, data = build(
        [deleted_candidate("a", 10 * GIB)],
        measurements=meas(free_before={"C": 100 * GIB}, free_after={"C": 103 * GIB}),
    )
    unit = data["units"][0]
    assert unit["contaminated"] is True
    assert unit["deleted_bytes"] == 10 * GIB
    assert unit["free_delta"] == 3 * GIB
    assert any(alert.startswith("contaminated:") for alert in data["alerts"])
    assert "ALERTA contaminated" in markdown


def test_no_alert_within_tolerance_and_tolerance_is_configurable():
    candidates = [deleted_candidate("a", 10 * GIB)]
    _, within = build(candidates, measurements=meas(free_before={"C": 100 * GIB}, free_after={"C": 110 * GIB}))
    assert within["units"][0]["contaminated"] is False
    assert within["alerts"] == []
    near = meas(free_before={"C": 100 * GIB}, free_after={"C": 100 * GIB + 19 * GIB // 2})
    _, default_tolerance = build(candidates, measurements=near)
    assert default_tolerance["units"][0]["contaminated"] is False
    tight = meas(
        free_before={"C": 100 * GIB},
        free_after={"C": 100 * GIB + 19 * GIB // 2},
        tolerance_percent=1,
        tolerance_bytes=0,
    )
    _, strict = build(candidates, measurements=tight)
    assert strict["units"][0]["contaminated"] is True


def test_contamination_detects_space_lost_with_nothing_deleted():
    _, data = build([make("a")], measurements=meas(free_before={"C": 100 * GIB}, free_after={"C": 90 * GIB}))
    assert data["units"][0]["contaminated"] is True


def test_written_bytes_are_discounted_from_the_expected_gain():
    candidates = [deleted_candidate("a", 10 * GIB, reversibility="quarantine")]
    _, data = build(
        candidates,
        measurements=meas(free_before={"C": 100 * GIB}, free_after={"C": 100 * GIB}, written_bytes={"C": 10 * GIB}),
    )
    assert data["units"][0]["contaminated"] is False


def test_contamination_not_evaluated_without_both_measurements_or_with_unknown_size():
    _, data = build([deleted_candidate("a", GIB)], measurements=meas(free_before={"C": GIB}))
    assert data["units"][0]["contaminated"] is None
    _, unknown = build(
        [deleted_candidate("a", None)],
        measurements=meas(free_before={"C": GIB}, free_after={"C": 5 * GIB}),
    )
    assert unknown["units"][0]["contaminated"] is None
    assert any("not evaluable" in warning for warning in unknown["warnings"])


def test_cloud_item_is_logical_only_with_zero_recoverable():
    markdown, data = build(
        [
            make(
                "cloud",
                path="C:\\Users\\<user>\\OneDrive\\Archive\\old",
                allocated_bytes=5 * GIB,
                logical_bytes=5 * GIB,
            ),
            make("flag", path="C:\\Sync\\folder", cloud=True, allocated_bytes=2 * GIB, logical_bytes=2 * GIB),
            make("local", allocated_bytes=GIB),
        ]
    )
    cloud = by_id(data, "cloud")
    assert cloud["cloud"] is True
    assert cloud["allocated_bytes"] == 0
    assert cloud["logical_bytes"] == 5 * GIB
    assert by_id(data, "flag")["cloud"] is True
    unit = data["units"][0]
    assert unit["cloud_logical_bytes"] == 7 * GIB
    assert unit["cloud_recoverable_bytes"] == 0
    assert unit["recoverable_bytes"] == GIB
    assert unit["allocated_bytes"] == GIB
    assert "nuvem, só lógico" in markdown


def test_cloud_roots_from_measurements_mark_items_as_cloud():
    _, data = build([make("a", path="C:\\Mirror\\docs\\a")], measurements=meas(cloud_roots=["C:/Mirror"]))
    assert by_id(data, "a")["cloud"] is True


def test_deleted_cloud_items_do_not_count_as_freed_space():
    _, data = build(
        [make("cloud", path="C:\\OneDrive\\x", allocated_bytes=9 * GIB, result="deleted")],
        measurements=meas(free_before={"C": 50 * GIB}, free_after={"C": 50 * GIB}),
    )
    assert data["units"][0]["deleted_bytes"] == 0
    assert data["units"][0]["contaminated"] is False


def test_coverage_matrix_without_docker_or_admin():
    markdown, data = build(
        [make("img", kind="docker-image", allocated_bytes=3 * GIB), make("opt", kind="optimize-volume")],
        measurements={"admin": False, "docker_available": False, "scopes_run": ALL_SCOPES},
    )
    states = {entry["scope"]: entry for entry in data["coverage"]}
    assert [entry["scope"] for entry in data["coverage"]] == ALL_SCOPES
    assert states["docker"]["state"] == "not covered"
    assert states["docker"]["reason"] == "Docker unavailable"
    assert states["optimize"]["state"] == "not covered"
    assert states["optimize"]["reason"] == "administrator rights missing"
    assert states["report"]["state"] == "covered"
    assert states["appdata"]["state"] == "covered"
    assert by_id(data, "img")["evidence_state"] == "unknown"
    assert by_id(data, "img")["eligible"] is False
    assert by_id(data, "opt")["eligible"] is False
    assert data["docker"]["state"] == "not covered"
    assert "Docker não coberto" in markdown


def test_coverage_matrix_with_everything_available():
    _, data = build([make("a")])
    assert {entry["state"] for entry in data["coverage"]} == {"covered"}


def test_absence_of_execution_is_not_coverage():
    _, data = build([], measurements={"admin": True, "docker_available": True, "scopes_run": ["appdata"]})
    states = {entry["scope"]: entry["state"] for entry in data["coverage"]}
    assert states["appdata"] == "covered"
    assert states["report"] == "covered"
    for scope in ("app-residue", "docker", "worktrees", "branches", "optimize"):
        assert states[scope] == "not covered"
    _, nothing = report.build_report([], [], None, None)
    assert {e["scope"]: e["state"] for e in nothing["coverage"]}["appdata"] == "not covered"


def test_partial_collector_forces_unknown_and_not_covered():
    _, data = build([make("a")], measurements=meas(partial_scopes=["appdata"]))
    assert by_id(data, "a")["evidence_state"] == "unknown"
    assert {e["scope"]: e["state"] for e in data["coverage"]}["appdata"] == "not covered"


def test_scope_aliases_are_canonicalised():
    _, data = build(
        [make("a")],
        measurements={"admin": True, "docker_available": True, "scopes_run": ["residue", "Worktree", "bogus"]},
    )
    states = {e["scope"]: e["state"] for e in data["coverage"]}
    assert states["app-residue"] == "covered"
    assert states["worktrees"] == "covered"
    assert any("bogus" in warning for warning in data["warnings"])


def test_admin_only_areas_are_not_covered_without_admin():
    _, data = build([], measurements=meas(admin=False, admin_areas=["system-update-cache"]))
    assert data["admin_areas"] == [
        {"area": "system-update-cache", "state": "not covered", "reason": "administrator rights missing"}
    ]
    _, with_admin = build([], measurements=meas(admin_areas=["system-update-cache"], covered_areas=[]))
    assert with_admin["admin_areas"][0]["state"] == "not covered"
    _, measured = build(
        [], measurements=meas(admin_areas=["system-update-cache"], covered_areas=["system-update-cache"])
    )
    assert measured["admin_areas"][0]["state"] == "covered"


def test_units_come_from_the_data():
    _, data = build(
        [
            make("a", allocated_bytes=GIB),
            make("b", path="vol2/data/b", unit="vol2", allocated_bytes=2 * GIB),
            make("c", path="/mnt/other/c", allocated_bytes=3 * GIB),
        ]
    )
    summary = {unit["unit"]: unit for unit in data["units"]}
    assert set(summary) == {"C", "vol2", "unknown"}
    assert summary["C"]["allocated_bytes"] == GIB
    assert summary["vol2"]["allocated_bytes"] == 2 * GIB
    assert summary["unknown"]["candidates"] == 1


def test_excluded_appendix_lists_each_reason():
    markdown, data = build(
        [make("a")],
        excluded=[
            {"path": "C:\\Programs\\App", "reason": "installed owner"},
            {"id": "x", "path": "C:\\Saves\\game", "reason": "save game"},
            {"path": "C:\\NoReason"},
        ],
    )
    assert [e["reason"] for e in data["excluded"]] == ["unspecified", "installed owner", "save game"]
    section = markdown.split("## Apêndice: excluídos", 1)[1].split("## Diferenças", 1)[0]
    assert "installed owner" in section and "save game" in section
    assert any("missing reason" in warning for warning in data["warnings"])
    with pytest.raises(ValueError):
        build([make("a")], excluded=[{"reason": "no path"}])


def test_secret_shaped_paths_are_never_listed_or_eligible():
    markdown, data = build(
        [make("s", path="C:\\Profile\\.ssh\\id_example"), make("k", path="C:\\Profile\\keys\\server.pem")],
        excluded=[{"path": "C:\\Profile\\.aws\\credentials", "reason": "secret"}],
    )
    assert ".ssh" not in markdown and ".aws" not in markdown and "server.pem" not in markdown
    assert by_id(data, "s")["eligible"] is False
    assert by_id(data, "k")["path"] == report.REDACTED_PATH


def test_table_cells_are_escaped():
    markdown, _ = build([make("a", rule="x | y\nz", path="C:\\a|b`c")])
    assert "x \\| y z" in markdown
    assert "`C:\\a\\|b'c`" in markdown


def test_output_is_deterministic_regardless_of_input_order():
    candidates = [make(f"c{i}", path=f"C:\\Caches\\item{i % 3}", allocated_bytes=i * GIB) for i in range(8)]
    excluded = [{"path": f"C:\\Keep\\{i}", "reason": "r"} for i in range(4)]
    first = report.build_report(candidates, excluded, None, meas())
    shuffled_candidates = candidates[:]
    shuffled_excluded = excluded[:]
    random.Random(7).shuffle(shuffled_candidates)
    random.Random(8).shuffle(shuffled_excluded)
    second = report.build_report(shuffled_candidates, shuffled_excluded, None, meas())
    assert first[0] == second[0]
    assert report.to_json(first[1]) == report.to_json(second[1])
    third = report.build_report(candidates, excluded, None, meas())
    assert report.to_json(first[1]) == report.to_json(third[1])


def test_header_records_the_four_hashes():
    hashes = {"code": "a" * 64, "catalog": "b" * 64, "config": "c" * 64, "criteria": "d" * 64}
    markdown, data = build([make("a")], measurements=meas(hashes=hashes, generated_at="2026-01-02T03:04:05Z"))
    assert data["header"]["hashes"] == hashes
    for value in hashes.values():
        assert value in markdown
    assert "2026-01-02T03:04:05Z" in markdown
    assert "not provided" in build([make("a")])[0]


def test_hash_files_is_content_based_and_location_independent(tmp_path):
    first, second = tmp_path / "one", tmp_path / "two"
    for folder in (first, second):
        (folder / "sub").mkdir(parents=True)
        (folder / "a.py").write_text("print(1)\n", encoding="utf-8")
        (folder / "sub" / "b.json").write_text("{}", encoding="utf-8")
    assert report.hash_files([first]) == report.hash_files([second])
    (second / "a.py").write_text("print(2)\n", encoding="utf-8")
    assert report.hash_files([first]) != report.hash_files([second])
    with pytest.raises(ValueError):
        report.hash_files([tmp_path / "missing"])


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def snapshot(root):
    return {
        str(path.relative_to(root)): (path.stat().st_size, path.read_bytes() if path.is_file() else None)
        for path in sorted(root.rglob("*"))
    }


def run_cli(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, check=False)


def test_cli_writes_only_inside_out_dir(tmp_path):
    inputs = tmp_path / "inputs"
    targets = tmp_path / "targets"
    out_dir = tmp_path / "out" / "nested"
    inputs.mkdir()
    (targets / "cache").mkdir(parents=True)
    (targets / "cache" / "canary.txt").write_text("canary", encoding="utf-8")
    candidates = write_json(inputs / "c.json", [make("a", path=str(targets / "cache"))])
    excluded = write_json(inputs / "e.json", [{"path": str(targets / "keep"), "reason": "owner"}])
    measurements = write_json(inputs / "m.json", meas())
    before_targets = snapshot(targets)
    before_inputs = snapshot(inputs)
    result = run_cli(
        "--candidates",
        candidates,
        "--excluded",
        excluded,
        "--measurements",
        measurements,
        "--out-dir",
        out_dir,
    )
    assert result.returncode == 0, result.stderr
    assert snapshot(targets) == before_targets
    assert snapshot(inputs) == before_inputs
    assert sorted(path.name for path in out_dir.iterdir()) == ["report.json", "report.md"]
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == ["nested"]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["inputs", "out", "targets"]
    data = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
    assert [row["id"] for row in data["candidates"]] == ["a"]
    assert data["header"]["hashes"]["code"]
    assert (out_dir / "report.md").read_text(encoding="utf-8").startswith("# Relatório de manutenção")


def test_cli_refuses_out_dir_overlapping_a_target(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    candidates = write_json(tmp_path / "c.json", [make("a", path=str(target))])
    excluded = write_json(tmp_path / "e.json", [])
    inside = run_cli("--candidates", candidates, "--excluded", excluded, "--out-dir", target / "reports")
    assert inside.returncode == 2
    assert "overlaps" in inside.stderr
    assert not (target / "reports").exists()
    parent = run_cli("--candidates", candidates, "--excluded", excluded, "--out-dir", tmp_path)
    assert parent.returncode == 2
    assert not (tmp_path / "report.md").exists()


def test_cli_refuses_out_dir_overlapping_an_excluded_path(tmp_path):
    kept = tmp_path / "kept"
    kept.mkdir()
    candidates = write_json(tmp_path / "c.json", [make("a")])
    excluded = write_json(tmp_path / "e.json", [{"path": str(kept), "reason": "owner"}])
    result = run_cli("--candidates", candidates, "--excluded", excluded, "--out-dir", kept / "r")
    assert result.returncode == 2
    assert not (kept / "r").exists()


def test_cli_refuses_out_dir_inside_a_git_work_tree(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    candidates = write_json(tmp_path / "c.json", [make("a")])
    excluded = write_json(tmp_path / "e.json", [])
    result = run_cli("--candidates", candidates, "--excluded", excluded, "--out-dir", repo / "out")
    assert result.returncode == 2
    assert "git work tree" in result.stderr
    assert not (repo / "out").exists()


def test_cli_diffs_against_a_previous_json_report(tmp_path):
    candidates = write_json(tmp_path / "c.json", [make("a"), make("b")])
    excluded = write_json(tmp_path / "e.json", [])
    out_one, out_two = tmp_path / "out1", tmp_path / "out2"
    assert run_cli("--candidates", candidates, "--excluded", excluded, "--out-dir", out_one).returncode == 0
    newer = write_json(tmp_path / "c2.json", [make("b", batch="b9"), make("c")])
    result = run_cli(
        "--candidates", newer, "--excluded", excluded, "--previous", out_one / "report.json", "--out-dir", out_two
    )
    assert result.returncode == 0, result.stderr
    diff = json.loads((out_two / "report.json").read_text(encoding="utf-8"))["diff"]
    assert (diff["new"], diff["removed"], [item["id"] for item in diff["changed"]]) == (["c"], ["a"], ["b"])


def test_cli_is_deterministic_across_runs(tmp_path):
    candidates = write_json(tmp_path / "c.json", [make(f"c{i}") for i in range(4)])
    excluded = write_json(tmp_path / "e.json", [{"path": "C:\\Keep", "reason": "r"}])
    outputs = []
    for name in ("one", "two"):
        out_dir = tmp_path / name
        assert run_cli("--candidates", candidates, "--excluded", excluded, "--out-dir", out_dir).returncode == 0
        outputs.append(((out_dir / "report.md").read_bytes(), (out_dir / "report.json").read_bytes()))
    assert outputs[0] == outputs[1]


def test_cli_rejects_unreadable_or_malformed_input(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    good = write_json(tmp_path / "e.json", [])
    result = run_cli("--candidates", bad, "--excluded", good, "--out-dir", tmp_path / "out")
    assert result.returncode == 2
    assert not (tmp_path / "out").exists()
    missing = run_cli("--candidates", tmp_path / "nope.json", "--excluded", good, "--out-dir", tmp_path / "out")
    assert missing.returncode == 2


def test_report_source_has_no_destructive_calls():
    text = SCRIPT.read_text(encoding="utf-8")
    for forbidden in ("rmtree", "os.remove", "shutil", "subprocess", "os.system", "eval(", "exec("):
        assert forbidden not in text, forbidden
    assert text.count("unlink(") == 1
    assert "Path(temp_name).unlink(missing_ok=True)" in text
