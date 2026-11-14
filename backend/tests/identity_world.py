"""Ayuda de pruebas: BigQuery simulado, CON ESTADO y SEGURO PARA HILOS, para la identidad unica de un catalogo (crear / reactivar). Sin red.

ES UNA SIMULACION: no ejecuta SQL ni demuestra el comportamiento real de BigQuery (eso lo demuestra la prueba DEV real, docs/catalog-identity-uniqueness.md §7). Modela, de forma explicita, lo MEDIDO en
DEV para las transacciones con fila de control (docs/catalog-field-batch-concurrency-dev-test.md, rondas 2-3):

  * La transaccion toma su INSTANTANEA al empezar (BEGIN). Sus lecturas ven solo esa instantanea.
  * El primer paso es un UPDATE de la fila REAL de `catalog_identity_control`: aborta («concurrent update») si la tabla de control fue modificada por una transaccion CONFIRMADA despues de la
    instantanea, o si otra transaccion abierta la esta modificando ahora. Sin fila (o duplicada) lanza CATALOG_IDENTITY_CONTROL_MISSING sin escribir nada.
  * Las escrituras se preparan aparte y solo se aplican en el COMMIT; el COMMIT tambien aborta si la tabla de control cambio desde la instantanea (gana el primero que confirma).
  * Cualquier excepcion (incluidos los RAISE) descarta lo preparado y libera el control: rollback.

La coordinacion entre hilos vive SOLO en este doble (el «almacenamiento»): el servicio no tiene ningun candado ni estado compartido. `pause` introduce latencia entre los pasos para entrelazar los hilos.
"""

import random
import threading
import time

from google.api_core.exceptions import BadRequest, NotFound

import identity_script

CONCURRENT = "Transaction is aborted due to concurrent update against table base-maestra-gn.catalog_manager.catalog_identity_control"
MARKS = ("CATALOG_NAME_EXISTS", "CATALOG_TABLE_EXISTS", "CATALOG_PHYSICAL_TABLE_TAKEN", "CATALOG_IDENTITY_CONTROL_MISSING", "CATALOG_NOT_REACTIVATABLE")


class Job:
    def __init__(self, rows=None, affected=None):
        self._rows = rows or []
        self.num_dml_affected_rows = affected

    def result(self):
        return self._rows


class Row(dict):
    def items(self):
        return super().items()


class IdentityWorld:
    def __init__(self, seed=0, pause=0.0, control_rows=1):
        self.mutex = threading.Lock()                 # protege SOLO el estado de este doble (el «almacenamiento»)
        self.rows = []                                # `catalogos` confirmados
        self.control_rows = control_rows              # filas de la tabla de control (exigidas: exactamente 1)
        self.control_version = 0
        self.control_open = False                     # una transaccion abierta la esta modificando
        self.field_controls = set()
        self.fields = []
        self.random = random.Random(seed)
        self.pause = pause
        self.calls = []
        self.scripts = 0
        self.aborts = 0
        self.script_error = None                      # excepcion a lanzar al ejecutar el script (tras el CONTROL)
        self.hooks = {}                               # nombre -> callable de un solo uso: "after_snapshot", "after_control"
        self.delete_fail = False

    # --- utilidades -----------------------------------------------------------------------------------------------------------
    def _nap(self):
        if self.pause:
            time.sleep(self.random.uniform(0, self.pause))

    def _hook(self, name):
        hook = self.hooks.pop(name, None)

        if hook:
            hook()

    @staticmethod
    def params(job_config):
        return {p.name: p.value for p in (job_config.query_parameters if job_config else [])}

    def add(self, **row):
        base = {"catalogo_id": f"id-{len(self.rows)}", "organizacion_id": "orgA", "nombre": "Cat", "tabla_bigquery": "t", "proyecto_bigquery": "p", "dataset_bigquery": "d",
                "activo": True, "permite_imagenes": False, "ruta_imagenes": None, "borrado_estado": None, "borrado_solicitado": False}
        base.update(row)
        self.rows.append(base)

        return base

    def commit_row(self, **row):
        """Otro actor CONFIRMA una fila: como un COMMIT real, tambien modifica la tabla de control (por eso aborta a quien tenia una instantanea anterior)."""

        with self.mutex:
            self.control_version += 1

        return self.add(**row)

    def committed(self, **filters):
        return [r for r in self.rows if all(r.get(k) == v for k, v in filters.items())]

    # --- predicados K1 / K2 / K3 (los mismos del SQL; la prueba de texto comprueba que el SQL los contiene) ---------------------------
    @staticmethod
    def k1(rows, org, nombre):
        return any(r["organizacion_id"] == org and r["activo"] and r["nombre"].lower() == nombre.lower() for r in rows)

    @staticmethod
    def k2(rows, org, tabla):
        return any(r["organizacion_id"] == org and r["activo"] and r["tabla_bigquery"].lower() == tabla.lower() for r in rows)

    @staticmethod
    def k3(rows, project, dataset, tabla):
        return any(r["proyecto_bigquery"] == project and r["dataset_bigquery"] == dataset and r["tabla_bigquery"].lower() == tabla.lower() for r in rows)

    # --- cliente BigQuery -----------------------------------------------------------------------------------------------------------
    def get_table(self, ref):
        raise NotFound(ref)

    def query(self, sql, job_config=None):
        text = " ".join(sql.split())
        params = self.params(job_config)
        self.calls.append(text)

        if identity_script.is_identity_script(sql):
            return self._transaction(sql, params)

        if text.startswith("SELECT organizacion_id, nombre, tabla_bigquery, proyecto_bigquery"):
            with self.mutex:
                snapshot = [dict(r) for r in self.rows]

            hits = [r for r in snapshot if (r["organizacion_id"] == params["organizacion_id"] and r["activo"] and (r["nombre"].lower() == params["nombre"].lower() or r["tabla_bigquery"].lower() == params["tabla_bigquery"].lower()))
                    or (r["proyecto_bigquery"] == params["proyecto_bigquery"] and r["dataset_bigquery"] == params["dataset_bigquery"] and r["tabla_bigquery"].lower() == params["tabla_bigquery"].lower())]

            return Job([Row(r) for r in hits])

        if text.startswith("SELECT catalogo_id, ruta_imagenes"):
            with self.mutex:
                return Job([Row(r) for r in self.rows if r["organizacion_id"] == params["organizacion_id"] and r.get("permite_imagenes")])

        if text.startswith("DELETE FROM"):
            if self.delete_fail:
                raise BadRequest("boom delete")

            catalog = params.get("catalog_id")

            with self.mutex:
                if ".catalogos_campos`" in text:
                    self.fields = [f for f in self.fields if f.get("catalogo_id") != catalog]
                elif "catalog_field_structure_control" in text:
                    self.field_controls.discard(catalog)
                else:
                    self.rows = [r for r in self.rows if r["catalogo_id"] != catalog]

            return Job(affected=1)

        return Job()

    # --- transaccion de identidad ---------------------------------------------------------------------------------------------------
    def _transaction(self, sql, params):
        creation = "INSERT INTO" in sql.upper()

        with self.mutex:
            snapshot_rows = [dict(r) for r in self.rows]
            snapshot_control = self.control_version
            self.scripts += 1

        self._nap()
        self._hook("after_snapshot")

        holding = False

        try:
            with self.mutex:
                if self.control_version != snapshot_control or self.control_open:
                    self.aborts += 1
                    raise BadRequest(CONCURRENT)

                if self.control_rows != 1:
                    raise BadRequest("CATALOG_IDENTITY_CONTROL_MISSING")

                self.control_open = True
                holding = True

            self._nap()
            self._hook("after_control")

            if self.script_error is not None:
                raise self.script_error

            staged = self._checks_and_stage(creation, sql, params, snapshot_rows)

            self._nap()

            with self.mutex:
                if self.control_version != snapshot_control:
                    self.aborts += 1
                    raise BadRequest(CONCURRENT)

                self._apply(staged)
                self.control_version += 1

            return Job(affected=1)
        finally:
            if holding:
                with self.mutex:
                    self.control_open = False

    def _checks_and_stage(self, creation, sql, params, snapshot):
        if creation:
            if self.k1(snapshot, params["organizacion_id"], params["nombre"]):
                raise BadRequest("CATALOG_NAME_EXISTS")

            if self.k2(snapshot, params["organizacion_id"], params["tabla_bigquery"]):
                raise BadRequest("CATALOG_TABLE_EXISTS")

            if self.k3(snapshot, params["proyecto_bigquery"], params["dataset_bigquery"], params["tabla_bigquery"]):
                raise BadRequest("CATALOG_PHYSICAL_TABLE_TAKEN")

            return ("insert", {
                "catalogo_id": params["catalogo_id"], "organizacion_id": params["organizacion_id"], "nombre": params["nombre"], "tabla_bigquery": params["tabla_bigquery"],
                "proyecto_bigquery": params["proyecto_bigquery"], "dataset_bigquery": params["dataset_bigquery"], "activo": True, "permite_imagenes": params["permite_imagenes"],
                "ruta_imagenes": params["ruta_imagenes"], "borrado_estado": None, "borrado_solicitado": False,
            })

        target = next((r for r in snapshot if r["catalogo_id"] == params["catalogo_id"]), None)
        others = [r for r in snapshot if target and r["organizacion_id"] == target["organizacion_id"] and r["catalogo_id"] != target["catalogo_id"]]

        if target and self.k1(others, target["organizacion_id"], target["nombre"]):
            raise BadRequest("CATALOG_NAME_EXISTS")

        if target and self.k2(others, target["organizacion_id"], target["tabla_bigquery"]):
            raise BadRequest("CATALOG_TABLE_EXISTS")

        if not target or target["activo"] or target.get("borrado_estado"):
            raise BadRequest("CATALOG_NOT_REACTIVATABLE")

        return ("reactivate", params["catalogo_id"])

    def _apply(self, staged):
        kind, value = staged

        if kind == "insert":
            self.rows.append(value)
            self.field_controls.add(value["catalogo_id"])
        else:
            for row in self.rows:
                if row["catalogo_id"] == value:
                    row["activo"] = True
                    row["borrado_solicitado"] = False
