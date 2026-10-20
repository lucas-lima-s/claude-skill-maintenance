"""Render the auditable maintenance report (markdown and JSON). Read-only: never touches a candidate path."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

SCHEMA_VERSION = 1
SCOPES = ("appdata", "app-residue", "docker", "report", "worktrees", "branches", "optimize")
SCOPE_ALIASES = {
    "app": "appdata",
    "residue": "app-residue",
    "app-cache": "app-residue",
    "containers": "docker",
    "dry-run": "report",
    "survey": "report",
    "worktree": "worktrees",
    "branch": "branches",
    "optimise": "optimize",
    "trim": "optimize",
}
ADMIN_SCOPES = frozenset({"optimize"})
DOCKER_SCOPES = frozenset({"docker"})
REVERSIBILITY = ("regenerable", "recoverable", "quarantine", "irrecoverable")
EXECUTABLE_REVERSIBILITY = frozenset({"regenerable", "recoverable", "quarantine"})
STATUSES = ("candidate", "review", "unknown", "decision", "approved", "approved_blocked_by_evidence", "retained")
ELIGIBLE_STATUSES = frozenset({"candidate", "approved"})
PENDING_STATUSES = frozenset({"review", "unknown", "decision", "approved_blocked_by_evidence"})
USER_DECISIONS = ("approved", "kept")
EVIDENCE_STATES = ("ok", "unknown")
APPLIED_RESULTS = frozenset({"deleted", "moved", "quarantined"})
DEFAULT_TOLERANCE_PERCENT = 10.0
DEFAULT_TOLERANCE_BYTES = 256 * 1024 * 1024
DIFF_FIELDS = (
    "path",
    "kind",
    "scope",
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
)
HASH_KEYS = ("code", "catalog", "config", "criteria")
REDACTED_PATH = "<redacted: secret-shaped path>"
SECRET_SHAPES = re.compile(
    r"(^|[\\/])(\.ssh|\.aws|\.gnupg|login data|cookies|\.env(\.[^\\/]*)?)([\\/]|$)|\.(pem|key|pfx|p12)$",
    re.IGNORECASE,
)
DRIVE_PREFIX = re.compile(r"^([A-Za-z]):")
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
REPORT_NAMES = ("report.md", "report.json")
HASHED_SUFFIXES = (".py", ".ps1", ".json", ".md", ".toml")


def canonical_scope(name):
    key = str(name).strip().casefold()
    key = SCOPE_ALIASES.get(key, key)
    return key if key in SCOPES else None


def normalize_unit(value):
    text = str(value).strip()
    if len(text) >= 1 and text[0].isalpha() and text[1:] in ("", ":", ":\\", ":/"):
        return text[0].upper()
    return text or "unknown"


def unit_of(path, explicit):
    if isinstance(explicit, str) and explicit.strip():
        return normalize_unit(explicit)
    match = DRIVE_PREFIX.match(path)
    return match.group(1).upper() if match else "unknown"


def norm_path(path):
    text = str(path).replace("\\", "/").casefold()
    while len(text) > 1 and text.endswith("/"):
        text = text[:-1]
    return text


def is_within(child, parent):
    return child == parent or child.startswith(parent.rstrip("/") + "/")


def format_bytes(value):
    if value is None:
        return "?"
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


def format_signed_bytes(value):
    if value is None:
        return "?"
    return ("-" if value < 0 else "") + format_bytes(abs(value))


def as_bytes(value, label, warnings):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        warnings.append(f"{label}: invalid byte count ignored")
        return None
    return value


def as_text_list(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return sorted({str(item) for item in value if str(item)})
    return [str(value)]


def as_optional_text(value):
    if value is None:
        return None
    text = str(value)
    return text if text else None


def file_sha256(path, chunk=1 << 20):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


def hash_files(paths):
    entries = []
    for raw in paths:
        root = Path(raw)
        if root.is_file():
            entries.append((root.name, root))
        elif root.is_dir():
            for item in root.rglob("*"):
                relative = item.relative_to(root)
                if "__pycache__" in relative.parts or not item.is_file():
                    continue
                if item.suffix.lower() in HASHED_SUFFIXES:
                    entries.append((relative.as_posix(), item))
        else:
            raise ValueError(f"hash input not found: {root.name}")
    digest = hashlib.sha256()
    for name, item in sorted(entries, key=lambda pair: pair[0]):
        digest.update(name.encode("utf-8") + b"\0" + file_sha256(item).encode("ascii") + b"\0")
    return digest.hexdigest()


def normalize_measurements(raw, warnings):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("measurements must be a JSON object")
    scopes_run = set()
    for name in raw.get("scopes_run") or []:
        scope = canonical_scope(name)
        if scope is None:
            warnings.append(f"measurements: unknown scope {str(name)!r} in scopes_run ignored")
        else:
            scopes_run.add(scope)
    partial = set()
    for name in raw.get("partial_scopes") or []:
        scope = canonical_scope(name)
        if scope is None:
            warnings.append(f"measurements: unknown scope {str(name)!r} in partial_scopes ignored")
        else:
            partial.add(scope)
    tolerance_percent = raw.get("tolerance_percent", DEFAULT_TOLERANCE_PERCENT)
    tolerance_bytes = raw.get("tolerance_bytes", DEFAULT_TOLERANCE_BYTES)
    for label, value in (("tolerance_percent", tolerance_percent), ("tolerance_bytes", tolerance_bytes)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError(f"measurements.{label} must be a non-negative number")

    def per_unit(key):
        result = {}
        source = raw.get(key) or {}
        if not isinstance(source, dict):
            raise ValueError(f"measurements.{key} must be an object keyed by unit")
        for unit, value in source.items():
            parsed = as_bytes(value, f"measurements.{key}[{unit}]", warnings)
            if parsed is not None:
                result[normalize_unit(unit)] = parsed
        return result

    hashes = raw.get("hashes") or {}
    if not isinstance(hashes, dict):
        raise ValueError("measurements.hashes must be an object")
    return {
        "generated_at": as_optional_text(raw.get("generated_at")),
        "hashes": {key: as_optional_text(hashes.get(key)) for key in HASH_KEYS},
        "admin": raw.get("admin") is True,
        "docker_available": raw.get("docker_available") is True,
        "scopes_run": scopes_run,
        "partial_scopes": partial,
        "cloud_roots": sorted({norm_path(item) for item in raw.get("cloud_roots") or [] if str(item)}),
        "free_before": per_unit("free_before"),
        "free_after": per_unit("free_after"),
        "written_bytes": per_unit("written_bytes"),
        "tolerance_percent": float(tolerance_percent),
        "tolerance_bytes": int(tolerance_bytes),
        "admin_areas": sorted({str(item) for item in raw.get("admin_areas") or [] if str(item)}),
        "covered_areas": sorted({str(item) for item in raw.get("covered_areas") or [] if str(item)}),
    }


def infer_scope(kind):
    text = str(kind or "").casefold()
    for prefix, scope in (
        ("docker", "docker"),
        ("worktree", "worktrees"),
        ("branch", "branches"),
        ("optimize", "optimize"),
        ("app-residue", "app-residue"),
        ("app_residue", "app-residue"),
    ):
        if text.startswith(prefix):
            return scope
    return "appdata"


def is_cloud(path, explicit, cloud_roots):
    if isinstance(explicit, bool):
        return explicit
    normalized = norm_path(path)
    if any(part.startswith("onedrive") for part in normalized.split("/")):
        return True
    return any(is_within(normalized, root) for root in cloud_roots)


def normalize_candidate(raw, meas, warnings):
    if not isinstance(raw, dict):
        raise ValueError("every candidate must be a JSON object")
    cid = raw.get("id")
    path = raw.get("path")
    if not isinstance(cid, str) or not cid or not isinstance(path, str) or not path:
        raise ValueError("every candidate needs a non-empty string id and path")
    blockers = []
    secret = bool(SECRET_SHAPES.search(path))
    shown_path = REDACTED_PATH if secret else path
    if secret:
        blockers.append("secret-shaped path is only counted, never listed or planned")
    scope = canonical_scope(raw["scope"]) if raw.get("scope") else infer_scope(raw.get("kind"))
    if scope is None:
        warnings.append(f"{cid}: unknown scope treated as appdata")
        scope = "appdata"
    if scope != "report" and scope not in meas["scopes_run"]:
        warnings.append(f"{cid}: scope {scope} has no coverage evidence")
    reversibility = raw.get("reversibility")
    if reversibility not in REVERSIBILITY:
        warnings.append(f"{cid}: invalid reversibility treated as irrecoverable")
        reversibility = "irrecoverable"
    evidence = raw.get("evidence_state")
    if evidence not in EVIDENCE_STATES:
        warnings.append(f"{cid}: invalid evidence_state treated as unknown")
        evidence = "unknown"
    decision = raw.get("user_decision")
    if decision is not None and decision not in USER_DECISIONS:
        warnings.append(f"{cid}: invalid user_decision ignored")
        decision = None
    declared = raw.get("status")
    if declared not in STATUSES:
        warnings.append(f"{cid}: invalid status treated as unknown")
        declared = "unknown"
    if scope in DOCKER_SCOPES and not meas["docker_available"]:
        evidence = "unknown"
        blockers.append("Docker unavailable, evidence cannot be collected")
    if scope in ADMIN_SCOPES and not meas["admin"]:
        evidence = "unknown"
        blockers.append("administrator rights missing, evidence cannot be collected")
    if scope in meas["partial_scopes"]:
        evidence = "unknown"
        blockers.append("collector failed or partial, evidence forced to unknown")
    cloud = is_cloud(path, raw.get("cloud"), meas["cloud_roots"])
    allocated = as_bytes(raw.get("allocated_bytes"), f"{cid}.allocated_bytes", warnings)
    logical = as_bytes(raw.get("logical_bytes"), f"{cid}.logical_bytes", warnings)
    if cloud:
        allocated = 0
    vetoes = as_text_list(raw.get("vetoes"))
    if decision == "kept":
        status = "retained"
    elif decision == "approved":
        status = "approved_blocked_by_evidence" if evidence == "unknown" else "approved"
    elif declared == "approved":
        warnings.append(f"{cid}: status approved without a user decision treated as decision")
        status = "decision"
    elif declared == "approved_blocked_by_evidence":
        warnings.append(f"{cid}: approved_blocked_by_evidence without a user decision treated as decision")
        status = "decision"
    elif evidence == "unknown" and declared != "retained":
        status = "unknown"
    else:
        status = declared
    if reversibility not in EXECUTABLE_REVERSIBILITY:
        blockers.append("irrecoverable class is not executable in this version")
    if vetoes:
        blockers.append("vetoes fired: " + ", ".join(vetoes))
    if evidence == "unknown":
        blockers.append("technical evidence unknown")
    if status in PENDING_STATUSES:
        blockers.append(f"status {status} needs a user decision or closed evidence")
    if status == "retained":
        blockers.append("retained")
    eligible = (
        reversibility in EXECUTABLE_REVERSIBILITY
        and status in ELIGIBLE_STATUSES
        and evidence == "ok"
        and not vetoes
        and not secret
    )
    return {
        "id": cid,
        "path": shown_path,
        "unit": unit_of(path, raw.get("unit")),
        "scope": scope,
        "kind": as_optional_text(raw.get("kind")),
        "rule": as_optional_text(raw.get("rule")),
        "signals": as_text_list(raw.get("signals")),
        "vetoes": vetoes,
        "last_write": as_optional_text(raw.get("last_write")),
        "allocated_bytes": allocated,
        "logical_bytes": logical,
        "cloud": cloud,
        "reversibility": reversibility,
        "batch": as_optional_text(raw.get("batch")),
        "declared_status": declared,
        "status": status,
        "user_decision": decision,
        "evidence_state": evidence,
        "eligible": eligible,
        "blockers": sorted(set(blockers)),
        "result": as_optional_text(raw.get("result")),
    }


def normalize_candidates(candidates, meas, warnings):
    if not isinstance(candidates, (list, tuple)):
        raise ValueError("candidates must be a list")
    rows = [normalize_candidate(item, meas, warnings) for item in candidates]
    seen = set()
    for row in rows:
        if row["id"] in seen:
            raise ValueError(f"duplicate candidate id: {row['id']}")
        seen.add(row["id"])
    return sorted(rows, key=lambda row: (row["unit"], row["path"].casefold(), row["id"]))


def normalize_excluded(excluded, warnings):
    if excluded is None:
        return []
    if not isinstance(excluded, (list, tuple)):
        raise ValueError("excluded must be a list")
    rows = []
    for raw in excluded:
        if not isinstance(raw, dict) or not isinstance(raw.get("path"), str) or not raw["path"]:
            raise ValueError("every excluded entry needs a string path")
        reason = as_optional_text(raw.get("reason"))
        if reason is None:
            warnings.append(f"excluded {raw.get('id') or 'entry'}: missing reason")
            reason = "unspecified"
        path = raw["path"]
        rows.append(
            {
                "id": as_optional_text(raw.get("id")),
                "path": REDACTED_PATH if SECRET_SHAPES.search(path) else path,
                "unit": unit_of(path, raw.get("unit")),
                "reason": reason,
            }
        )
    return sorted(rows, key=lambda row: (row["unit"], row["path"].casefold(), row["id"] or "", row["reason"]))


def build_coverage(meas):
    entries = []
    for scope in SCOPES:
        if scope == "report":
            state, reason = "covered", "this report was produced"
        elif scope in DOCKER_SCOPES and not meas["docker_available"]:
            state, reason = "not covered", "Docker unavailable"
        elif scope in ADMIN_SCOPES and not meas["admin"]:
            state, reason = "not covered", "administrator rights missing"
        elif scope in meas["partial_scopes"]:
            state, reason = "not covered", "collector failed or partial"
        elif scope not in meas["scopes_run"]:
            state, reason = "not covered", "scope did not run"
        else:
            state, reason = "covered", "scope ran"
        entries.append({"scope": scope, "state": state, "reason": reason})
    return entries


def build_admin_areas(meas):
    areas = []
    for name in meas["admin_areas"]:
        if not meas["admin"]:
            state, reason = "not covered", "administrator rights missing"
        elif name not in meas["covered_areas"]:
            state, reason = "not covered", "area was not measured"
        else:
            state, reason = "covered", "measured with administrator rights"
        areas.append({"area": name, "state": state, "reason": reason})
    return areas


def build_units(rows, meas, warnings):
    unit_names = sorted({row["unit"] for row in rows} | set(meas["free_before"]) | set(meas["free_after"]))
    units = []
    alerts = []
    for unit in unit_names:
        members = [row for row in rows if row["unit"] == unit]
        local = [row for row in members if not row["cloud"]]
        applied = [row for row in local if row["result"] in APPLIED_RESULTS]
        deleted = sum(row["allocated_bytes"] or 0 for row in applied)
        deleted_known = all(row["allocated_bytes"] is not None for row in applied)
        written = meas["written_bytes"].get(unit, 0)
        before = meas["free_before"].get(unit)
        after = meas["free_after"].get(unit)
        delta = expected = tolerance = contaminated = None
        if before is not None and after is not None:
            delta = after - before
            expected = deleted - written
            tolerance = max(meas["tolerance_bytes"], int(meas["tolerance_percent"] / 100 * deleted))
            if deleted_known:
                contaminated = abs(delta - expected) > tolerance
            else:
                warnings.append(f"unit {unit}: applied item without allocated size, contamination not evaluable")
        if contaminated:
            alerts.append(
                f"contaminated: unit {unit} free space changed {format_signed_bytes(delta)} but the removal accounts "
                f"for {format_signed_bytes(expected)}; difference exceeds tolerance {format_bytes(tolerance)}"
            )
        units.append(
            {
                "unit": unit,
                "candidates": len(members),
                "eligible": sum(1 for row in members if row["eligible"]),
                "allocated_bytes": sum(row["allocated_bytes"] or 0 for row in local),
                "recoverable_bytes": sum(
                    row["allocated_bytes"] or 0
                    for row in local
                    if row["eligible"] and row["result"] not in APPLIED_RESULTS
                ),
                "cloud_logical_bytes": sum(row["logical_bytes"] or 0 for row in members if row["cloud"]),
                "cloud_recoverable_bytes": 0,
                "deleted_bytes": deleted,
                "written_bytes": written,
                "free_before": before,
                "free_after": after,
                "free_delta": delta,
                "expected_delta": expected,
                "tolerance_bytes": tolerance,
                "contaminated": contaminated,
            }
        )
    return units, alerts


def previous_candidates(previous):
    if previous is None:
        return None
    items = previous.get("candidates") if isinstance(previous, dict) else previous
    if not isinstance(items, list) or not all(isinstance(item, dict) and "id" in item for item in items):
        raise ValueError("previous report must hold a candidates list with ids")
    return {str(item["id"]): item for item in items}


def build_diff(rows, previous):
    before = previous_candidates(previous)
    if before is None:
        return None
    now = {row["id"]: row for row in rows}
    changed = []
    for cid in sorted(set(now) & set(before)):
        fields = {}
        for field in DIFF_FIELDS:
            old, new = before[cid].get(field), now[cid].get(field)
            if old != new:
                fields[field] = {"before": old, "after": new}
        if fields:
            changed.append({"id": cid, "fields": fields})
    return {
        "new": sorted(set(now) - set(before)),
        "removed": sorted(set(before) - set(now)),
        "changed": changed,
    }


def cell(value):
    if value is None or value == "" or value == []:
        return "-"
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(item) for item in value)
    text = CONTROL_CHARS.sub(" ", str(value)).replace("|", "\\|")
    return text.strip() or "-"


def path_cell(value):
    return "`" + CONTROL_CHARS.sub(" ", str(value)).replace("`", "'").replace("|", "\\|") + "`"


def table(headers, body):
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines.extend("| " + " | ".join(row) + " |" for row in body)
    return lines


def size_cell(row, key):
    if row["cloud"] and key == "allocated_bytes":
        return "0 (nuvem, só lógico)"
    return format_bytes(row[key])


def render_markdown(data):
    header = data["header"]
    out = ["# Relatório de manutenção (modo report, somente leitura)", ""]
    out.append(f"Versão do esquema: {data['schema_version']}")
    out.append(f"Gerado em: {cell(header['generated_at'])}")
    out.append(
        f"Administrador: {'sim' if header['admin'] else 'não'}; Docker disponível: "
        f"{'sim' if header['docker_available'] else 'não'}"
    )
    out.append(
        f"Tolerância de contaminação: {header['tolerance_percent']:g}% do apagado, mínimo "
        f"{format_bytes(header['tolerance_bytes'])}"
    )
    out.append("")
    out.append("## Hashes desta lista")
    out.append("")
    out.extend(table(["Item", "SHA-256"], [[key, cell(header["hashes"][key] or "not provided")] for key in HASH_KEYS]))
    out.append("")
    out.append(
        "Qualquer alteração em código, catálogo, config ou critérios depois deste relatório exige repetir os testes e "
        "gerar um relatório novo; a validação anterior não é reaproveitada."
    )
    out.append("")
    if data["alerts"]:
        out.append("## Alertas")
        out.append("")
        out.extend(f"- ALERTA {alert}" for alert in data["alerts"])
        out.append("")
    out.append("## Matriz de cobertura")
    out.append("")
    out.extend(table(["Escopo", "Estado", "Motivo"], [[e["scope"], e["state"], e["reason"]] for e in data["coverage"]]))
    out.append("")
    out.append("Ausência de execução não é cobertura: escopo que não rodou aparece como not covered.")
    out.append("")
    out.append("## Resumo por unidade")
    out.append("")
    unit_rows = []
    for unit in data["units"]:
        flag = "n/a" if unit["contaminated"] is None else ("contaminated" if unit["contaminated"] else "ok")
        unit_rows.append(
            [
                cell(unit["unit"]),
                str(unit["candidates"]),
                str(unit["eligible"]),
                format_bytes(unit["allocated_bytes"]),
                format_bytes(unit["recoverable_bytes"]),
                format_bytes(unit["cloud_logical_bytes"]) + " (recuperável 0 B)",
                format_bytes(unit["deleted_bytes"]),
                format_signed_bytes(unit["free_delta"]),
                flag,
            ]
        )
    out.extend(
        table(
            [
                "Unidade",
                "Candidatos",
                "Elegíveis",
                "Alocado",
                "Recuperável",
                "Nuvem (lógico)",
                "Apagado",
                "Variação do espaço livre",
                "Contaminação",
            ],
            unit_rows,
        )
    )
    out.append("")
    out.append(
        "Tamanhos são espaço alocado em disco. Arquivos em nuvem entram só como tamanho lógico, com recuperável zero, "
        "e nunca são hidratados."
    )
    out.append("")
    out.append("## Candidatos")
    out.append("")
    cand_rows = [
        [
            cell(row["id"]),
            cell(row["unit"]),
            path_cell(row["path"]),
            cell(row["kind"]),
            cell(row["rule"]),
            cell(row["signals"]),
            cell(row["vetoes"]),
            cell(row["last_write"]),
            size_cell(row, "allocated_bytes"),
            size_cell(row, "logical_bytes"),
            row["reversibility"],
            cell(row["batch"]),
            cell(row["user_decision"]),
            row["evidence_state"],
            row["status"],
            "sim" if row["eligible"] else "não",
            cell(row["result"]),
        ]
        for row in data["candidates"]
    ]
    out.extend(
        table(
            [
                "ID",
                "Unidade",
                "Caminho",
                "Tipo",
                "Regra",
                "Sinais",
                "Vetos",
                "Última escrita",
                "Alocado",
                "Lógico",
                "Reversibilidade",
                "Lote",
                "Decisão do usuário",
                "Evidência técnica",
                "Status",
                "Elegível",
                "Resultado",
            ],
            cand_rows,
        )
    )
    out.append("")
    out.append(
        "Decisão do usuário e evidência técnica são estados separados. Item aprovado com evidência unknown fica "
        "approved_blocked_by_evidence até a evidência fechar. A classe irrecoverable aparece, mas não é elegível a "
        "execução nesta versão. Elegível é condição necessária, nunca aprovação da execução."
    )
    out.append("")
    out.append("## Pendências e bloqueios")
    out.append("")
    blocked = [row for row in data["candidates"] if row["blockers"]]
    if blocked:
        out.extend(f"- {cell(row['id'])} ({row['status']}): {cell(row['blockers'])}" for row in blocked)
    else:
        out.append("Nenhuma.")
    out.append("")
    out.append("## Docker")
    out.append("")
    docker = data["docker"]
    out.append(f"Estado: {docker['state']} ({docker['reason']})")
    out.append(f"Candidatos Docker: {len(docker['candidate_ids'])}; alocado: {format_bytes(docker['allocated_bytes'])}")
    if docker["state"] != "covered":
        out.append("Docker não coberto: nada foi medido nem proposto neste escopo.")
    out.append("")
    out.append("## Áreas que exigem administrador")
    out.append("")
    if data["admin_areas"]:
        out.extend(
            table(
                ["Área", "Estado", "Motivo"], [[cell(a["area"]), a["state"], a["reason"]] for a in data["admin_areas"]]
            )
        )
    else:
        out.append("Nenhuma área declarada.")
    out.append("")
    out.append("## Apêndice: excluídos")
    out.append("")
    if data["excluded"]:
        out.extend(
            table(
                ["ID", "Unidade", "Caminho", "Motivo"],
                [[cell(e["id"]), cell(e["unit"]), path_cell(e["path"]), cell(e["reason"])] for e in data["excluded"]],
            )
        )
    else:
        out.append("Nenhum.")
    out.append("")
    out.append("## Diferenças contra o relatório anterior")
    out.append("")
    diff = data["diff"]
    if diff is None:
        out.append("Sem relatório anterior.")
    else:
        out.append(f"Novos: {len(diff['new'])}; removidos: {len(diff['removed'])}; mudados: {len(diff['changed'])}")
        out.extend(f"- novo: {cell(cid)}" for cid in diff["new"])
        out.extend(f"- removido: {cell(cid)}" for cid in diff["removed"])
        for item in diff["changed"]:
            parts = [
                f"{field}: {cell(change['before'])} para {cell(change['after'])}"
                for field, change in sorted(item["fields"].items())
            ]
            out.append(f"- mudado: {cell(item['id'])}: " + "; ".join(parts))
    out.append("")
    out.append("## Avisos sobre os dados")
    out.append("")
    if data["warnings"]:
        out.extend(f"- {cell(w)}" for w in data["warnings"])
    else:
        out.append("Nenhum.")
    out.append("")
    return "\n".join(out)


def build_report(candidates, excluded, previous_report=None, measurements=None):
    warnings = []
    meas = normalize_measurements(measurements, warnings)
    rows = normalize_candidates(candidates, meas, warnings)
    excluded_rows = normalize_excluded(excluded, warnings)
    coverage = build_coverage(meas)
    units, alerts = build_units(rows, meas, warnings)
    docker_cov = next(entry for entry in coverage if entry["scope"] == "docker")
    docker_rows = [row for row in rows if row["scope"] == "docker"]
    data = {
        "schema_version": SCHEMA_VERSION,
        "header": {
            "generated_at": meas["generated_at"],
            "hashes": meas["hashes"],
            "admin": meas["admin"],
            "docker_available": meas["docker_available"],
            "tolerance_percent": meas["tolerance_percent"],
            "tolerance_bytes": meas["tolerance_bytes"],
        },
        "coverage": coverage,
        "units": units,
        "candidates": rows,
        "pending": [row["id"] for row in rows if row["status"] in PENDING_STATUSES],
        "excluded": excluded_rows,
        "docker": {
            "state": docker_cov["state"],
            "reason": docker_cov["reason"],
            "candidate_ids": [row["id"] for row in docker_rows],
            "allocated_bytes": sum(row["allocated_bytes"] or 0 for row in docker_rows),
        },
        "admin_areas": build_admin_areas(meas),
        "diff": build_diff(rows, previous_report),
        "alerts": alerts,
        "warnings": sorted(set(warnings)),
    }
    return render_markdown(data), data


def to_json(data):
    return json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def has_git_ancestor(path):
    return any((parent / ".git").exists() for parent in [path, *path.parents])


def check_out_dir(out_dir, candidates, excluded):
    resolved = Path(out_dir).resolve()
    target = norm_path(str(resolved))
    if has_git_ancestor(resolved):
        raise ValueError("out-dir is inside a git work tree; choose a directory outside every target repository")
    for item in [*candidates, *excluded]:
        path = item.get("path") if isinstance(item, dict) else None
        if not isinstance(path, str) or not path:
            continue
        normalized = norm_path(path)
        if is_within(target, normalized) or is_within(normalized, target):
            raise ValueError("out-dir overlaps a candidate or excluded path; reports must live outside the targets")
    return resolved


def write_atomic(directory, name, text):
    handle, temp_name = tempfile.mkstemp(dir=directory, prefix=".report-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        os.replace(temp_name, directory / name)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def write_report(out_dir, markdown, data, candidates, excluded):
    directory = check_out_dir(out_dir, candidates, excluded)
    directory.mkdir(parents=True, exist_ok=True)
    write_atomic(directory, REPORT_NAMES[0], markdown if markdown.endswith("\n") else markdown + "\n")
    write_atomic(directory, REPORT_NAMES[1], to_json(data))
    return [directory / name for name in REPORT_NAMES]


def load_json(path, label):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {label}: {exc}") from exc


def unwrap_list(value, key, label):
    if isinstance(value, dict) and key in value:
        value = value[key]
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a JSON list or an object with a {key!r} list")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Render the maintenance report from candidate and excluded JSON. Writes only report.md and "
        "report.json inside --out-dir and never touches a candidate path."
    )
    parser.add_argument("--candidates", required=True, help="JSON list of candidates")
    parser.add_argument("--excluded", required=True, help="JSON list of excluded entries")
    parser.add_argument("--previous", default=None, help="previous report.json for the diff")
    parser.add_argument("--measurements", default=None, help="JSON with coverage, free-space and tolerance data")
    parser.add_argument("--out-dir", required=True, help="output directory, outside every target")
    for key in HASH_KEYS:
        parser.add_argument(f"--{key}", action="append", default=None, help=f"file or directory hashed as {key}")
    args = parser.parse_args(argv)
    try:
        candidates = unwrap_list(load_json(args.candidates, "candidates"), "candidates", "candidates")
        excluded = unwrap_list(load_json(args.excluded, "excluded"), "excluded", "excluded")
        previous = load_json(args.previous, "previous report") if args.previous else None
        measurements = load_json(args.measurements, "measurements") if args.measurements else {}
        if not isinstance(measurements, dict):
            raise ValueError("measurements must be a JSON object")
        hashes = dict(measurements.get("hashes") or {})
        for key in HASH_KEYS:
            paths = getattr(args, key) or ([str(Path(__file__).resolve().parent)] if key == "code" else [])
            if paths:
                hashes[key] = hash_files(paths)
        measurements = {**measurements, "hashes": hashes}
        markdown, data = build_report(candidates, excluded, previous, measurements)
        written = write_report(args.out_dir, markdown, data, candidates, excluded)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for path in written:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
