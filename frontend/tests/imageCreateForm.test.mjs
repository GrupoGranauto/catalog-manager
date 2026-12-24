// E3.2 en pantalla: el aviso del guardado queda a la vista y «se sigue guardando» no se trata como error ni como captura que se perderia. Datos sinteticos y red simulada.
import assert from "node:assert/strict";
import test from "node:test";

import { json, mountRecordForm } from "./helpers/recordFormHarness.mjs";

const FIELDS = [
  { campo_id: "n", nombre_campo: "NOMBRE", etiqueta: "Nombre", tipo: "STRING", obligatorio: false },
  { campo_id: "f", nombre_campo: "FOTO", etiqueta: "Foto", tipo: "IMAGEN", obligatorio: false },
];
const STILL = /se siguen guardando/;

async function send(t, operation) {
  let clock = 0;

  t.mock.method(performance, "now", () => (clock += 100_000));         // el plazo de espera vence en la primera consulta

  const form = await mountRecordForm({ fields: FIELDS, imageDeferred: true }, (call) =>
    call.method === "POST" ? json({ operation: { state: "received" } }, 202) : json({ operation }), { formDirty: true });

  form.type("NOMBRE", "Ana");
  form.chooseFile("FOTO");
  await form.submit();

  return form;
}

const tone = (form) => form.elements((item) => item.type?.name === "Alert")[0].props.tone;

test("«se sigue guardando» es informacion y salir ya no pide confirmacion", async (t) => {
  const form = await send(t, { state: "received" });

  assert.match(form.alerts(), STILL);
  assert.equal(tone(form), "info");
  assert.equal(form.unsaved().dirty, false);
});

test("si despues se cambia algo, el aviso se retira y vuelve la proteccion de lo capturado", async (t) => {
  const form = await send(t, { state: "received" });

  form.elements((item) => item.props.onInput !== undefined && item.props.onChange !== undefined)[0].props.onChange({ target: { name: "NOMBRE" } });

  assert.doesNotMatch(form.alerts(), STILL);
  assert.equal(form.unsaved().dirty, true);
});

test("un envio que no se pudo terminar sigue siendo error y protege lo capturado", async (t) => {
  const form = await send(t, { state: "failed", message: "No se creó el registro." });

  assert.equal(tone(form), "danger");
  assert.equal(form.unsaved().dirty, true);
});

test("el aviso general se lleva al centro de la pantalla para que no quede bajo los botones fijos", async (t) => {
  const form = await send(t, { state: "failed", message: "No se creó el registro." });

  assert.deepEqual(form.revealAlert({ activeElement: null, body: null }), { block: "center" });
});
