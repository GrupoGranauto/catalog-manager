"""Ayuda de pruebas: adapta audit_service.event (A-16) a un dict con las claves que usan pruebas anteriores."""


def legacy_audit(sink):
    def record(actor, action, **kw):
        sink.append({
            "accion": action.value, "usuario_id": actor["usuario_id"], "catalogo_id": kw.get("catalog_id"),
            "campo": kw.get("field"), "valor_nuevo": (kw.get("metadata") or {}).get("motivo"), **kw,
        })

    return record
