// AI DS v1.0: detalles de paridad visual contrastados con el PDF de ejemplos (`npm test`). Solo presentacion.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");

test("Campo de texto (AI DS 12): el error pone borde rojo en el control e icono junto al mensaje; el helper no cambia", () => {
  const field = source("components/ui/FormField.tsx");

  assert.match(field, /aria-invalid:border-danger aria-invalid:focus:border-danger aria-invalid:focus:ring-danger/);
  assert.match(field, /min-h-10/);                                                                    // 40 px
  assert.match(field, /import \{ CircleAlert \} from "lucide-react"/);
  assert.match(field, /<CircleAlert className="mt-px h-3\.5 w-3\.5 shrink-0" strokeWidth=\{1\.75\} aria-hidden="true" \/>/);
  assert.match(field, /\{hint && !error && <p id=\{messageTarget\} className="mt-2 text-xs text-muted">\{hint\}<\/p>\}/);
  assert.match(field, /const messageTarget = describedBy \?\? groupMessage;/);
});

test("Tabla de datos (AI DS 14): la celda principal (primera columna) va en Medium; el resto en Regular, sin cuadricula vertical", () => {
  const table = source("components/RecordsTable.tsx");
  const styles = source("components/ui/table.ts");

  assert.match(table, /fieldIndex === 0 \? `\$\{tdClass\} font-medium` : tdClass/);
  assert.doesNotMatch(styles, /border-r|divide-x/);                                                  // tabla estandar: solo divisores horizontales
  assert.match(styles, /h-\(--ai-table-header-height\) whitespace-nowrap border-b border-line bg-table-head/);   // encabezado de 40 px (token)
  assert.match(styles, /h-\(--ai-row-default\)/);                                                              // filas de 48 px (token)
  assert.match(source("app/globals.css"), /--ai-table-header-height: 40px;[\s\S]*--ai-row-default: 48px;[\s\S]*--ai-row-compact: 36px;/);
});

test("Paginacion (AI DS 17): el rango nunca supera el total mientras llega la pagina siguiente", () => {
  assert.match(source("components/RecordsTable.tsx"), /const lastShown = Math\.min\(start \+ pageRecords\.length, view\.total\)/);
});

test("Tabla densa (AI DS 18): la variante compacta existe pero es OPT-IN; ninguna tabla actual la usa por omision", () => {
  const styles = source("components/ui/table.ts").replace(/^\/\/.*$/gm, "");                        // sin comentarios

  assert.match(styles, /export const tableCompactClass/);
  assert.match(styles, /h-\(--ai-table-header-height-compact\)/);                                      // encabezado de 36 px
  assert.match(styles, /h-\(--ai-row-compact\)/);                                                       // filas de 36 px
  assert.match(styles, /text-\[13px\]/);

  for (const file of ["components/OrganizationsGrid.tsx", "components/RecordsTable.tsx", "components/AuditLog.tsx", "components/CatalogFieldsTable.tsx", "components/access/AccessManager.tsx", "app/deletion-requests/page.tsx"]) {
    assert.doesNotMatch(source(file), /tableCompactClass|tdCompactClass|thCompactClass/, file);
  }
});

test("Modal (AI DS 24): radio 10 px, sombra solo flotante, margen lateral de 16 px y alto acotado con scroll interno", () => {
  const modal = source("components/ui/Modal.tsx");
  const confirm = source("components/ui/ConfirmDialog.tsx");

  for (const code of [modal, confirm]) {
    assert.match(code, /rounded-ai-lg border border-line bg-surface p-6 shadow-ai-2/);
    assert.match(code, /fixed inset-0 z-\[?\d+\]? flex items-center justify-center p-4/);           // 16 px a los lados (375 px)
  }

  assert.match(modal, /w-full overflow-y-auto/);
  assert.match(modal, /max-h-\[calc\(100vh-4rem\)\]/);
});

test("Menu movil: el drawer es el menu expandido de 280 px sobre un overlay completo, con boton Cerrar y cierre con Escape", () => {
  const shell = source("components/shell/AppShell.tsx");

  assert.match(shell, /fixed inset-0 z-50 lg:hidden/);
  assert.match(shell, /absolute inset-0 bg-overlay/);
  assert.match(shell, /absolute inset-y-0 left-0 w-70 max-w-\[85vw\] shadow-ai-2/);
  assert.match(shell, /<Sidebar onNavigate=\{closeDrawer\} \/>/);                                   // sin `collapsed`: siempre expandido
  assert.match(shell, /aria-label="Cerrar menú"/);
  assert.match(shell, /event\.key === "Escape"/);
});
