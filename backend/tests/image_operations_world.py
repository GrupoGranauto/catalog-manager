"""Mundo simulado de E3: BigQuery en memoria que entiende SOLO el SQL de image_journal (reserva, confirmacion en una transaccion, transiciones y lecturas) y un almacenamiento en memoria con la
misma semantica que el FTPS (un renombrado que sobrescribe hace fallar la prueba). Los dos admiten fallar antes o despues de cualquier paso. Cualquier otra consulta falla la prueba."""

import ftplib
import re
import threading
from datetime import datetime, timezone

from google.api_core.exceptions import BadRequest, NotFound, ServiceUnavailable

HOLDS = ("RESERVED", "RECEIVED", "ABORTING", "CLEANUP_FAILED")


class Boom(ConnectionError):
    """Corte de red: quien llama no sabe si el paso llego a hacerse."""


class Faults:
    """Falla UNA vez en el paso numero `at` (antes o despues de aplicarlo). Sin `at` solo cuenta."""

    def __init__(self):
        self.lock = threading.Lock()
        self.arm(None, False)

    def arm(self, at, after):
        self.at, self.after, self.count, self.fired = at, after, 0, None

    def step(self, name, action):
        with self.lock:
            self.count += 1
            mine = self.count == self.at

        if mine and not self.after:
            self.fired = name
            raise Boom(name)

        value = action()

        if mine:
            self.fired = name
            raise Boom(name)

        return value


class Job:
    def __init__(self, rows=(), affected=None):
        self.rows, self.num_dml_affected_rows = rows, affected

    def result(self, **_):
        return iter(self.rows)


def _moment(seconds):
    """El reloj simulado como lo entrega BigQuery (TIMESTAMP con microsegundos)."""

    return datetime.fromtimestamp(seconds, timezone.utc)


def _values(config):
    values = {}

    for param in config.query_parameters:
        if hasattr(param, "values"):
            values[param.name] = [dict(item.struct_values) if hasattr(item, "struct_values") else item for item in param.values]
        else:
            values[param.name] = param.value

    return values


class BigQuery:
    def __init__(self, faults):
        self.faults, self.lock, self.now = faults, threading.RLock(), 1000.0
        self.operations, self.records, self.audit, self.lock_row = {}, {}, [], True
        self.aborts, self.statements = 0, []

    def query(self, sql, job_config=None, **_):
        params, kind = _values(job_config), self._kind(sql)
        self.statements.append(kind)

        def run():
            with self.lock:
                if kind != "select" and self.aborts > 0:
                    self.aborts -= 1
                    raise BadRequest("Transaction is aborted due to concurrent update against table")

                return getattr(self, f"_{kind}")(sql, params)

        try:
            return self.faults.step(f"bq:{kind}", run)
        except Boom as error:
            raise ServiceUnavailable(str(error)) from None

    @staticmethod
    def _kind(sql):
        text = sql.strip()
        journal = "operaciones_registro_imagen" in text

        if text.startswith("MERGE") and journal:
            return "reserve"
        if text.startswith("BEGIN TRANSACTION"):
            return "supersede" if "cm_img_superseded" in text else "confirm"
        if text.startswith("UPDATE") and journal:
            if "UNNEST(@rec)" in text:
                return "receive"
            if "fence = fence + 1" in text:
                return "cancel"
            if "SET datos = @datos, actualizado" in text:
                return "savedata"
            return "takeover" if "@siguiente" in text else "move"
        if text.startswith("SELECT datos, vence_en") and journal:
            return "loadrec"
        if text.startswith("SELECT") and journal:
            return "select"

        raise AssertionError(f"consulta no prevista: {text[:120]}")

    def _holder(self, carpeta, archivo, replaces=None):
        return next((op for op in self.operations.values() if op["estado"] in HOLDS and op["carpeta"] == carpeta and op["archivo"].lower() == archivo.lower() and op["operacion_id"] != replaces), None)

    def _reserve(self, sql, params):
        if not self.lock_row:
            return Job(affected=0)

        new = [op for op in params["operaciones"] if op["operacion_id"] not in self.operations and self._holder(op["carpeta"], op["archivo"], op.get("reemplaza")) is None]

        for op in new:
            self.operations[op["operacion_id"]] = {**op, "lease_hasta": self.now + 180, "actualizado": self.now}

        return Job(affected=len(new) + 1)

    def _confirm(self, sql, params):
        """Todo o nada, en el orden del script."""

        finish = params["img_fin"]
        rows = [self.operations.get(item["id"]) for item in finish]

        deferred = "T.estado = 'RECEIVED'" in sql
        wanted = "RECEIVED" if deferred else "RESERVED"

        if any(row is None or row["fence"] != item["fence"] or row["estado"] != wanted or (deferred and row.get("vence_en", 0) <= self.now) for row, item in zip(rows, finish, strict=True)):
            raise BadRequest("Assertion failed: cm_img_fence")

        records, audit = {key: dict(value) for key, value in self.records.items()}, list(self.audit)

        for statement in [part.strip() for part in sql.split(";")][1:]:
            insert = re.match(r"INSERT INTO `([^`]+)`\s*\((.*?)\)\s*VALUES\s*(\(.*\))$", statement, re.S)

            if insert:
                names = [name.strip().strip("`") for name in insert.group(2).split(",")]

                for values in re.findall(r"\(((?:[^()]|\(\))*)\)", insert.group(3)):          # una o varias filas
                    row = {name: params[value.strip()[1:]] for name, value in zip(names, values.split(","), strict=True) if value.strip().startswith("@")}

                    if insert.group(1) == "P.d.t".replace("P", insert.group(1).split(".")[0]):
                        assert row["registro_id"] not in records, "registro duplicado"
                        records[row["registro_id"]] = row
                    else:
                        audit.append(row)
            elif statement.startswith("UPDATE") and "operaciones_registro_imagen" not in statement:
                prefix = re.search(r"registro_id = @(r\d+_)registro_id", statement).group(1)
                column = re.search(r"SET `([^`]+)`", statement).group(1)
                row = records.get(params[f"{prefix}registro_id"])

                if row is None or (row.get(column) or "") != params[f"{prefix}previous"]:
                    raise BadRequest("Assertion failed: cm_img_record")

                row[column] = params[f"{prefix}filename"]

        for row, item in zip(rows, finish, strict=True):
            row.update(estado=item["estado"], error_code=None, lease_hasta=self.now, actualizado=self.now)

            if deferred:
                row["datos"] = None

        self.records, self.audit = records, audit

        return Job(affected=1)

    def _receive(self, sql, params):
        done = 0

        for item in params["rec"]:
            row = self.operations.get(item["id"])

            if row is not None and row["fence"] == item["fence"] and row["estado"] == "RESERVED":
                row.update(estado="RECEIVED", datos=item["datos"], vence_en=self.now + params["vigencia"], error_code=None, actualizado=self.now, lease_hasta=self.now + 180)
                done += 1

        return Job(affected=done)

    def _supersede(self, sql, params):
        new, old = self.operations.get(params["id"]), self.operations.get(params["viejo"])

        if new is None or new["fence"] != params["fence"] or new["estado"] != "RESERVED":
            raise BadRequest("Assertion failed: cm_img_fence")

        if (old is None or old["estado"] != "RECEIVED" or (old["usuario_id"], old["organizacion_id"], old["catalogo_id"]) != (params["usuario"], params["org"], params["cat"])
                or old.get("vence_en", 0) <= self.now or ("vence_en = @vence" in sql and _moment(old["vence_en"]) != params["vence"])):
            raise BadRequest("Assertion failed: cm_img_superseded")

        new.update(estado="RECEIVED", datos=params["datos"], vence_en=old["vence_en"], error_code=None, actualizado=self.now, lease_hasta=self.now + 180)
        old.update(estado="ABORTING", fence=old["fence"] + 1, token=params["token_viejo"], error_code="SUPERSEDED", datos=None, actualizado=self.now, lease_hasta=self.now)

        return Job(affected=1)

    def _cancel(self, sql, params):
        row = self.operations.get(params["id"])

        if row is None or row["estado"] != "RECEIVED" or ("@usuario" in sql and row["usuario_id"] != params["usuario"]) or ("vence_en <=" in sql and row.get("vence_en", 0) > self.now):
            return Job(affected=0)

        row.update(estado="ABORTING", fence=row["fence"] + 1, token=params["token"], error_code=params["codigo"], datos=None, actualizado=self.now, lease_hasta=self.now)

        return Job(affected=1)

    def _savedata(self, sql, params):
        row = self.operations.get(params["id"])

        if row is None or row["fence"] != params["fence"] or row["estado"] != "RECEIVED":
            return Job(affected=0)

        row["datos"] = params["datos"]

        return Job(affected=1)

    def _loadrec(self, sql, params):
        row = self.operations.get(params["id"])

        if row is None or row["estado"] != "RECEIVED":
            return Job([])

        return Job([{"datos": row.get("datos"), "vencida": row.get("vence_en", 0) < self.now, "vence_en": _moment(row.get("vence_en", 0))}])

    def _takeover(self, sql, params):
        row = self.operations.get(params["id"])

        if row is None or row["fence"] != params["fence"] or row["estado"] != params["desde"] or row["lease_hasta"] > self.now:
            return Job(affected=0)

        row.update(fence=params["siguiente"], token=params["token"], estado=params["estado"], sha256=params["sha"] or row["sha256"], intentos=row["intentos"] + 1, lease_hasta=self.now + 180)

        return Job(affected=1)

    def _move(self, sql, params):
        row = self.operations.get(params["id"])

        if row is None or row["fence"] != params["fence"] or row["estado"] != params["desde"]:
            return Job(affected=0)

        row.update(estado=params["estado"], error_code=params["error"], lease_hasta=self.now, actualizado=self.now)

        return Job(affected=1)

    def _select(self, sql, params):
        def match(op):
            holds = op["estado"] in HOLDS

            if "@gracia" in sql:
                stale = ("ABORTING", "CLEANUP_PENDING") + (("CLEANUP_FAILED",) if "'CLEANUP_FAILED'" in sql else ())

                return op["lease_hasta"] < self.now and (
                    op["estado"] in stale or op["estado"] == "RESERVED" and (op["tipo"] == "RENAME" or op["lease_hasta"] < self.now - params["gracia"]))

            if "@nombres" in sql:
                return op["operacion_id"] in params["ids"] or holds and op["carpeta"] + op["archivo"].lower() in params["nombres"]

            if "estado = 'RECEIVED'" in sql:
                if "error_code = 'SUPERSEDED'" in sql and op["estado"] == "ABORTING" and op.get("error_code") == "SUPERSEDED":
                    return True

                return op["estado"] == "RECEIVED" and ("@usuario" not in sql or (op["usuario_id"], op["catalogo_id"], op["tipo"]) == (params["usuario"], params["catalogo"], "CREATE"))

            if "@carpeta" in sql:
                return holds and op["carpeta"] == params["carpeta"] and op["archivo"].lower() == params["archivo"].lower()

            return op["operacion_id"] == params["id"]

        found = [op for op in list(self.operations.values()) if match(op)]

        if "estado = 'RECEIVED'" in sql:
            found.sort(key=lambda op: op.get("vence_en", 0))

        return Job([{**op, "vence_en": _moment(op.get("vence_en", 0)), "lease_vencida": op["lease_hasta"] < self.now, "lease_en": max(int(op["lease_hasta"] - self.now), 0), "vencida": op.get("vence_en", 0) < self.now, "datos": op.get("datos")}
                    for op in found])

    def get_table(self, ref, **_):
        raise NotFound(str(ref))


class Disk:
    """Arbol de archivos compartido por todas las conexiones."""

    def __init__(self):
        self.files, self.folders, self.lock = {}, {"/public_html/Fotos/OrgA/", "/public_html/Fotos/OrgA/fotos/"}, threading.RLock()

    def listing(self, folder):
        with self.lock:
            files = [path[len(folder):] for path in self.files if path.startswith(folder) and "/" not in path[len(folder):]]
            folders = [path[len(folder):-1] for path in self.folders if path != folder and path.startswith(folder) and path.count("/") == folder.count("/") + 1]

            return files + folders


class Ftp:
    """Cliente con los metodos de ftplib que usa la aplicacion."""

    def __init__(self, disk, faults):
        self.disk, self.faults, self.folder = disk, faults, "/"

    def _path(self, name):
        return name if name.startswith("/") else self.folder + name

    def _step(self, name, action):
        def locked():
            with self.disk.lock:
                return action()

        return self.faults.step(f"ftp:{name}", locked)

    def cwd(self, folder):
        folder = folder.rstrip("/") + "/"

        if folder not in self.disk.folders:
            raise ftplib.error_perm("550 no existe")

        self.folder = folder

    def nlst(self, *args):
        return self._step("nlst", lambda: self.disk.listing(self.folder))

    def mkd(self, folder):
        self._step("mkd", lambda: self.disk.folders.add(folder.rstrip("/") + "/"))

    def storbinary(self, command, stream):
        path = self._path(command.split(" ", 1)[1])
        self._step("stor", lambda: self.disk.files.__setitem__(path, stream.read()))

    def size(self, name):
        return self._step("size", lambda: len(self.disk.files[self._path(name)]))

    def retrbinary(self, command, callback):
        path = self._path(command.split(" ", 1)[1])

        if path not in self.disk.files:
            raise ftplib.error_perm("550 no existe")

        callback(self._step("retr", lambda: self.disk.files[path]))

    def rename(self, old, new):
        old, new = self._path(old), self._path(new)

        if old not in self.disk.files:
            raise ftplib.error_perm("550 no existe")

        def action():
            assert new not in self.disk.files, f"SOBRESCRITURA de {new}"
            self.disk.files[new] = self.disk.files.pop(old)

        self._step("rename", action)

    def voidcmd(self, command):
        self._step("noop", lambda: None)

    def quit(self):
        pass

    def close(self):
        pass
