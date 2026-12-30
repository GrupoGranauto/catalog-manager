"""CAT-OBJETIVOS (RF-17, S12): capacidades de un usuario sobre los planes de una organizacion. Puro: sin BigQuery ni red.

Decision del Owner (29-12-2026): el rol decide.
  * ADMIN y SUPER_ADMIN (quien administra catalogos): ven, capturan, configuran, anulan y corrigen periodos cerrados sin agregarse.
  * EDITOR: ve y captura SOLO los planes a los que se le agrego (una concesion guardada, cualquiera); no configura, anula ni corrige.
  * VIEWER y quien no tiene rol en la organizacion: nada, aunque exista una concesion guardada.
  * Guardar una captura publica: capturar y publicar van juntos.
"""
from collections.abc import Iterable

from app.services import objective_plan as op
from app.utils.authorization import Permission, can, role_for

GRANTABLE = frozenset({op.CAPTURE, op.PUBLISH, op.VOID, op.CORRECT_CLOSED, op.VIEW})


def capabilities(user: dict, organization_id: str, granted: Iterable[str], approvers: Iterable[str]) -> frozenset:
    role = role_for(user, organization_id)

    if role is None:
        return frozenset()

    if can(role, Permission.MANAGE_CATALOG):
        result = {op.VIEW, op.CAPTURE, op.PUBLISH, op.CONFIGURE, op.VOID, op.CORRECT_CLOSED}
    elif set(granted) & GRANTABLE and can(role, Permission.WRITE_RECORDS):
        result = {op.VIEW, op.CAPTURE, op.PUBLISH}
    else:
        return frozenset()

    if str(user["usuario_id"]) in set(approvers):
        result.add(op.APPROVE)

    return frozenset(result)
