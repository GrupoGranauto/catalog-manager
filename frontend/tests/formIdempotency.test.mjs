// PHASE-4A / E2-4: el formulario REAL con el alta idempotente. Backend y localStorage simulados.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { fakeBackend, json, memoryStorage } from "./helpers/idempotencyBackend.mjs";
import { loadTsx } from "./helpers/loadTsx.mjs";
import { mountRecordForm } from "./helpers/recordFormHarness.mjs";

const field = (nombre_campo, tipo, extra = {}) => ({ campo_id: `id-${nombre_campo}`, nombre_campo, etiqueta: nombre_campo, tipo, obligatorio: false, ...extra });
const FIELDS = [field("NOMBRE", "STRING", { obligatorio: true })];
const LIST = "/organizations/org-synthetic/catalogs/cat-synthetic";
const tick = () => new Promise((resolve) => setImmediate(resolve));
const until = async (condition) => {
  for (let i = 0; i < 500 && !condition(); i += 1) {
    await tick();
  }

  assert.ok(condition(), "la condicion no llego a cumplirse");
};

// `backend` responde el alta y el estado; las imagenes se simulan aparte.
async function form(backend, storage, props = {}, images = () => json({ status: "ok" })) {
  const mounted = await mountRecordForm(
    { fields: FIELDS, idempotentCreate: true, ...props },
    (call) => (call.url.includes("/images/") ? images(call) : backend.fetch(call.url, { method: call.method, headers: call.headers, signal: call.signal, body: call.body && JSON.stringify(call.body) })),
    { storage }
  );

  return mounted;
}

const keyOf = (call) => call.headers["Idempotency-Key"];

test("backend apagado: sin cabecera, sin consultas y sin guardar nada (el alta de siempre)", async () => {
  const storage = memoryStorage();
  const backend = fakeBackend();
  const view = await form(backend, storage, { idempotentCreate: false });

  view.mount();
  view.type("NOMBRE", "Ana");
  await view.submit();

  assert.equal(keyOf(view.posts()[0]), undefined);
  assert.equal(view.calls.length, 1);
  assert.equal(storage.names().length, 0);
  assert.equal(view.notice(), null);
  // Tras guardar, los campos quedan bloqueados hasta que se navega: lo que se escribiera ahi ya no se guardaria.
  assert.equal(view.locked(), true);
  assert.deepEqual(view.navigations, [LIST]);
});

test("Historico y edicion no usan la clave aunque el indicador este presente", async () => {
  const storage = memoryStorage();
  const historic = await form(fakeBackend(), storage, { historic: true });

  historic.mount();
  historic.type("fecha_efectiva", "2026-11-30");
  historic.type("NOMBRE", "Ana");
  await historic.submit();

  const edit = await form(fakeBackend(), storage, { mode: "edit", registroId: "reg-1", initialData: { NOMBRE: "Ana" } });

  edit.mount();
  edit.type("NOMBRE", "Eva");
  await edit.submit();

  for (const call of [...historic.calls, ...edit.calls]) {
    assert.equal(keyOf(call), undefined);
    assert.ok(!call.url.includes("record-operations"));
  }

  assert.equal(storage.names().length, 0);
});

test("encendido: envia la clave, navega y olvida la operacion; un doble envio manda un solo POST", async () => {
  const storage = memoryStorage();
  const backend = fakeBackend();
  const view = await form(backend, storage);

  view.mount();
  view.type("NOMBRE", "Ana");
  await Promise.all([view.submit(), view.submit()]);

  assert.equal(view.posts().length, 1);
  assert.match(keyOf(view.posts()[0]), /^\d{13}\./);
  assert.equal(backend.rows.length, 1);
  assert.deepEqual(view.navigations, [LIST]);
  assert.equal(storage.names().length, 0);
});

test("envio sin confirmar: datos bloqueados, Guardar reintenta el MISMO envio y no duplica", async () => {
  const storage = memoryStorage();
  const backend = fakeBackend();

  backend.postFaults.push("lose-response");
  backend.statusFaults.push(json({ detail: "Operacion no disponible" }, 404));

  const view = await form(backend, storage);

  view.mount();
  view.type("NOMBRE", "Ana");
  await view.submit();

  assert.equal(view.notice().title, "Alta sin confirmar");
  assert.match(view.notice().text, /no cancela el envío/);
  assert.match(view.notice().text, /Pulsa Guardar/);
  assert.equal(view.locked(), true);
  assert.equal(view.submitButton().disabled, false);
  assert.equal(view.submitButton().children, "Guardar y cerrar");
  assert.deepEqual(view.navigations, []);

  await view.submit();

  assert.equal(new Set(view.posts().map(keyOf)).size, 1);
  assert.equal(backend.rows.length, 1);
  assert.deepEqual(view.navigations, [LIST]);
});

test("tras recargar un alta ya guardada: aviso, Guardar deshabilitado y nada se envia; Cancelar la da por vista", async () => {
  const storage = memoryStorage();
  const backend = fakeBackend();

  backend.outcomes.push("running");

  const first = await form(backend, storage);
  const leave = first.mount();

  first.type("NOMBRE", "Ana");

  const sending = first.submit();

  await until(() => first.posts().length === 1);
  // Salir de la pagina solo deja de esperar.
  leave();
  await sending;
  assert.equal(storage.entries().length, 1);
  backend.finish(backend.keys()[0]);

  const reloaded = await form(backend, storage);

  reloaded.mount();
  await until(() => reloaded.notice()?.title === "El registro anterior sí se guardó");

  assert.equal(reloaded.submitButton().disabled, true);
  reloaded.type("NOMBRE", "Ana");
  await reloaded.submit();
  assert.equal(reloaded.posts().length, 0);

  reloaded.cancel();
  assert.deepEqual(reloaded.navigations, [LIST]);
  assert.equal(storage.names().length, 0);

  const next = await form(backend, storage);

  next.mount();
  assert.equal(next.notice(), null);
  next.type("NOMBRE", "Eva");
  await next.submit();
  assert.equal(backend.rows.length, 2);
  assert.equal(backend.keys().length, 2);
});

test("sin confirmacion tras recargar: ningun dato sale y Cancelar conserva la operacion", async () => {
  const storage = memoryStorage();
  const backend = fakeBackend();

  backend.postFaults.push("never-arrives");

  const first = await form(backend, storage);
  const leave = first.mount();

  first.type("NOMBRE", "Ana");

  const sending = first.submit();

  await until(() => first.posts().length === 1);
  leave();
  await sending;

  const [{ key }] = storage.entries();

  // La consulta al abrir termina de inmediato (proteccion no disponible); las siguientes responden not_found.
  backend.statusFaults.push(json({ detail: "Operacion no disponible" }, 404));

  const reloaded = await form(backend, storage);

  reloaded.mount();
  await until(() => reloaded.notice()?.title === "Alta sin confirmar" && reloaded.submitButton().disabled === false);
  assert.equal(reloaded.locked(), false);

  for (const name of ["Eva", "Ana"]) {
    reloaded.type("NOMBRE", name);
    await reloaded.submit();
    assert.match(reloaded.notice().text, /No se envió nada/);
  }

  assert.equal(reloaded.posts().length, 0);
  reloaded.cancel();
  assert.deepEqual(reloaded.navigations, [LIST]);
  assert.equal(storage.entries()[0].key, key);
});

test("rechazo definitivo en el primer envio: se muestra como siempre, se corrige y viaja con la misma clave", async () => {
  const storage = memoryStorage();
  const backend = fakeBackend();

  backend.postFaults.push(json({ detail: "Campo obligatorio vacio: NOMBRE" }, 400));

  const view = await form(backend, storage);

  view.mount();
  view.type("NOMBRE", "Ana");
  await view.submit();

  assert.equal(view.alerts(), "Campo obligatorio vacio: NOMBRE");
  assert.equal(view.notice(), null);
  assert.equal(view.locked(), false);

  view.type("NOMBRE", "Ana Maria");
  await view.submit();

  assert.equal(new Set(view.posts().map(keyOf)).size, 1);
  assert.equal(backend.rows.length, 1);
  assert.deepEqual(view.navigations, [LIST]);
});

test("fallo confirmado: aviso, datos bloqueados y Guardar reintenta con la misma clave", async () => {
  const storage = memoryStorage();
  const backend = fakeBackend();

  backend.outcomes.push("fail");

  const view = await form(backend, storage);

  view.mount();
  view.type("NOMBRE", "Ana");
  await view.submit();

  assert.equal(view.notice().title, "El envío no se guardó");
  assert.equal(view.locked(), true);

  await view.submit();

  assert.equal(new Set(view.posts().map(keyOf)).size, 1);
  assert.equal(backend.rows.length, 1);
});

test("con imagen: si falla la subida, la operacion se conserva como guardada hasta terminar y no se crea otro registro", async () => {
  const storage = memoryStorage();
  const backend = fakeBackend();
  let uploads = 0;
  const view = await form(backend, storage, { fields: [...FIELDS, field("FOTO", "IMAGEN")] }, () => {
    uploads += 1;

    return uploads === 1 ? json({ detail: "FTP no disponible" }, 502) : json({ status: "ok" });
  });

  view.mount();
  view.type("NOMBRE", "Ana");
  view.chooseFile("FOTO");
  await view.submit();

  assert.match(view.alerts(), /El registro se guardó, pero falta la imagen/);
  assert.equal(storage.entries()[0].state, "succeeded");
  assert.equal(view.notice(), null);

  await view.submit();

  assert.equal(view.posts().length, 1);
  assert.equal(view.uploads().length, 2);
  assert.equal(backend.rows.length, 1);
  assert.equal(storage.names().length, 0);
});

test("sin confirmacion no se sube ninguna imagen", async () => {
  const storage = memoryStorage();
  const backend = fakeBackend();

  backend.postFaults.push(json({ detail: { code: "IDEMPOTENCY_KEY_REUSED", message: "reusada" } }, 422));

  const view = await form(backend, storage, { fields: [...FIELDS, field("FOTO", "IMAGEN")] });

  view.mount();
  view.type("NOMBRE", "Ana");
  view.chooseFile("FOTO");
  await view.submit();

  assert.equal(view.uploads().length, 0);
  assert.equal(view.notice().title, "Hay un alta sin confirmar en este catálogo");
});

test("sin usuario identificado no se envia nada", async () => {
  const view = await mountRecordForm({ fields: FIELDS, idempotentCreate: true }, () => json({ status: "ok", registro_id: "reg-1" }), { appUser: null, storage: memoryStorage() });

  view.mount();
  view.type("NOMBRE", "Ana");
  await view.submit();

  assert.equal(view.calls.length, 0);
  assert.match(view.alerts(), /No se envió nada/);
});

test("el alta idempotente no agrega ningun control: en cada estado solo estan Cancelar y Guardar, y el aviso no lleva acciones", async () => {
  const baseline = await form(fakeBackend(), memoryStorage(), { idempotentCreate: false });
  const expected = baseline.controls();

  assert.deepEqual(expected, ["button:Cancelar", "LoadingButton:Guardar y agregar otro", "LoadingButton:Guardar y cerrar"]);

  const scenarios = [
    (backend) => backend.outcomes.push("fail"),
    (backend) => backend.postFaults.push(json({ detail: { code: "IDEMPOTENCY_KEY_REUSED" } }, 422)),
    (backend) => backend.postFaults.push(json({ detail: { code: "IDEMPOTENCY_KEY_EXPIRED" } }, 422)),
    (backend) => {
      backend.postFaults.push("lose-response");
      backend.statusFaults.push(json({ detail: "x" }, 404));
    },
  ];

  for (const prepare of scenarios) {
    const backend = fakeBackend();
    const storage = memoryStorage();

    // El primer caso del rechazo por vigencia necesita un envio previo incierto para quedar en revision.
    prepare(backend);

    const view = await form(backend, storage);

    view.mount();
    view.type("NOMBRE", "Ana");
    await view.submit();
    assert.deepEqual(view.controls(), expected);
  }
});

test("mientras se envia tampoco hay controles nuevos", async () => {
  const backend = fakeBackend();

  backend.outcomes.push("running");

  const view = await form(backend, memoryStorage());
  const leave = view.mount();

  view.type("NOMBRE", "Ana");

  const sending = view.submit();

  await until(() => view.posts().length === 1 && view.notice() !== null);
  assert.deepEqual(view.controls(), ["button:Cancelar", "LoadingButton:Guardar y agregar otro", "LoadingButton:Guardar y cerrar"]);
  assert.equal(view.submitButton().disabled, true);
  leave();
  await sending;
});

// --- cierre seguro: lo que se ve en el formulario -----------------------------------------------------------------------------------

// Deja un envio sin confirmar cuyo ultimo envio fue hace `ageMs`.
async function leftPending(ageMs) {
  const storage = memoryStorage();
  const backend = fakeBackend();

  backend.postFaults.push("never-arrives");

  const first = await form(backend, storage);
  const leave = first.mount();

  first.type("NOMBRE", "Ana");

  const sending = first.submit();

  await until(() => first.posts().length === 1);
  leave();
  await sending;

  const [name] = storage.names();
  const entry = JSON.parse(storage.getItem(name));

  storage.setItem(name, JSON.stringify({ ...entry, lastSentAt: entry.lastSentAt - ageMs }));

  return { storage, backend, key: entry.key };
}

test("el cierre no descarta lo capturado: los valores siguen y el siguiente Guardar los envia con otra clave", async () => {
  const { storage, backend, key } = await leftPending(0);
  const view = await form(backend, storage);

  backend.statusFaults.push(json({ detail: "x" }, 404));
  view.mount();
  await until(() => view.notice()?.title === "Alta sin confirmar" && view.submitButton().disabled === false);
  view.type("NOMBRE", "Valor Escrito");

  // Ya pasaron los dos minutos: Guardar resuelve el pendiente sin enviar.
  const [name] = storage.names();
  const entry = JSON.parse(storage.getItem(name));

  storage.setItem(name, JSON.stringify({ ...entry, lastSentAt: entry.lastSentAt - 130000 }));
  await view.submit();

  assert.equal(view.notice().title, "El envío anterior no se guardó");
  assert.equal(view.posts().length, 0);
  assert.equal(view.shown("NOMBRE"), "Valor Escrito");
  assert.equal(view.locked(), false);
  assert.equal(view.submitButton().disabled, false);
  assert.deepEqual(view.controls(), ["button:Cancelar", "LoadingButton:Guardar y agregar otro", "LoadingButton:Guardar y cerrar"]);
  assert.deepEqual(view.navigations, []);

  await view.submit();

  assert.notEqual(keyOf(view.posts()[0]), key);
  assert.deepEqual(view.posts()[0].body, { NOMBRE: "Valor Escrito" });
  assert.equal(backend.rows.length, 1);
  assert.deepEqual(view.navigations, [LIST]);
});

test("al abrir pasado el minimo se cierra solo, sin enviar nada", async () => {
  const { storage, backend } = await leftPending(130000);
  const view = await form(backend, storage);

  view.mount();
  await until(() => view.notice()?.title === "El envío anterior no se guardó");

  assert.equal(view.posts().length, 0);
  assert.equal(backend.closes().length, 1);
  assert.equal(storage.names().length, 0);
  assert.equal((await backend.deliverLate()[0]).status, 422);
  assert.equal(backend.rows.length, 0);
});

test("sin funcion anunciada (drain) un pendiente no se elude con el alta de siempre; tras cerrarlo, el alta va sin clave", async () => {
  const { storage, backend } = await leftPending(0);

  backend.draining = true;
  backend.statusFaults.push(json({ detail: "x" }, 404));

  const view = await form(backend, storage, { idempotentCreate: false });

  view.mount();
  await until(() => view.notice()?.title === "Alta sin confirmar" && view.submitButton().disabled === false);
  view.type("NOMBRE", "Eva");
  await view.submit();

  assert.equal(view.posts().length, 0);
  assert.equal(backend.rows.length, 0);

  const [name] = storage.names();
  const entry = JSON.parse(storage.getItem(name));

  storage.setItem(name, JSON.stringify({ ...entry, lastSentAt: entry.lastSentAt - 130000 }));
  await view.submit();
  assert.equal(view.notice().title, "El envío anterior no se guardó");
  assert.equal(view.posts().length, 0);

  await view.submit();

  assert.equal(view.posts().length, 1);
  assert.equal(keyOf(view.posts()[0]), undefined);
  assert.equal(view.shown("NOMBRE"), "Eva");
});

test("funcion apagada y sin rutas de recuperacion: el pendiente mantiene bloqueada el alta de siempre", async () => {
  const { storage, backend, key } = await leftPending(130000);

  backend.enabled = false;

  const view = await form(backend, storage, { idempotentCreate: false });

  view.mount();
  await until(() => view.notice() !== null && view.submitButton().disabled === false);
  view.type("NOMBRE", "Eva");
  await view.submit();

  assert.equal(view.posts().length, 0);
  assert.equal(backend.rows.length, 0);
  assert.equal(storage.entries()[0].key, key);
});

// --- E2-7: el servidor empieza a exigir la clave, y el foco ---------------------------------------------------------------------------

test("428: no se guardo nada, lo capturado sigue y el siguiente Guardar usa la clave, sin controles nuevos ni reenvio automatico", async () => {
  const { MSG_KEY_NOW_REQUIRED } = await loadTsx("@/lib/recordOperation");
  const storage = memoryStorage();
  const backend = fakeBackend();

  backend.requireKey = true;

  const view = await form(backend, storage, { idempotentCreate: false });

  view.mount();
  view.type("NOMBRE", "Ana");
  await view.submit();

  assert.equal(view.posts().length, 1);
  assert.equal(keyOf(view.posts()[0]), undefined);
  assert.equal(backend.rows.length, 0);
  assert.ok(view.alerts().includes(MSG_KEY_NOW_REQUIRED));
  assert.equal(view.shown("NOMBRE"), "Ana");
  assert.equal(view.submitButton().disabled, false);
  assert.deepEqual(view.controls(), ["button:Cancelar", "LoadingButton:Guardar y agregar otro", "LoadingButton:Guardar y cerrar"]);
  assert.deepEqual(view.navigations, []);
  assert.equal(storage.names().length, 0);

  await view.submit();

  assert.equal(view.posts().length, 2);
  assert.match(keyOf(view.posts()[1]), /^\d{13}\./);
  assert.deepEqual(view.posts()[1].body, { NOMBRE: "Ana" });
  assert.equal(backend.rows.length, 1);
  assert.deepEqual(view.navigations, [LIST]);
});

test("el foco va al aviso solo cuando ya no hay actividad y habia caido al documento", async () => {
  const backend = fakeBackend();

  backend.outcomes.push("fail");

  const view = await form(backend, memoryStorage());

  view.mount();
  view.type("NOMBRE", "Ana");
  await view.submit();

  const body = {};

  assert.equal(view.focusNotice({ body, activeElement: body }), 1);
  assert.equal(view.focusNotice({ body, activeElement: null }), 1);
  assert.equal(view.focusNotice({ body, activeElement: { name: "otro campo" } }), 0);

  const idle = await form(fakeBackend(), memoryStorage());

  idle.mount();
  assert.equal(idle.focusNotice({ body, activeElement: body }), null);
});

test("mientras se envia el foco no se mueve", async () => {
  const backend = fakeBackend();

  backend.outcomes.push("running");

  const view = await form(backend, memoryStorage());
  const leave = view.mount();

  view.type("NOMBRE", "Ana");

  const sending = view.submit();

  await until(() => view.posts().length === 1 && view.notice() !== null);

  const body = {};

  assert.equal(view.focusNotice({ body, activeElement: body }), 0);
  leave();
  await sending;
});

test("borrado bloqueado por auditoria: se muestra el motivo del servidor, no el objeto", async () => {
  const { parseTemporalFailure } = await loadTsx("@/lib/temporalErrors");
  const body = { detail: { code: "RECORD_AUDIT_NOT_ASSURED", message: "No se eliminó nada.", retryable: true } };

  assert.equal(parseTemporalFailure(503, body, "No se pudo eliminar el registro").message, "No se eliminó nada.");
  assert.equal(parseTemporalFailure(404, { detail: "Registro no encontrado" }, "x").message, "Registro no encontrado");
  assert.match(readFileSync(new URL("../src/components/DeleteRecordButton.tsx", import.meta.url), "utf8"), /parseTemporalFailure\(response\.status, errorData, "No se pudo eliminar el registro"\)\.message/);
});
