"""Actualizacion de un catalogo HISTORICO contra un archivo (carga inicial con bajas y carga periodica). Modulo PURO: compara el archivo con las versiones guardadas y dice que hay que escribir.

La persona (entidad) se reconoce SOLO por la clave de negocio. Reglas:
  * clave nueva                                  -> alta (con su baja, si el archivo la trae);
  * abierta y cambia un campo que genera versiones -> nueva vigencia desde la fecha efectiva;
  * abierta y cambia otro campo                  -> correccion de la version vigente;
  * abierta y el archivo trae fecha de baja      -> baja (con sus correcciones);
  * cerrada y vuelve a venir sin fecha de baja   -> reingreso (nueva version);
  * abierta y ausente del archivo                -> baja, SOLO si se pidio y, con un campo de alcance, solo dentro de los valores que el archivo trae en ese campo.
Una celda vacia o una columna que no viene NO borra el dato guardado. Cualquier problema rechaza el archivo completo.
"""

import unicodedata
import uuid
from datetime import date, timedelta

ENTITY, VERSION, FROM, TO = "_entidad_id", "_version", "_vigencia_desde", "_vigencia_hasta"

NEW, CHANGE, FIX, REJOIN, CLOSE = "alta", "cambio", "correccion", "reingreso", "baja"


def normalized(value) -> str:
    """Para comparar: sin distinguir mayusculas, acentos ni espacios sobrantes."""

    if value is None:
        return ""

    text = value.isoformat() if isinstance(value, date) else str(value)
    text = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))

    return " ".join(text.split()).casefold()


def as_date(value) -> date | None:
    if value in (None, ""):
        return None

    return value if isinstance(value, date) and not hasattr(value, "hour") else date.fromisoformat(str(value)[:10])


def _new_id() -> str:
    return str(uuid.uuid4())


def plan_sync(*, fields: list[dict], provided: set, rows: list, versions: list[dict], key_names: list[str], versioned_names: list[str], start_field: str | None,
              effective: date, close_absent: str = "", label_field: str | None = None) -> dict:
    """`rows`: `(numero_de_fila, {campo: valor}, fecha_baja | None)`; `provided`: campos que el archivo trae; `versions`: TODAS las filas de la tabla.
    Devuelve `{rows, closes, fixes, details, counts, problems}`: `rows` = versiones a insertar, `closes` = versiones a cerrar, `fixes` = filas a corregir en sitio."""

    names = [f["nombre_campo"] for f in fields]
    shown = {f["nombre_campo"]: f.get("etiqueta") or f["nombre_campo"] for f in fields}          # los mensajes hablan con etiquetas
    required = [f["nombre_campo"] for f in fields if f.get("obligatorio") and str(f.get("tipo")).upper() != "IMAGEN" and f["nombre_campo"] != start_field]
    history: dict = {}

    for row in versions:
        history.setdefault(row[ENTITY], []).append(row)

    by_key = {}

    for items in history.values():
        items.sort(key=lambda r: int(r[VERSION]))
        by_key[tuple(normalized(items[-1].get(name)) for name in key_names)] = items

    plan = {"rows": [], "closes": [], "fixes": [], "details": [], "problems": [], "counts": {NEW: 0, CHANGE: 0, FIX: 0, REJOIN: 0, CLOSE: 0, "sin_cambios": 0}}
    seen: dict = {}

    def note(kind, number, values, text=""):
        plan["counts"][kind] += 1
        label = values.get(label_field) if label_field else None
        plan["details"].append({"tipo": kind, "fila": number, "registro": str(label or " ".join(str(values.get(name) or "") for name in key_names)), "detalle": text})

    def problem(number, text):
        plan["problems"].append(f"Fila {number}: {text}" if number else text)

    for number, values, leave in rows:
        key = tuple(normalized(values.get(name)) for name in key_names)

        if any(part == "" for part in key):
            problem(number, "falta la clave que identifica al registro")
            continue

        if key in seen:
            problem(number, f"la clave se repite en el archivo (fila {seen[key]})")
            continue

        seen[key] = number
        hasta = leave + timedelta(days=1) if leave else None
        own_start = as_date(values.get(start_field)) if start_field else None
        items = by_key.get(key)

        if items is None:
            desde = own_start or effective
            missing = [name for name in required if values.get(name) in (None, "")]

            if missing:
                problem(number, f"registro nuevo sin {', '.join(shown[name] for name in missing)}")
            elif hasta and hasta <= desde:
                problem(number, "la fecha de baja es anterior a la fecha de inicio")
            else:
                new = {name: values.get(name) for name in names}

                if start_field:
                    new[start_field] = desde.isoformat()

                plan["rows"].append({"entidad_id": _new_id(), "version": 1, "desde": desde, "hasta": hasta, "values": new})
                note(NEW, number, new, f"baja {leave.isoformat()}" if leave else "")

            continue

        last = items[-1]
        is_open = last.get(TO) is None
        changed = [name for name in names if name in provided and name != start_field and name not in key_names
                   and values.get(name) not in (None, "") and normalized(values.get(name)) != normalized(last.get(name))]
        merged = {name: values[name] if name in changed else last.get(name) for name in names}
        text = "; ".join(f"{shown[name]}: {last.get(name) if last.get(name) is not None else 'vacío'} → {values[name]}" for name in changed)
        entity, version = last[ENTITY], int(last[VERSION])

        if not is_open and not leave:
            desde = own_start if own_start and own_start >= last[TO] else max(effective, last[TO])

            if start_field:
                merged[start_field] = desde.isoformat()

            plan["rows"].append({"entidad_id": entity, "version": version + 1, "desde": desde, "hasta": None, "values": merged})
            note(REJOIN, number, merged, "; ".join(filter(None, [f"desde {desde.isoformat()}", text])))
            continue

        closing = is_open and leave is not None

        if closing and hasta <= last[FROM]:
            problem(number, "la fecha de baja es anterior al inicio de su vigencia")
            continue

        if is_open and not closing and effective > last[FROM] and any(name in versioned_names for name in changed):
            plan["closes"].append({"entidad_id": entity, "version": version, "hasta": effective})
            plan["rows"].append({"entidad_id": entity, "version": version + 1, "desde": effective, "hasta": None, "values": merged})
            note(CHANGE, number, merged, text)
            continue

        if changed:
            plan["fixes"].append({"registro_id": last["registro_id"], "entidad_id": entity, "version": version, "values": merged,
                                  "changes": [(name, last.get(name), values[name]) for name in changed]})

        if closing:
            plan["closes"].append({"entidad_id": entity, "version": version, "hasta": hasta})
            note(CLOSE, number, merged, "; ".join(filter(None, [f"baja {leave.isoformat()}", text])))
        elif changed:
            note(FIX, number, merged, text)
        else:
            plan["counts"]["sin_cambios"] += 1

    if close_absent:
        covered = None if close_absent == "*" else {normalized(values.get(close_absent)) for _, values, _ in rows} - {""}

        for key, items in by_key.items():
            last = items[-1]

            if key in seen or last.get(TO) is not None or (covered is not None and normalized(last.get(close_absent)) not in covered):
                continue

            hasta = effective + timedelta(days=1)

            if hasta <= last[FROM]:
                continue

            plan["closes"].append({"entidad_id": last[ENTITY], "version": int(last[VERSION]), "hasta": hasta})
            note(CLOSE, None, {name: last.get(name) for name in names}, "no viene en el archivo")

    return plan
