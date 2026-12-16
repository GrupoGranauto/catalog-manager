// Cambios sin guardar (D1), errores por campo de los formularios nativos y bloqueo de «Obligatorio» en imagenes (D8). Sin navegador ni peticiones.

import assert from "node:assert/strict";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { loadTsx } from "./helpers/loadTsx.mjs";

const { leavesPage, registerLeaveGuard, requestLeave, snapshotOf } = await loadTsx("@/lib/unsavedChanges");
const { controlProblems, MSG_FIELD_EMAIL, MSG_FIELD_REQUIRED } = await loadTsx("@/lib/formProblems");
const { applyChanges, buildBatchField, emptyRow } = await loadTsx("@/lib/fieldBuilder");
const { default: FieldAdditionalSettings, MSG_IMAGE_NOT_REQUIRED } = await loadTsx("@/components/FieldAdditionalSettings");
const { default: FormField } = await loadTsx("@/components/ui/FormField");
const { reactivateCatalog, MSG_REACTIVATE_FAILED } = await loadTsx("@/lib/catalogReactivation");

const guard = (active) => {
  const asked = [];

  return { asked, active: () => active, request: (action) => asked.push(action) };
};

test("salir sin nada que perder es inmediato; con cambios decide el formulario activo mas reciente", () => {
  let left = 0;
  const leave = () => (left += 1);

  requestLeave(leave);
  assert.equal(left, 1);

  const page = guard(true);
  const dialog = guard(true);
  const clean = guard(false);
  const undo = [page, dialog, clean].map(registerLeaveGuard);

  requestLeave(leave);
  assert.equal(left, 1);
  assert.deepEqual([page.asked.length, dialog.asked.length, clean.asked.length], [0, 1, 0]);

  undo[1]();
  requestLeave(leave);
  assert.equal(page.asked.length, 1);

  undo[0]();
  undo[0]();
  requestLeave(leave);
  assert.equal(left, 2);
  undo[2]();
});

test("volver al valor original deja de contar como cambio, y elegir un archivo si cuenta", () => {
  const before = snapshotOf([["NOMBRE", "Ana"], ["FOTO", { name: "", size: 0 }]]);

  assert.notEqual(snapshotOf([["NOMBRE", "Ana "], ["FOTO", null]]), before);
  assert.equal(snapshotOf([["NOMBRE", "Ana"], ["FOTO", null]]), before);
  assert.notEqual(snapshotOf([["NOMBRE", "Ana"], ["FOTO", { name: "a.jpg", size: 4, lastModified: 1 }]]), before);
});

test("un ancla o un correo no sacan del formulario; otra ruta o consulta si", () => {
  const here = { href: "https://x.test/a?b=1", origin: "https://x.test", pathname: "/a", search: "?b=1" };

  assert.equal(leavesPage("#seccion", here), false);
  assert.equal(leavesPage("mailto:a@b.c", here), false);
  assert.equal(leavesPage("/a?b=2", here), true);
  assert.equal(leavesPage("/otra", here), true);
});

test("los errores de un formulario nativo se reunen por campo y en orden, con solo espacios como vacio", () => {
  const control = (id, value, extra = {}) => ({ id, value, willValidate: true, required: true, title: "", validity: { valid: true }, ...extra });

  assert.deepEqual(
    controlProblems([
      control("nombre", "   "),
      control("codigo", "A B", { title: "Solo letras", validity: { valid: false, patternMismatch: true } }),
      control("correo", "x", { validity: { valid: false, typeMismatch: true } }),
      control("ok", "x"),
      control("opcional", "", { required: false }),
      control("bloqueado", "", { willValidate: false }),
    ]),
    [["nombre", MSG_FIELD_REQUIRED], ["codigo", "Solo letras."], ["correo", MSG_FIELD_EMAIL]],
  );
});

test("FormField enlaza el mensaje con su control y lo marca como no valido", () => {
  const html = renderToStaticMarkup(createElement(FormField, { label: "Nombre", htmlFor: "nombre", error: "Falta" }, createElement("input", { id: "nombre" })));

  assert.match(html, /aria-describedby="nombre-mensaje"/);
  assert.match(html, /aria-invalid="true"/);
  assert.match(html, /<p id="nombre-mensaje"/);
});

test("D8: un campo de imagen no se envia ni se muestra como obligatorio, con su explicacion", () => {
  const row = { ...emptyRow(1), nombre_campo: "FOTO", etiqueta: "Foto", obligatorio: true };

  assert.equal(applyChanges(row, { tipo: "IMAGEN" }).obligatorio, false);
  assert.equal(applyChanges(row, { tipo: "DATE" }).obligatorio, undefined);
  assert.equal(buildBatchField({ ...row, tipo: "IMAGEN" }).obligatorio, false);
  assert.equal(buildBatchField({ ...row, tipo: "STRING" }).obligatorio, true);

  const html = renderToStaticMarkup(
    createElement(FieldAdditionalSettings, { requiredId: "r", calculated: false, obligatorio: true, onObligatorioChange: () => undefined, imageBlocked: true }),
  );

  assert.match(html, /aria-checked="false"[^>]*disabled=""/);
  assert.ok(html.includes(MSG_IMAGE_NOT_REQUIRED));
});

test("una foto vacia se rechaza al elegirla (antes se guardaba el registro sin foto y sin aviso)", async () => {
  const { recordImageProblem, MSG_IMAGE_UNREADABLE } = await loadTsx("@/lib/recordImage");

  assert.equal(recordImageProblem({ type: "image/png", size: 0 }), MSG_IMAGE_UNREADABLE);
  assert.equal(recordImageProblem({ type: "image/png", size: 5 * 1024 * 1024 }), null);
});

test("una respuesta de error sin JSON da el mensaje propio, no el error tecnico", async () => {
  const broken = { ok: false, json: () => Promise.reject(new SyntaxError("Unexpected token '<'")) };

  await assert.rejects(reactivateCatalog(async () => broken, () => undefined), { message: MSG_REACTIVATE_FAILED });
});
