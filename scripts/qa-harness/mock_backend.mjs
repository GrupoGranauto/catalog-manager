// Backend SIMULADO para el QA de navegador de CAT-LOOKUP (datos sinteticos, memoria, sin red ni BigQuery). Solo escucha en 127.0.0.1.
//   node scripts/qa-harness/mock_backend.mjs [puerto]
// El rol sale del token (`qa-admin|qa-editor|qa-viewer|qa-super`). `/__qa/state` (GET/POST) cambia la funcion de referencias y reinicia los datos; `/__qa/log` lista las peticiones de escritura.
import { createServer } from "node:http";

const PORT = Number(process.argv[2] ?? 8765);
const ORG = "00000000-0000-4000-8000-0000000000a1";
const id = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const C = { clientes: id(101), ventas: id(102), plazas: id(103), precios: id(104), empleados: id(105), puestos: id(106) };
const F = { cKey: id(201), cName: id(202), vFolio: id(203), vClient: id(204), vMonto: id(205), pName: id(206), prCode: id(207), prPrice: id(208) };

let state;
let log;
// Preferencias simuladas por rol (favoritos y usos) y descripciones de campo: viven en memoria y se reinician con /__qa/state.
let prefs;
let descriptions;
let unavailableFavorites = false;
const DEFAULT_DESCRIPTIONS = { [id(209)]: "Nombre completo de la persona, como aparece en su identificación.", [id(202)]: "Razón social o nombre comercial del cliente." };
// Alcance simulado del QA de navegacion (sobrevive a los reinicios de datos): numero de organizaciones (1 o 2), un solo catalogo y rol retirado.
const scope = { organizations: 1, singleCatalog: false, role: null, tableless: false, revoked: [] };
const ORG2 = "00000000-0000-4000-8000-0000000000b2";
const organizations = () => [
  { organizacion_id: ORG, nombre: "Organización QA", codigo: "QA", activo: true },
  { organizacion_id: ORG2, nombre: "Organización Norte", codigo: "QN", activo: true },
].slice(0, scope.organizations);

function reset(feature = true) {
  log = [];
  prefs = {};
  descriptions = {};
  state = {
    feature,
    referencesBroken: false,
    // Filtros guardados: predeterminado por catalogo y conjuntos por usuario (rol).
    filterDefaults: {},
    filterSets: {},
    catalogs: {
      [C.clientes]: cat(C.clientes, "Clientes", "actual"),
      [C.ventas]: cat(C.ventas, "Ventas", "actual"),
      [C.plazas]: cat(C.plazas, "Plazas", "actual"),
      [C.precios]: cat(C.precios, "Precios", "historico"),
      // Gestion de registros: Normal que conserva bajas e historico automatico (fecha inicial + campo que genera versiones).
      [C.empleados]: { ...cat(C.empleados, "Empleados", "actual"), conserva_bajas: true },
      [C.puestos]: { ...cat(C.puestos, "Puestos", "historico"), campo_fecha_inicio: "FECHA_ALTA" },
    },
    fields: {
      [C.clientes]: [fld(C.clientes, F.cKey, "CLAVE", "STRING", 1, { key: true }), fld(C.clientes, F.cName, "NOMBRE", "STRING", 2)],
      [C.ventas]: [fld(C.ventas, F.vFolio, "FOLIO", "STRING", 1), fld(C.ventas, F.vClient, "CLIENTE", "STRING", 2, { ref: { v: 1, catalogo_id: C.clientes, campo_llave_id: F.cKey, campo_presentacion_id: F.cName } }), fld(C.ventas, F.vMonto, "MONTO", "NUMERIC", 3)],
      [C.plazas]: [fld(C.plazas, F.pName, "NOMBRE", "STRING", 1)],
      [C.precios]: [fld(C.precios, F.prCode, "CODIGO", "STRING", 1, { clave_negocio: true }), fld(C.precios, F.prPrice, "PRECIO", "NUMERIC", 2)],
      [C.empleados]: [fld(C.empleados, id(209), "NOMBRE", "STRING", 1)],
      [C.puestos]: [fld(C.puestos, id(210), "CODIGO", "STRING", 1, { clave_negocio: true }), fld(C.puestos, id(211), "FECHA_ALTA", "DATE", 2), fld(C.puestos, id(212), "PUESTO", "STRING", 3, { versionado: true }), fld(C.puestos, id(213), "NOTA", "STRING", 4)],
    },
    rows: {
      [C.clientes]: [row("c1", { CLAVE: "A1", NOMBRE: "Acme" }), row("c2", { CLAVE: "B2", NOMBRE: "Beta" }), row("c3", { CLAVE: "Z9", NOMBRE: "Zeta" }, false)],
      [C.ventas]: [row("v1", { FOLIO: "F-1", CLIENTE: "A1", MONTO: 100 }), row("v2", { FOLIO: "F-2", CLIENTE: "B2", MONTO: 250 }), row("v3", { FOLIO: "F-3", CLIENTE: "ZZ", MONTO: 5 }), row("v4", { FOLIO: "F-4", CLIENTE: "Z9", MONTO: 7 }), row("v5", { FOLIO: "F-5", CLIENTE: null, MONTO: 9 })],
      [C.plazas]: [row("p1", { NOMBRE: "Centro" }), row("p2", { NOMBRE: "Norte" })],
      [C.precios]: [row("h1", { CODIGO: "X", PRECIO: 10 })],
      [C.empleados]: [row("e1", { NOMBRE: "Ana" }), row("e2", { NOMBRE: "Beto" }, false)],
      [C.puestos]: [
        row("h1a", { CODIGO: "E1", FECHA_ALTA: "2024-03-01", PUESTO: "Aprendiz", NOTA: "", _entidad_id: "ent-1", _version: 1, _vigencia_desde: "2024-03-01", _vigencia_hasta: "2025-01-01" }),
        row("h2", { CODIGO: "E1", FECHA_ALTA: "2024-03-01", PUESTO: "Asesor", NOTA: "", _entidad_id: "ent-1", _version: 2, _vigencia_desde: "2025-01-01", _vigencia_hasta: null }),
        row("h3", { CODIGO: "E2", FECHA_ALTA: "2023-01-01", PUESTO: "Gerente", NOTA: "", _entidad_id: "ent-2", _version: 1, _vigencia_desde: "2023-01-01", _vigencia_hasta: "2025-06-01" }),
      ],
    },
  };
}

function cat(catalogo_id, nombre, modo) {
  return { catalogo_id, organizacion_id: ORG, nombre, descripcion: null, campo_nombre_imagen: null, tipo_catalogo: "normal", modo_vigencia: modo, activo: true, borrado_solicitado: false, fecha_creacion: "2026-12-01T00:00:00Z", fecha_actualizacion: "2026-12-01T00:00:00Z" };
}

function fld(catalogo_id, campo_id, nombre_campo, tipo, orden, extra = {}) {
  return { campo_id, catalogo_id, nombre_campo, etiqueta: nombre_campo[0] + nombre_campo.slice(1).toLowerCase(), tipo, obligatorio: false, orden, activo: true, ...extra };
}

function row(registro_id, values, activo = true) {
  return { registro_id, ...values, _activo: activo };
}

const clean = (record) => Object.fromEntries(Object.entries(record).filter(([key]) => key !== "_activo"));

function roleOf(request) {
  const token = (request.headers.authorization || "").replace(/^Bearer /, "");

  return { "qa-admin": "ADMIN", "qa-editor": "EDITOR", "qa-viewer": "VIEWER", "qa-super": "SUPER_ADMIN" }[token] ?? null;
}

const isAdmin = (role) => role === "ADMIN" || role === "SUPER_ADMIN";
const canWrite = (role) => role !== "VIEWER";

function keyOf(catalogId) {
  const field = state.fields[catalogId].find((item) => item.key === true);

  return field ? field.nombre_campo : null;
}

function referenceFields(catalogId) {
  return state.fields[catalogId].filter((item) => item.ref);
}

function annotate(catalogId, record) {
  const refs = referenceFields(catalogId);
  const out = clean(record);

  if (!state.feature || refs.length === 0) {
    return out;
  }

  out._referencias = {};

  for (const field of refs) {
    const originId = field.ref.catalogo_id;
    const key = keyOf(originId);
    const name = state.fields[originId].find((item) => item.campo_id === field.ref.campo_presentacion_id).nombre_campo;
    const value = record[field.nombre_campo];

    if (value === null || value === undefined || value === "") {
      out._referencias[field.nombre_campo] = { presentacion: null, estado: "VACIA" };
      continue;
    }

    const matches = state.rows[originId].filter((item) => String(item[key]).toUpperCase() === String(value).toUpperCase());

    out._referencias[field.nombre_campo] = matches.length === 0 ? { presentacion: null, estado: "NO_ENCONTRADA" } : matches.length > 1 ? { presentacion: null, estado: "CONFLICTO" } : matches[0]._activo === false ? { presentacion: null, estado: "INACTIVA" } : { presentacion: matches[0][name], estado: "OK" };
  }

  return out;
}

function schemaFor(catalogId, role) {
  const fields = state.fields[catalogId].map((item) => {
    const { key, ref, ...base } = item;
    const out = { ...base };
    const text = descriptions[item.campo_id] === undefined ? DEFAULT_DESCRIPTIONS[item.campo_id] : descriptions[item.campo_id];

    if (text) {
      out.descripcion = text;
    }

    if (state.feature && ref) {
      out.es_referencia = true;

      if (isAdmin(role)) {
        out.referencia = ref;
      }
    }

    if (state.feature && isAdmin(role) && (key === true || key === false)) {
      out.clave_referencia = key;
    }

    return out;
  });
  const response = { catalog: state.catalogs[catalogId], fields };

  if (state.feature) {
    response.capabilities = { reference_keys: true };
  }

  return response;
}

function incoming(catalogId) {
  return Object.values(state.fields).flat().filter((item) => item.ref && item.ref.catalogo_id === catalogId).map((item) => ({ catalogo_id: item.catalogo_id, nombre: state.catalogs[item.catalogo_id].nombre, campo_id: item.campo_id, nombre_campo: item.nombre_campo, activo: item.activo }));
}

function matchesSearch(catalogId, annotated, text) {
  const needle = text.toLowerCase();

  return Object.entries(annotated).some(([name, value]) => name !== "_referencias" && String(value ?? "").toLowerCase().includes(needle)) || Object.values(annotated._referencias ?? {}).some((cell) => String(cell.presentacion ?? "").toLowerCase().includes(needle));
}

function applyFilters(catalogId, rows, filters) {
  return rows.filter((record) =>
    filters.every((filter) => {
      const cell = record._referencias?.[filter.field];
      const value = filter.by === "presentacion" ? (cell?.presentacion ?? "") : String(record[filter.field] ?? "");

      return filter.values === undefined ? true : filter.values.includes(value);
    }),
  );
}

const json = (response, status, body) => {
  response.writeHead(status, { "Content-Type": "application/json", "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*", "Access-Control-Allow-Methods": "*" });
  response.end(JSON.stringify(body));
};
const problem = (response, status, code, message, extra = {}) => json(response, status, { detail: { code, message, ...extra } });

async function bodyOf(request) {
  const chunks = [];

  for await (const chunk of request) {
    chunks.push(chunk);
  }

  const text = Buffer.concat(chunks).toString("utf8");

  if ((request.headers["content-type"] || "").includes("application/json")) {
    return text ? JSON.parse(text) : {};
  }

  return text;
}

function formValues(text, contentType) {
  const boundary = /boundary=(.+)$/.exec(contentType || "")?.[1];
  const values = {};

  if (!boundary) {
    return values;
  }

  for (const part of text.split(`--${boundary}`)) {
    const match = /name="([^"]+)"\r?\n(?:[^\r\n]+\r?\n)*\r?\n([\s\S]*?)\r?\n?$/.exec(part);

    if (match) {
      values[match[1]] = match[2];
    }
  }

  return values;
}

function validateReferences(catalogId, values, isUpdate) {
  for (const field of referenceFields(catalogId)) {
    const value = values[field.nombre_campo];

    if (value === undefined || value === "") {
      if (field.obligatorio) {
        return { code: "REFERENCE_VALUE_INVALID", message: "El valor de la llave no es válido (vacío, caracteres de control o más de 256 caracteres)." };
      }

      continue;
    }

    const originId = field.ref.catalogo_id;
    const found = state.rows[originId].find((item) => String(item[keyOf(originId)]).toUpperCase() === String(value).toUpperCase());

    if (!found) {
      return { code: "REFERENCE_KEY_NOT_FOUND", message: "La llave indicada no existe en el catálogo de origen." };
    }

    if (found._activo === false) {
      return { code: "REFERENCE_KEY_INACTIVE", message: "La llave indicada corresponde a un registro inactivo del catálogo de origen." };
    }
  }

  return null;
}

reset();

const IMPORTS = process.env.QA_IMPORT_BACKEND ?? "";

// --- Inicio, Analisis y estadisticas, favoritos (simulados con datos sinteticos; el contrato es el del backend real) -------------------------------------------------------------
function visibleCatalogs(organizationId) {
  const all = organizationId === ORG2 ? [{ ...cat(id(107), "Sucursales", "actual"), organizacion_id: ORG2 }] : Object.values(state.catalogs);

  return (scope.singleCatalog ? all.slice(0, 1) : all).filter((item) => !scope.revoked.includes(item.nombre));
}

function prefsOf(role) {
  prefs[role] ??= { [C.clientes]: { favorito: false, usos: 5 }, [C.ventas]: { favorito: true, usos: 1 } };

  return prefs[role];
}

const countOf = (catalogId) => (state.rows[catalogId] ?? []).filter((item) => item._activo !== false).length;
const MODIFIED = "2026-12-09T18:30:00Z";

// Hora de calculo de los indicadores: cambia con cada `refresh=true` (la caché simulada se reinicia).
let calculated = "2026-12-11T17:00:00Z";
let refreshes = 0;

function stamp(url) {
  if (url.searchParams.get("refresh") === "true") {
    refreshes += 1;
    calculated = new Date(Date.UTC(2026, 11, 11, 17, refreshes)).toISOString();
  }

  return calculated;
}

function generalRoute(response, url, role) {
  const effective = role === "SUPER_ADMIN" ? role : scope.role ?? role;
  const list = organizations();
  const body = {
    actualizado: stamp(url),
    indicadores: { organizaciones: list.length, catalogos_disponibles: 3 * list.length, catalogos_activos: 3 * list.length, registros: 12 * list.length },
    organizaciones: list.map((item) => ({ organizacion_id: item.organizacion_id, nombre: item.nombre, catalogos: 3, registros: 12 })),
  };

  if (isAdmin(effective)) {
    body.administracion = { catalogos_inactivos: list.length, usuarios: { activos: 4, inactivos: 1 }, solicitudes: { catalogos: 1, usuarios: 0 }, errores: { total: 3, dias: 30 } };
  }

  return json(response, 200, body);
}

function card(item) {
  return { catalogo_id: item.catalogo_id, nombre: item.nombre, descripcion: item.descripcion, registros: countOf(item.catalogo_id), modificado: MODIFIED, disponible: true };
}

function days(from, to) {
  const out = [];

  for (let time = Date.parse(from); time <= Date.parse(to); time += 86_400_000) {
    out.push(new Date(time).toISOString().slice(0, 10));
  }

  return out;
}

function periodOf(url) {
  const kind = url.searchParams.get("period") ?? "month";
  const today = "2026-12-11";
  const start = { month: "2026-12-01", "7d": "2026-12-05", "30d": "2026-11-12" }[kind] ?? url.searchParams.get("start");
  const end = kind === "custom" ? url.searchParams.get("end") : today;

  return { tipo: kind, desde: start, hasta: end, zona: "America/Hermosillo" };
}

async function dashboardRoute(response, request, url, method, role, found) {
  const effective = role === "SUPER_ADMIN" ? role : scope.role ?? role;
  const organizationId = found[1];
  const visible = visibleCatalogs(organizationId);
  const mine = prefsOf(effective);
  const authorized = new Set(visible.map((item) => item.catalogo_id));

  if (found[0].endsWith("/usage")) {
    const entry = (mine[found[2]] ??= { favorito: false, usos: 0 });

    entry.usos += 1;

    return json(response, 200, { status: "ok" });
  }

  if (found[2] === "favorites" && found[3]) {
    if (!authorized.has(found[3])) {
      return json(response, 403, { detail: "No tienes permiso para realizar esta acción." });
    }

    if (unavailableFavorites) {
      return json(response, 503, { detail: "Los favoritos todavía no están disponibles." });
    }

    if (method === "POST" && !mine[found[3]]?.favorito && Object.entries(mine).filter(([catalogId, item]) => item.favorito && authorized.has(catalogId)).length >= 5) {
      return json(response, 409, { detail: "Puedes fijar hasta 5 catálogos favoritos en esta organización. Quita uno para agregar otro." });
    }

    (mine[found[3]] ??= { favorito: false, usos: 0 }).favorito = method === "POST";

    return json(response, 200, { status: "ok", favorito: method === "POST" });
  }

  if (found[2] === "favorites") {
    return json(response, 200, { disponible: !unavailableFavorites, favoritos: Object.entries(mine).filter(([catalogId, item]) => item.favorito && authorized.has(catalogId)).map(([catalogId]) => catalogId).sort() });
  }

  if (found[2] === "dashboard") {
    const active = visible.filter((item) => item.activo);
    const favoritos = active.filter((item) => mine[item.catalogo_id]?.favorito).map(card);
    const frecuentes = active.filter((item) => !mine[item.catalogo_id]?.favorito && (mine[item.catalogo_id]?.usos ?? 0) >= 3).map(card).slice(0, 4);
    const body = {
      organizacion_id: organizationId, rol: effective, actualizado: stamp(url),
      indicadores: { catalogos_disponibles: visible.length, catalogos_activos: active.length, registros: active.reduce((sum, item) => sum + countOf(item.catalogo_id), 0) },
      favoritos, frecuentes, ultimas_modificaciones: active.slice(0, 5).map((item, index) => ({ catalogo_id: item.catalogo_id, catalogo: item.nombre, operacion: ["altas", "cambios", "bajas", "importaciones"][index % 4], responsable: "Persona Editora", fecha: MODIFIED })), favoritos_disponibles: !unavailableFavorites,
    };

    if (isAdmin(effective)) {
      body.administracion = {
        catalogos_inactivos: 1, usuarios: { activos: 4, inactivos: 1 }, solicitudes: { catalogos: 1, usuarios: null }, errores: { total: 3, dias: 30 },
        actividad: [{ accion: "CREATE_RECORD", resultado: "SUCCESS", fecha: MODIFIED, catalogo: "Clientes", usuario: "Persona Editora" }, { accion: "DELETE_CATALOG_FAILED", resultado: "FAILURE", fecha: MODIFIED, catalogo: "Plazas", usuario: "Persona Admin" }],
      };
    }

    return json(response, 200, body);
  }

  const period = periodOf(url);
  const body = {
    organizacion_id: organizationId, rol: effective, periodo: period, tiene_metricas_temporales: isAdmin(effective),
    distribucion_registros: visible.filter((item) => item.activo).map((item) => ({ catalogo_id: item.catalogo_id, nombre: item.nombre, registros: countOf(item.catalogo_id) })).sort((a, b) => b.registros - a.registros),
  };

  if (isAdmin(effective)) {
    const range = days(period.desde, period.hasta);
    const wave = (index, base) => (index * 7 + base) % 5;

    body.administracion = {
      actividad_registros: range.map((dia, index) => ({ dia, altas: wave(index, 1), cambios: wave(index, 2), bajas: index % 4 === 0 ? 1 : 0, importaciones: index % 6 === 0 ? 2 : 0, total: 0 })),
      actividad_administrativa: { por_dia: range.map((dia, index) => ({ dia, total: wave(index, 3) })), por_categoria: [{ categoria: "accesos", total: 6 }, { categoria: "catalogos", total: 2 }, { categoria: "campos", total: 4 }, { categoria: "configuracion", total: 0 }] },
      errores: { total: 3, por_dia: range.map((dia, index) => ({ dia, total: index === 2 ? 3 : 0 })), por_accion: [{ accion: "DELETE_CATALOG_FAILED", total: 2 }, { accion: "IMAGE_TRASH_PENDING", total: 1 }] },
      usuarios: [{ rol: "ADMIN", activos: 1, inactivos: 0 }, { rol: "EDITOR", activos: 1, inactivos: 0 }, { rol: "VIEWER", activos: 2, inactivos: 1 }],
    };
  }

  return json(response, 200, body);
}

// Administracion de usuarios simulada (personas sinteticas): permisos fijos, desactivacion, solicitud y aprobacion, y ultimo filtro.
const people = [
  { usuario_id: "u-editor", email: "editora@qa.invalid", nombre: "Persona Editora", rol: "EDITOR", total: 2 },
  { usuario_id: "u-admin", email: "otra.admin@qa.invalid", nombre: "Persona Admin", rol: "ADMIN", total: 1 },
].map((person) => ({ ...person, activo: true, pending: false }));
const views = {};

function accessRow(person, role) {
  const allowed = role === "SUPER_ADMIN" || person.rol !== "ADMIN";
  const reactivable = allowed && !person.activo && !person.pending;

  return {
    usuario_id: person.usuario_id, email: person.email, nombre: person.nombre, activo: person.activo, pendiente: false, sin_organizacion: false,
    assignments: [{ usuario_organizacion_id: `uo-${person.usuario_id}`, organizacion_id: ORG, organizacion_nombre: "Organización QA", rol: person.rol, catalogos: [] }],
    nombre_usuario: person.usuario_id.slice(2), puesto: "Gerente", puesto_id: "p1", editable: allowed, revocable: allowed, datos_editables: true, puede_reactivar: reactivable,
    puede_desactivar: allowed && person.activo, puede_eliminar: allowed && !person.pending, organizaciones_total: person.total, eliminacion_pendiente: person.pending,
  };
}

createServer(async (request, response) => {
  const url = new URL(request.url, `http://127.0.0.1:${PORT}`);
  const path = url.pathname;
  const method = request.method;

  if (method === "OPTIONS") {
    return json(response, 204, {});
  }

  try {
    if (path === "/__qa/state") {
      if (method === "POST") {
        const body = await bodyOf(request);

        reset(body.feature !== false);
        state.referencesBroken = body.consumers === true;
        scope.organizations = body.organizations ?? 1;
        scope.singleCatalog = body.singleCatalog === true;
        scope.role = body.role ?? null;
        scope.tableless = body.tableless === true;
        scope.revoked = body.revoked ?? [];
        unavailableFavorites = body.favoritesUnavailable === true;
      }

      return json(response, 200, { feature: state.feature });
    }

    if (path === "/__qa/log") {
      return json(response, 200, log);
    }

    if (path === "/health") {
      return json(response, 200, { status: "ok" });
    }

    // Importador: con QA_IMPORT_BACKEND las rutas de importacion las atiende el codigo real (import_server.py).
    if (IMPORTS && method === "POST" && /^\/catalogs\/(preview-file|import-file|[^/]+\/import-(preview|records))$/.test(path)) {
      const chunks = [];

      for await (const chunk of request) chunks.push(chunk);

      const answer = await fetch(`${IMPORTS}${path}`, { method, headers: { "content-type": request.headers["content-type"] }, body: Buffer.concat(chunks) });

      log.push({ method, path, status: answer.status });

      return json(response, answer.status, await answer.json());
    }

    const role = roleOf(request);

    if (!role) {
      return json(response, 401, { detail: "No autenticado" });
    }

    if (method !== "GET") {
      log.push({ method, path, role, body: method === "POST" || method === "PUT" ? await Promise.resolve().then(() => null) : null });
    }

    if (path === "/dashboard/overview") {
      return generalRoute(response, url, role);
    }

    const dashboard = /^\/organizations\/([^/]+)\/(dashboard|analytics|favorites)(?:\/([^/]+))?$/.exec(path) ?? /^\/organizations\/([^/]+)\/catalogs\/([^/]+)\/usage$/.exec(path);

    if (dashboard) {
      return dashboardRoute(response, request, url, method, role, dashboard);
    }

    if (/^\/catalogs\/[^/]+\/fields\/[^/]+$/.test(path) && method === "PUT") {
      log[log.length - 1].body = await bodyOf(request);

      return json(response, 200, { status: "ok" });
    }

    const description = /^\/catalogs\/([^/]+)\/fields\/([^/]+)\/description$/.exec(path);

    if (description && method === "PUT") {
      if (!isAdmin(scope.role ?? role)) {
        return json(response, 403, { detail: "No tienes permiso para realizar esta acción." });
      }

      const body = await bodyOf(request);

      descriptions[description[2]] = body.descripcion ?? null;
      log[log.length - 1].body = body;

      return json(response, 200, { status: "ok", descripcion: body.descripcion ?? null });
    }

    if (path === "/auth/me") {
      return json(response, 200, { usuario_id: `qa-${role}`, email: `${role.toLowerCase()}@qa.invalid`, nombre: `QA ${role}`, is_super_admin: role === "SUPER_ADMIN", can_manage_access: isAdmin(role), roles: organizations().map((item) => ({ organizacion_id: item.organizacion_id, rol: role === "SUPER_ADMIN" ? "ADMIN" : scope.role ?? role })) });
    }

    if (path === "/access/options") {
      return json(response, 200, { roles: ["VIEWER", "EDITOR", "ADMIN"], can_manage_all: role === "SUPER_ADMIN", organizations: [{ organizacion_id: ORG, nombre: "Organización QA", codigo: "QA", catalogs: [] }] });
    }

    if (path === "/access/job-titles") {
      return json(response, 200, { total: 1, data: [{ puesto_id: "p1", nombre: "Gerente", activo: true }], available: true });
    }

    if (path === "/access/users" && method === "GET") {
      const data = people.map((person) => accessRow(person, role));

      return json(response, 200, { total: data.length, page: 1, page_size: 25, total_pages: 1, data });
    }

    const lifecycle = path.match(/^\/access\/users\/([^/]+)\/(deactivate|reactivate|deletion-request)$/);

    if (lifecycle && method === "POST") {
      const person = people.find((item) => item.usuario_id === lifecycle[1]);
      person.activo = lifecycle[2] === "reactivate";
      person.pending = lifecycle[2] === "deletion-request" || person.pending;

      return json(response, 200, { status: "ok", organizaciones: person.total });
    }

    if (path === "/admin/deletion-requests") {
      return json(response, 200, { total: 0, data: [] });
    }

    if (path === "/admin/user-deletion-requests") {
      const data = people.filter((person) => person.pending).map((person) => ({ usuario_id: person.usuario_id, email: person.email, nombre: person.nombre, solicitado_en: "2026-12-10T12:00:00Z", solicitado_por: "admin@qa.invalid" }));

      return json(response, 200, { total: data.length, data });
    }

    const decision = path.match(/^\/admin\/user-deletion-requests\/([^/]+)\/(approve|reject)$/);

    if (decision && method === "POST") {
      const index = people.findIndex((item) => item.usuario_id === decision[1]);

      if (decision[2] === "approve") people.splice(index, 1);
      else people[index].pending = false;

      return json(response, 200, { status: "ok" });
    }

    const view = path.match(/^\/catalogs\/([^/]+)\/last-view$/);

    if (view) {
      const key = `${role}:${view[1]}`;

      if (method === "PUT") {
        views[key] = { definition: (await bodyOf(request)).definition, at: Date.now() };

        return json(response, 200, { status: "ok" });
      }

      const saved = views[key];

      return json(response, 200, { available: true, state: saved ? "fresh" : "none", definition: saved?.definition ?? null, age_seconds: saved ? Math.floor((Date.now() - saved.at) / 1000) : null });
    }

    if (path === "/organizations") {
      return json(response, 200, { total: organizations().length, data: organizations() });
    }

    if (path === `/organizations/${ORG}/catalog-datasets`) {
      return json(response, 200, { project: "qa-project", datasets: [{ dataset: "qa_dataset", is_default: true }] });
    }

    if (path === "/catalogs" && method === "POST") {
      if (!isAdmin(role)) {
        return json(response, 403, { detail: "Sin permiso" });
      }

      log[log.length - 1].body = await bodyOf(request);

      return json(response, 201, { status: "ok", catalogo_id: Object.keys(state.catalogs)[0] });
    }

    if (path === "/catalogs" && method === "GET") {
      const all = url.searchParams.get("organization_id") === ORG2 ? [{ ...cat(id(107), "Sucursales", "actual"), organizacion_id: ORG2 }] : Object.values(state.catalogs);
      const visible = (scope.singleCatalog ? all.slice(0, 1) : all).filter((item) => !scope.revoked.includes(item.nombre));
      // `capture`: con `tableless` el segundo catalogo no tiene tabla; VIEWER nunca captura.
      const data = url.searchParams.get("capture") === "true"
        ? visible.map((item, index) => ({ ...item, puede_capturar: (scope.role ?? role) !== "VIEWER" && !(scope.tableless && index === 1) }))
        : visible;

      return json(response, 200, { total: data.length, data });
    }

    const match = /^\/catalogs\/([^/]+)(?:\/(.*))?$/.exec(path);

    if (!match || !state.catalogs[match[1]]) {
      return json(response, 404, { detail: "No encontrado" });
    }

    const catalogId = match[1];
    const rest = match[2] ?? "";

    if (scope.revoked.includes(state.catalogs[catalogId].nombre)) {
      return json(response, 403, { detail: "No tienes permiso para realizar esta acción" });
    }

    if (rest === "" && method === "GET") {
      return json(response, 200, state.catalogs[catalogId]);
    }

    if (rest === "schema") {
      return json(response, 200, schemaFor(catalogId, role));
    }

    if (rest === "table-status") {
      return json(response, 200, { exists: true, pending: false, status: "ready", physical_fields: [], missing_columns: [], type_mismatches: [] });
    }

    if (rest === "records" && method === "GET") {
      const limit = Number(url.searchParams.get("limit") ?? 50);
      const offset = Number(url.searchParams.get("offset") ?? 0);
      const search = url.searchParams.get("search");
      const filters = url.searchParams.get("filters") ? JSON.parse(url.searchParams.get("filters")) : [];
      const retains = state.catalogs[catalogId].conserva_bajas === true;
      const estado = url.searchParams.get("estado") ?? "activos";
      const historic = state.catalogs[catalogId].modo_vigencia === "historico";
      const vigencia = url.searchParams.get("vigencia") ?? "actual";

      if (vigencia === "todos" && !isAdmin(role)) {
        return json(response, 403, { detail: "No autorizado" });
      }

      const all = state.rows[catalogId]
        .filter((record) => !historic || vigencia === "todos" || (vigencia === "bajas") === Boolean(record._vigencia_hasta && record.registro_id === "h3") && (vigencia === "bajas" || !record._vigencia_hasta))
        .filter((record) => !retains || estado === "todos" || (estado === "inactivos") === (record._activo === false))
        .map((record) => (retains ? { ...annotate(catalogId, record), _activo: record._activo } : annotate(catalogId, record)));
      const shown = applyFilters(catalogId, search ? all.filter((record) => matchesSearch(catalogId, record, search)) : all, filters);

      return json(response, 200, { total: shown.length, total_unfiltered: all.length, limit, offset, data: shown.slice(offset, offset + limit) });
    }

    const history = /^entities\/([^/]+)\/history$/.exec(rest);

    if (history) {
      const versions = state.rows[catalogId]
        .filter((record) => record._entidad_id === history[1])
        .map((record) => ({ registro_id: record.registro_id, version: record._version, vigencia_desde: record._vigencia_desde, vigencia_hasta: record._vigencia_hasta, fecha_baja: record._vigencia_hasta, vigente: !record._vigencia_hasta, futura: false, valores: clean(record) }));
      const full = isAdmin(role);
      const current = versions.filter((item) => item.vigente);

      return json(response, 200, { entidad_id: history[1], versiones: full ? versions : current.length ? current : versions.slice(-1), consistente: true, completo: full });
    }

    const dropped = /^filter-sets\/(.+)$/.exec(rest);

    if (method === "DELETE" && (dropped || rest === "filter-default")) {
      const owner = `${catalogId}:${role}`;

      if (rest === "filter-default") {
        if (!isAdmin(role)) {
          return json(response, 403, { detail: "Sin permiso" });
        }

        delete state.filterDefaults[catalogId];
      } else {
        const own = state.filterSets[owner] ?? [];
        const id_ = decodeURIComponent(dropped[1]);

        if (!own.some((item) => item.id === id_)) {
          return json(response, 404, { detail: "El conjunto de filtros ya no existe." });
        }

        state.filterSets[owner] = own.filter((item) => item.id !== id_);
      }

      return json(response, 200, { available: true, catalog_default: state.filterDefaults[catalogId] ?? null, sets: state.filterSets[owner] ?? [] });
    }

    if (rest === "filter-sets" || rest === "filter-default") {
      const owner = `${catalogId}:${role}`;

      if (method === "PUT") {
        if (rest === "filter-default" && !isAdmin(role)) {
          return json(response, 403, { detail: "Sin permiso" });
        }

        const body = await bodyOf(request);

        log[log.length - 1].body = body;

        if (rest === "filter-default") {
          state.filterDefaults[catalogId] = { id: `def-${catalogId}`, name: "Predeterminado del catálogo", default: true, definition: body.definition };
        } else {
          const others = (state.filterSets[owner] ?? []).filter((item) => item.name.toLowerCase() !== body.name.trim().toLowerCase()).map((item) => (body.default ? { ...item, default: false } : item));

          state.filterSets[owner] = [...others, { id: `${owner}:${body.name}`, name: body.name.trim(), default: body.default, definition: body.definition }];
        }
      }

      return json(response, 200, { available: true, catalog_default: state.filterDefaults[catalogId] ?? null, sets: state.filterSets[owner] ?? [] });
    }

    if (rest === "records/distinct") {
      const field = url.searchParams.get("field");
      const by = url.searchParams.get("by");
      const counts = new Map();

      const estado = url.searchParams.get("estado") ?? "activos";
      const retains = state.catalogs[catalogId].conserva_bajas === true;
      const scoped = state.rows[catalogId].filter((record) => !retains || estado === "todos" || (estado === "inactivos") === (record._activo === false));

      for (const record of scoped.map((item) => annotate(catalogId, item))) {
        const value = by === "presentacion" ? (record._referencias?.[field]?.presentacion ?? "") : String(record[field] ?? "");

        counts.set(value, (counts.get(value) ?? 0) + 1);
      }

      return json(response, 200, { values: [...counts].map(([key, count]) => ({ key, count })), truncated: false });
    }

    const one = /^records\/([^/]+)$/.exec(rest);
    const reactivate = /^records\/([^/]+)\/reactivate$/.exec(rest);

    if ((one && method === "DELETE") || (reactivate && method === "POST")) {
      const target = (one ?? reactivate)[1];

      if (!canWrite(role) || (reactivate && !isAdmin(role))) {
        return json(response, 403, { detail: "Sin permiso" });
      }

      if (!state.catalogs[catalogId].conserva_bajas) {
        state.rows[catalogId] = state.rows[catalogId].filter((item) => item.registro_id !== target);
      } else {
        state.rows[catalogId].find((item) => item.registro_id === target)._activo = Boolean(reactivate);
      }

      return json(response, 200, { status: "ok" });
    }

    if (one && method === "GET") {
      const record = state.rows[catalogId].find((item) => item.registro_id === one[1]);

      return record ? json(response, 200, annotate(catalogId, record)) : json(response, 404, { detail: "Registro no encontrado" });
    }

    if ((rest === "records" && method === "POST") || (one && method === "PUT")) {
      if (!canWrite(role)) {
        return json(response, 403, { detail: "Sin permiso" });
      }

      const raw = await bodyOf(request);
      const values = typeof raw === "object" ? raw : formValues(raw, request.headers["content-type"]);
      const rejection = state.feature ? validateReferences(catalogId, values, method === "PUT") : null;

      if (rejection) {
        return problem(response, 409, rejection.code, rejection.message);
      }

      if (method === "POST") {
        const record = row(`n${state.rows[catalogId].length + 1}`, values);

        state.rows[catalogId].push(record);
        log[log.length - 1].saved = values;

        return json(response, 201, annotate(catalogId, record));
      }

      Object.assign(state.rows[catalogId].find((item) => item.registro_id === one[1]), values);
      log[log.length - 1].saved = values;

      return json(response, 200, { status: "ok" });
    }

    if (rest === "references") {
      if (!state.feature) {
        return problem(response, 404, "REFERENCE_KEYS_DISABLED", "Función no disponible.");
      }

      if (!isAdmin(role)) {
        return json(response, 403, { detail: "Sin permiso" });
      }

      const data = incoming(catalogId);
      const answer = { total: data.length, data };

      if (state.referencesBroken && catalogId === C.clientes) {
        answer.consumidores = [{ nombre: "objetivos", total: 2 }];
      }

      return json(response, 200, answer);
    }

    if (rest === "reference-key" && method === "PUT") {
      if (!state.feature) {
        return problem(response, 404, "REFERENCE_KEYS_DISABLED", "Función no disponible.");
      }

      if (!isAdmin(role)) {
        return json(response, 403, { detail: "Sin permiso" });
      }

      const body = await bodyOf(request);
      const fields = state.fields[catalogId];

      if (body.campo_id === null) {
        if (incoming(catalogId).length > 0 || (state.referencesBroken && catalogId === C.clientes)) {
          return problem(response, 409, "REFERENCE_IN_USE", "La llave está en uso por otros catálogos. No se modificó nada.", { count: incoming(catalogId).length + (state.referencesBroken ? 2 : 0) });
        }

        for (const field of fields) {
          if (field.key === true) {
            field.key = false;
          }
        }

        return json(response, 200, { status: "ok", catalogo_id: catalogId, declarada: false, reservada: true });
      }

      const target = fields.find((item) => item.campo_id === body.campo_id);

      if (!target) {
        return problem(response, 400, "REFERENCE_KEY_FIELD_INVALID", "El campo no es válido como llave.");
      }

      for (const field of fields) {
        delete field.key;
      }

      target.key = true;

      return json(response, 200, { status: "ok", catalogo_id: catalogId, campo_id: target.campo_id, declarada: true });
    }

    const options = /^fields\/([^/]+)\/reference-options$/.exec(rest);

    if (options) {
      if (!state.feature) {
        return problem(response, 404, "REFERENCE_KEYS_DISABLED", "Función no disponible.");
      }

      if (!canWrite(role)) {
        return json(response, 403, { detail: "Sin permiso" });
      }

      const field = state.fields[catalogId].find((item) => item.campo_id === options[1] && item.ref);

      if (!field) {
        return problem(response, 400, "REFERENCE_FIELD_INVALID", "El campo no es de referencia.");
      }

      const originId = field.ref.catalogo_id;
      const key = keyOf(originId);
      const name = state.fields[originId].find((item) => item.campo_id === field.ref.campo_presentacion_id).nombre_campo;
      const q = (url.searchParams.get("q") ?? "").toLowerCase();
      const limit = Math.min(Number(url.searchParams.get("limit") ?? 20), 50);
      const offset = Number(url.searchParams.get("cursor") ? Buffer.from(url.searchParams.get("cursor"), "base64").toString() : 0);
      const all = state.rows[originId].filter((item) => item._activo !== false && (q === "" || String(item[key]).toLowerCase().includes(q) || String(item[name]).toLowerCase().includes(q))).sort((a, b) => String(a[name]).localeCompare(String(b[name])));
      const page = all.slice(offset, offset + limit);

      return json(response, 200, { data: page.map((item) => ({ llave: item[key], presentacion: item[name] })), siguiente: offset + limit < all.length ? Buffer.from(String(offset + limit)).toString("base64") : null });
    }

    if (rest === "fields" && method === "POST") {
      if (!isAdmin(role)) {
        return json(response, 403, { detail: "Sin permiso" });
      }

      const body = await bodyOf(request);

      log[log.length - 1].body = body;

      if (state.feature && body.referencia) {
        const origin = state.fields[body.referencia.catalogo_id];

        if (!origin || !origin.some((item) => item.key === true && item.campo_id === body.referencia.campo_llave_id)) {
          return problem(response, 409, "REFERENCE_CONTRACT_INVALID", "La configuración de referencia no es válida.");
        }
      }

      const created = fld(catalogId, id(900 + state.fields[catalogId].length), body.nombre_campo, body.tipo ?? "STRING", body.orden ?? 99, { obligatorio: Boolean(body.obligatorio), ...(body.referencia ? { ref: body.referencia } : {}) });

      created.etiqueta = body.etiqueta ?? created.etiqueta;
      state.fields[catalogId].push(created);

      return json(response, 201, { status: "ok", campo_id: created.campo_id, tabla_pendiente: true });
    }

    if (rest === "import-records" && method === "POST") {
      const text = await bodyOf(request);
      const rejected = String(text).includes("NOEXISTE");

      if (rejected) {
        return problem(response, 409, "REFERENCE_IMPORT_REJECTED", "El archivo se rechazó: hay referencias inválidas. No se importó nada.", { errors: ["Fila 3: CLIENTE «NOEXISTE» no existe en el catálogo de origen."], filas_rechazadas: 1 });
      }

      return json(response, 200, { status: "ok", registros_insertados: 1, registros_actualizados: 0, duplicados_omitidos: 0, filas_omitidas: 0, errores: [] });
    }

    if (path.endsWith("/export")) {
      log.push({ method, path, role, query: Object.fromEntries(url.searchParams) });

      if (url.searchParams.get("vigencia") === "historico" && !isAdmin(role)) {
        return json(response, 403, { detail: "No autorizado" });
      }

      return json(response, 200, { simulado: true });
    }

    if (rest === "" && method === "DELETE") {
      if (incoming(catalogId).length > 0) {
        return problem(response, 409, "REFERENCE_IN_USE", "La llave está en uso por otros catálogos. No se modificó nada.", { count: incoming(catalogId).length });
      }

      state.catalogs[catalogId].activo = false;

      return json(response, 200, { status: "ok" });
    }

    log.push({ unhandled: `${method} ${path}` });

    return json(response, 404, { detail: `Sin simulación para ${method} ${path}` });
  } catch (error) {
    return json(response, 500, { detail: String(error) });
  }
}).listen(PORT, "127.0.0.1", () => console.log(`Backend simulado en http://127.0.0.1:${PORT}`));
