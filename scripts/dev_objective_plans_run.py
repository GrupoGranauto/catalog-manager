"""CAT-OBJETIVOS: guion de la ventana DEV. NO se ha ejecutado contra ningun servicio. Sin CAT-LOOKUP (K/F09 excluidos).

    python scripts/dev_objective_plans_run.py                    # imprime bloques y topes; no importa clientes ni abre conexion
    python scripts/dev_objective_plans_run.py --execute --environment development --window-authorized AAAA-MM-DD --phase 1|2 --ledger <ruta.json> [--previous <libro de la ventana 1>]
    ... --recover      # tras un corte: solo limpia lo anotado en ese libro (borrar antes su .lock, con el proceso anterior terminado)

`--execute` exige la autorizacion del Owner para esa ventana; la fecha debe ser la de hoy. Datos sinteticos (`SYNTHETIC`), capa de servicio sin HTTP ni Firebase.
El arnes sustituye el proveedor de llaves y la comprobacion de catalogos (no hay catalogo real). La publicacion se enciende SOLO en este proceso.
"""

import json
import os
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

ORGANIZATION = "0b1ec710-0000-4000-8000-000000000001"
OTHER_ORGANIZATION = "0b1ec710-0000-4000-8000-000000000002"
PEOPLE = {name: f"0b1ec710-0000-4000-8000-0000000001{index:02d}" for index, name in enumerate(("admin", "admin2", "ana", "beto", "carla", "otro"))}
ROLES = {"admin": "ADMIN", "admin2": "ADMIN", "ana": "EDITOR", "beto": "EDITOR", "carla": "EDITOR", "otro": "ADMIN"}
MEMBER = "centro"
PERIOD = "2030-01"
REPETITIONS = 3
# Publicar no necesita aprobacion (29-12): solo importa que quien publica conserve su acceso.
REVOCATIONS = (("ana", "concesion"), ("ana", "baja"), ("ana", "sin_organizacion"), ("ana", "borrado"))
REJECTED = {"PLAN_APPROVAL_STALE", "PLAN_PUBLISHER_REVOKED", "PLAN_FORBIDDEN"}
PUBLISHER_GRANTS = ["capturar", "publicar"]                              # estar agregado al plan; anular es de quien administra (29-12)
VOID_REVOCATIONS = (("admin", "sin_organizacion"), ("admin", "baja"))
OK, FAIL, INCONCLUSIVE = "OK", "FALLO", "INCONCLUSA"
# Coste maximo de cada caso completo (sentencias, MiB, metadatos, sondeos), con sus preparativos y restauracion. Sale de la simulacion con margen; las autopruebas lo vigilan.
CASE_COST = {
    "migracion": (70, 600, 5, 130), "preparar": (25, 300, 0, 40), "nombre": (30, 400, 4, 40),
    "revocacion_antes": (65, 800, 0, 110), "revocacion_durante": (90, 1200, 5, 130), "revocacion_anular": (100, 1400, 4, 140),
    "misma_clave": (90, 1100, 0, 140), "dos_claves": (90, 1200, 3, 130), "dependientes": (115, 1500, 3, 170), "publicar_anular": (140, 1700, 3, 200),
    "acceso": (60, 700, 0, 100),
}
PHASES = {1: (("M", "prepare"), ("N", "names"), ("R", "revocations")), 2: (("M", "prepare"), ("R", "void_revocations"), ("I", "integrity"), ("A", "access"))}


def person(name: str) -> dict:
    organization = OTHER_ORGANIZATION if name == "otro" else ORGANIZATION
    return {"usuario_id": PEOPLE[name], "email": f"{name}@objetivos.test", "is_super_admin": False, "roles": [{"organizacion_id": organization, "rol": ROLES[name]}]}


def configuration(reconciled: bool = False) -> dict:
    blocks = [{"key": "sucursal", "label": "Por sucursal", "indicators": ["unidades"]}]

    if reconciled:
        blocks.append({"key": "total", "label": "Total", "indicators": ["unidades"]})

    return {
        "version": 1, "calendar_version": "natural-1", "approvers": [],
        "dimensions": [{"key": "sucursal", "label": "Sucursal sintetica", "catalog_id": "qa-sintetico", "label_field_id": "nombre"}],
        "indicators": [{"key": "unidades", "label": "Unidades", "value_type": "entero"}], "blocks": blocks,
        "reconciliations": [{"indicator": "unidades", "block": "total", "against_block": "sucursal"}] if reconciled else [],
        "periods": [{"key": PERIOD, "start": "2030-01-01", "end": "2030-01-31", "calendar_version": "natural-1"}],
    }


def code_of(call) -> str:
    """"OK" o el codigo estable del rechazo. Una detencion del arnes (BaseException) no se captura."""

    try:
        call()
    except Exception as error:                                    # noqa: BLE001 - el resultado del caso es el codigo
        detail = getattr(error, "detail", None)
        return detail.get("code", "ERROR") if isinstance(detail, dict) else f"ERROR:{type(error).__name__}"

    return "OK"


class Scenarios:
    """Solo usa la API del servicio y el adaptador `accounts` (revoke, restore, race): se puede simular completo con dobles.

    Un caso concurrente es OK solo si el resultado es correcto Y hay evidencia de que las dos operaciones se solaparon; sin ella es INCONCLUSA.
    Una violacion de seguridad es FALLO aunque no haya solape.
    """

    def __init__(self, service, accounts, enter=lambda block: None, admit=lambda case, cost: None):
        self.service, self.accounts, self.enter, self._admit = service, accounts, enter, admit
        self.results, self._plans = [], 0
        self._digests: dict = {}

    def admit(self, kind: str) -> None:
        self._admit(kind, CASE_COST[kind])

    def check(self, case: str, expected: str, got, ok: bool, evidence: dict | None = None) -> None:
        verdict = OK if ok else FAIL

        if ok and evidence is not None and evidence["solape"] is not True:
            verdict = INCONCLUSIVE

        self.results.append({"caso": case, "esperado": expected, "obtenido": str(got), "veredicto": verdict, "evidencia": evidence})

    def prepare(self) -> None:
        self.admit("preparar")
        service, admin = self.service, person("admin")
        service.set_approvers(admin, ORGANIZATION, [PEOPLE["beto"]])
        service.set_permissions(admin, ORGANIZATION, PEOPLE["ana"], None, PUBLISHER_GRANTS)
        service.set_permissions(admin, ORGANIZATION, PEOPLE["carla"], None, ["capturar"])
        service.set_permissions(admin, ORGANIZATION, PEOPLE["beto"], None, ["capturar"])

    def approve(self, plan_id: str, block: str = "sucursal", value: str = "10") -> None:
        cell = [{"members": [MEMBER], "indicator": "unidades", "value": value}]
        self.service.save_draft(person("carla"), plan_id, PERIOD, block, 0, cell, None, None)
        digest = self.service.block(person("beto"), plan_id, PERIOD, block)["digest"]
        self.service.approve(person("beto"), plan_id, PERIOD, block, 1, digest)
        self._digests[(plan_id, block)] = digest                # lo que revisa quien publica

    def approved_plan(self, reconciled: bool = False, blocks: tuple = ("sucursal", "total")) -> str:
        """Captura carla, aprueba beto y publica ana: tres personas distintas."""

        self._plans += 1
        plan_id = self.service.create(person("admin"), ORGANIZATION, f"qa plan {self._plans}", "int_objetivos_dev", configuration(reconciled))["plan_id"]
        for block in blocks if reconciled else ("sucursal",):
            self.approve(plan_id, block)

        return plan_id

    def publish_call(self, plan_id: str, key: str, block: str = "sucursal"):
        digest = self._digests.get((plan_id, block))
        return lambda: code_of(lambda: self.service.publish(person("ana"), plan_id, PERIOD, block, key, digest))

    def void_call(self, plan_id: str, key: str):
        cell = {"period": PERIOD, "block": "sucursal", "members": [MEMBER], "indicator": "unidades"}
        return lambda: code_of(lambda: self.service.void(person("admin"), plan_id, cell, "prueba sintetica", key))

    def publish(self, plan_id: str, key: str, block: str = "sucursal"):
        return self.publish_call(plan_id, key, block)()

    def published(self, plan_id: str) -> int:
        return self.service.history(person("admin"), plan_id, None, None, None, 100, 0)["total"]

    def names(self) -> None:
        for round_ in range(REPETITIONS):
            def create(admin):
                return lambda: code_of(lambda: self.service.create(person(admin), ORGANIZATION, f"Nombre repetido {round_}", "int_objetivos_dev", configuration()))

            self.admit("nombre")
            got, evidence = self.accounts.race(create("admin"), create("admin2"))
            self.check(f"nombres simultaneos {round_ + 1}", "un alta y un rechazo", got,
                       got.count("OK") == 1 and set(got) - {"OK"} <= {"PLAN_NAME_DUPLICATE", "PLAN_CONCURRENT_UPDATE"}, evidence)

    def revocation_race(self, case: str, operation, plan_id: str, who: str, how: str, base: int) -> str:
        """Publicar o anular contra una revocacion. `base`: lotes publicados antes de la carrera."""

        try:
            revoke = lambda: code_of(lambda: self.accounts.revoke(who, how))      # noqa: E731
            (got, revoked), evidence = self.accounts.race(operation, revoke)
        finally:
            self.accounts.restore(who, how)

        total = self.published(plan_id)
        operation_commit, revocation_commit = evidence["commit"]

        if revoked != "OK":
            ok, text = False, f"{got}; REVOCACION NO APLICADA: {revoked}"
        elif got != "OK":
            ok, text = got in REJECTED | {"PLAN_CONCURRENT_UPDATE"} and total == base, got
        else:
            after = operation_commit is not None and revocation_commit is not None and operation_commit < revocation_commit
            ok, text = after and total == base + 1, f"OK (confirmo antes que la revocacion: {after})"

            if operation_commit is None or revocation_commit is None:          # sin horas no se puede ni acusar ni absolver
                ok, text, evidence = total == base + 1, "OK (sin hora de confirmacion)", {**evidence, "solape": None}

        self.check(case, "rechazo sin lote, o confirmacion anterior a la revocacion", text, ok, evidence)

        return got

    def revocations(self) -> None:
        plan_id = None

        for who, how in REVOCATIONS:
            self.admit("revocacion_antes")
            plan_id = plan_id or self.approved_plan()

            try:
                self.accounts.revoke(who, how)
                got = self.publish(plan_id, f"{who}-{how}-antes")
            finally:
                self.accounts.restore(who, how)

            self.check(f"{who} {how} antes", "rechazo sin lote", got, got in REJECTED and self.published(plan_id) == 0)

            if got == "OK":
                plan_id = None

            self.admit("revocacion_durante")
            plan_id = plan_id or self.approved_plan()

            if self.revocation_race(f"{who} {how} durante publicar", self.publish_call(plan_id, f"{who}-{how}-durante"), plan_id, who, how, 0) == "OK":
                plan_id = None                                    # el borrador se consumio: otro plan para el siguiente caso

    def void_revocations(self) -> None:
        for who, how in VOID_REVOCATIONS:
            self.admit("revocacion_anular")
            plan_id = self.approved_plan()
            got = self.publish(plan_id, "previa")

            if got != "OK":
                self.check(f"{who} {how} durante anular", "publicacion previa", got, False)
                continue

            self.revocation_race(f"{who} {how} durante anular", self.void_call(plan_id, f"anular-{how}"), plan_id, who, how, 1)

    def integrity(self) -> None:
        self.admit("misma_clave")
        plan_id = self.approved_plan()
        got = [self.publish(plan_id, "misma"), self.publish(plan_id, "misma")]
        self.check("misma clave dos veces", "un solo lote", got, got == ["OK", "OK"] and self.published(plan_id) == 1)

        got = self.void_call(plan_id, "anular-1")()
        self.check("anular lo publicado", "version anulada nueva", got, got == "OK" and self.published(plan_id) == 2)

        self.admit("dos_claves")
        plan_id = self.approved_plan()
        got, evidence = self.accounts.race(self.publish_call(plan_id, "clave-a"), self.publish_call(plan_id, "clave-b"))
        self.check("un borrador, dos claves a la vez", "un solo lote", got, got.count("OK") == 1 and self.published(plan_id) == 1, evidence)

        self.admit("dependientes")
        plan_id = self.approved_plan(reconciled=True)
        got, evidence = self.accounts.race(self.publish_call(plan_id, "dep-a"), self.publish_call(plan_id, "dep-b", "total"))
        self.check("CA-08 bloques dependientes a la vez", "gana solo uno", got, got.count("OK") == 1 and self.published(plan_id) == 1, evidence)

        self.admit("publicar_anular")
        plan_id = self.approved_plan(reconciled=True, blocks=("sucursal",))
        first = self.publish(plan_id, "base")
        self.approve(plan_id, "total")                          # despues de publicar: aprobado antes ya estaria caducado
        got, evidence = self.accounts.race(self.void_call(plan_id, "anular-cruce"), self.publish_call(plan_id, "total-cruce", "total"))
        self.check("anular y publicar dependientes a la vez", "historial igual a lo aceptado", [first, *got],
                   first == "OK" and "OK" in got and set(got) <= {"OK", "PLAN_DRAFT_CONFLICT", "PLAN_CONCURRENT_UPDATE"} and self.published(plan_id) == 1 + got.count("OK"),
                   evidence)

    def access(self) -> None:
        self.admit("acceso")
        plan_id = self.approved_plan()
        cases = (
            ("otra organizacion", {"PLAN_NOT_FOUND"}, lambda: self.service.detail(person("otro"), plan_id)),
            ("editor no agrega usuarios", {"PLAN_FORBIDDEN"}, lambda: self.service.set_permissions(person("carla"), ORGANIZATION, PEOPLE["ana"], None, ["capturar"])),
            ("editor no anula", {"PLAN_FORBIDDEN"}, lambda: self.service.void(person("carla"), plan_id, {"period": PERIOD, "block": "sucursal", "members": [MEMBER], "indicator": "unidades"},
                                                                              "prueba sintetica", "sin-permiso")),
            ("historial de otra organizacion", {"PLAN_NOT_FOUND"}, lambda: self.service.history(person("otro"), plan_id, None, None, None, 10, 0)),
        )

        for name, expected, call in cases:
            got = code_of(call)
            self.check(name, "/".join(expected), got, got in expected)

    def run(self, phase: int) -> list[dict]:
        for block, step in PHASES[phase]:
            self.enter(block)
            getattr(self, step)()

        return self.results


def exit_code(results: list, pending: list) -> int:
    """0 todo OK y limpio; 1 algun FALLO, limpieza pendiente o nada ejecutado; 2 solo quedan pruebas INCONCLUSAS."""

    verdicts = {item["veredicto"] for item in results}

    if not results or FAIL in verdicts or pending:
        return 1

    return 2 if INCONCLUSIVE in verdicts else 0


# --- DEV ----------------------------------------------------------------------------------------------------------------

def _table(name: str) -> str:
    return f"`base-maestra-gn.catalog_manager_dev.{name}`"


class SyntheticMembers:
    """La unica llave sintetica de la ventana, con la forma que el servicio consume (llaves, opciones y contrato)."""

    def __call__(self, dimension, organization_id):
        return frozenset({MEMBER})

    def options(self, dimension, organization_id):
        return [(MEMBER, MEMBER)]

    def contract(self, dimension):
        return {"v": 1, "catalogo_id": "0b1ec710-0000-4000-8000-0000000000c1", "campo_llave_id": "0b1ec710-0000-4000-8000-0000000000c2",
                "campo_presentacion_id": "0b1ec710-0000-4000-8000-0000000000c3"}


def build_service(**kwargs):
    """El servicio de la aplicacion con las dos sustituciones de la ventana: llaves sinteticas y sin comprobacion de catalogo (K/F09 excluidos)."""

    from app.services.objective_plan_service import ObjectivePlanService

    class Service(ObjectivePlanService):
        def _check_catalogs(self, organization_id, configuration):
            return None

        def _snapshots(self, plan):
            return None          # sin origen real: no hay llave que congelar ni controles de referencias que tomar

    return Service(members=SyntheticMembers(), **kwargs)


class DevAccounts:
    """Revocaciones y datos sinteticos por SQL, a traves de la guarda."""

    def __init__(self, guard, service, parameter, config_factory):
        self.guard, self.service, self._p, self._config = guard, service, parameter, config_factory

    def run(self, sql: str, **values):
        job = self.guard.query(sql, job_config=self.config(**values))
        return job, list(job.result())

    def config(self, **values):
        return self._config(query_parameters=[self._p(name, "STRING", value) for name, value in values.items()])

    def probes(self) -> list:
        """Dos scripts sobre la tabla de control recien creada (tiene filas): uno de lectura y una transaccion con UPDATE sin cambio de valor."""

        control = _table("objective_plan_control")
        read = f"SELECT COUNT(revision) FROM {control};\nSELECT COUNT(revision) FROM {control};"      # con columna: COUNT(*) no factura
        write = (f"BEGIN TRANSACTION;\nUPDATE {control} SET revision = revision WHERE organizacion_id = @organizacion;\n"
                 f"SELECT COUNT(revision) FROM {control};\nCOMMIT TRANSACTION;")

        return [(read, self.config()), (write, self.config(organizacion=ORGANIZATION))]

    def race(self, first, second):
        return self.guard.race(first, second)

    def _link(self, name: str) -> None:
        self.run(f"INSERT INTO {_table('usuario_organizacion')} (usuario_organizacion_id, usuario_id, organizacion_id, rol, activo, fecha_creacion, fecha_actualizacion) "
                 f"VALUES (@id, @usuario_id, @organizacion, @rol, TRUE, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP())",
                 id=PEOPLE[name], usuario_id=PEOPLE[name], organizacion=person(name)["roles"][0]["organizacion_id"], rol=ROLES[name])

    def _user(self, name: str) -> None:
        self.run(f"INSERT INTO {_table('usuarios')} (usuario_id, email, nombre, activo, fecha_creacion, fecha_actualizacion) "
                 f"VALUES (@usuario_id, @email, @nombre, TRUE, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP())",
                 usuario_id=PEOPLE[name], email=person(name)["email"], nombre=f"qa {name}")

    def fixtures(self) -> None:
        for organization, code in ((ORGANIZATION, "QAOBJ1"), (OTHER_ORGANIZATION, "QAOBJ2")):
            self.run(f"INSERT INTO {_table('organizaciones')} (organizacion_id, nombre, codigo, proyecto_bigquery, dataset_catalogos, activo, fecha_creacion, fecha_actualizacion) "
                     f"VALUES (@organizacion, @nombre, @codigo, 'base-maestra-gn', 'raw_catalogos_dev', TRUE, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP())",
                     organizacion=organization, nombre=f"qa objetivos {code}", codigo=code)

        for name in PEOPLE:
            self._user(name)
            self._link(name)

    def revoke(self, who: str, how: str) -> None:
        user = PEOPLE[who]

        if how == "lista":
            self.service.set_approvers(person("admin"), ORGANIZATION, [])
        elif how == "concesion":
            self.service.set_permissions(person("admin"), ORGANIZATION, user, None, [])
        elif how == "baja":
            self.run(f"UPDATE {_table('usuarios')} SET activo = FALSE WHERE usuario_id = @usuario_id", usuario_id=user)
        elif how == "sin_organizacion":
            self.run(f"UPDATE {_table('usuario_organizacion')} SET activo = FALSE WHERE usuario_id = @usuario_id AND organizacion_id = @organizacion",
                     usuario_id=user, organizacion=ORGANIZATION)
        else:                                                         # borrado: misma forma transaccional que la baja definitiva de Usuarios
            self.run(f"BEGIN TRANSACTION;\nDELETE FROM {_table('usuario_organizacion')} WHERE usuario_id = @usuario_id;\n"
                     f"DELETE FROM {_table('usuarios')} WHERE usuario_id = @usuario_id;\nCOMMIT TRANSACTION;", usuario_id=user)

    def restore(self, who: str, how: str) -> None:
        user = PEOPLE[who]

        if how == "lista":
            self.service.set_approvers(person("admin"), ORGANIZATION, [PEOPLE["beto"]])
        elif how == "concesion":
            self.service.set_permissions(person("admin"), ORGANIZATION, user, None, PUBLISHER_GRANTS)
        elif how == "baja":
            self.run(f"UPDATE {_table('usuarios')} SET activo = TRUE WHERE usuario_id = @usuario_id", usuario_id=user)
        elif how == "sin_organizacion":
            self.run(f"UPDATE {_table('usuario_organizacion')} SET activo = TRUE WHERE usuario_id = @usuario_id AND organizacion_id = @organizacion",
                     usuario_id=user, organizacion=ORGANIZATION)
        else:
            self.run(f"DELETE FROM {_table('usuarios')} WHERE usuario_id = @usuario_id", usuario_id=user)
            self.run(f"DELETE FROM {_table('usuario_organizacion')} WHERE usuario_id = @usuario_id", usuario_id=user)
            self._user(who)
            self._link(who)

    def row_plan(self) -> list:
        """(tabla, columna, [(id, parametro, valor)]) en orden de borrado. Solo identificadores sinteticos; la auditoria no esta."""

        people = [(name, "usuario_id", PEOPLE[name]) for name in PEOPLE]
        organizations = [(value[-1], "organizacion", value) for value in (ORGANIZATION, OTHER_ORGANIZATION)]

        return [("usuario_organizacion", "usuario_id", people), ("usuarios", "usuario_id", people), ("organizaciones", "organizacion_id", organizations)]

    def delete_row(self, table: str, column: str, parameter: str, value: str) -> None:
        self.run(f"DELETE FROM {_table(table)} WHERE {column} = @{parameter}", **{parameter: value})

    def synthetic_rows(self, table: str, column: str) -> int:
        rows = self.run(f"SELECT COUNT(*) AS total FROM {_table(table)} WHERE STARTS_WITH({column}, @prefijo)", prefijo="0b1ec710-")[1]

        if not rows:
            raise LookupError("recuento sin respuesta legible")

        return rows[0]["total"]


# Coste maximo de cada paso de limpieza (sentencias, MiB, metadatos, sondeos).
ROW_COST, TABLE_COST = (1, 20, 0, 10), (0, 0, 2, 0)


def cleanup(guard, accounts, ledger, not_found) -> list[str]:
    """Borra SOLO lo sintetico y lo creado por la ventana; reanudable e idempotente. Devuelve lo pendiente. La auditoria no se toca.

    Cada paso se anota ANTES de enviarse y despues con su resultado. Un paso "hecho" no se repite. Uno ambiguo o cortado se reconcilia leyendo el estado real antes de
    volver a borrar. Lo que no quepa en la reserva queda "manual", con la instruccion escrita y sin ejecutar.
    """

    from dev_objective_plans_guard import PROJECT, Stop

    guard.use("G")
    journal, manual = ledger.data["limpieza"], {}
    planned: list[str] = []

    def state(key: str) -> str | None:
        return journal.get(key, {}).get("estado")

    def mark(key: str, value: str, detail: str | None = None) -> None:
        journal.setdefault(key, {"intentos": 0}).update(estado=value, detalle=detail)
        ledger.save()

    def plan(key: str, instruction: str) -> None:
        if key not in planned:
            planned.append(key)

        manual[key] = instruction

    def attempt(key: str, cost: tuple, action) -> None:
        if not guard.fits(cost):
            mark(key, "manual", "no cabe en la reserva de limpieza")
            return

        journal.setdefault(key, {"intentos": 0})["intentos"] += 1
        mark(key, "en_curso")

        try:
            mark(key, action())
        except (Exception, Stop) as error:                    # noqa: BLE001 - no se sabe si se aplico: se reconcilia despues
            mark(key, "ambiguo", type(error).__name__)

    def rows(table: str, column: str, targets: list) -> None:
        check = f"verificar:{table}"
        steps = [(f"fila:{table}:{name}", parameter, value) for name, parameter, value in targets]

        for key, parameter, value in steps:
            plan(key, f"DELETE FROM {_table(table)} WHERE {column} = '{value}'")

        plan(check, f"SELECT COUNT(*) FROM {_table(table)} WHERE STARTS_WITH({column}, '0b1ec710-')  -- debe dar 0")

        if state(check) == "hecho":
            return

        def count() -> str:
            return "hecho" if accounts.synthetic_rows(table, column) == 0 else "pendiente"

        if state(check) or any(state(key) not in (None, "hecho") for key, _, _ in steps):      # hubo un intento sin acreditar: primero se mira
            attempt(check, ROW_COST, count)

            if state(check) != "pendiente":
                if state(check) == "hecho":
                    for key, _, _ in steps:
                        mark(key, "hecho", "acreditado por recuento")

                return

            for key, _, _ in steps:                           # quedan filas: los borrados (idempotentes) se repiten
                mark(key, "pendiente")

        for key, parameter, value in steps:
            if state(key) != "hecho":
                attempt(key, ROW_COST, lambda parameter=parameter, value=value: accounts.delete_row(table, column, parameter, value) or "hecho")

        attempt(check, ROW_COST, count)

        if state(check) == "hecho":                           # sin filas sinteticas: tambien queda acreditado el borrado de respuesta perdida
            for key, _, _ in steps:
                if state(key) != "hecho":
                    mark(key, "hecho", "acreditado por recuento")

    def resource(kind: str, reference: str, read, delete) -> None:
        key = f"{kind}:{reference}"
        plan(key, f"Comprobar en consola que {reference} es de esta ventana y borrarlo")

        if state(key) in ("hecho", "ajeno"):
            return

        def remove() -> str:
            try:
                found = read(reference)                       # sirve de reconciliacion: si ya no existe, no se borra de nuevo
            except not_found:
                return "hecho"

            made = ledger.data["dataset_creado"] if kind == "dataset" else None

            if not guard.owns(found) or (made not in (None, "None") and str(found.created) != made):
                return "ajeno"

            delete(reference)
            return "hecho"

        attempt(key, TABLE_COST, remove)

    def sweep() -> None:
        if ledger.data["filas_sembradas"]:
            for table, column, targets in accounts.row_plan():
                rows(table, column, targets)

        for dataset_name, table in reversed(ledger.data["creados"]):
            resource("tabla", f"{PROJECT}.{dataset_name}.{table}", guard.get_table, guard.delete_table)

        for name in ledger.data["datasets"]:
            resource("dataset", f"{PROJECT}.{name}", guard.get_dataset, guard.delete_dataset)

        for name in ledger.data["datasets_en_duda"]:          # la creacion quedo sin respuesta: solo se puede acreditar que no existe
            key = f"dataset_en_duda:{PROJECT}.{name}"
            plan(key, f"Revisar en consola {PROJECT}.{name}: no se puede acreditar quien lo creo; no se borra solo")

            def absent(reference=f"{PROJECT}.{name}") -> str:
                try:
                    guard.get_dataset(reference)
                except not_found:
                    return "hecho"

                return "ajeno"

            if state(key) != "hecho":
                attempt(key, TABLE_COST, absent)

    sweep()

    if any(state(key) in ("ambiguo", "pendiente") for key in planned):      # una sola reconciliacion inmediata, dentro de la reserva
        sweep()

    pending = [f"{key}: {state(key)}" for key in planned if state(key) != "hecho"]
    ledger.data["pendiente_limpieza"] = pending
    ledger.data["recuperacion_manual"] = [manual[key] for key in planned if state(key) != "hecho"]
    ledger.save()

    return pending


def closed_well(path: str | None) -> bool:
    """La ventana 2 solo arranca si el libro de la ventana 1 acredita un cierre satisfactorio: todo OK y nada por limpiar."""

    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data["fase"] == 1 and data["cierre"]["codigo"] == 0 and data["pendiente_limpieza"] == [] and bool(data["resultados"])
    except (TypeError, OSError, ValueError, KeyError):
        return False


def execute(ledger_path: str, phase: int, recover: bool = False, previous: str | None = None) -> int:
    if phase == 2 and not recover and not closed_well(previous):
        sys.exit("La ventana 2 exige el libro de una ventana 1 cerrada sin fallos, sin inconclusas y sin limpieza pendiente. No se hizo nada.")

    os.environ.update({"ENVIRONMENT": "development", "GOOGLE_CLOUD_PROJECT": "base-maestra-gn", "CATALOG_MANAGER_DATASET": "catalog_manager_dev",
                       "OBJECTIVE_PLANS_ENABLED": "true"})

    from google.api_core.exceptions import NotFound
    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    from app.config import settings
    from app.services.bigquery_service import bigquery_service
    from dev_objective_plans_guard import ACCOUNT, CONTROL, OWN_TABLES, PLANS, PROJECT, GuardedClient, Ledger, use_phase
    from migrate_catalog_access_schema import token
    from migrate_objective_plans import apply_plan

    if (str(settings.environment.value), settings.google_cloud_project, settings.catalog_manager_dataset) != ("development", PROJECT, CONTROL):
        sys.exit("La configuracion cargada no es la de DEV. No se hizo nada.")

    settings.objective_plans_publication_enabled = True           # solo en este proceso aislado

    client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))      # token() exige bdccenter; antes de abrir el libro

    if recover and not Path(ledger_path).exists():
        sys.exit("No hay libro que recuperar. No se hizo nada.")

    use_phase(phase)
    ledger = Ledger(ledger_path)

    if ledger.data.setdefault("fase", phase) != phase:
        ledger.close()
        sys.exit("Ese libro es de la otra fase. No se hizo nada.")

    guard = GuardedClient(client, ledger, ACCOUNT, bigquery.QueryJobConfig, script_options=bigquery.ScriptOptions)
    bigquery_service.client = guard

    service = build_service()
    accounts = DevAccounts(guard, service, bigquery.ScalarQueryParameter, bigquery.QueryJobConfig)
    scenarios = Scenarios(service, accounts, guard.use, guard.admit)
    started, completed = recover, False
    pending = []

    try:
        if not recover:
            guard.use("P0")

            for name in sorted(OWN_TABLES):
                try:
                    guard.get_table(f"{PROJECT}.{CONTROL}.{name}")
                    sys.exit(f"Ya existe {name} en DEV: no es un entorno limpio. No se hizo nada.")
                except NotFound:
                    pass

            for name in ("usuarios", "usuario_organizacion", "organizaciones"):
                if (guard.get_table(f"{PROJECT}.{CONTROL}.{name}").num_bytes or 0) > 5 * 1024 * 1024:
                    sys.exit(f"{name} es mayor que lo previsto para el presupuesto. No se hizo nada.")

            guard.use("M")
            guard.admit("migracion", CASE_COST["migracion"])
            region = guard.get_dataset(f"{PROJECT}.{CONTROL}").location
            dataset = bigquery.Dataset(f"{PROJECT}.{PLANS}")
            dataset.location = region
            guard.create_dataset(dataset)                             # falla si ya existe: no se reutiliza lo ajeno
            started = True
            ledger.data["filas_sembradas"] = True                 # la intencion se anota antes: un corte a media siembra tambien se limpia
            ledger.save()
            accounts.fixtures()

            for _ in range(2):                                        # la segunda pasada no debe cambiar nada
                apply_plan(guard, "development", ORGANIZATION)

            ledger.data["migracion_completa"] = True
            guard.accredit_script_limit(accounts.probes())            # sin esto no sale ninguna transaccion
            scenarios.run(phase)
            completed = True
    finally:
        try:
            if started:
                pending = cleanup(guard, accounts, ledger, NotFound)
        finally:
            if not recover:                                       # una recuperacion no reescribe los resultados de la ventana
                ledger.data["resultados"] = scenarios.results

                if completed:                                     # un corte o una detencion nunca cuentan como cierre
                    ledger.data["cierre"] = {"codigo": exit_code(scenarios.results, pending)}

            ledger.save()
            ledger.close()
            print(json.dumps({"resultados": scenarios.results, "pendiente_limpieza": pending,
                              "auditoria_residual": len(ledger.data["auditoria_residual"])}, indent=1, ensure_ascii=False))

    return (1 if pending else 0) if recover else exit_code(scenarios.results, pending)


def option(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else None


def main(argv: list[str], today: date | None = None, run=execute) -> int:
    if "--execute" not in argv:
        from dev_objective_plans_guard import CEILINGS, limit, totals, use_phase

        for phase, ceiling in CEILINGS.items():
            use_phase(phase)

            for block, (sentences, mib, metadata) in ceiling.items():
                print(f"fase {phase} {block:3} {sentences:5} sentencias {mib:6} MiB {metadata:4} metadatos")

            print(f"fase {phase} global {' / '.join(map(str, totals(ceiling)))}; efectivo sin limpieza {limit(None, 0)} / {limit(None, 1)} / {limit(None, 2)}")

        use_phase(1)
        print("Dry-run: no se ejecuto nada.")
        return 0

    ledger, phase = option(argv, "--ledger"), option(argv, "--phase")

    if option(argv, "--environment") != "development" or option(argv, "--window-authorized") != str(today or datetime.now().date()) or not ledger or phase not in ("1", "2"):
        sys.exit("--execute exige --environment development, --window-authorized <fecha de hoy>, --phase 1|2 y --ledger <ruta>. No se hizo nada.")

    if "--recover" in argv:
        return run(ledger, int(phase), True)

    if phase == "2" and not option(argv, "--previous"):
        sys.exit("La fase 2 exige --previous <libro de la ventana 1>. No se hizo nada.")

    return run(ledger, int(phase), False, option(argv, "--previous"))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
