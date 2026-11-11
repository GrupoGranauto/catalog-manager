"""Adaptadores y decisiones de SERVICIO para la integridad de un catalogo de OBJETIVOS (Paso C). Sin BigQuery ni FastAPI: convierte las filas de metadata en `ObjectiveField`, llama a
`objective_integrity` (la UNICA fuente de verdad de la regla) y traduce su resultado en un problema con codigo estable. Quien lo usa (`catalog_service`) lo eleva como rechazo HTTP.

Reglas (D3, "no empeorar"): un catalogo de objetivos puede existir incompleto mientras se configura. Una operacion estructural se rechaza solo si hace desaparecer un requisito que hoy esta
satisfecho (OBJECTIVE_REQUIRED_FIELD); crear o actualizar la tabla fisica exige el estado completo (OBJECTIVE_REQUIREMENTS_UNMET). Un catalogo `normal` nunca pasa por aqui.

Codigos y estado HTTP: 409 en ambos (el estado del catalogo impide la operacion; la peticion esta bien formada). Un conflicto de INFRAESTRUCTURA (otra operacion toco la estructura) sigue siendo
FIELD_STRUCTURE_CONFLICT y nunca se convierte en estos codigos.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field

from app.services import catalog_type, objective_integrity as oi

CODE_REQUIRED_FIELD = "OBJECTIVE_REQUIRED_FIELD"
CODE_REQUIREMENTS_UNMET = "OBJECTIVE_REQUIREMENTS_UNMET"

TYPE_LABELS = {oi.STRING: "de texto (STRING)", oi.DATE: "de fecha (DATE)", oi.NUMERIC: "numérico (NUMERIC)"}
MISSING_LABELS = {oi.STRING: "texto (STRING)", oi.DATE: "fecha (DATE)", oi.NUMERIC: "numérico (NUMERIC)"}

OPERATION_REMOVAL = "removal"
OPERATION_TYPE_CHANGE = "type_change"
OPERATION_PENDING_DISCARD = "pending_discard"


@dataclass(frozen=True)
class ObjectiveProblem:
    """Rechazo funcional de la integridad de objetivos: codigo estable, mensaje para el usuario, estado HTTP y datos de contexto (`required_type`, `missing_types`, `campo_id`)."""

    code: str
    message: str
    status: int = 409
    context: dict = field(default_factory=dict)

    @property
    def detail(self) -> dict:
        return {"code": self.code, "message": self.message, **self.context}


def applies(catalog: dict | None) -> bool:
    """Las reglas de objetivos solo aplican cuando `tipo_catalogo` es `objetivos`; cualquier otro caso (incluida metadata anterior sin tipo) es un catalogo normal y no cambia."""

    return catalog_type.is_objectives(catalog)


def objective_fields(rows: Iterable[dict]) -> tuple:
    """Filas de metadata (`catalogos_campos`) -> `ObjectiveField`. El adapter vive aqui, no en `objective_integrity`: el modulo puro no conoce BigQuery. Una fila sin `activo` es activa
    (igual que el resto del backend) y es calculada si trae `calculado` verdadero o una formula (`calculo` dict)."""

    return tuple(oi.as_objective_field(dict(row, campo_id=row.get("campo_id"))) for row in rows)


def summary(rows: Iterable[dict]) -> dict:
    """Resumen serializable de los requisitos de un conjunto de campos (para auditoria y respuestas)."""

    result = oi.evaluate_objective_requirements(objective_fields(rows))

    return {"is_valid": result.is_valid, "missing_types": list(result.missing_types), "counts": dict(result.counts)}


def _lost_message(kind: str, operation: str) -> str:
    what = {
        OPERATION_REMOVAL: "No se puede eliminar o desactivar este campo",
        OPERATION_TYPE_CHANGE: "No se puede cambiar el tipo de este campo",
        OPERATION_PENDING_DISCARD: "No se pueden descartar los cambios pendientes",
    }[operation]

    return f"{what}: es el último campo {TYPE_LABELS[kind]} activo y un catálogo de objetivos necesita al menos uno."


def _required_problem(result: oi.ObjectiveOperationResult, operation: str, campo_id=None) -> ObjectiveProblem:
    context = {"required_type": result.required_type}

    if campo_id is not None:
        context["campo_id"] = campo_id

    return ObjectiveProblem(CODE_REQUIRED_FIELD, _lost_message(result.required_type, operation), context=context)


def removal_problem(rows: Iterable[dict], campo_id: str) -> ObjectiveProblem | None:
    """None si el campo puede eliminarse o desactivarse; si no, OBJECTIVE_REQUIRED_FIELD. Un campo que no esta entre los activos no tiene efecto estructural (lo resuelve quien llama: 404)."""

    result = oi.check_field_removal(objective_fields(rows), campo_id)

    return None if result.allowed else _required_problem(result, OPERATION_REMOVAL, campo_id)


def type_change_problem(rows: Iterable[dict], campo_id: str, new_type: str) -> ObjectiveProblem | None:
    """None si el cambio de tipo no hace desaparecer un requisito satisfecho; si no, OBJECTIVE_REQUIRED_FIELD."""

    result = oi.check_type_change(objective_fields(rows), campo_id, new_type)

    return None if result.allowed else _required_problem(result, OPERATION_TYPE_CHANGE, campo_id)


def pending_discard_problem(rows: Iterable[dict], campo_ids: Iterable[str]) -> ObjectiveProblem | None:
    """Descartar campos pendientes = quitarlos uno tras otro (mismo criterio que la regla de imagenes): rechaza si alguno deja sin campo contable a un tipo requerido que aun cumple."""

    remaining = list(rows)

    for campo_id in campo_ids:
        problem = removal_problem(remaining, campo_id)

        if problem is not None:
            result = oi.check_field_removal(objective_fields(remaining), campo_id)

            return _required_problem(result, OPERATION_PENDING_DISCARD, campo_id)

        remaining = [row for row in remaining if row.get("campo_id") != campo_id]

    return None


def table_readiness_problem(rows: Iterable[dict]) -> ObjectiveProblem | None:
    """None si los campos activos cumplen la estructura minima y se puede crear o actualizar la tabla fisica; si no, OBJECTIVE_REQUIREMENTS_UNMET con los tipos faltantes."""

    result = oi.evaluate_objective_requirements(objective_fields(rows))

    if result.is_valid:
        return None

    missing = list(result.missing_types)
    names = ", ".join(MISSING_LABELS[kind] for kind in missing)

    return ObjectiveProblem(
        CODE_REQUIREMENTS_UNMET,
        f"El catálogo de objetivos todavía no cumple su estructura mínima: falta al menos un campo {names}. Agrégalo antes de crear o actualizar la tabla.",
        context={"missing_types": missing},
    )
