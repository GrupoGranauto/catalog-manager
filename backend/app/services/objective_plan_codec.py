"""CAT-OBJETIVOS: estado del plan <-> JSON. Puro. Las celdas publicadas NO van aqui: viven en la bitacora del destino, que es su unica fuente."""

from datetime import date, datetime
from decimal import Decimal

from app.services import objective_plan as op


def _period(item: op.Period) -> dict:
    return {"key": item.key, "start": item.start.isoformat(), "end": item.end.isoformat(), "calendar_version": item.calendar_version}


def period_from(data: dict) -> op.Period:
    return op.Period(data["key"], date.fromisoformat(data["start"]), date.fromisoformat(data["end"]), data["calendar_version"])


def _number(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _decimal(value) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def key_to(key: op.CellKey) -> dict:
    return {"period": key.period, "block": key.block, "members": list(key.members), "indicator": key.indicator}


def key_from(data: dict) -> op.CellKey:
    return op.CellKey(data["period"], data["block"], tuple(data["members"]), data["indicator"])


def configuration_to(item: op.Configuration) -> dict:
    return {
        "version": item.version,
        "dimensions": [{"key": d.key, "label": d.label, "catalog_id": d.catalog_id, "label_field_id": d.label_field_id} for d in item.dimensions],
        "indicators": [{"key": i.key, "label": i.label, "value_type": i.value_type, "minimum": _number(i.minimum), "maximum": _number(i.maximum)} for i in item.indicators],
        "blocks": [{"key": b.key, "label": b.label, "indicators": list(b.indicators)} for b in item.blocks],
        "calendar_version": item.calendar_version,
        "calendar_timezone": item.calendar_timezone,
        "approvers": sorted(item.approvers),
        "reconciliations": [{"indicator": r.indicator, "block": r.block, "against_block": r.against_block, "tolerance": str(r.tolerance)} for r in item.reconciliations],
        "variation_warning": str(item.variation_warning),
        "periods": [_period(p) for p in item.periods],
    }


def configuration_from(data: dict) -> op.Configuration:
    """Entrada de la API o estado guardado. Un dato con forma incorrecta es PLAN_CONFIGURATION_INVALID, no un 500. Sin `minimum`, los negativos se rechazan."""

    try:
        return op.Configuration(
            int(data["version"]),
            tuple(op.Dimension(d["key"], d["label"], d["catalog_id"], d.get("label_field_id") or "") for d in data["dimensions"]),
            tuple(op.Indicator(i["key"], i["label"], i.get("value_type") or op.INTEGER, _decimal(i.get("minimum", "0")), _decimal(i.get("maximum"))) for i in data["indicators"]),
            tuple(op.Block(b["key"], b["label"], tuple(b["indicators"])) for b in data["blocks"]),
            data["calendar_version"],
            data.get("calendar_timezone") or op.DEFAULT_TIMEZONE,
            frozenset(data.get("approvers") or ()),
            tuple(op.Reconciliation(r["indicator"], r["block"], r["against_block"], Decimal(str(r.get("tolerance", "0")))) for r in data.get("reconciliations") or ()),
            Decimal(str(data.get("variation_warning", "0.5"))),
            tuple(period_from(p) for p in data.get("periods") or ()),
        )
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
        raise op.PlanError("PLAN_CONFIGURATION_INVALID", "La configuración no tiene el formato esperado.", 400) from None


def _draft(item: op.Draft) -> dict:
    return {"period": item.period, "block": item.block, "version": item.version, "values": [[key_to(k), str(v)] for k, v in item.values],
            "capturers": sorted(item.capturers), "approved_by": item.approved_by, "approved_digest": item.approved_digest,
            "correction_reason": item.correction_reason, "approved_after_close": item.approved_after_close, "reasons": [list(r) for r in item.reasons]}


def _draft_from(data: dict) -> op.Draft:
    return op.Draft(data["period"], data["block"], data["version"], tuple((key_from(k), Decimal(v)) for k, v in data["values"]), frozenset(data["capturers"]),
                    data["approved_by"], data["approved_digest"], data["correction_reason"], data["approved_after_close"], tuple((a, b) for a, b in data["reasons"]))


def state_to(plan: op.Plan) -> dict:
    """Todo lo mutable del plan menos las celdas, los eventos y los aprobadores de la organizacion (tienen su tabla)."""

    return {
        "configuration": configuration_to(plan.configuration),
        "drafts": [_draft(d) for _, d in sorted(plan.drafts.items())],
        "batches": [{"batch_id": b.batch_id, "idempotency_key": b.idempotency_key, "fingerprint": b.fingerprint, "period": b.period, "block": b.block,
                     "block_version": b.block_version, "published_at": b.published_at.isoformat(), "published_by": b.published_by, "approved_by": b.approved_by,
                     "cells": b.cells, "capturers": sorted(b.capturers), "reasons": [list(r) for r in b.reasons]} for b in plan.batches],
        "block_versions": [[period, block, version] for (period, block), version in sorted(plan.block_versions.items())],
        "void_approvals": [{"key": key_to(a.key), "version": a.version, "reason": a.reason, "config_version": a.config_version, "approved_by": a.approved_by,
                            "approved_after_close": a.approved_after_close} for a in plan.void_approvals],
        "reopen_approvals": [{"period": a.period, "reason": a.reason, "config_version": a.config_version, "approved_by": a.approved_by} for a in plan.reopen_approvals],
        "closed_periods": sorted(plan.closed_periods),
        "retired_periods": {key: [_period(item), zone] for key, (item, zone) in plan.retired_periods.items()},
    }


def plan_from(header: dict, state: dict, cells: tuple, organization_approvers) -> op.Plan:
    return op.Plan(
        header["plan_id"], header["organizacion_id"], header["proyecto"], header["dataset"], configuration_from(state["configuration"]),
        drafts={(d["period"], d["block"]): _draft_from(d) for d in state["drafts"]},
        cells=tuple(cells),
        batches=tuple(op.Batch(b["batch_id"], b["idempotency_key"], b["fingerprint"], b["period"], b["block"], b["block_version"], datetime.fromisoformat(b["published_at"]),
                               b["published_by"], b["approved_by"], b["cells"], frozenset(b["capturers"]), tuple((x, y) for x, y in b["reasons"])) for b in state["batches"]),
        block_versions={(period, block): version for period, block, version in state["block_versions"]},
        organization_approvers=frozenset(organization_approvers),
        void_approvals=tuple(op.VoidApproval(key_from(a["key"]), a["version"], a["reason"], a["config_version"], a["approved_by"], a["approved_after_close"])
                             for a in state["void_approvals"]),
        closed_periods=frozenset(state["closed_periods"]),
        retired_periods={key: (period_from(item), zone) for key, (item, zone) in state["retired_periods"].items()},
        reopen_approvals=tuple(op.ReopenApproval(a["period"], a["reason"], a["config_version"], a["approved_by"]) for a in state["reopen_approvals"]),
    )


def cell_to_row(cell: op.CellVersion, batch: op.Batch) -> dict:
    return {
        "lote_id": cell.batch_id, "periodo": cell.period.key, "periodo_desde": cell.period.start.isoformat(), "periodo_hasta": cell.period.end.isoformat(),
        "version_calendario": cell.period.calendar_version, "zona_calendario": cell.timezone, "bloque": cell.key.block,
        "miembro_1": cell.key.members[0], "miembro_2": cell.key.members[1] if len(cell.key.members) > 1 else None, "indicador": cell.key.indicator,
        "version": cell.version, "estado": cell.status, "valor": _number(cell.value), "motivo": cell.reason,
        "instantanea_1": cell.snapshots[0] if cell.snapshots else None, "instantanea_2": cell.snapshots[1] if len(cell.snapshots) > 1 else None,
        "bloque_nombre": cell.names[0] if cell.names else None, "indicador_nombre": cell.names[1] if cell.names else None,
        "publicado_por": batch.published_by, "aprobado_por": batch.approved_by or None, "fecha_publicacion": batch.published_at.isoformat(),
    }


def cell_from_row(row: dict) -> op.CellVersion:
    members = (row["miembro_1"],) if row["miembro_2"] is None else (row["miembro_1"], row["miembro_2"])
    period = op.Period(row["periodo"], row["periodo_desde"], row["periodo_hasta"], row["version_calendario"])
    key = op.CellKey(row["periodo"], row["bloque"], members, row["indicador"])

    return op.CellVersion(key, row["version"], row["estado"], _decimal(row["valor"]), row["lote_id"], period, row["motivo"] or "", row["zona_calendario"],
                          tuple(item for item in (row.get("instantanea_1"), row.get("instantanea_2")) if item),
                          (row["bloque_nombre"], row["indicador_nombre"]) if row.get("bloque_nombre") else ())
