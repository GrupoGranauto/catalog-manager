// Captura segura y accesible del formulario de registros (bloque 1). Datos sinteticos y red simulada.
import assert from "node:assert/strict";
import test from "node:test";

import { html, json, mountRecordForm } from "./helpers/recordFormHarness.mjs";

const field = (nombre_campo, tipo, extra = {}) => ({ campo_id: `id-${nombre_campo}`, nombre_campo, etiqueta: nombre_campo, tipo, obligatorio: false, ...extra });
const required = (name, tipo = "STRING", extra = {}) => field(name, tipo, { obligatorio: true, ...extra });
const isCreate = (call) => call.method === "POST" && /\/records$/.test(call.url);
const happy = (call) => (isCreate(call) ? json({ status: "ok", registro_id: "reg-1" }) : json({ status: "ok" }));
const LIST = "/organizations/org-synthetic/catalogs/cat-synthetic";

test("todos los errores se muestran y cada uno queda en su campo; no se envia nada", async () => {
  const form = await mountRecordForm({ fields: [required("NOMBRE"), required("FECHA", "DATE"), required("EDAD", "INT64"), field("NOTA", "STRING")] }, happy);

  form.type("EDAD", "1.5");
  await form.submit();

  assert.equal(form.calls.length, 0);
  assert.deepEqual(Object.keys(form.fieldErrors()), ["NOMBRE", "FECHA", "EDAD"]);
  assert.match(form.fieldErrors().NOMBRE, /obligatorio/);
  assert.match(form.alerts(), /NOMBRE.*FECHA/s);
  assert.equal(form.focusTarget(), "NOMBRE");
});

test("un obligatorio con solo espacios no se envia, ni en el alta ni al modificar", async () => {
  const create = await mountRecordForm({ fields: [required("NOMBRE")] }, happy);

  create.type("NOMBRE", "   ");
  await create.submit();
  assert.equal(create.calls.length, 0);
  assert.match(create.fieldErrors().NOMBRE, /obligatorio/);

  const edit = await mountRecordForm({ fields: [required("NOMBRE")], mode: "edit", registroId: "reg-1", initialData: { NOMBRE: "Ana" } }, happy);

  edit.type("NOMBRE", "  ");
  await edit.submit();
  assert.equal(edit.calls.length, 0);
});

test("un obligatorio heredado vacio sin tocar no bloquea la edicion de otro campo", async () => {
  for (const inherited of [null, "", "  "]) {
    const form = await mountRecordForm({ fields: [required("NOMBRE"), required("FECHA", "DATE"), field("NOTA", "STRING")], mode: "edit", registroId: "reg-1", initialData: { NOMBRE: inherited, FECHA: null, NOTA: "a" } }, happy);

    form.type("NOTA", "b");
    await form.submit();
    assert.deepEqual(form.puts().map((call) => call.body), [{ NOTA: "b" }]);
  }
});

test("una referencia obligatoria vacia se avisa antes de enviar", async () => {
  const form = await mountRecordForm({ fields: [field("NOTA", "STRING"), required("CLIENTE", "STRING", { es_referencia: true })] }, happy);

  form.type("NOTA", "x");
  await form.submit();
  assert.equal(form.calls.length, 0);
  assert.match(form.fieldErrors().CLIENTE, /obligatorio/);
});

test("la foto se valida antes de crear el registro: tipo y 5 MB", async () => {
  const big = new File([new Uint8Array(5 * 1024 * 1024 + 1)], "grande.jpg", { type: "image/jpeg" });
  const pdf = new File(["x"], "doc.pdf", { type: "application/pdf" });

  for (const [file, text] of [[big, /5 MB/], [pdf, /JPG, PNG o WEBP/]]) {
    const form = await mountRecordForm({ fields: [field("NOMBRE", "STRING"), field("FOTO", "IMAGEN")] }, happy);

    form.type("NOMBRE", "Ana");
    form.chooseFile("FOTO", file);
    await form.submit();
    assert.equal(form.calls.length, 0);
    assert.match(form.fieldErrors().FOTO, text);
  }

  const exact = new File([new Uint8Array(5 * 1024 * 1024)], "justa.png", { type: "image/png" });
  const form = await mountRecordForm({ fields: [field("NOMBRE", "STRING"), field("FOTO", "IMAGEN")] }, happy);

  form.type("NOMBRE", "Ana");
  form.chooseFile("FOTO", exact);
  await form.submit();
  assert.equal(form.uploads().length, 1);
});

test("mientras guarda los campos no se pueden modificar y se distingue la subida de la imagen", async () => {
  const seen = [];
  let form;
  const respond = (call) => {
    seen.push([call.url.includes("/images/") ? "imagen" : "registro", form.locked(), form.submitButton().loadingLabel]);
    return happy(call);
  };

  form = await mountRecordForm({ fields: [field("NOMBRE", "STRING"), field("FOTO", "IMAGEN")] }, respond);
  form.type("NOMBRE", "Ana");
  form.chooseFile("FOTO");
  assert.equal(form.locked(), false);
  await form.submit();

  assert.deepEqual(seen, [["registro", true, "Guardando..."], ["imagen", true, "Subiendo imagen..."]]);
});

test("tras un fallo los campos se vuelven a habilitar y el mensaje es legible", async () => {
  const form = await mountRecordForm({ fields: [field("NOMBRE", "STRING")], mode: "edit", registroId: "reg-1", initialData: { NOMBRE: "a" } }, () => html(502));

  form.type("NOMBRE", "b");
  await form.submit();
  assert.equal(form.locked(), false);
  assert.doesNotMatch(form.alerts(), /JSON|token|</);
});

test("Cancelar lleva siempre a la lista del catalogo, nunca «atras»", async () => {
  const form = await mountRecordForm({ fields: [field("NOMBRE", "STRING")] }, happy);

  form.cancel();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(form.navigations, [LIST]);
});
