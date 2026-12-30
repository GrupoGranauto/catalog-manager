"""Dominios de correo por organizacion: normalizacion, formato, unicidad, principal, permisos, auditoria y su papel en el login.

REGLA: un dominio permitido solo hace ELEGIBLE a un correo; nunca concede acceso. Sin red.

    python -m unittest discover -s tests -v
"""

import asyncio
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException

from test_auth_security import AuthBase, DOMAIN, FORBIDDEN_DETAIL, make_token, mod, user_row
from test_authorization import arequest

from app.main import app
from app.routes import organizations as organizations_routes
from app.services import email_domains as ed
from app.services.audit_service import AuditAction, audit_service
from app.utils import rate_limit as rl
from app.utils.auth import get_current_user
from app.utils.cache import user_cache

ROOT = Path(__file__).resolve().parents[2]
A, B = "orgA", "orgB"

# Mismos casos que tests/emailDomains.test.mjs.
NORMALIZE_VECTORS = [("grupohuerpel.mx", "grupohuerpel.mx"), ("@grupohuerpel.mx", "grupohuerpel.mx"), ("GRUPOHUERPEL.MX", "grupohuerpel.mx"),
                     (" @GrupoHuerpel.mx ", "grupohuerpel.mx"), ("  empresa.mx", "empresa.mx"), ("@@x.mx", "@x.mx"), ("", ""), (None, "")]
VALID = ["empresa.mx", "sub.empresa.com.mx", "grupohuerpel.mx", "a-b.c-d.mx", "xn--empresa-9ta.mx", "x1.y2.co"]
INVALID = ["usuario@empresa.mx", "https://empresa.mx", "http://empresa.mx", "empresa.mx/path", "empresa", "@", "@@", "", " ", "empresa .mx", "em presa.mx",
           "-empresa.mx", "empresa-.mx", ".empresa.mx", "empresa..mx", "empresa.m", "empresa.123", "1.2.3.4", "empresa.mx:8080", "empresa.mx?x=1", "emp*resa.mx",
           "a" * 64 + ".mx", "ñandú.mx"]


def person(uid, roles=(), super_admin=False, grants=()):
    return {"usuario_id": uid, "email": f"{uid}@grupogranauto.mx", "nombre": uid, "is_super_admin": super_admin,
            "roles": [{"organizacion_id": o, "rol": r} for o, r in roles],
            "catalog_grants": [{"organizacion_id": o, "catalogo_id": c} for o, c in grants]}


SUPER = person("sa", super_admin=True)
ADMIN_A = person("admin-a", [(A, "ADMIN")])
ADMIN_B = person("admin-b", [(B, "ADMIN")])
VIEWER = person("viewer", [(A, "VIEWER")], grants=[(A, "c1")])
EDITOR = person("editor", [(A, "EDITOR")], grants=[(A, "c1")])


class MemoryDomains:
    """Misma semantica que DomainRepository sobre listas."""

    def __init__(self):
        self.orgs = {A: True, B: True, "orgC": True}
        self.rows = []
        self.fail_update_after = None
        self.updates = 0
        self.users_and_roles = {"usuarios": ["u1"], "roles": ["r1"], "catalogos": ["c1"]}         # lo que desactivar un dominio NO debe tocar

    def organization_is_active(self, org):
        return self.orgs.get(org, False)

    def list_for_organization(self, org):
        return [dict(r) for r in sorted(self.rows, key=lambda r: (not r["principal"], r["dominio"])) if r["organizacion_id"] == org]

    def get(self, domain_id):
        return next((dict(r) for r in self.rows if r["organizacion_dominio_id"] == domain_id), None)

    def find_by_domain(self, domain):
        return [dict(r) for r in self.rows if r["dominio"] == domain]

    def insert(self, domain_id, org, domain, principal, actor_id):
        self.rows.append({"organizacion_dominio_id": domain_id, "organizacion_id": org, "dominio": domain, "activo": True, "principal": principal,
                          "creado_por": actor_id})

    def update(self, domain_id, **changes):
        self.updates += 1

        if self.fail_update_after is not None and self.updates > self.fail_update_after:
            raise RuntimeError("fallo simulado")

        row = next(r for r in self.rows if r["organizacion_dominio_id"] == domain_id)
        row.update(changes)

        return 1

    def clear_principal_except(self, org, keep_id):
        count = 0

        for row in self.rows:
            if row["organizacion_id"] == org and row["principal"] and row["organizacion_dominio_id"] != keep_id:
                row["principal"] = False
                count += 1

        return count

    def is_active_domain(self, domain):
        return any(r["dominio"] == domain and r["activo"] and self.orgs.get(r["organizacion_id"]) for r in self.rows)

    def active(self, org):
        return sorted(r["dominio"] for r in self.rows if r["organizacion_id"] == org and r["activo"])

    def principals(self, org):
        return [r["dominio"] for r in self.rows if r["organizacion_id"] == org and r["activo"] and r["principal"]]


class DomainCase(unittest.TestCase):
    def setUp(self):
        self.repo = MemoryDomains()
        self.service = ed.EmailDomainService(self.repo)
        self.events = []

        for patcher in (mock.patch.object(audit_service, "event", lambda actor, action, **kw: self.events.append((action, kw))),):
            patcher.start()
            self.addCleanup(patcher.stop)

    def code(self, status, func, *args, **kwargs):
        with self.assertRaises(HTTPException) as caught:
            func(*args, **kwargs)

        self.assertEqual(caught.exception.status_code, status)

        return caught.exception.detail["code"]

    def actions(self):
        return [a for a, _ in self.events]


class Normalization(unittest.TestCase):
    def test_normalizacion(self):
        for raw, expected in NORMALIZE_VECTORS:
            with self.subTest(raw=raw):
                self.assertEqual(ed.normalize_email_domain(raw), expected)

    def test_formatos_validos(self):
        for domain in VALID:
            with self.subTest(domain=domain):
                self.assertEqual(ed.validate_email_domain(domain), domain)
                self.assertEqual(ed.validate_email_domain("@" + domain.upper()), domain)

    def test_formatos_invalidos(self):
        for domain in INVALID:
            with self.subTest(domain=domain):
                with self.assertRaises(HTTPException) as caught:
                    ed.validate_email_domain(domain)

                self.assertEqual((caught.exception.status_code, caught.exception.detail["code"]), (400, "INVALID_DOMAIN"))

    def test_nunca_se_consulta_dns(self):
        source = (ROOT / "backend" / "app" / "services" / "email_domains.py").read_text(encoding="utf-8")

        for word in ("socket", "dns", "gethostbyname", "requests", "urllib"):
            self.assertNotIn(f"import {word}", source)
            self.assertNotIn(f"{word}.", source.split('"""', 2)[2])

    def test_no_se_almacena_arroba_esquema_ni_ruta(self):
        for raw in ("@Empresa.MX", " empresa.mx "):
            domain = ed.validate_email_domain(raw)

            for char in ("@", "/", ":", " "):
                self.assertNotIn(char, domain)


class Create(DomainCase):
    def test_super_admin_crea_un_dominio_normalizado(self):
        result = self.service.create_domain(SUPER, A, " @GrupoHuerpel.MX ")

        self.assertEqual((result["status"], result["dominio"]), ("ok", "grupohuerpel.mx"))
        self.assertEqual(self.repo.active(A), ["grupohuerpel.mx"])
        self.assertEqual(self.repo.rows[0]["creado_por"], "sa")
        self.assertEqual(self.actions(), [AuditAction.ORG_DOMAIN_CREATED])

    def test_varios_dominios_por_organizacion(self):
        self.service.create_domain(SUPER, A, "grupohuerpel.mx")
        self.service.create_domain(SUPER, A, "empresa-huerpel.com.mx")

        self.assertEqual(self.repo.active(A), ["empresa-huerpel.com.mx", "grupohuerpel.mx"])

    def test_un_dominio_se_comparte_entre_organizaciones(self):
        self.service.create_domain(SUPER, A, "grupohuerpel.mx")

        self.assertTrue(self.service.create_domain(SUPER, B, "GRUPOHUERPEL.MX")["principal"])
        self.assertEqual(self.repo.active(A), ["grupohuerpel.mx"])
        self.assertEqual(self.repo.active(B), ["grupohuerpel.mx"])

    def test_el_mismo_dominio_en_la_misma_organizacion_no_se_duplica(self):
        self.service.create_domain(SUPER, A, "grupohuerpel.mx")
        rows = len(self.repo.rows)

        self.assertEqual(self.code(409, self.service.create_domain, SUPER, A, "@grupohuerpel.mx"), "DOMAIN_EXISTS")
        self.assertEqual(len(self.repo.rows), rows)

    def test_un_dominio_dado_de_baja_se_reactiva_sin_crear_otra_fila(self):
        created = self.service.create_domain(SUPER, A, "grupohuerpel.mx")
        self.service.disable_domain(SUPER, A, created["domain_id"])

        again = self.service.create_domain(SUPER, A, "grupohuerpel.mx")

        self.assertEqual(again["domain_id"], created["domain_id"])
        self.assertEqual(len(self.repo.rows), 1)
        self.assertEqual(self.actions()[-1], AuditAction.ORG_DOMAIN_ENABLED)

    def test_un_dominio_inactivo_de_otra_organizacion_no_bloquea(self):
        first = self.service.create_domain(SUPER, A, "grupohuerpel.mx")
        self.service.disable_domain(SUPER, A, first["domain_id"])

        self.service.create_domain(SUPER, B, "grupohuerpel.mx")

        self.assertEqual(self.repo.active(B), ["grupohuerpel.mx"])

    def test_reactivar_un_dominio_que_otra_organizacion_tiene_activo_se_permite(self):
        first = self.service.create_domain(SUPER, A, "grupohuerpel.mx")
        self.service.disable_domain(SUPER, A, first["domain_id"])
        self.service.create_domain(SUPER, B, "grupohuerpel.mx")

        self.assertEqual(self.service.create_domain(SUPER, A, "grupohuerpel.mx")["domain_id"], first["domain_id"])
        self.assertEqual(self.repo.active(A), ["grupohuerpel.mx"])

    def test_formato_invalido_y_organizacion_inexistente(self):
        self.assertEqual(self.code(400, self.service.create_domain, SUPER, A, "usuario@x.mx"), "INVALID_DOMAIN")
        self.repo.orgs["orgX"] = False
        self.assertEqual(self.code(404, self.service.create_domain, SUPER, "orgX", "x.mx"), "ORGANIZATION_NOT_FOUND")
        self.assertEqual(self.code(404, self.service.create_domain, SUPER, "no-existe", "x.mx"), "ORGANIZATION_NOT_FOUND")
        self.assertEqual(self.repo.rows, [])

    def test_una_organizacion_sin_dominio_es_valida(self):
        self.assertEqual(self.service.list_domains(SUPER, "orgC"), {"total": 0, "data": [], "can_manage": True})

    def test_un_dominio_global_tambien_puede_ser_de_una_organizacion(self):
        with mock.patch.object(ed.settings, "allowed_email_domains", "grupogranauto.mx"):
            self.service.create_domain(SUPER, A, "grupogranauto.mx")

            self.assertTrue(self.service.is_email_domain_allowed("x@grupogranauto.mx"))
            self.assertEqual(self.repo.active(A), ["grupogranauto.mx"])

    def test_no_se_siembran_dominios_ni_se_infieren_por_nombre(self):
        self.assertEqual(self.repo.rows, [])
        source = (ROOT / "backend" / "app" / "services" / "email_domains.py").read_text(encoding="utf-8")

        self.assertEqual(source.count("self.repo.insert("), 1)                  # solo create_domain escribe filas nuevas
        for path in (ROOT / "backend" / "app").rglob("*.py"):
            if path.name != "email_domains.py":
                self.assertNotIn("organizacion_dominios", path.read_text(encoding="utf-8"), path.name)


class Principal(DomainCase):
    def test_el_primer_dominio_queda_como_principal(self):
        self.service.create_domain(SUPER, A, "grupohuerpel.mx")

        self.assertEqual(self.repo.principals(A), ["grupohuerpel.mx"])

    def test_un_segundo_dominio_no_es_principal_salvo_que_se_pida(self):
        self.service.create_domain(SUPER, A, "grupohuerpel.mx")
        self.service.create_domain(SUPER, A, "empresa-huerpel.com.mx")

        self.assertEqual(self.repo.principals(A), ["grupohuerpel.mx"])

    def test_marcar_uno_nuevo_como_principal_quita_el_anterior(self):
        self.service.create_domain(SUPER, A, "grupohuerpel.mx")

        self.service.create_domain(SUPER, A, "empresa-huerpel.com.mx", principal=True)

        self.assertEqual(self.repo.principals(A), ["empresa-huerpel.com.mx"])
        self.assertIn(AuditAction.ORG_DOMAIN_PRIMARY_CHANGED, self.actions())

    def test_cambiar_el_principal_por_edicion(self):
        first = self.service.create_domain(SUPER, A, "grupohuerpel.mx")
        second = self.service.create_domain(SUPER, A, "empresa-huerpel.com.mx")

        result = self.service.update_domain(SUPER, A, second["domain_id"], {"principal": True})

        self.assertFalse(result["unchanged"])
        self.assertEqual(self.repo.principals(A), ["empresa-huerpel.com.mx"])
        self.assertEqual(len(self.repo.principals(A)), 1)
        self.assertEqual(self.repo.get(first["domain_id"])["principal"], False)

    def test_nunca_hay_dos_principales_aunque_se_repita(self):
        ids = [self.service.create_domain(SUPER, A, f"d{i}.mx")["domain_id"] for i in range(4)]

        for domain_id in ids + ids[::-1]:
            self.service.update_domain(SUPER, A, domain_id, {"principal": True})
            self.assertLessEqual(len(self.repo.principals(A)), 1)

    def test_el_principal_de_una_organizacion_no_afecta_a_otra(self):
        self.service.create_domain(SUPER, A, "a.mx")
        self.service.create_domain(SUPER, B, "b.mx")

        self.assertEqual((self.repo.principals(A), self.repo.principals(B)), (["a.mx"], ["b.mx"]))

    def test_un_fallo_a_medias_deja_cero_principales_no_dos(self):
        self.service.create_domain(SUPER, A, "a.mx")
        second = self.service.create_domain(SUPER, A, "b.mx")
        self.repo.fail_update_after = self.repo.updates                      # el siguiente UPDATE (marcar el nuevo) falla

        with self.assertRaises(RuntimeError):
            self.service.update_domain(SUPER, A, second["domain_id"], {"principal": True})

        self.assertEqual(len(self.repo.principals(A)), 0)                    # primero se quito el anterior: nunca dos

    def test_un_dominio_inactivo_no_puede_ser_principal(self):
        row = self.service.create_domain(SUPER, A, "a.mx")
        self.service.disable_domain(SUPER, A, row["domain_id"])

        self.assertEqual(self.code(409, self.service.update_domain, SUPER, A, row["domain_id"], {"principal": True}), "DOMAIN_INACTIVE")

    def test_desactivar_el_principal_lo_deja_de_ser(self):
        row = self.service.create_domain(SUPER, A, "a.mx")

        self.service.disable_domain(SUPER, A, row["domain_id"])

        self.assertEqual(self.repo.principals(A), [])
        self.assertFalse(self.repo.get(row["domain_id"])["principal"])


class Update(DomainCase):
    def test_super_admin_cambia_el_dominio(self):
        row = self.service.create_domain(SUPER, A, "viejo.mx")

        result = self.service.update_domain(SUPER, A, row["domain_id"], {"dominio": " @NUEVO.mx "})

        self.assertEqual(result["dominio"], "nuevo.mx")
        self.assertEqual(self.repo.active(A), ["nuevo.mx"])
        self.assertEqual(self.actions()[-1], AuditAction.ORG_DOMAIN_UPDATED)
        self.assertEqual(self.events[-1][1]["metadata"], {"anterior": "viejo.mx"})

    def test_se_puede_cambiar_a_un_dominio_que_usa_otra_organizacion(self):
        self.service.create_domain(SUPER, B, "ajeno.mx")
        row = self.service.create_domain(SUPER, A, "mio.mx")

        self.service.update_domain(SUPER, A, row["domain_id"], {"dominio": "ajeno.mx"})

        self.assertEqual(self.repo.active(A), ["ajeno.mx"])
        self.assertEqual(self.repo.active(B), ["ajeno.mx"])

    def test_no_se_puede_cambiar_a_uno_que_ya_tiene_la_misma_organizacion(self):
        self.service.create_domain(SUPER, A, "uno.mx")
        row = self.service.create_domain(SUPER, A, "dos.mx")

        self.assertEqual(self.code(409, self.service.update_domain, SUPER, A, row["domain_id"], {"dominio": "uno.mx"}), "DOMAIN_EXISTS")

    def test_formato_invalido_al_editar(self):
        row = self.service.create_domain(SUPER, A, "uno.mx")

        self.assertEqual(self.code(400, self.service.update_domain, SUPER, A, row["domain_id"], {"dominio": "https://uno.mx"}), "INVALID_DOMAIN")

    def test_sin_cambios_no_audita(self):
        row = self.service.create_domain(SUPER, A, "uno.mx")
        self.events.clear()

        result = self.service.update_domain(SUPER, A, row["domain_id"], {"dominio": "UNO.mx", "activo": True})

        self.assertTrue(result["unchanged"])
        self.assertEqual(self.events, [])

    def test_cambios_invalidos(self):
        row = self.service.create_domain(SUPER, A, "uno.mx")

        for data in ({}, {"otro": 1}, {"activo": "si"}, {"principal": 1}, {"organizacion_id": B}):
            self.assertEqual(self.code(400, self.service.update_domain, SUPER, A, row["domain_id"], data), "INVALID_CHANGES")

    def test_un_dominio_de_otra_organizacion_no_se_toca_por_esta_ruta(self):
        row = self.service.create_domain(SUPER, B, "b.mx")

        self.assertEqual(self.code(404, self.service.update_domain, SUPER, A, row["domain_id"], {"activo": False}), "DOMAIN_NOT_FOUND")
        self.assertEqual(self.code(404, self.service.disable_domain, SUPER, A, row["domain_id"]), "DOMAIN_NOT_FOUND")
        self.assertEqual(self.repo.active(B), ["b.mx"])


class Disable(DomainCase):
    def test_desactivar_es_baja_logica(self):
        row = self.service.create_domain(SUPER, A, "uno.mx")

        result = self.service.disable_domain(SUPER, A, row["domain_id"])

        self.assertEqual((result["status"], result["unchanged"]), ("ok", False))
        self.assertEqual(len(self.repo.rows), 1)                              # la fila sigue existiendo
        self.assertFalse(self.repo.rows[0]["activo"])
        self.assertEqual(self.actions()[-1], AuditAction.ORG_DOMAIN_DISABLED)

    def test_desactivar_no_toca_usuarios_roles_ni_catalogos(self):
        before = json.dumps(self.repo.users_and_roles, sort_keys=True)
        row = self.service.create_domain(SUPER, A, "uno.mx")

        self.service.disable_domain(SUPER, A, row["domain_id"])

        self.assertEqual(json.dumps(self.repo.users_and_roles, sort_keys=True), before)

    def test_reactivar_restaura_la_elegibilidad(self):
        row = self.service.create_domain(SUPER, A, "uno.mx")
        self.service.disable_domain(SUPER, A, row["domain_id"])
        self.assertFalse(self.service.is_email_domain_allowed("x@uno.mx"))

        self.service.update_domain(SUPER, A, row["domain_id"], {"activo": True})

        self.assertTrue(self.service.is_email_domain_allowed("x@uno.mx"))
        self.assertEqual(self.actions()[-1], AuditAction.ORG_DOMAIN_ENABLED)

    def test_desactivar_dos_veces_no_falla_ni_audita_de_nuevo(self):
        row = self.service.create_domain(SUPER, A, "uno.mx")
        self.service.disable_domain(SUPER, A, row["domain_id"])
        self.events.clear()

        self.assertTrue(self.service.disable_domain(SUPER, A, row["domain_id"])["unchanged"])
        self.assertEqual(self.events, [])

    def test_el_codigo_no_borra_filas_ni_usuarios(self):
        source = (ROOT / "backend" / "app" / "services" / "email_domains.py").read_text(encoding="utf-8")

        self.assertNotIn("DELETE FROM", source)
        self.assertNotIn("DROP", source)
        self.assertNotIn("usuario_organizacion", source)
        self.assertNotIn("usuario_catalogo", source)


class Permissions(DomainCase):
    def test_solo_super_admin_administra_en_el_servicio(self):
        row = self.service.create_domain(SUPER, A, "uno.mx")

        for actor in (ADMIN_A, ADMIN_B, VIEWER, EDITOR, person("x")):
            with self.subTest(actor=actor["usuario_id"]):
                self.assertEqual(self.code(403, self.service.create_domain, actor, A, "otro.mx"), "DOMAIN_ADMIN_REQUIRED")
                self.assertEqual(self.code(403, self.service.update_domain, actor, A, row["domain_id"], {"activo": False}), "DOMAIN_ADMIN_REQUIRED")
                self.assertEqual(self.code(403, self.service.disable_domain, actor, A, row["domain_id"]), "DOMAIN_ADMIN_REQUIRED")

        self.assertEqual(self.repo.active(A), ["uno.mx"])

    def test_is_super_admin_debe_ser_exactamente_true(self):
        for value in ("true", 1, "SUPER_ADMIN"):
            self.assertEqual(self.code(403, self.service.create_domain, {**ADMIN_A, "is_super_admin": value}, A, "x.mx"), "DOMAIN_ADMIN_REQUIRED")

    def test_el_admin_lee_solo_los_dominios_activos_y_super_admin_todos(self):
        row = self.service.create_domain(SUPER, A, "uno.mx")
        self.service.create_domain(SUPER, A, "dos.mx")
        self.service.disable_domain(SUPER, A, row["domain_id"])

        self.assertEqual([d["dominio"] for d in self.service.list_domains(ADMIN_A, A)["data"]], ["dos.mx"])
        self.assertEqual(sorted(d["dominio"] for d in self.service.list_domains(SUPER, A)["data"]), ["dos.mx", "uno.mx"])
        self.assertFalse(self.service.list_domains(ADMIN_A, A)["can_manage"])
        self.assertTrue(self.service.list_domains(SUPER, A)["can_manage"])

    def test_las_respuestas_no_exponen_infraestructura(self):
        self.service.create_domain(SUPER, A, "uno.mx")
        payload = self.service.list_domains(SUPER, A)

        self.assertEqual(set(payload["data"][0]), {"domain_id", "dominio", "activo", "principal"})
        text = json.dumps(payload).lower()
        for word in ("proyecto", "dataset", "ftp", "storage", "logo_ruta", "bigquery", "ruta", "creado_por"):
            self.assertNotIn(word, text)


class Audit(DomainCase):
    def test_eventos_con_actor_organizacion_dominio(self):
        row = self.service.create_domain(SUPER, A, "uno.mx")
        self.service.update_domain(SUPER, A, row["domain_id"], {"dominio": "dos.mx"})
        self.service.create_domain(SUPER, A, "tres.mx", principal=True)
        self.service.disable_domain(SUPER, A, row["domain_id"])

        self.assertEqual(self.actions(), [AuditAction.ORG_DOMAIN_CREATED, AuditAction.ORG_DOMAIN_UPDATED, AuditAction.ORG_DOMAIN_CREATED,
                                          AuditAction.ORG_DOMAIN_PRIMARY_CHANGED, AuditAction.ORG_DOMAIN_DISABLED])

        for _, details in self.events:
            self.assertEqual(details["organization_id"], A)
            self.assertEqual(details["resource_type"], "organizacion_dominio")
            self.assertIn(details["after"], ("uno.mx", "dos.mx", "tres.mx"))

    def test_el_evento_pasa_el_saneado_real_y_no_lleva_secretos(self):
        captured = []

        with mock.patch.object(audit_service, "event", lambda actor, action, **kw: captured.append((actor, action, kw))):
            self.service.create_domain(SUPER, A, "uno.mx")

        actor, action, details = captured[0]
        row = audit_service.__class__().build_row(actor, action, **details)

        self.assertEqual((row["accion"], row["usuario_id"], row["organizacion_id"], row["valor_nuevo"]), ("ORG_DOMAIN_CREATED", "sa", A, "uno.mx"))
        for word in ("token", "password", "secret", "credential"):
            self.assertNotIn(word, json.dumps(row).lower())

    def test_acciones_en_el_enum(self):
        for name in ("ORG_DOMAIN_CREATED", "ORG_DOMAIN_UPDATED", "ORG_DOMAIN_DISABLED", "ORG_DOMAIN_ENABLED", "ORG_DOMAIN_PRIMARY_CHANGED"):
            self.assertEqual(AuditAction[name].value, name)


class CacheInvalidation(DomainCase):
    def test_cada_cambio_vacia_la_cache_de_identidad(self):
        for operation in ("create", "update", "disable"):
            user_cache.set("token", {"usuario_id": "u"})
            self.assertTrue(user_cache.get("token")[0])

            if operation == "create":
                row = self.service.create_domain(SUPER, A, "uno.mx")
                self.domain_id = row["domain_id"]
            elif operation == "update":
                self.service.update_domain(SUPER, A, self.domain_id, {"dominio": "dos.mx"})
            else:
                self.service.disable_domain(SUPER, A, self.domain_id)

            self.assertFalse(user_cache.get("token")[0], operation)

    def test_la_lista_de_dominios_no_se_cachea(self):
        source = (ROOT / "backend" / "app" / "services" / "email_domains.py").read_text(encoding="utf-8")

        self.assertNotIn("cached_metadata", source)
        self.assertNotIn("metadata_cache", source)

    def test_un_dominio_desactivado_deja_de_aceptarse_en_el_siguiente_request(self):
        row = self.service.create_domain(SUPER, A, "uno.mx")
        self.assertTrue(self.service.is_email_domain_allowed("x@uno.mx"))

        self.service.disable_domain(SUPER, A, row["domain_id"])

        self.assertFalse(self.service.is_email_domain_allowed("x@uno.mx"))


class Eligibility(DomainCase):
    def test_lista_global_no_consulta_la_base(self):
        with mock.patch.object(ed.settings, "allowed_email_domains", "grupogranauto.mx"):
            repo = mock.Mock()
            service = ed.EmailDomainService(repo)

            self.assertTrue(service.is_email_domain_allowed("Ana@GrupoGranAuto.MX"))
            repo.is_active_domain.assert_not_called()

    def test_dominio_de_organizacion_activo(self):
        with mock.patch.object(ed.settings, "allowed_email_domains", "grupogranauto.mx"):
            self.service.create_domain(SUPER, A, "grupohuerpel.mx")

            self.assertTrue(self.service.is_email_domain_allowed("persona@grupohuerpel.mx"))
            self.assertTrue(self.service.is_email_domain_allowed("persona@grupogranauto.mx"))

    def test_comparacion_exacta_del_dominio_completo(self):
        with mock.patch.object(ed.settings, "allowed_email_domains", "grupogranauto.mx"):
            self.service.create_domain(SUPER, A, "grupohuerpel.mx")

            for email in ("a@sub.grupohuerpel.mx", "a@evilgrupohuerpel.mx", "a@grupohuerpel.mx.evil.com", "a@grupohuerpel.m", "a@grupohuerpel", "a@",
                          "sin-arroba", "", "a@@grupohuerpel.mx", "a@gmail.com"):
                with self.subTest(email=email):
                    self.assertFalse(self.service.is_email_domain_allowed(email))

    def test_dominio_de_organizacion_inactiva_no_cuenta(self):
        self.service.create_domain(SUPER, A, "grupohuerpel.mx")
        self.repo.orgs[A] = False

        self.assertFalse(self.service.is_email_domain_allowed("x@grupohuerpel.mx"))

    def test_un_error_de_consulta_no_concede_acceso(self):
        repo = mock.Mock()
        repo.is_active_domain.side_effect = RuntimeError("bq caido")

        with mock.patch.object(ed.settings, "allowed_email_domains", "grupogranauto.mx"):
            with self.assertRaises(RuntimeError):
                ed.EmailDomainService(repo).is_email_domain_allowed("x@otro.mx")


class Http(unittest.TestCase):
    """La app ASGI real con el servicio sobre memoria: permisos por rol de cada ruta."""

    def setUp(self):
        self.repo = MemoryDomains()
        self.service = ed.EmailDomainService(self.repo)
        self.actor = SUPER
        app.dependency_overrides[get_current_user] = lambda: self.actor
        rl.rate_limiter.reset()

        for patcher in (mock.patch.object(organizations_routes, "email_domain_service", self.service), mock.patch.object(audit_service, "event", lambda *a, **k: True)):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(rl.rate_limiter.reset)
        self.row = self.service.create_domain(SUPER, A, "grupohuerpel.mx")

    def call(self, method, path, actor, body=None):
        self.actor = actor
        headers = [("content-type", "application/json")] if body is not None else []
        status, _, payload = asyncio.run(arequest(method, path, headers=headers, body=json.dumps(body).encode() if body is not None else b""))

        return status, json.loads(payload or b"null")

    def test_super_admin_crea_edita_y_desactiva(self):
        status, payload = self.call("POST", f"/organizations/{A}/domains", SUPER, {"dominio": "@Empresa-Huerpel.com.mx"})
        self.assertEqual((status, payload["dominio"]), (200, "empresa-huerpel.com.mx"))

        status, _ = self.call("PUT", f"/organizations/{A}/domains/{payload['domain_id']}", SUPER, {"dominio": "otro.com.mx", "principal": True})
        self.assertEqual(status, 200)
        self.assertEqual(self.repo.principals(A), ["otro.com.mx"])

        status, _ = self.call("DELETE", f"/organizations/{A}/domains/{payload['domain_id']}", SUPER)
        self.assertEqual(status, 200)
        self.assertEqual(self.repo.active(A), ["grupohuerpel.mx"])

    def test_super_admin_lee_activos_e_inactivos(self):
        self.service.disable_domain(SUPER, A, self.row["domain_id"])

        status, payload = self.call("GET", f"/organizations/{A}/domains", SUPER)

        self.assertEqual((status, payload["total"], payload["can_manage"]), (200, 1, True))

    def test_admin_de_la_organizacion_solo_lee(self):
        status, payload = self.call("GET", f"/organizations/{A}/domains", ADMIN_A)

        self.assertEqual((status, [d["dominio"] for d in payload["data"]], payload["can_manage"]), (200, ["grupohuerpel.mx"], False))

        for method, path, body in (("POST", f"/organizations/{A}/domains", {"dominio": "x.mx"}),
                                   ("PUT", f"/organizations/{A}/domains/{self.row['domain_id']}", {"activo": False}),
                                   ("DELETE", f"/organizations/{A}/domains/{self.row['domain_id']}", None)):
            status, _ = self.call(method, path, ADMIN_A, body)

            self.assertEqual(status, 403, method)

        self.assertEqual(self.repo.active(A), ["grupohuerpel.mx"])

    def test_admin_de_otra_organizacion_no_lee_ni_modifica(self):
        for method, path, body in (("GET", f"/organizations/{A}/domains", None), ("POST", f"/organizations/{A}/domains", {"dominio": "x.mx"}),
                                   ("PUT", f"/organizations/{A}/domains/{self.row['domain_id']}", {"activo": False}),
                                   ("DELETE", f"/organizations/{A}/domains/{self.row['domain_id']}", None)):
            status, _ = self.call(method, path, ADMIN_B, body)

            self.assertEqual(status, 403, method)

        self.assertEqual(self.repo.active(A), ["grupohuerpel.mx"])

    def test_viewer_y_editor_no_leen_ni_modifican(self):
        for actor in (VIEWER, EDITOR):
            for method, path, body in (("GET", f"/organizations/{A}/domains", None), ("POST", f"/organizations/{A}/domains", {"dominio": "x.mx"}),
                                       ("PUT", f"/organizations/{A}/domains/{self.row['domain_id']}", {"activo": False}),
                                       ("DELETE", f"/organizations/{A}/domains/{self.row['domain_id']}", None)):
                with self.subTest(actor=actor["usuario_id"], method=method):
                    status, _ = self.call(method, path, actor, body)

                    self.assertEqual(status, 403)

        self.assertEqual(self.repo.active(A), ["grupohuerpel.mx"])

    def test_por_http_dos_organizaciones_comparten_el_dominio(self):
        status, _ = self.call("POST", f"/organizations/{B}/domains", SUPER, {"dominio": "grupohuerpel.mx"})

        self.assertEqual(status, 200)

    def test_400_por_http_con_un_formato_invalido(self):
        status, payload = self.call("POST", f"/organizations/{A}/domains", SUPER, {"dominio": "usuario@empresa.mx"})

        self.assertEqual((status, payload["detail"]["code"]), (400, "INVALID_DOMAIN"))

    def test_las_respuestas_no_traen_infraestructura(self):
        _, payload = self.call("GET", f"/organizations/{A}/domains", ADMIN_A)
        text = json.dumps(payload).lower()

        for word in ("proyecto_bigquery", "dataset", "ruta_ftp", "storage", "logo_ruta"):
            self.assertNotIn(word, text)


class LoginGate(AuthBase):
    """El dominio hace ELEGIBLE a un correo; la autorizacion sigue siendo la de siempre."""

    ORG_DOMAIN = "grupohuerpel.mx"

    def setUp(self):
        super().setUp()
        self.email = f"persona@{self.ORG_DOMAIN}"
        self.client.domains = [self.ORG_DOMAIN]
        self.client.users = [user_row(email=self.email, usuario_id="u-persona")]
        self.client.roles = [{"organizacion_id": "orgA", "rol": "ADMIN"}]

    def denied(self, **overrides):
        error = self.assertStatus(403, **overrides)
        self.assertEqual(error.detail, FORBIDDEN_DETAIL)

        return error

    def domain_queries(self):
        return [q for q in self.client.queries if q[1] == "domains"]

    def test_dominio_global_con_acceso_valido_entra_sin_consultar_dominios(self):
        self.client.users = [user_row()]

        self.assertEqual(len(self.resolve()["roles"]), 1)
        self.assertEqual(self.domain_queries(), [])

    def test_dominio_de_organizacion_activo_con_acceso_valido_entra(self):
        user = self.resolve(email=self.email)

        self.assertEqual((user["email"], len(user["roles"])), (self.email, 1))
        self.assertEqual(len(self.domain_queries()), 1)

    def test_dominio_de_organizacion_con_usuario_desconocido_es_403_y_no_se_crea(self):
        self.client.users = []

        self.denied(email=self.email)

        self.assertEqual(self.client.users, [])
        self.assertEqual(self.client.writes, [])

    def test_dominio_de_organizacion_con_cero_organizaciones_es_403(self):
        self.client.roles = []

        self.denied(email=self.email)

    def test_viewer_sin_catalogos_con_dominio_de_organizacion_es_403(self):
        self.client.roles = [{"organizacion_id": "orgA", "rol": "VIEWER"}]
        self.client.grants = []

        self.denied(email=self.email)

    def test_viewer_con_un_catalogo_y_dominio_de_organizacion_entra(self):
        self.client.roles = [{"organizacion_id": "orgA", "rol": "VIEWER"}]
        self.client.grants = [{"organizacion_id": "orgA", "catalogo_id": "c1"}]

        self.assertEqual(len(self.resolve(email=self.email)["catalog_grants"]), 1)

    def test_usuario_inactivo_con_dominio_de_organizacion_es_403(self):
        self.client.users = [user_row(email=self.email, activo=False)]

        self.denied(email=self.email)

    def test_dominio_desactivado_se_rechaza_en_la_puerta_del_dominio_sin_buscar_al_usuario(self):
        self.client.domains = []

        self.denied(email=self.email)

        self.assertEqual([q for q in self.client.queries if q[1] != "domains"], [])

    def test_el_dominio_no_limita_a_que_organizacion_puede_pertenecer(self):
        self.client.roles = [{"organizacion_id": "orgMena", "rol": "ADMIN"}]                 # el dominio es de otra organizacion

        user = self.resolve(email=self.email)

        self.assertEqual(user["roles"], [{"organizacion_id": "orgMena", "rol": "ADMIN"}])

    def test_un_dominio_valido_no_asigna_ninguna_organizacion_rol_ni_usuario(self):
        self.client.roles = []

        self.denied(email=self.email)

        self.assertEqual(self.client.writes, [])
        self.assertEqual(self.client.roles, [])
        self.assertEqual(len(self.client.users), 1)

    def test_comparacion_exacta_no_acepta_subdominios_ni_sufijos(self):
        for email in (f"x@sub.{self.ORG_DOMAIN}", f"x@evil{self.ORG_DOMAIN}", f"x@{self.ORG_DOMAIN}.evil.com"):
            with self.subTest(email=email):
                self.client.users = [user_row(email=email)]

                self.denied(email=email)

    def test_token_invalido_es_401_antes_de_mirar_el_dominio(self):
        self.assertStatus(401, token="aaa.bbb.ccc")
        self.assertEqual(self.client.queries, [])

    def test_correo_no_verificado_es_401_antes_del_dominio(self):
        self.assertStatus(401, email=self.email, email_verified=False)
        self.assertEqual(self.client.queries, [])

    def test_la_excepcion_de_super_admin_no_cambia(self):
        self.set_setting("super_admin_emails", self.email)
        self.client.users = []
        self.client.roles = []

        user = self.resolve(email=self.email)

        self.assertTrue(user["is_super_admin"])
        self.assertEqual([w[0] for w in self.client.writes], ["BEGIN"])

    def test_super_admin_tambien_necesita_un_dominio_elegible(self):
        self.client.domains = []
        self.set_setting("super_admin_emails", self.email)

        self.denied(email=self.email)

    def test_un_dominio_de_organizacion_no_se_acepta_como_proveedor_ni_cuenta_distinta(self):
        self.assertStatus(401, email=self.email, firebase={"sign_in_provider": "password"})

    def test_el_gate_de_plataforma_no_sabe_de_dominios(self):
        source = (ROOT / "backend" / "app" / "services" / "platform_access.py").read_text(encoding="utf-8")

        self.assertNotIn("email_domains", source)
        self.assertNotIn("organizacion_dominios", source)
        self.assertNotIn("allowed_email_domains", source)

    def test_el_dominio_no_crea_usuarios_ni_roles_en_el_codigo(self):
        source = (ROOT / "backend" / "app" / "services" / "email_domains.py").read_text(encoding="utf-8")

        for forbidden in ("create_pending_user", "create_super_admin_user", "INSERT INTO `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuarios", "assign",
                          "usuario_organizacion", "usuario_catalogo"):
            self.assertNotIn(forbidden, source)

    def test_el_orden_documentado_token_dominio_usuario_activo_gate(self):
        source = (ROOT / "backend" / "app" / "services" / "auth_service.py").read_text(encoding="utf-8")
        chain = source[source.index("    def resolve_current_user"):]
        order = ["self.verify_token(token)", "self.validate_identity(claims)", "self.check_revocation(claims)", "self.get_registered_user(email)",
                 'user.get("activo") is not True', "self.get_user_roles(", "self.require_platform_access(resolved)"]

        positions = [chain.index(item) for item in order]
        self.assertEqual(positions, sorted(positions))


class SqlShape(unittest.TestCase):
    def run_all(self):
        recorded = []

        class Recording:
            def query(inner, sql, job_config=None):             # noqa: N805
                recorded.append((" ".join(sql.split()), {p.name: getattr(p, "value", None) for p in job_config.query_parameters}))

                return SimpleNamespace(result=lambda: [{"organizacion_dominio_id": "x", "organizacion_id": "x", "dominio": "x", "activo": True, "principal": False}],
                                       num_dml_affected_rows=1)

        repo = ed.DomainRepository()

        with mock.patch.object(ed.bigquery_service, "client", Recording()):
            repo.organization_is_active("org-secret"); repo.list_for_organization("org-secret"); repo.get("id-secret"); repo.find_by_domain("dom-secret.mx")
            repo.insert("id-secret", "org-secret", "dom-secret.mx", True, "actor-secret"); repo.update("id-secret", dominio="dom-secret.mx", activo=False, principal=False)
            repo.clear_principal_except("org-secret", "id-secret"); repo.is_active_domain("dom-secret.mx")

        return recorded

    def test_parametrizadas_y_sin_borrado_fisico(self):
        for sql, _ in self.run_all():
            for forbidden in ("DELETE", "DROP", "TRUNCATE", "MERGE", "OR REPLACE", "ALTER"):
                self.assertNotIn(forbidden, sql.upper())
            self.assertNotIn("secret", sql.lower())

    def test_la_elegibilidad_exige_dominio_activo_y_organizacion_activa_con_igualdad_exacta(self):
        sql = next(s for s, _ in self.run_all() if "LIMIT 1" in s and "JOIN" in s)

        for needle in ("d.dominio = @domain", "d.activo = TRUE", "o.activo = TRUE", "o.organizacion_id = d.organizacion_id"):
            self.assertIn(needle, sql)
        self.assertNotIn("LIKE", sql)
        self.assertNotIn("ENDS_WITH", sql.upper())

    def test_las_columnas_de_update_salen_de_una_lista_fija(self):
        with self.assertRaises(ValueError):
            ed.DomainRepository().update("x", organizacion_id="otra")

    def test_usa_la_tabla_existente_sin_cambiar_el_esquema(self):
        source = (ROOT / "backend" / "app" / "services" / "email_domains.py").read_text(encoding="utf-8")

        self.assertIn("organizacion_dominios", source)
        for forbidden in ("CREATE TABLE", "ADD COLUMN", "ALTER TABLE"):
            self.assertNotIn(forbidden, source)


class Docs(unittest.TestCase):
    def test_la_documentacion_cubre_el_modelo(self):
        text = (ROOT / "docs" / "dominios-organizacion.md").read_text(encoding="utf-8")

        for needle in ("ALLOWED_EMAIL_DOMAINS", "organizacion_dominios", "Normalización", "principal", "DOMAIN_EXISTS", "SUPER_ADMIN", "ADMIN", "solo lectura",
                       "Authorized domains", "ORG_DOMAIN_CREATED", "ORG_DOMAIN_PRIMARY_CHANGED", "invalidate_user_access", "No se infiere", "has_platform_access",
                       "Un dominio permitido nunca concede acceso automáticamente a Catalog Manager."):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
