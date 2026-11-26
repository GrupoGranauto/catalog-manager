// PHASE-4A: integridad del formulario de registros. Datos sinteticos y red simulada.
import assert from "node:assert/strict";
import test from "node:test";

import { html, json, mountRecordForm } from "./helpers/recordFormHarness.mjs";

const field = (nombre_campo, tipo, extra = {}) => ({ campo_id: `id-${nombre_campo}`, nombre_campo, etiqueta: nombre_campo, tipo, obligatorio: false, ...extra });
const isUpload = (call) => call.url.includes("/images/");
const isCreate = (call) => call.method === "POST" && /\/records$/.test(call.url);
const happy = (call) => (isCreate(call) ? json({ status: "ok", registro_id: "reg-1" }) : json({ status: "ok" }));
const NETWORK = () => {
  throw new Error("No se pudo conectar con el servidor. Revisa tu conexión e intenta de nuevo.");
};

// --- H4-1: preservar lo que no se modifica ------------------------------------------------------------------------------------

const temporalFields = [field("NOMBRE", "STRING"), field("VISTO", "TIMESTAMP"), field("CITA", "DATETIME")];
const stored = { NOMBRE: "Ana", VISTO: "2026-01-31T21:30:00.123456+00:00", CITA: "2026-01-31T14:30:00.123456" };

test("H4-1 editar otro campo no envia TIMESTAMP ni DATETIME sin tocar", async () => {
  const form = await mountRecordForm({ fields: temporalFields, mode: "edit", registroId: "reg-1", initialData: stored }, happy);

  form.type("NOMBRE", "Ana Maria");
  await form.submit();

  assert.deepEqual(form.puts()[0].body, { NOMBRE: "Ana Maria" });
});

test("H4-1 un texto guardado con salto de linea no se reescribe si no se toca", async () => {
  const form = await mountRecordForm({ fields: [field("NOTA", "STRING"), field("NOMBRE", "STRING")], mode: "edit", registroId: "reg-1", initialData: { NOTA: "a\r\nb", NOMBRE: "Ana" } }, happy);

  form.type("NOMBRE", "Eva");
  await form.submit();

  assert.deepEqual(form.puts()[0].body, { NOMBRE: "Eva" });
});

test("TIMESTAMP se muestra en hora de Hermosillo y, si se modifica, viaja como instante UTC; DATETIME es hora civil sin zona", async () => {
  const form = await mountRecordForm({ fields: temporalFields, mode: "edit", registroId: "reg-1", initialData: stored }, happy);

  assert.equal(form.shown("VISTO"), "2026-01-31T14:30");
  assert.equal(form.shown("CITA"), "2026-01-31T14:30");

  form.type("VISTO", "2026-01-31T23:15");
  form.type("CITA", "2026-02-01T09:00");
  await form.submit();

  assert.deepEqual(form.puts()[0].body, { VISTO: "2026-02-01T06:15:00Z", CITA: "2026-02-01T09:00:00" });
});

test("TIMESTAMP: reescribir el mismo valor no lo envia y borrarlo a proposito si envia null", async () => {
  const same = await mountRecordForm({ fields: temporalFields, mode: "edit", registroId: "reg-1", initialData: stored }, happy);

  same.type("VISTO", "2026-01-31T14:30");
  await same.submit();
  assert.equal(same.puts().length, 0);

  const cleared = await mountRecordForm({ fields: temporalFields, mode: "edit", registroId: "reg-1", initialData: stored }, happy);

  cleared.type("VISTO", "");
  await cleared.submit();
  assert.deepEqual(cleared.puts()[0].body, { VISTO: null });
});

test("TIMESTAMP en el alta (normal e historica) se captura en Hermosillo", async () => {
  const form = await mountRecordForm({ fields: temporalFields }, happy);

  form.type("VISTO", "2026-12-31T20:00");
  await form.submit();

  assert.equal(form.posts()[0].body.VISTO, "2027-01-01T03:00:00Z");
});

test("Historico: la correccion no envia campos bloqueados ni fechas sin tocar", async () => {
  const fields = [field("CLAVE", "STRING", { clave_negocio: true }), field("AGENCIA", "STRING", { versionado: true }), field("VISTO", "TIMESTAMP"), field("NOTA", "STRING")];
  const form = await mountRecordForm({ fields, mode: "edit", historic: true, registroId: "reg-1", initialData: { CLAVE: "A1", AGENCIA: "N", VISTO: stored.VISTO, NOTA: "x" } }, happy);

  form.type("NOTA", "y");
  await form.submit();

  assert.deepEqual(form.puts()[0].body, { NOTA: "y" });
});

// --- H4-2: reintentos sin duplicados ------------------------------------------------------------------------------------------

const photoFields = [field("NOMBRE", "STRING"), field("FOTO", "IMAGEN")];

async function createWithPhoto(respond, fields = photoFields) {
  const form = await mountRecordForm({ fields }, respond);

  form.type("NOMBRE", "Ana");
  form.chooseFile("FOTO");

  return form;
}

for (const [label, failure] of [["rechazo 400", () => json({ detail: "La imagen supera el límite de 5 MB" }, 400)], ["error 502", () => html(502)], ["fallo de red", NETWORK]]) {
  test(`H4-2 falla la imagen (${label}): reintentar solo sube la imagen, sin segundo alta`, async () => {
    let attempts = 0;
    const form = await createWithPhoto((call) => (isUpload(call) && ++attempts === 1 ? failure() : happy(call)));

    await form.submit();
    assert.deepEqual(form.navigations, []);                                          // sin exito mientras falte la imagen
    await form.submit();

    assert.equal(form.posts().length, 1);
    assert.equal(form.puts().length, 0);
    assert.equal(form.uploads().length, 2);
    assert.ok(form.uploads()[1].url.endsWith("/records/reg-1"));
    assert.equal(form.navigations.length, 1);
  });
}

test("H4-2 si tras el alta se corrige un dato, el reintento actualiza el mismo registro", async () => {
  let attempts = 0;
  const form = await createWithPhoto((call) => (isUpload(call) && ++attempts === 1 ? json({ detail: "x" }, 400) : happy(call)));

  await form.submit();
  form.type("NOMBRE", "Ana Maria");
  await form.submit();

  assert.equal(form.posts().length, 1);
  assert.deepEqual(form.puts().map((call) => [call.url.endsWith("/records/reg-1"), call.body]), [[true, { NOMBRE: "Ana Maria" }]]);
});

test("H4-2 con dos imagenes, la que ya subio no se vuelve a subir", async () => {
  let attempts = 0;
  const form = await createWithPhoto((call) => (isUpload(call) && ++attempts === 2 ? json({ detail: "x" }, 400) : happy(call)), [...photoFields, field("FOTO2", "IMAGEN")]);

  form.chooseFile("FOTO2");
  await form.submit();
  await form.submit();

  assert.deepEqual(form.uploads().map((call) => call.body.get("field_name")), ["FOTO", "FOTO2", "FOTO2"]);
});

for (const [label, answer] of [
  ["fallo de red", NETWORK],
  ["504 sin JSON", () => html(504)],
  ["500", () => json({ detail: "Internal Server Error" }, 500)],
  ["2xx sin JSON", () => html(200)],
  ["2xx sin registro_id", () => json({ status: "ok" })],
]) {
  test(`H4-2 alta ambigua (${label}): no se vuelve a enviar y se pide revisar la lista`, async () => {
    const form = await createWithPhoto((call) => (isCreate(call) ? answer() : happy(call)));

    await form.submit();
    await form.submit();

    assert.equal(form.posts().length, 1);
    assert.equal(form.uploads().length, 0);
    assert.deepEqual(form.navigations, []);
    assert.match(form.alerts(), /No pudimos confirmar/);
    assert.equal(form.submitButton().disabled, true);
  });
}

test("H4-2 un rechazo definitivo (400) permite corregir y volver a enviar", async () => {
  let attempts = 0;
  const form = await createWithPhoto((call) => (isCreate(call) && ++attempts === 1 ? json({ detail: "Campo no permitido" }, 400) : happy(call)));

  await form.submit();
  await form.submit();

  assert.equal(form.posts().length, 2);
  assert.equal(form.navigations.length, 1);
});

test("H4-2 tras el exito, otro envio mientras se navega no crea nada", async () => {
  const form = await createWithPhoto(happy);

  await form.submit();
  await form.submit();

  assert.equal(form.posts().length, 1);
  assert.equal(form.uploads().length, 1);
});

test("Historico: alta ambigua se puede reintentar porque el servidor rechaza la clave repetida", async () => {
  let attempts = 0;
  const form = await mountRecordForm({ fields: [field("CLAVE", "STRING", { clave_negocio: true })], historic: true }, () =>
    ++attempts === 1 ? NETWORK() : json({ detail: { code: "TEMPORAL_ENTITY_EXISTS", message: "x" } }, 409),
  );

  form.type("CLAVE", "A1");
  form.type("fecha_efectiva", "2026-01-01");
  await form.submit();
  await form.submit();

  assert.equal(form.posts().length, 2);
  assert.match(form.alerts(), /Ya existe un registro con esa clave de negocio/);
  assert.deepEqual(form.navigations, []);
});

test("edicion: si falla la imagen, el reintento no repite el PUT ya aplicado", async () => {
  let attempts = 0;
  const form = await mountRecordForm({ fields: photoFields, mode: "edit", registroId: "reg-1", initialData: { NOMBRE: "Ana", FOTO: "ana.jpg" } }, (call) =>
    isUpload(call) && ++attempts === 1 ? html(502) : happy(call),
  );

  form.type("NOMBRE", "Eva");
  form.chooseFile("FOTO");
  await form.submit();
  await form.submit();

  assert.equal(form.puts().length, 1);
  assert.equal(form.uploads().length, 2);
});

// --- H4-3: imagen obligatoria -------------------------------------------------------------------------------------------------

const requiredPhoto = [field("NOMBRE", "STRING"), field("FOTO", "IMAGEN", { obligatorio: true })];
const editRequired = (initialData, respond) => mountRecordForm({ fields: requiredPhoto, mode: "edit", registroId: "reg-1", initialData }, respond);
const existsAs = (status) => (call) => (call.url.includes("/exists") ? json({ status, exists: status === "available" }) : happy(call));

test("H4-3 alta sin la imagen obligatoria: no se envia nada", async () => {
  const form = await mountRecordForm({ fields: requiredPhoto }, happy);

  form.type("NOMBRE", "Ana");
  await form.submit();

  assert.equal(form.calls.length, 0);
  assert.match(form.alerts(), /FOTO.*obligatoria/);
});

test("H4-3 alta con imagen obligatoria elegida: el servidor aun la rechaza; se explica y no se declara exito", async () => {
  const form = await createWithPhoto((call) => (isCreate(call) ? json({ detail: "Campo obligatorio vacio: FOTO" }, 400) : happy(call)), requiredPhoto);

  await form.submit();

  assert.deepEqual(form.posts()[0].body, { NOMBRE: "Ana", FOTO: null });             // contrato actual intacto: no se envia "" ni un nombre inventado
  assert.equal(form.uploads().length, 0);
  assert.deepEqual(form.navigations, []);
  assert.match(form.alerts(), /servidor todavía no permite/);
});

test("H4-3 edicion: una foto existente y disponible cumple la obligatoriedad", async () => {
  const form = await editRequired({ NOMBRE: "Ana", FOTO: "ana.jpg" }, existsAs("available"));

  form.type("NOMBRE", "Eva");
  await form.submit();

  assert.deepEqual(form.puts()[0].body, { NOMBRE: "Eva" });
  assert.equal(form.navigations.length, 1);
});

for (const [label, initialPhoto, respond, message] of [
  ["sin foto registrada", null, happy, /obligatoria/],
  ["archivo no encontrado", "ana.jpg", existsAs("missing"), /obligatoria/],
  ["verificacion fallida", "ana.jpg", (call) => (call.url.includes("/exists") ? html(502) : happy(call)), /No pudimos comprobar/],
  ["verificacion sin red", "ana.jpg", (call) => (call.url.includes("/exists") ? NETWORK() : happy(call)), /No pudimos comprobar/],
]) {
  test(`H4-3 edicion con foto invalida (${label}): no guarda ni declara exito`, async () => {
    const form = await editRequired({ NOMBRE: "Ana", FOTO: initialPhoto }, respond);

    form.type("NOMBRE", "Eva");
    await form.submit();

    assert.equal(form.puts().length, 0);
    assert.deepEqual(form.navigations, []);
    assert.match(form.alerts(), message);
  });
}

test("H4-3 edicion: elegir una foto nueva cumple la obligatoriedad sin verificar la anterior", async () => {
  const form = await editRequired({ NOMBRE: "Ana", FOTO: null }, happy);

  form.chooseFile("FOTO");
  await form.submit();

  assert.deepEqual(form.calls.map((call) => isUpload(call)), [true]);
  assert.equal(form.navigations.length, 1);
});

// --- H4-4: respuestas que no son JSON -----------------------------------------------------------------------------------------

for (const [label, answer] of [["502 HTML", () => html(502)], ["413 HTML", () => html(413)], ["detail como objeto", () => json({ detail: { code: "x" } }, 400)]]) {
  test(`H4-4 subida de imagen con ${label}: mensaje legible y recuperable`, async () => {
    const form = await createWithPhoto((call) => (isUpload(call) ? answer() : happy(call)));

    await form.submit();

    assert.doesNotMatch(form.alerts(), /Unexpected token|JSON|\[object Object\]/);
    assert.match(form.alerts(), /El registro se guardó, pero/);
    assert.notEqual(form.submitButton().disabled, true);
  });
}

// --- Historico: dialogo de nueva vigencia y reingreso -------------------------------------------------------------------------

const { loadTsx } = await import("./helpers/loadTsx.mjs");
const T = await loadTsx("@/lib/temporalValues");
const dialogFields = [field("VISTO", "TIMESTAMP", { obligatorio: true }), field("CITA", "DATETIME"), field("AGENCIA", "STRING")];
const textsOf = (values) => Object.fromEntries(dialogFields.map((item) => [item.nombre_campo, T.textOf(item.tipo, values[item.nombre_campo])]));
const changesOf = (current, texts) => {
  const parsed = T.parseAll(dialogFields, texts);

  assert.equal(parsed.ok, true);

  return T.editedValues(dialogFields, current, texts, parsed.values);
};
const latest = { VISTO: stored.VISTO, CITA: stored.CITA, AGENCIA: "N" };

test("Historico (dialogo): las fechas actuales se muestran y, sin tocarlas, no cuentan como cambio de version", () => {
  const texts = textsOf(latest);

  assert.equal(texts.VISTO, "2026-01-31T14:30:00");
  assert.equal(texts.CITA, "2026-01-31T14:30:00");
  assert.deepEqual(changesOf(latest, texts), {});
  assert.deepEqual(changesOf(latest, { ...texts, VISTO: "2026-01-31T14:30" }), {});          // forma que reescribe el navegador
  assert.deepEqual(changesOf(latest, { ...texts, AGENCIA: "S" }), { AGENCIA: "S" });
});

test("Historico (dialogo): un TIMESTAMP modificado viaja como instante UTC desde Hermosillo", () => {
  assert.deepEqual(changesOf(latest, { ...textsOf(latest), VISTO: "2026-06-01T08:15" }), { VISTO: "2026-06-01T15:15:00Z" });
});

test("los controles de fecha y hora admiten segundos (sin bloqueo nativo por step)", async () => {
  const form = await mountRecordForm({ fields: temporalFields, mode: "edit", registroId: "reg-1", initialData: { ...stored, VISTO: "2026-01-31T21:30:45+00:00" } }, happy);

  assert.equal(form.shown("VISTO"), "2026-01-31T14:30:45");
  assert.equal(form.step("VISTO"), 1);

  const { readFileSync } = await import("node:fs");

  assert.match(readFileSync(new URL("../src/components/EntityActionDialog.tsx", import.meta.url), "utf8"), /step=\{stepOf\(field\.tipo\)\}/);
});
