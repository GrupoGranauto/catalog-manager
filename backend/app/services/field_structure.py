"""Estructura de campos por lote: creacion en bloque y reordenamiento en bloque (Fase 2, Paso D). Logica PURA (sin BigQuery): analiza el cuerpo, valida TODO el lote y deja
listo lo que el servicio escribe. Diseno y limites: docs/catalog-field-batch-and-reorder.md.

Reglas del contrato:
  - Se valida el lote COMPLETO antes de escribir y se devuelven todos los problemas detectables (no solo el primero). Si hay uno, no se escribe nada.
  - Los errores son estables: `detail = {"code", "message", "client_id"?, "field"?, "errors": [...]}`. El codigo de maquina y el mensaje del primer problema van arriba (para
    clientes que solo leen `detail`) y la lista completa en `errors`.
  - Un campo calculado referencia a otro campo con una referencia TIPADA (`{"kind": "client", "id": ...}` para un campo del mismo lote, `{"kind": "field", "id": <uuid>}` para uno ya
    existente). Nunca por nombre ni por una cadena ambigua. El servidor asigna los `campo_id` definitivos ANTES de compilar y la formula guardada solo lleva ids reales.
  - El BACKEND es la fuente de verdad: el frontend repite las reglas de nombre solo para dar feedback inmediato.
"""

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException

from app.services import calculated_fields, image_integrity
from app.utils.sql_identifiers import FIELD_NAME, MSG_INVALID_FIELD, MSG_RESERVED_FIELD, SQL_TYPES, canonical, is_reserved

MAX_BATCH_FIELDS = 100                    # por solicitud; NO es un limite de campos por catalogo
CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}", re.ASCII)

# --- codigos estables ------------------------------------------------------------------------------------------------------

FIELD_BATCH_LIMIT_EXCEEDED = "FIELD_BATCH_LIMIT_EXCEEDED"
FIELD_BATCH_INVALID = "FIELD_BATCH_INVALID"
FIELD_CLIENT_ID_INVALID = "FIELD_CLIENT_ID_INVALID"
FIELD_NAME_INVALID = "FIELD_NAME_INVALID"
FIELD_NAME_RESERVED = "FIELD_NAME_RESERVED"
FIELD_NAME_DUPLICATE = "FIELD_NAME_DUPLICATE"
FIELD_LABEL_INVALID = "FIELD_LABEL_INVALID"
FIELD_TYPE_UNSUPPORTED = "FIELD_TYPE_UNSUPPORTED"
FIELD_IMAGE_REQUIRED_UNAVAILABLE = "FIELD_IMAGE_REQUIRED_UNAVAILABLE"
FIELD_ORDER_INVALID = "FIELD_ORDER_INVALID"
FIELD_ORDER_CONFLICT = "FIELD_ORDER_CONFLICT"
FIELD_REFERENCE_INVALID = "FIELD_REFERENCE_INVALID"
FIELD_CALCULATION_INVALID = "FIELD_CALCULATION_INVALID"
FIELD_CALCULATION_DISABLED = "FIELD_CALCULATION_DISABLED"
FIELD_CALCULATION_LIMIT = "FIELD_CALCULATION_LIMIT"
FIELD_COLUMN_CONFLICT = "FIELD_COLUMN_CONFLICT"
FIELD_STRUCTURE_CONFLICT = "FIELD_STRUCTURE_CONFLICT"
FIELD_STRUCTURE_CONTROL_MISSING = "FIELD_STRUCTURE_CONTROL_MISSING"
FIELD_NOT_FOUND = "FIELD_NOT_FOUND"
FIELD_CATALOG_MISMATCH = "FIELD_CATALOG_MISMATCH"

MSG_ORDER_CONFLICT = "La estructura de campos cambió desde que fue cargada. Vuelve a cargar los campos e inténtalo de nuevo."
MSG_STRUCTURE_CONFLICT = "La estructura de campos está siendo modificada o cambió desde que se inició la operación. Vuelve a cargar los campos e inténtalo de nuevo."
MSG_STRUCTURE_CONTROL_MISSING = "El catálogo no tiene su registro de control de estructura. No se creó ningún campo; contacta a un administrador."


@dataclass(frozen=True)
class FieldIssue:
    """Un problema detectado. `client_id` identifica el borrador del lote; `field` la propiedad afectada; `campo_id` el campo existente (reorden)."""

    code: str
    message: str
    status: int = 400
    client_id: str | None = None
    field: str | None = None
    campo_id: str | None = None

    def to_dict(self) -> dict:
        data: dict[str, Any] = {"code": self.code, "message": self.message}

        for key in ("client_id", "field", "campo_id"):
            if getattr(self, key) is not None:
                data[key] = getattr(self, key)

        return data


class FieldStructureRejection(HTTPException):
    """Rechazo con errores estables. El codigo, el mensaje y el contexto del PRIMER problema van en `detail`; todos, en `detail["errors"]`. Estado HTTP: 400 si algun problema es 400;
    si no, el del primero (404 / 409)."""

    def __init__(self, issues: list[FieldIssue]):
        if not issues:
            raise ValueError("Un rechazo necesita al menos un problema")

        first = issues[0]
        status = 400 if any(issue.status == 400 for issue in issues) else first.status

        super().__init__(status_code=status, detail={**first.to_dict(), "errors": [issue.to_dict() for issue in issues]})
        self.issues = list(issues)
        self.code = first.code


# --- lote: analisis y validacion -------------------------------------------------------------------------------------------

ELEMENT_KEYS = frozenset({"client_id", "nombre_campo", "etiqueta", "tipo", "obligatorio", "orden", "calculo"})


@dataclass
class PlannedField:
    """Un campo del lote ya validado, con su `campo_id` definitivo y la formula (si es calculado) con ids reales."""

    client_id: str
    campo_id: str
    nombre_campo: str
    etiqueta: str
    tipo: str
    obligatorio: bool
    orden: int
    calculado: bool = False
    calculo_json: str | None = None
    compiled: Any = None
    dependencias: list[str] = field(default_factory=list)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_elements(body, issues: list[FieldIssue]) -> list[dict]:
    """Forma del cuerpo: `{"fields": [...]}` con 1 a MAX_BATCH_FIELDS elementos."""

    if not isinstance(body, dict) or set(body) != {"fields"}:
        issues.append(FieldIssue(FIELD_BATCH_INVALID, 'El cuerpo debe ser {"fields": [...]}.'))
        return []

    elements = body["fields"]

    if not isinstance(elements, list) or not elements:
        issues.append(FieldIssue(FIELD_BATCH_INVALID, "El lote debe incluir al menos un campo.", field="fields"))
        return []

    if len(elements) > MAX_BATCH_FIELDS:
        raise FieldStructureRejection([FieldIssue(
            FIELD_BATCH_LIMIT_EXCEEDED, f"Una solicitud admite como máximo {MAX_BATCH_FIELDS} campos nuevos; recibió {len(elements)}.", field="fields",
        )])

    return elements


def _check_client_ids(elements: list, issues: list[FieldIssue]) -> list[str | None]:
    """client_id de cada elemento (None si no es valido). Los repetidos se marcan todos."""

    ids: list[str | None] = []
    seen: dict[str, int] = {}

    for element in elements:
        if not isinstance(element, dict):
            ids.append(None)                      # lo reporta el analisis del elemento (FIELD_BATCH_INVALID)
            continue

        value = element.get("client_id")

        if isinstance(value, str) and CLIENT_ID.fullmatch(value):
            seen[value] = seen.get(value, 0) + 1
            ids.append(value)
        else:
            ids.append(None)

            issues.append(FieldIssue(
                FIELD_CLIENT_ID_INVALID, "El client_id es obligatorio: letras, números, guion y guion bajo (1 a 64 caracteres).",
                client_id=value if isinstance(value, str) and len(value) <= 64 else None, field="client_id",
            ))

    for value, times in seen.items():
        if times > 1:
            issues.append(FieldIssue(FIELD_CLIENT_ID_INVALID, "El client_id se repite en el lote.", client_id=value, field="client_id"))

    return ids


def _resolve_references(calculo: dict, client_ids: dict[str, str], calculated_clients: set[str], existing_ids: set[str], client_id: str) -> tuple[dict | None, list[FieldIssue]]:
    """Sustituye cada referencia tipada por el `campo_id` real. Una referencia ambigua (cadena suelta, nombre, kind desconocido) o inexistente es FIELD_REFERENCE_INVALID.
    Un campo calculado del lote no puede ser el origen de otro (V1 del motor)."""

    issues: list[FieldIssue] = []
    args = calculo.get("args")

    if not isinstance(args, list):
        return calculo, issues                      # la forma de la formula la valida el motor

    resolved_args = []

    for arg in args:
        if not isinstance(arg, dict) or "field" not in arg:
            resolved_args.append(arg)
            continue

        reference = arg["field"]

        def bad(message: str) -> None:
            issues.append(FieldIssue(FIELD_REFERENCE_INVALID, message, client_id=client_id, field="calculo"))

        if not isinstance(reference, dict) or set(reference) != {"kind", "id"} or not isinstance(reference["id"], str) or not reference["id"]:
            bad('Cada referencia debe ser {"kind": "client" | "field", "id": "..."}: no se aceptan cadenas sueltas ni nombres.')
            resolved_args.append(arg)
            continue

        kind, target = reference["kind"], reference["id"]

        if kind == "client":
            if target not in client_ids:
                bad("La referencia apunta a un client_id que no está en el lote.")
            elif target in calculated_clients:
                bad("Un campo calculado solo puede depender de campos normales.")
            else:
                resolved_args.append({**{k: v for k, v in arg.items() if k != "field"}, "field": client_ids[target]})
                continue
        elif kind == "field":
            if target not in existing_ids:
                bad("La referencia apunta a un campo que no existe (o no está activo) en este catálogo.")
            else:
                resolved_args.append({**{k: v for k, v in arg.items() if k != "field"}, "field": target})
                continue
        else:
            bad('El kind de una referencia solo puede ser "client" o "field".')

        resolved_args.append(arg)

    return {**calculo, "args": resolved_args}, issues


def plan_batch(body, existing_fields: list[dict], *, calculated_enabled: bool, max_calculated: int) -> list[PlannedField]:
    """Valida el lote COMPLETO contra los campos activos del catalogo y devuelve los campos listos para escribir. Lanza FieldStructureRejection con TODOS los problemas."""

    issues: list[FieldIssue] = []
    elements = _parse_elements(body, issues)

    if not elements:
        raise FieldStructureRejection(issues)

    client_ids = _check_client_ids(elements, issues)
    existing_names = {canonical(item["nombre_campo"]) for item in existing_fields}
    existing_orders = {item["orden"] for item in existing_fields}
    existing_ids = {str(item["campo_id"]) for item in existing_fields}
    existing_calculated = sum(1 for item in existing_fields if item.get("calculado"))

    parsed: list[dict] = []                         # elementos validos de forma, con lo que se necesita despues

    for index, element in enumerate(elements):
        cid = client_ids[index]

        if not isinstance(element, dict):
            issues.append(FieldIssue(FIELD_BATCH_INVALID, "Cada campo debe ser un objeto.", client_id=cid))
            continue

        for key in sorted(set(element) - ELEMENT_KEYS):
            issues.append(FieldIssue(FIELD_BATCH_INVALID, f"Propiedad no permitida: {str(key)[:40]}.", client_id=cid, field=str(key)[:40]))

        item: dict = {"client_id": cid, "ok": True}

        name = element.get("nombre_campo")

        if not isinstance(name, str) or not FIELD_NAME.fullmatch(name):
            issues.append(FieldIssue(FIELD_NAME_INVALID, MSG_INVALID_FIELD, client_id=cid, field="nombre_campo"))
            item["ok"] = False
        elif is_reserved(name):
            issues.append(FieldIssue(FIELD_NAME_RESERVED, MSG_RESERVED_FIELD, client_id=cid, field="nombre_campo"))
            item["ok"] = False

        label = element.get("etiqueta")

        if not isinstance(label, str) or not label.strip():
            issues.append(FieldIssue(FIELD_LABEL_INVALID, "La etiqueta es obligatoria.", client_id=cid, field="etiqueta"))
            item["ok"] = False

        required = element.get("obligatorio", False)

        if not isinstance(required, bool):
            issues.append(FieldIssue(FIELD_BATCH_INVALID, "obligatorio debe ser verdadero o falso.", client_id=cid, field="obligatorio"))
            item["ok"] = False

        order = element.get("orden")

        if order is not None and (not _is_int(order) or order < 1):
            issues.append(FieldIssue(FIELD_ORDER_INVALID, "El orden debe ser un entero mayor o igual a 1.", client_id=cid, field="orden"))
            item["ok"] = False

        calculo = element.get("calculo")
        calculated = calculo is not None

        if calculated and not isinstance(calculo, dict):
            issues.append(FieldIssue(FIELD_CALCULATION_INVALID, "La fórmula debe ser un objeto.", client_id=cid, field="calculo"))
            item["ok"] = False

        declared = element.get("tipo")

        if declared is not None and (not isinstance(declared, str) or declared.upper() not in SQL_TYPES):
            issues.append(FieldIssue(FIELD_TYPE_UNSUPPORTED, f"Tipo no soportado: {str(declared)[:30]}", client_id=cid, field="tipo"))
            item["ok"] = False
        elif declared is None and not calculated:
            issues.append(FieldIssue(FIELD_TYPE_UNSUPPORTED, "El tipo es obligatorio en un campo normal.", client_id=cid, field="tipo"))
            item["ok"] = False

        if required is True and not calculated and isinstance(declared, str) and image_integrity.activates_required_image(None, declared, True):
            issues.append(FieldIssue(FIELD_IMAGE_REQUIRED_UNAVAILABLE, image_integrity.MSG_IMAGE_NOT_REQUIRED, client_id=cid, field="obligatorio"))
            item["ok"] = False

        item.update(name=name, label=label, required=required, order=order, calculo=calculo, calculated=calculated, declared=declared.upper() if isinstance(declared, str) else None)
        parsed.append(item)

    # Nombres repetidos dentro del lote y contra los campos activos existentes (sin distinguir mayusculas, como BigQuery).
    groups: dict[str, list[dict]] = {}

    for item in parsed:
        if item["ok"]:
            groups.setdefault(canonical(item["name"]), []).append(item)

    for key, members in groups.items():
        if len(members) > 1:
            for member in members:
                issues.append(FieldIssue(FIELD_NAME_DUPLICATE, "Este nombre se repite en el lote.", client_id=member["client_id"], field="nombre_campo"))
                member["ok"] = False
        elif key in existing_names:
            issues.append(FieldIssue(
                FIELD_NAME_DUPLICATE, f"Ya existe un campo con el nombre '{members[0]['name']}' en este catalogo", status=409, client_id=members[0]["client_id"], field="nombre_campo",
            ))
            members[0]["ok"] = False

    # Ordenes explicitos: unicos dentro del lote y contra los campos activos. Los que no traen orden reciben el siguiente libre.
    explicit: dict[int, list[dict]] = {}

    for item in parsed:
        if item["ok"] and item["order"] is not None:
            explicit.setdefault(item["order"], []).append(item)

    for value, members in explicit.items():
        if len(members) > 1 or value in existing_orders:
            for member in members:
                message = "El orden se repite en el lote." if len(members) > 1 else "Ya existe un campo con ese orden en este catalogo."
                issues.append(FieldIssue(FIELD_ORDER_INVALID, message, status=400 if len(members) > 1 else 409, client_id=member["client_id"], field="orden"))
                member["ok"] = False

    # Campos calculados: bandera, tope y formula. Primero se asigna el campo_id definitivo a TODOS los campos (los calculados solo pueden depender de los normales).
    new_calculated = [item for item in parsed if item["calculated"]]

    if new_calculated and not calculated_enabled:
        for item in new_calculated:
            issues.append(FieldIssue(FIELD_CALCULATION_DISABLED, "Los campos calculados no estan habilitados.", client_id=item["client_id"], field="calculo"))
            item["ok"] = False
    elif new_calculated and existing_calculated + len(new_calculated) > max_calculated:
        issues.append(FieldIssue(FIELD_CALCULATION_LIMIT, f"Un catalogo admite como maximo {max_calculated} campos calculados.", field="calculo"))

    for item in parsed:
        item["campo_id"] = str(uuid.uuid4())

    by_client = {item["client_id"]: item["campo_id"] for item in parsed if item["client_id"] is not None}
    calculated_clients = {item["client_id"] for item in new_calculated if item["client_id"] is not None}
    engine_fields = [dict(item, activo=True) for item in existing_fields]

    for item in parsed:
        engine_fields.append({
            "campo_id": item["campo_id"], "nombre_campo": item["name"] if isinstance(item["name"], str) else "", "tipo": item["declared"] or "",
            "activo": True, "calculado": item["calculated"],
        })

    compiled_by_client: dict[str, tuple] = {}

    for item in parsed:
        if not item["calculated"] or not item["ok"] or not isinstance(item["calculo"], dict):
            continue

        resolved, reference_issues = _resolve_references(item["calculo"], by_client, calculated_clients, existing_ids, item["client_id"])

        if reference_issues:
            issues.extend(reference_issues)
            item["ok"] = False
            continue

        try:
            compiled = calculated_fields.validate_formula(resolved, engine_fields)
        except calculated_fields.CalculatedFieldValidationError as error:
            issues.append(FieldIssue(FIELD_CALCULATION_INVALID, str(error), client_id=item["client_id"], field="calculo"))
            item["ok"] = False
            continue

        if item["declared"] not in (None, "") and item["declared"] != compiled.output_type:
            issues.append(FieldIssue(
                FIELD_CALCULATION_INVALID, f"El tipo de un campo calculado lo determina su formula ({compiled.output_type}), no puede ser {item['declared']}.",
                client_id=item["client_id"], field="tipo",
            ))
            item["ok"] = False
            continue

        compiled_by_client[item["client_id"]] = (compiled, resolved)

    if issues:
        raise FieldStructureRejection(issues)

    # Todo valido: ordenes pendientes (siguientes al mayor entre los existentes y los explicitos) y salida.
    taken = [value for value in existing_orders] + [item["order"] for item in parsed if item["order"] is not None]
    next_order = max(taken, default=0)
    planned: list[PlannedField] = []

    for item in parsed:
        if item["order"] is None:
            next_order += 1
            item["order"] = next_order

        entry = PlannedField(
            client_id=item["client_id"], campo_id=item["campo_id"], nombre_campo=item["name"], etiqueta=item["label"], tipo=item["declared"] or "",
            obligatorio=False if item["calculated"] else item["required"], orden=item["order"], calculado=item["calculated"],
        )

        if item["calculated"]:
            compiled, _ = compiled_by_client[item["client_id"]]
            names = {str(f["campo_id"]): f["nombre_campo"] for f in engine_fields}

            entry.tipo = compiled.output_type
            entry.compiled = compiled
            entry.calculo_json = json.dumps(compiled.to_dict(), ensure_ascii=False, separators=(",", ":"))
            entry.dependencias = [names[campo_id] for campo_id in compiled.dependencies]

        planned.append(entry)

    return planned


# --- reordenamiento --------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class OrderRequest:
    expected: dict[str, int]          # campo_id -> orden que el cliente vio (en el orden recibido)
    new: dict[str, int]               # campo_id -> orden que quiere guardar


def _parse_pairs(name: str, raw, issues: list[FieldIssue]) -> dict[str, int]:
    pairs: dict[str, int] = {}

    if not isinstance(raw, list) or not raw:
        issues.append(FieldIssue(FIELD_ORDER_INVALID, f"{name} debe ser una lista con todos los campos activos.", field=name))
        return pairs

    for entry in raw:
        if not isinstance(entry, dict) or set(entry) != {"campo_id", "orden"}:
            issues.append(FieldIssue(FIELD_ORDER_INVALID, f'Cada elemento de {name} debe ser {{"campo_id", "orden"}}.', field=name))
            continue

        campo_id, orden = entry["campo_id"], entry["orden"]

        if not isinstance(campo_id, str) or not campo_id.strip() or len(campo_id) > 128:
            issues.append(FieldIssue(FIELD_ORDER_INVALID, "campo_id debe ser un texto.", field=name))
            continue

        if not _is_int(orden) or orden < 1:
            issues.append(FieldIssue(FIELD_ORDER_INVALID, "El orden debe ser un entero mayor o igual a 1.", field=name, campo_id=campo_id))
            continue

        if campo_id in pairs:
            issues.append(FieldIssue(FIELD_ORDER_INVALID, f"El campo_id se repite en {name}.", field=name, campo_id=campo_id))
            continue

        pairs[campo_id] = orden

    values = list(pairs.values())

    if len(set(values)) != len(values):
        issues.append(FieldIssue(FIELD_ORDER_INVALID, f"Hay órdenes repetidos en {name}.", field=name))

    return pairs


def parse_reorder(body) -> OrderRequest:
    """Forma del cuerpo y reglas internas: `expected` y `fields` con los mismos campos, sin repetidos, y `fields` como permutacion EXACTA 1..n (sin huecos ni repetidos)."""

    issues: list[FieldIssue] = []

    if not isinstance(body, dict) or set(body) != {"expected", "fields"}:
        raise FieldStructureRejection([FieldIssue(FIELD_ORDER_INVALID, 'El cuerpo debe ser {"expected": [...], "fields": [...]}.')])

    expected = _parse_pairs("expected", body["expected"], issues)
    new = _parse_pairs("fields", body["fields"], issues)

    if not issues:
        if set(expected) != set(new):
            issues.append(FieldIssue(FIELD_ORDER_INVALID, "expected y fields deben incluir exactamente los mismos campos.", field="fields"))

        if sorted(new.values()) != list(range(1, len(new) + 1)):
            issues.append(FieldIssue(FIELD_ORDER_INVALID, f"El orden nuevo debe ser exactamente 1..{len(new)}, sin huecos ni repetidos.", field="fields"))

    if issues:
        raise FieldStructureRejection(issues)

    return OrderRequest(expected=expected, new=new)


def check_order_against_catalog(request: OrderRequest, active_fields: list[dict]) -> list[str]:
    """Compara la peticion con los campos ACTIVOS del catalogo. Devuelve los campo_id desconocidos (el servicio los clasifica); si todo existe pero la estructura cambio
    (campos nuevos, bajas, o un orden distinto al esperado) lanza FIELD_ORDER_CONFLICT (409): no se aplica nada."""

    current = {str(item["campo_id"]): item["orden"] for item in active_fields}
    unknown = [campo_id for campo_id in request.new if campo_id not in current]

    if unknown:
        return unknown

    if set(current) != set(request.new) or current != request.expected:
        raise FieldStructureRejection([FieldIssue(FIELD_ORDER_CONFLICT, MSG_ORDER_CONFLICT, status=409)])

    return []
