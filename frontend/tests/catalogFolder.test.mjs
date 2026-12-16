// Carpeta de imagenes por catalogo: validacion del nombre (misma regla que backend/app/services/catalog_folders.py) y comprobaciones del formulario (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { FOLDER_MAX_LENGTH, MSG_FOLDER_INVALID, MSG_FOLDER_REQUIRED, folderNameError, folderNameLiveError } from "../src/lib/catalogFolder.ts";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");

// Mismos casos que backend/tests/test_catalog_image_folders.py.
const VALID = ["APV", "Gerentes", "Gerentes generales", "Vendedores_2026", "a-b", "Ventas 2026 Norte", "x", "A".repeat(60)];
const INVALID = [
  "..", "../x", "a/../b", "a/b", "/public_html/Fotos/x", "a\\b", "c:\\x", "a:b", ".oculta", "a.b", "a*", "a?", "a<b>", "a|b", "a;b", "a\nb", "a\tb", "a\u0000b",
  "%2e%2e", "~root", "$HOME", "http://x", " APV", "APV ", "Gerentes  generales", " ", "A".repeat(61), "Gestión", "Peña", "ñandú", "_papelera", "_branding",
];

test("nombres validos, incluidos los que llevan espacio interno", () => {
  for (const name of VALID) {
    assert.equal(folderNameError(name), null, name);
  }
});

test("traversal, separadores, caracteres peligrosos, espacios en los bordes, acentos y reservados se rechazan", () => {
  for (const name of INVALID) {
    assert.equal(folderNameError(name), MSG_FOLDER_INVALID, JSON.stringify(name));
  }
});

test("vacio es obligatorio, pero mientras se escribe no se marca como error", () => {
  assert.equal(folderNameError(""), MSG_FOLDER_REQUIRED);
  assert.equal(folderNameLiveError(""), null);
  assert.equal(folderNameLiveError("a/b"), MSG_FOLDER_INVALID);
  assert.equal(folderNameLiveError("Gerentes generales"), null);
});

test("60 caracteres es el maximo (no se trunca: se rechaza)", () => {
  assert.equal(FOLDER_MAX_LENGTH, 60);
  assert.equal(folderNameError("a".repeat(60)), null);
  assert.equal(folderNameError("a".repeat(61)), MSG_FOLDER_INVALID);
});

test("el mensaje no repite el valor enviado", () => {
  assert.doesNotMatch(MSG_FOLDER_INVALID, /public_html|\.\./);
});

// --- formulario ---------------------------------------------------------------------------------------------------------------

test("el campo de carpeta solo aparece con 'Permite imagenes' y es obligatorio", () => {
  const form = source("components/NewCatalogForm.tsx");
  const permitePart = form.slice(form.indexOf("{allowImages && permiteImagenes && ("));

  assert.match(permitePart, /label="Nombre de la carpeta de imágenes"/);
  assert.match(permitePart, /htmlFor="carpeta_imagenes"\s*required/);
  assert.ok(form.indexOf('label="Nombre de la carpeta de imágenes"') > form.indexOf("{allowImages && permiteImagenes && ("));
  assert.equal((form.match(/label="Nombre de la carpeta de imágenes"/g) ?? []).length, 1);
});

test("sin imagenes no se exige ni se envia la carpeta; con imagenes se envia solo el nombre", () => {
  const form = source("components/NewCatalogForm.tsx");

  // Con objetivos las imagenes estan deshabilitadas (`allowImages`): "imagenes activas" = el tipo las admite Y se marco la casilla.
  assert.match(form, /const imagesOn = allowImages && permiteImagenes;/);
  assert.match(form, /const carpetaError = imagesOn \? folderNameError\(carpetaImagenes\) : null;/);
  assert.match(form, /carpetaImagenes,\s*datasetBigquery: datasets\.state\.selected,\s*\}\);/);                                                    // el cuerpo de POST /catalogs lo arma buildCreateCatalogPayload
  assert.match(form, /if \(imagesOn\) \{\s*uploadData\.append\("carpeta_imagenes", carpetaImagenes\);/);
  assert.match(form, /allowImages && permiteImagenes && folderNameError\(carpetaImagenes\) !== null/);             // el boton se deshabilita
  assert.doesNotMatch(form, /ruta_imagenes|public_html|ruta_ftp/);                                   // el frontend nunca arma ni muestra rutas
});

test("los errores del backend (detail con code/message) se muestran como texto funcional", () => {
  const form = source("components/NewCatalogForm.tsx");

  assert.equal((form.match(/parseApiError\(response\.status, errorData,/g) ?? []).length, 3);        // revisar, importar y crear
  assert.match(form, /parseStructureFailure\(response\.status, errorData\)/);                          // codigos estables del tipo de catalogo
  assert.doesNotMatch(form, /errorData\.detail \|\| "No se pudo (importar|crear)/);
});
