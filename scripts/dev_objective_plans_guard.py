"""CAT-OBJETIVOS: guardas de la ventana DEV. Envuelve el cliente de BigQuery y falla cerrado. NO se ha ejecutado contra ningun servicio.

Solo existen las operaciones de `GuardedClient`; cualquier otro metodo del cliente detiene la ejecucion. Cada envio se comprueba ANTES: identidad, referencias, sentencias, filas
sinteticas, topes del bloque, tope global y duracion de la ventana. Se aparta el maximo que podria facturar y despues se sustituye por lo facturado.

Bytes: una consulta suelta lleva `maximum_bytes_billed`. Para un SCRIPT o transaccion no esta documentado que ese tope rija, asi que se BLOQUEA hasta que la sonda
(`accredit_script_limit`) demuestre en la propia ventana que `script_options.statement_byte_budget` se aplica.

Presupuesto: fuera de la limpieza rige el menor entre el 80 % del techo y el techo global menos la reserva de G. Cada envio, sondeo y llamada de metadatos se cuenta antes de salir;
los reintentos HTTP de la libreria estan apagados (`retry=None`).
"""

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.services import objective_plan_schema as schema

PROJECT, CONTROL, PLANS = "base-maestra-gn", "catalog_manager_dev", "int_objetivos_dev"
ACCOUNT = "bdccenter@grupogranauto.mx"
SYNTHETIC = "0b1ec710-"                     # prefijo de TODOS los usuarios y organizaciones que crea la ventana
MIB = 1024 * 1024
QUERY_CAP, SCRIPT_CAP, CLEANUP_CAP = 64 * MIB, 384 * MIB, 20 * MIB
TABLE_MINIMUM = 10 * MIB                     # minimo facturable por tabla referenciada
JOB_TIMEOUT_MS = 120_000
POLLS_PER_JOB, POLL_CEILING, POLL_RESERVE = 150, 8000, 600      # sondeos del estado de un trabajo: contador aparte, con su reserva de limpieza
RENDEZVOUS_SECONDS = 60
WINDOW = timedelta(hours=2)
CLOCK_SKEW = timedelta(seconds=30)           # margen entre el reloj local y el de BigQuery

SHARED_TABLES = frozenset({"usuarios", "usuario_organizacion", "organizaciones", "auditoria"})     # ya existen en DEV y son de todos
OWN_TABLES = frozenset(f"{schema.METADATA_PREFIX}_{table}" for table in schema.METADATA_TABLES)

# Bloque: (sentencias, MiB, metadatos). PROPUESTA NO APROBADA. Dos ventanas (fases) con el MISMO total; G es la limpieza y no se transfiere.
#   Fase 1: nombres y publicar contra revocaciones.   Fase 2: anular, integridad y acceso.
CEILINGS = {
    1: {"P0": (0, 0, 20), "M": (110, 1300, 10), "N": (120, 1400, 20), "R": (1000, 12300, 45), "I": (0, 0, 0), "A": (0, 0, 0), "G": (60, 600, 40)},
    2: {"P0": (0, 0, 20), "M": (110, 1300, 10), "N": (0, 0, 0), "R": (260, 3000, 35), "I": (760, 8900, 20), "A": (100, 1800, 10), "G": (60, 600, 40)},
}
CEILING = CEILINGS[1]


def totals(ceiling: dict) -> tuple:
    return tuple(sum(block[i] for block in ceiling.values()) for i in range(3))


GLOBAL_CEILING = totals(CEILING)
STOP_AT = 0.8
NAMES = ("sentencias", "mib", "metadatos")


def use_phase(phase: int) -> None:
    """Elige la tabla de topes de la ventana. Se hace una vez, antes de abrir el libro."""

    global CEILING, GLOBAL_CEILING

    CEILING = CEILINGS[phase]
    GLOBAL_CEILING = totals(CEILING)


def limit(block: str | None, index: int) -> int:
    """Tope vigente. `block=None` es el global. La limpieza (G) usa el techo entero; lo demas nunca puede comerse su reserva."""

    ceiling = GLOBAL_CEILING[index] if block is None else CEILING[block][index]

    if block == "G":
        return ceiling

    if block is None:
        return min(int(ceiling * STOP_AT), ceiling - CEILING["G"][index])

    return int(ceiling * STOP_AT)

_FORBIDDEN = re.compile(r"\b(GRANT|REVOKE|EXPORT|CALL|EXECUTE|LOAD|EXTERNAL_QUERY|SCHEMA|DROP|ALTER|TRUNCATE|MERGE)\b", re.I)
_REFERENCE = re.compile(r"`([^`]*)`")
_UNQUOTED = re.compile(r"(?<![\w@-])(catalog_manager\w*|int_objetivos\w*|raw_catalogos\w*|base-maestra-\w+|gasme-bi)\b", re.I)
_TARGET = re.compile(r"\b(FROM|JOIN|INTO|UPDATE|TABLE|VIEW)\b\s*(?:IF\s+(?:NOT\s+)?EXISTS\s+)?", re.I)
_WRITE = re.compile(r"^(?:BEGIN\s+TRANSACTION\s+)?(INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+`([^`]*)`", re.I)
# Parametros que identifican personas u organizaciones: en tablas compartidas solo pueden valer filas sinteticas.
_IDENTITY = re.compile(r"^(usuario|usuario_id|publicador|aprobador_\d+|organizacion|organizacion_id|id)$")


class Stop(BaseException):
    """BaseException: los `except Exception` de la aplicacion no deben tragarse una detencion."""


def strip_sql(sql: str) -> str:
    """Sin literales ni comentarios; los identificadores entre comillas invertidas se conservan."""

    pattern = re.compile(r"`[^`]*`|'''.*?'''|\"\"\".*?\"\"\"|'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|--[^\n]*|#[^\n]*|/\*.*?\*/", re.S)
    return pattern.sub(lambda m: m.group(0) if m.group(0).startswith("`") else ("''" if m.group(0)[0] in "'\"" else " "), sql)


def segments(sql: str) -> list[str]:
    return [" ".join(part.split()) for part in strip_sql(sql).split(";") if part.strip()]


def billable(sql: str) -> list[int]:
    """Por cada sentencia que toca tablas, cuantas tablas distintas referencia (minimo de facturacion: 10 MiB por tabla)."""

    counts = [len({ref for ref in _REFERENCE.findall(part) if "." in ref}) for part in segments(sql)]
    return [count for count in counts if count]


def _reference(path: str) -> tuple[str, str] | None:
    """(dataset, tabla) si la referencia esta autorizada; si no, None."""

    parts = path.split(".")

    if len(parts) != 3 or parts[0] != PROJECT:
        return None

    _, dataset, table = parts

    if dataset == PLANS or (dataset == CONTROL and table in SHARED_TABLES | OWN_TABLES):
        return dataset, table

    return None


def check_sql(sql: str, parameters: dict) -> list[tuple[str, str]]:
    """Lanza Stop si algo se sale. Devuelve las tablas que la sentencia CREA."""

    text = strip_sql(sql)
    bare = _REFERENCE.sub("`x`", text)

    if text.count("`") % 2 or _FORBIDDEN.search(bare):
        raise Stop(f"BLOQUEADO: sentencia no permitida {(_FORBIDDEN.search(bare) or [''])[0]}")

    if _UNQUOTED.search(bare):
        raise Stop(f"BLOQUEADO: referencia sin comillas a {_UNQUOTED.search(bare).group(0)}")

    for path in _REFERENCE.findall(text):
        if "." in path and _reference(path) is None:
            raise Stop(f"BLOQUEADO: referencia fuera del alcance {path}")

    for match in _TARGET.finditer(text):
        after = text[match.end():]

        if not (after.startswith("(") or re.match(r"UNNEST\s*\(", after, re.I) or re.match(r"`[^`]*\.[^`]*`", after)):
            raise Stop(f"BLOQUEADO: tabla no verificable tras {match.group(1)}: {after[:40]!r}")

    created = []

    for part in segments(sql):
        if re.match(r"CREATE\s+(TABLE|VIEW)\b", part, re.I):
            dataset, table = _reference(_REFERENCE.search(part).group(1))

            if table in SHARED_TABLES:
                raise Stop(f"BLOQUEADO: DDL sobre una tabla compartida {table}")

            created.append((dataset, table))

        write = _WRITE.match(part)

        if write is None or _reference(write.group(2))[1] not in SHARED_TABLES:
            continue

        verb, table = write.group(1).upper().split()[0], _reference(write.group(2))[1]

        if table == "auditoria":
            if verb != "INSERT":
                raise Stop("BLOQUEADO: la auditoria solo admite altas")

            if any(_IDENTITY.match(name) and value is not None and not str(value).startswith(SYNTHETIC) for name, value in parameters.items()):
                raise Stop("BLOQUEADO: fila de auditoria sobre una persona u organizacion no sintetica")
            continue

        if verb != "INSERT" and not re.search(r"\bWHERE\b.*@", part, re.I):
            raise Stop(f"BLOQUEADO: {verb} sin filtro parametrizado sobre {table}")

        identities = {name: value for name, value in parameters.items() if _IDENTITY.match(name) and value is not None}

        if not identities or any(not str(value).startswith(SYNTHETIC) for value in identities.values()):
            raise Stop(f"BLOQUEADO: escritura en {table} fuera de las filas sinteticas")

    return created


class Ledger:
    """Libro en disco: consumo por bloque y objetos creados. Un solo proceso a la vez (archivo de bloqueo)."""

    def __init__(self, path):
        self.path = Path(path)
        self._lock_path = self.path.with_suffix(".lock")

        try:
            os.close(os.open(self._lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            raise Stop("Otro proceso tiene abierto el libro (o quedo el .lock de una ventana interrumpida): una ventana, un proceso") from None

        fresh = {"inicio": datetime.now().isoformat(timespec="seconds"), "bloques": {}, "trabajos": [], "creados": [], "datasets": [], "datasets_en_duda": [],
                 "parada": None, "hallazgos": [], "sondeos": 0, "auditoria_residual": [], "pendiente_limpieza": [],
                 "inicio_utc": datetime.now(timezone.utc).isoformat(), "filas_sembradas": False, "migracion_completa": False, "ddl_fin": [],
                 "dataset_creado": None, "limpieza": {}, "recuperacion_manual": [], "cierre": None}
        self.data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else fresh
        self.save()

    def save(self):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        os.replace(temporary, self.path)

    def close(self):
        self._lock_path.unlink(missing_ok=True)

    def block(self, name):
        return self.data["bloques"].setdefault(name, {"sentencias": 0, "metadatos": 0, "detenido": None})

    def used(self, index, block=None):
        if index == 1:
            return sum(job["mib"] for job in self.data["trabajos"] if block in (None, job["bloque"]))

        names = [block] if block else list(self.data["bloques"])
        return sum(self.block(name)[NAMES[index]] for name in names)


class Job:
    def __init__(self, guard, job, entry, script):
        self._guard, self._job, self._entry, self.is_script = guard, job, entry, script

    def result(self, *args, **kwargs):
        try:
            for _ in range(POLLS_PER_JOB):
                self._guard._poll()

                if self._job.done(retry=None):
                    break

                self._guard.pause(1)
            else:
                raise Stop("DETENCION: un trabajo no termino dentro de sus sondeos")

            self._guard._poll()
            kwargs.update(retry=None, job_retry=None)
            return self._job.result(*args, **kwargs)
        finally:
            self._guard.observe(self._job, self._entry)

    def __getattr__(self, name):
        return getattr(self._job, name)


class GuardedClient:
    def __init__(self, inner, ledger: Ledger, account: str, config_factory, clock=datetime.now, script_options=None, pause=time.sleep):
        if account != ACCOUNT:
            raise Stop(f"Identidad no autorizada: se requiere {ACCOUNT}")

        self._inner, self.ledger, self._config, self._clock = inner, ledger, config_factory, clock
        self._lock = threading.RLock()
        self._local = threading.local()
        self.block_name = None
        self._script_options, self.pause = script_options, pause
        self.script_limit_accredited = False

    def __getattr__(self, name):
        raise Stop(f"BLOQUEADO: operacion de cliente no permitida: {name}")

    # --- topes ---------------------------------------------------------------------------------------------------------
    def use(self, block: str) -> None:
        if block not in CEILING:
            raise Stop("Bloque desconocido")

        self.block_name = block

    def _stop(self, reason: str, everything: bool = False):
        self.ledger.block(self.block_name)["detenido"] = reason

        if everything:
            self.ledger.data["parada"] = reason

        self.ledger.save()
        raise Stop(f"[{self.block_name}] {reason}")

    def _reserve(self, amounts: tuple) -> None:
        name = self.block_name

        if name is None:
            raise Stop("Sin bloque elegido")

        cleanup = name == "G"
        self._alive()

        for index, extra in enumerate(amounts):
            if extra and self.ledger.used(index, name) + extra > limit(name, index):
                self._stop(f"DETENCION: {NAMES[index]} del bloque superaria {limit(name, index)}")

            total = GLOBAL_CEILING[index] if cleanup else limit(None, index)

            if extra and self.ledger.used(index) + extra > total:
                self._stop(f"DETENCION global: {NAMES[index]} superaria {total}", everything=True)

    def _alive(self) -> None:
        name = self.block_name

        if self.ledger.block(name)["detenido"]:
            raise Stop(f"[{name}] bloque detenido: {self.ledger.block(name)['detenido']}")

        if name != "G":
            if self.ledger.data["parada"]:
                raise Stop(f"parada: {self.ledger.data['parada']}")

            if self._clock() - datetime.fromisoformat(self.ledger.data["inicio"]) > WINDOW:
                self._stop("ventana de 2 h agotada", everything=True)

    def admit(self, case: str, cost: tuple) -> None:
        """Un caso solo empieza si cabe ENTERO (sentencias, MiB, metadatos, sondeos) en su bloque y en el global."""

        with self._lock:
            self._alive()

            for index, extra in enumerate(cost[:3]):
                if self.ledger.used(index, self.block_name) + extra > limit(self.block_name, index) or self.ledger.used(index) + extra > (GLOBAL_CEILING[index] if self.block_name == "G" else limit(None, index)):
                    self._stop(f"DETENCION: el caso '{case}' no cabe entero en {NAMES[index]}; no se inicia")

            if len(cost) > 3 and self.ledger.data["sondeos"] + cost[3] > POLL_CEILING - POLL_RESERVE:
                self._stop(f"DETENCION: el caso '{case}' no cabe entero en sondeos; no se inicia", everything=True)

    def _poll(self) -> None:
        with self._lock:
            ceiling = POLL_CEILING if self.block_name == "G" else POLL_CEILING - POLL_RESERVE

            if self.ledger.data["sondeos"] + 1 > ceiling:
                self._stop("DETENCION: sondeos agotados", everything=True)

            self.ledger.data["sondeos"] += 1
            self.ledger.save()                                  # un corte no devuelve sondeos ya gastados

    def fits(self, cost: tuple) -> bool:
        """Si un paso de limpieza cabe en lo que queda de la reserva. No detiene nada: lo que no quepa se documenta para hacerlo a mano."""

        with self._lock:
            if self.ledger.block("G")["detenido"] or self.ledger.data["sondeos"] + cost[3] > POLL_CEILING:
                return False

            return all(self.ledger.used(i, "G") + extra <= limit("G", i) and self.ledger.used(i) + extra <= GLOBAL_CEILING[i] for i, extra in enumerate(cost[:3]))

    def owns(self, resource) -> bool:
        """El objeto se creo dentro de ESTA ventana (hora del servidor). Sin hora legible no se puede afirmar: no se borra."""

        created = getattr(resource, "created", None)

        if created is None:
            return False

        start = datetime.fromisoformat(self.ledger.data["inicio_utc"])
        done = self.ledger.data["migracion_completa"] and self.ledger.data["ddl_fin"]
        end = datetime.fromisoformat(max(self.ledger.data["ddl_fin"])) if done else start + WINDOW

        return start - CLOCK_SKEW <= created <= end + CLOCK_SKEW

    def _metadata(self) -> None:
        with self._lock:
            self._reserve((0, 0, 1))
            self.ledger.block(self.block_name)["metadatos"] += 1
            self.ledger.save()

    # --- consultas -----------------------------------------------------------------------------------------------------
    def query(self, sql, job_config=None, probe: bool = False, **kwargs):
        with self._lock:
            config = job_config or self._config()
            parameters = {p.name: getattr(p, "value", None) for p in (config.query_parameters or [])}
            refs = billable(sql)
            count = len(refs)

            if not count:
                raise Stop("BLOQUEADO: consulta sin tablas reconocibles")

            created = check_sql(sql, parameters)
            script = len(segments(sql)) > 1

            if script:
                if not (probe or self.script_limit_accredited):
                    raise Stop("BLOQUEADO: transaccion sin limite de bytes acreditado")

                budget = max(refs) * TABLE_MINIMUM
                cap = count * budget

                if cap > SCRIPT_CAP:
                    raise Stop(f"BLOQUEADO: el script podria facturar {cap // MIB} MiB")

                config.script_options = self._script_options(statement_byte_budget=MIB if probe else budget)
            else:
                cap = CLEANUP_CAP if self.block_name == "G" else QUERY_CAP

            self._reserve((count, cap // MIB, 0))
            config.maximum_bytes_billed = min(int(config.maximum_bytes_billed or cap), cap)
            config.job_timeout_ms = JOB_TIMEOUT_MS

            if probe:
                config.use_query_cache = False                  # un resultado en cache no facturaria y falsearia la sonda

            self.ledger.block(self.block_name)["sentencias"] += count
            writes = [found for found in map(_WRITE.match, segments(sql)) if found]
            audit = any(found.group(2).endswith(".auditoria") for found in writes)
            entry = {"bloque": self.block_name, "mib": cap / MIB, "sentencias": count, "job_id": None, "estado": "incierto",
                     "escribe": any(not found.group(2).endswith(".auditoria") for found in writes), "script": script, "ddl": bool(created)}
            self.ledger.data["trabajos"].append(entry)
            self.ledger.data["creados"] += [list(item) for item in created if list(item) not in self.ledger.data["creados"]]

            if audit:                                           # rastro de cada fila de auditoria que la ventana deja para siempre
                row = {name: parameters.get(name) for name in ("auditoria_id", "usuario_id", "organizacion_id", "accion")}
                self.ledger.data["auditoria_residual"].append({**row, "estado": "incierto"})
                entry["auditoria"] = len(self.ledger.data["auditoria_residual"]) - 1

            self.ledger.save()                                  # antes de enviar: un corte a medias no pierde la reserva

        side = getattr(self._local, "side", None)

        if side is not None and entry["escribe"]:
            self._meet(side)

        kwargs["job_retry"] = None
        kwargs["retry"] = None

        try:
            job = self._inner.query(sql, job_config=config, **kwargs)
        except Exception:
            entry["estado"] = "error al enviar"
            raise

        entry["job_id"] = getattr(job, "job_id", None)

        if side is not None and entry["escribe"]:
            side["escrituras"].append((job, entry))

        return Job(self, job, entry, script)

    def observe(self, job, entry) -> None:
        with self._lock:
            billed = getattr(job, "total_bytes_billed", None)
            failed = bool(getattr(job, "error_result", None))
            done = getattr(job, "state", None) == "DONE"

            if billed is not None:
                entry["mib"] = billed / MIB
            elif done and not failed:
                entry["mib"] = 0                                # DDL y similares no informan bytes

            entry["estado"] = "error" if failed else ("ok" if done else "incierto")

            if entry.get("ddl") and entry["estado"] == "ok" and getattr(job, "ended", None):
                self.ledger.data["ddl_fin"].append(job.ended.isoformat())

            if "auditoria" in entry and entry["estado"] == "ok":
                self.ledger.data["auditoria_residual"][entry["auditoria"]]["estado"] = "escrita"

            self.ledger.save()

    def accredit_script_limit(self, probes: list) -> None:
        """Cada sonda va con un presupuesto por sentencia de 1 MiB: BigQuery DEBE rechazarla. Si alguna pasa, o falla por otra cosa, no hay transacciones."""

        for sql, config in probes:
            try:
                self.query(sql, job_config=config, probe=True).result()
            except Exception as error:                          # noqa: BLE001 - el rechazo por bytes es el resultado buscado
                text = f"{error} {getattr(error, 'errors', '')}".lower()

                if "bytesbilledlimitexceeded" in text or "limit for bytes billed" in text:
                    continue

                self._stop(f"sonda de bytes no concluyente: {type(error).__name__}", everything=True)

            self._stop("el limite de bytes por sentencia NO se aplico a un script", everything=True)

        self.script_limit_accredited = bool(probes)

    # --- concurrencia --------------------------------------------------------------------------------------------------
    def _meet(self, side: dict) -> None:
        """La primera escritura de cada lado espera a la del otro, con las lecturas y decisiones ya hechas."""

        if side["cita"]:
            return

        side["cita"] = True

        try:
            side["barrera"].wait(timeout=RENDEZVOUS_SECONDS)
            side["juntas"] = True
        except threading.BrokenBarrierError:
            pass

    def race(self, first, second) -> tuple[list, dict]:
        """Ejecuta dos operaciones a la vez y devuelve sus resultados y la evidencia de solape, tomada de las horas del SERVIDOR."""

        barrier = threading.Barrier(2)
        sides = [{"barrera": barrier, "cita": False, "juntas": False, "escrituras": []} for _ in range(2)]
        results, stops = [None, None], []

        def run(index, call):
            self._local.side = sides[index]

            try:
                results[index] = call()
            except BaseException as stop:                       # la detencion debe llegar al hilo principal
                stops.append(stop)
            finally:
                self._local.side = None

                if not sides[index]["cita"]:
                    barrier.abort()                             # este lado no llego a escribir: no hay a quien esperar

        threads = [threading.Thread(target=run, args=(index, call)) for index, call in enumerate((first, second))]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join()

        if stops:
            raise stops[0]

        return results, self._evidence(sides)

    def _times(self, job, entry) -> dict:
        """inicio, fin y confirmacion (None si no confirmo) de un trabajo de escritura."""

        start, end = getattr(job, "started", None), getattr(job, "ended", None)
        commit = end if entry["estado"] == "ok" else None

        if entry["script"]:
            self._metadata()
            children = list(self._inner.list_jobs(parent_job=entry["job_id"], retry=None))
            commits = [c.ended for c in children if str(getattr(c, "statement_type", "")).upper().startswith("COMMIT") and not getattr(c, "error_result", None)]
            start = min((c.started for c in children if getattr(c, "started", None)), default=start)
            commit = commits[0] if commits else None

        return {"job_id": entry["job_id"], "inicio": start, "fin": end, "commit": commit}

    def _evidence(self, sides: list) -> dict:
        times = [[self._times(job, entry) for job, entry in side["escrituras"]] for side in sides]
        overlap = None

        if all(side["juntas"] and found for side, found in zip(sides, times)):
            first, second = times[0][0], times[1][0]

            if all(value is not None for item in (first, second) for value in (item["inicio"], item["fin"])):
                overlap = first["inicio"] < second["fin"] and second["inicio"] < first["fin"]

        confirmed = [next((item["commit"] for item in reversed(found) if item["commit"] is not None), None) for found in times]

        return {"solape": overlap, "commit": confirmed, "trabajos": [[{k: str(v) for k, v in item.items()} for item in found] for found in times]}

    # --- metadatos y limpieza ------------------------------------------------------------------------------------------
    def _dataset(self, reference: str) -> str:
        parts = str(reference).split(".")

        if len(parts) != 2 or parts[0] != PROJECT or parts[1] not in (CONTROL, PLANS):
            raise Stop(f"BLOQUEADO: dataset fuera del alcance {reference}")

        return parts[1]

    def get_dataset(self, reference):
        self._dataset(reference)
        self._metadata()
        return self._inner.get_dataset(reference, retry=None)

    def get_table(self, reference):
        if _reference(str(reference)) is None:
            raise Stop(f"BLOQUEADO: tabla fuera del alcance {reference}")

        self._metadata()
        return self._inner.get_table(reference, retry=None)

    def create_dataset(self, dataset):
        name = self._dataset(f"{dataset.project}.{dataset.dataset_id}")

        if name != PLANS or self.block_name != "M":
            raise Stop("BLOQUEADO: solo el bloque M crea el dataset de planes")

        self._metadata()
        self.ledger.data["datasets_en_duda"].append(name)    # si la llamada se corta no se sabe si se creo: no se borra solo, se informa
        self.ledger.save()

        try:
            created = self._inner.create_dataset(dataset, retry=None)        # sin exists_ok: si ya existe, no es nuestro
        except Exception as error:
            if type(error).__name__ == "Conflict":
                self.ledger.data["datasets_en_duda"].remove(name)
                self.ledger.save()

            raise

        self.ledger.data["datasets_en_duda"].remove(name)
        self.ledger.data["datasets"].append(name)
        self.ledger.data["dataset_creado"] = str(getattr(created, "created", None))
        self.ledger.save()

        return created

    def delete_table(self, reference):
        found = _reference(str(reference))

        if self.block_name != "G" or found is None or list(found) not in self.ledger.data["creados"]:
            raise Stop(f"BLOQUEADO: solo la limpieza borra, y solo lo creado por la ventana: {reference}")

        self._metadata()
        self._inner.delete_table(reference, not_found_ok=True, retry=None)

    def delete_dataset(self, reference):
        name = self._dataset(reference)

        if self.block_name != "G" or name not in self.ledger.data["datasets"]:
            raise Stop("BLOQUEADO: solo se borra el dataset creado por la ventana")

        self._metadata()
        self._inner.delete_dataset(reference, delete_contents=False, not_found_ok=True, retry=None)      # con contenido ajeno, falla
