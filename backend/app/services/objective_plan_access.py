"""CAT-OBJETIVOS (RF-17, S12): capacidades de un usuario sobre los planes de una organizacion. Puro: sin BigQuery ni red.

  * Sin rol en la organizacion no hay ninguna capacidad, aunque exista una concesion guardada.
  * Configurar y ver salen del rol (quien administra catalogos).
  * Capturar, publicar (RF-17: por separado), anular y corregir periodos cerrados son concesiones EXPLICITAS: tampoco SUPER_ADMIN las tiene por serlo.
  * Aprobar sale de estar en la lista de aprobadores (de la organizacion o del plan); nunca de una concesion aparte.
"""

from collections.abc import Iterable

from app.services import objective_plan as op
from app.utils.authorization import Permission, can, role_for

GRANTABLE = frozenset({op.CAPTURE, op.PUBLISH, op.VOID, op.CORRECT_CLOSED, op.VIEW})


def capabilities(user: dict, organization_id: str, granted: Iterable[str], approvers: Iterable[str]) -> frozenset:
    role = role_for(user, organization_id)

    if role is None:
        return frozenset()

    result = set(granted) & GRANTABLE

    if can(role, Permission.MANAGE_CATALOG):
        result |= {op.CONFIGURE, op.VIEW}

    if str(user["usuario_id"]) in set(approvers):
        result |= {op.APPROVE, op.VIEW}

    if result:
        result.add(op.VIEW)

    return frozenset(result)
