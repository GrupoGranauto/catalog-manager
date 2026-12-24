// UI-LOADERS-1 (`npm test`): feedback global de espera (acciones con espera, doble envio, navegacion) e indicador de solicitudes de borrado pendientes. Se prueba el comportamiento de los
// modulos puros, el HTML que se renderiza y, donde la logica vive en componentes de cliente, la estructura del codigo (mismo estilo que el resto de las pruebas del proyecto).
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { createActionGuard, errorMessage, MSG_UNEXPECTED_ERROR, runGuarded } from "../src/lib/asyncAction.ts";
import {
  BADGE_MAX_VISIBLE,
  DELETION_REQUESTS_CHANGED_EVENT,
  DELETION_REQUESTS_MIN_REFETCH_MS,
  badgeAriaLabel,
  badgeText,
  canSeeDeletionRequests,
  navLabel,
  notifyDeletionRequestsChanged,
  pendingCountFrom,
  shouldRefetch,
  shouldShowBadge,
} from "../src/lib/deletionRequestsBadge.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const SRC = fileURLToPath(new URL("../src/", import.meta.url));
const source = (file) => readFileSync(path.join(SRC, file), "utf8").replace(/\r\n/g, "\n");
const html = (element) => renderToStaticMarkup(element);

const { default: LoadingButton } = await loadTsx("@/components/ui/LoadingButton");
const { default: PageLoading } = await loadTsx("@/components/ui/PageLoading");

// Texto de un bloque de codigo entre dos marcas (para afirmar el ORDEN de lo que hace una funcion).
function between(text, start, end) {
  const from = text.indexOf(start);

  assert.notEqual(from, -1, `no se encontro: ${start}`);

  const to = text.indexOf(end, from + start.length);

  assert.notEqual(to, -1, `no se encontro: ${end}`);

  return text.slice(from, to);
}

// --- Accion protegida contra doble envio (asyncAction) ----------------------------------------------------------------------------------

test("el guard deja pasar una sola solicitud a la vez y se libera al terminar", () => {
  const guard = createActionGuard();

  assert.equal(guard.busy, false);
  assert.equal(guard.tryStart(), true);
  assert.equal(guard.busy, true);
  assert.equal(guard.tryStart(), false, "un segundo envio mientras dura se ignora");

  guard.finish();

  assert.equal(guard.busy, false);
  assert.equal(guard.tryStart(), true);
});

test("doble clic: dos envios seguidos arrancan UNA sola solicitud", async () => {
  const guard = createActionGuard();
  let calls = 0;
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });

  const first = runGuarded(guard, async () => {
    calls += 1;
    await gate;

    return "ok";
  });
  const second = runGuarded(guard, async () => {
    calls += 1;

    return "duplicada";
  });

  assert.deepEqual(await second, { status: "ignored" });

  release();

  assert.deepEqual(await first, { status: "done", value: "ok" });
  assert.equal(calls, 1);
  assert.equal(guard.busy, false);
});

test("el turno se libera SIEMPRE: 400, 401, 403, 404, 409, 500, red caida y tiempo agotado nunca dejan el boton o el overlay pegados", async () => {
  for (const reason of ["400 Bad Request", "401 Unauthorized", "403 Forbidden", "404 Not Found", "409 Conflict", "500 Internal Server Error", "No se pudo conectar con el servidor.", "timeout"]) {
    const guard = createActionGuard();
    const outcome = await runGuarded(guard, async () => {
      throw new Error(reason);
    });

    assert.equal(outcome.status, "failed", reason);
    assert.equal(errorMessage(outcome.error), reason);
    assert.equal(guard.busy, false, `${reason}: el guard debe quedar libre`);
    assert.equal(guard.tryStart(), true, `${reason}: se puede reintentar`);
  }
});

test("tras un exito el guard tambien queda libre y el resultado llega a quien lo pidio", async () => {
  const guard = createActionGuard();

  assert.deepEqual(await runGuarded(guard, async () => 42), { status: "done", value: 42 });
  assert.equal(guard.busy, false);
});

test("errorMessage usa el mensaje del Error y, si no hay, el de respaldo", () => {
  assert.equal(errorMessage(new Error("motivo real")), "motivo real");
  assert.equal(errorMessage(new Error("")), MSG_UNEXPECTED_ERROR);
  assert.equal(errorMessage("texto suelto"), MSG_UNEXPECTED_ERROR);
  assert.equal(errorMessage(null, "respaldo"), "respaldo");
});

test("el hook useGuardedAction usa el guard puro (turno fuera del render) y useRefreshPending mantiene el estado pendiente de router.refresh", () => {
  const hook = source("lib/useGuardedAction.ts");

  assert.match(hook, /createActionGuard\(\)/);
  assert.match(hook, /runGuarded\(guard\.current, action\)/);
  assert.match(hook, /setBusy\(false\);/);
  assert.match(hook, /useTransition\(\)/);
  assert.match(hook, /startTransition\(\(\) => router\.refresh\(\)\)/);
  assert.doesNotMatch(hook, /setTimeout|setInterval/);                                          // sin temporizadores: el estado es el de la solicitud real
});

// --- Borrado y aprobacion: loader real hasta la respuesta -------------------------------------------------------------------------------

test("aprobar borrado: el dialogo NO se cierra antes de la solicitud y el loader dura hasta la respuesta", () => {
  const code = source("components/DeletionRequestControls.tsx");

  // Orden en submitApproval: marca la operacion y entra a `run(` sin cerrar ningun dialogo.
  const beforeRequest = between(code, "async function submitApproval", "const outcome = await run(");

  assert.doesNotMatch(beforeRequest, /setApproveOpen\(false\)|setMissingTableOpen\(false\)|setRequestOpen\(false\)/);

  // Los dialogos se ocultan solo cuando termino todo (respuesta 2xx + lista recargada), nunca al confirmar.
  assert.match(code, /const finished = completed && !working;/);
  assert.match(code, /open=\{requestOpen && !finished\}/);
  assert.match(code, /open=\{approveOpen && !finished\}/);
  assert.match(code, /open=\{missingTableOpen && !finished\}/);

  // El exito (cerrar y recargar) solo se dispara con una respuesta 2xx.
  assert.match(code, /else if \(outcome\.status === "done"\) \{\s*if \(outcome\.value === "missingTable"\)/);
  assert.match(code, /function succeeded\(\) \{\s*setCompleted\(true\);\s*notifyDeletionRequestsChanged\(\);\s*refresh\(\);/);
});

test("aprobar borrado: mensaje «Eliminando catálogo...», controles bloqueados y un solo envio", () => {
  const code = source("components/DeletionRequestControls.tsx");

  assert.match(code, /const LABEL_APPROVING = "Eliminando catálogo\.\.\.";/);
  assert.match(code, /loading=\{approving\}\s*loadingLabel=\{LABEL_APPROVING\}/);
  assert.match(code, /loading=\{acknowledging\}\s*loadingLabel=\{LABEL_APPROVING\}/);               // tambien la confirmacion de «tabla fisica ausente»
  assert.equal((code.match(/disabled=\{approving\}/g) ?? []).length, 2, "casilla y nombre bloqueados mientras elimina");
  assert.match(code, /useGuardedAction\(\)/);                                                       // un solo envio activo (los repetidos se ignoran)
  assert.match(code, /<LoadingButton variant="dangerSolid" className=\{btnSmall\} disabled=\{working\}/);      // el disparador no abre otro dialogo mientras trabaja
  assert.match(code, /const LABEL_REJECTING = "Rechazando\.\.\.";/);
  assert.match(code, /loading=\{active === "reject"\}\s*loadingLabel=\{LABEL_REJECTING\}/);
  assert.match(code, /const LABEL_REQUESTING = "Solicitando borrado\.\.\.";/);
  assert.match(code, /Puede tardar varios segundos\. No cierres esta ventana\./);                    // no afirma nada que aun no termino
});

test("aprobar borrado: si el backend falla se quita el loader, se habilita todo y se muestra el motivo en el dialogo (no hay exito)", () => {
  const code = source("components/DeletionRequestControls.tsx");

  assert.match(code, /if \(outcome\.status === "failed"\) \{\s*setError\(errorMessage\(outcome\.error\)\);/);
  assert.match(code, /\{error && \(\s*<Alert tone="danger">/);

  // El 409 de «tabla fisica ausente» sigue pidiendo confirmacion DESPUES de la respuesta y sin bucle.
  assert.match(code, /!acknowledgeMissingTable && isMissingTableConflict/);
  assert.equal((code.match(/approve-deletion/g) ?? []).length, 1);
});

test("el conteo de pendientes se invalida con cada mutacion: solicitar, aprobar y rechazar", () => {
  const code = source("components/DeletionRequestControls.tsx");

  assert.equal((code.match(/notifyDeletionRequestsChanged\(\);/g) ?? []).length, 2);                // succeeded() (solicitar y aprobar) y rechazar
  assert.match(between(code, "async function handleReject", "const requesting"), /notifyDeletionRequestsChanged\(\);\s*refresh\(\);/);
});

test("desactivar, eliminar registro y revocar rol: dialogo abierto con loader hasta la respuesta, sin cerrar antes ni doble confirmacion", () => {
  const expectations = [
    ["components/DeactivateCatalogButton.tsx", "handleDeactivate", "Desactivando catálogo..."],
    ["components/DeleteRecordButton.tsx", "handleDelete", "Eliminando registro..."],
    ["components/RevokeRoleButton.tsx", "handleRevoke", "Revocando rol..."],
  ];

  for (const [file, handler, label] of expectations) {
    const code = source(file);
    const beforeRequest = between(code, `async function ${handler}`, "const outcome = await run(");

    assert.doesNotMatch(beforeRequest, /setConfirmOpen\(false\)/, `${file}: no se cierra antes de la solicitud`);
    assert.match(code, /useGuardedAction\(\)/, file);
    assert.match(code, /const working = busy \|\| refreshing;/, file);
    assert.match(code, /const dialogOpen = confirmOpen && !finished;/, file);
    assert.match(code, new RegExp(`loading=\\{working\\}\\s*loadingLabel="${label.replace(/\./g, "\\.")}"`), file);
    assert.match(code, /if \(outcome\.status === "failed"\) \{\s*setError\(errorMessage\(outcome\.error\)\);/, file);
  }
});

test("el dialogo de confirmacion no se cierra (Escape, fondo, Cancelar) mientras hay una solicitud en curso", () => {
  const dialog = source("components/ui/ConfirmDialog.tsx");

  assert.match(dialog, /if \(!loadingRef\.current\) \{\s*onCancelRef\.current\(\);/);                 // Escape
  assert.match(dialog, /onClick=\{loading \? undefined : onCancel\}/);                                // fondo
  assert.match(dialog, /disabled=\{loading\}/);                                                       // Cancelar
});

// --- Botones y superficies de espera ----------------------------------------------------------------------------------------------------

test("LoadingButton cargando: deshabilitado, aria-busy, texto del proceso y loader decorativo; libre: sin aria-busy", () => {
  const busy = html(createElement(LoadingButton, { loading: true, loadingLabel: "Guardando...", type: "submit" }, "Guardar"));
  const idle = html(createElement(LoadingButton, { loading: false }, "Guardar"));

  assert.match(busy, /disabled=""/);
  assert.match(busy, /aria-busy="true"/);
  assert.match(busy, /Guardando\.\.\./);
  assert.match(busy, /type="submit"/);
  assert.doesNotMatch(idle, /aria-busy/);
  assert.doesNotMatch(idle, /disabled=""/);
});

test("las acciones con espera de los formularios usan LoadingButton (loader institucional), no un texto que cambia", () => {
  const files = [
    ["components/NewCatalogForm.tsx", 'loadingLabel={hasFile && !review ? "Revisando archivo..." : "Creando catálogo..."}'],
    ["components/DynamicRecordForm.tsx", "loadingLabel={savingLabel}"],
    ["components/OrganizationForm.tsx", "Creando organización..."],
    ["components/AssignRoleForm.tsx", 'loadingLabel="Asignando..."'],
    ["components/access/AddUserDialog.tsx", 'loadingLabel="Agregando..."'],
    ["components/access/GrantAccessDialog.tsx", 'loadingLabel="Concediendo..."'],
    ["components/access/EditAccessDialog.tsx", 'loadingLabel="Cambiando rol..."'],
    ["components/CreateTableButton.tsx", "Creando tabla..."],
    ["components/ExportButton.tsx", 'loadingName="Preparando exportación..."'],
    ["components/ImportRecordsForm.tsx", 'loadingLabel="Preparando plantilla..."'],
    ["components/OrganizationLogoManager.tsx", 'loadingLabel="Subiendo logo..."'],
    ["components/OrganizationDomains.tsx", 'loadingLabel="Agregando..."'],
    ["components/ReactivateCatalogButton.tsx", 'loadingLabel="Reactivando..."'],
  ];

  for (const [file, marker] of files) {
    const code = source(file);

    assert.match(code, /LoadingButton/, file);
    assert.ok(code.includes(marker), `${file}: ${marker}`);
  }
});

test("ningun componente deja un boton con solo un texto que cambia a «...» sin loader", () => {
  const offenders = [];

  function walk(directory) {
    for (const entry of readdirSync(directory)) {
      const full = path.join(directory, entry);

      if (statSync(full).isDirectory()) {
        walk(full);
      } else if (full.endsWith(".tsx")) {
        readFileSync(full, "utf8").split("\n").forEach((line, index) => {
          // Un tooltip (`data-tooltip`/`title`) o aria-label cambiante o el texto junto a un loader (VendorStatusToggle: icono -> loader) no son el feedback visual; cualquier otro ternario de texto si.
          if (/\{(saving|creating|deleting|submitting|busy|removing|downloading|downloadingTemplate|working)[A-Za-z]* \? "[^"]*(\.\.\.|…)"/.test(line) && !/title=|data-tooltip=|VendorStatusToggle/.test(line + full)) {
            offenders.push(`${path.relative(SRC, full)}:${index + 1}`);
          }
        });
      }
    }
  }

  walk(path.join(SRC, "components"));

  assert.deepEqual(offenders, []);
});

test("el borrado del catalogo y la tabla de registros usan el loader institucional en sus esperas", () => {
  assert.match(source("components/ImageStatus.tsx"), /<AutoInsightsLoader size="sm" decorative \/>/);
  assert.doesNotMatch(source("components/ImageStatus.tsx"), /Loader2|animate-spin/);                  // un solo spinner en toda la app
  assert.match(source("components/RecordsTable.tsx"), /<LoadingOverlay active=\{loading\} label="Cargando registros…">/);
  assert.match(source("components/TableSyncGuard.tsx"), /loading=\{busy\}\s*loadingLabel="Cancelando\.\.\."/);
});

// --- Navegacion ---------------------------------------------------------------------------------------------------------------------------

test("PageLoading: estado de carga de pagina con rol status, aria-busy y texto; el aparecer retrasado es solo CSS", () => {
  const markup = html(createElement(PageLoading, {}));
  const custom = html(createElement(PageLoading, { label: "Cargando solicitudes…" }));

  assert.match(markup, /aria-busy="true"/);
  assert.match(markup, /role="status"/);
  assert.match(markup, /aria-live="polite"/);
  assert.match(markup, /Cargando…/);
  assert.match(markup, /ai-delayed-appear/);
  assert.match(custom, /Cargando solicitudes…/);
});

test("navegacion: loading.tsx raiz (Suspense nativo del App Router) muestra el loader; sin temporizadores falsos", () => {
  const loading = source("app/loading.tsx");
  const page = source("components/ui/PageLoading.tsx");

  assert.match(loading, /import PageLoading from "@\/components\/ui\/PageLoading";/);
  assert.match(loading, /export default function Loading\(\) \{\s*return <PageLoading \/>;/);
  assert.doesNotMatch(loading + page, /setTimeout|setInterval|useEffect|useState/);                  // refleja la navegacion real, no un reloj
});

test("el aparecer retrasado evita el destello en navegaciones instantaneas y respeta reduced-motion", () => {
  const css = source("app/globals.css");

  assert.match(css, /\.ai-delayed-appear \{\s*opacity: 0;\s*animation: ai-delayed-appear 150ms ease-out 200ms forwards;/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\) \{[\s\S]*?animation-duration: 0\.01ms !important;/);
});

test("el arranque de la sesion usa el loader institucional", () => {
  const guard = source("components/RequireAuth.tsx");

  assert.match(guard, /<AutoInsightsLoader size="lg" label="Cargando\.\.\." \/>/);
});

// --- Indicador de solicitudes de borrado pendientes -------------------------------------------------------------------------------------

test("conteo: 0, 1 y varias pendientes salen del `total` del endpoint existente", () => {
  assert.equal(pendingCountFrom({ total: 0, data: [] }), 0);
  assert.equal(pendingCountFrom({ total: 1, data: [{}] }), 1);
  assert.equal(pendingCountFrom({ total: 3, data: [{}, {}, {}] }), 3);
});

test("conteo: sin `total` valido se cuenta la lista; si nada es utilizable no se inventa un numero", () => {
  assert.equal(pendingCountFrom({ data: [{}, {}] }), 2);
  assert.equal(pendingCountFrom({ total: "3", data: [{}] }), 1);
  assert.equal(pendingCountFrom({ total: -1 }), null);
  assert.equal(pendingCountFrom({ total: 1.5 }), null);
  assert.equal(pendingCountFrom({}), null);
  assert.equal(pendingCountFrom(null), null);
  assert.equal(pendingCountFrom("error"), null);
  assert.equal(pendingCountFrom(undefined), null);
});

test("estado cero y errores: sin pendientes (o sin dato) no se dibuja el badge", () => {
  assert.equal(shouldShowBadge(0), false);
  assert.equal(shouldShowBadge(null), false);
  assert.equal(shouldShowBadge(undefined), false);
  assert.equal(shouldShowBadge(1), true);
  assert.equal(shouldShowBadge(12), true);
});

test("texto del badge compacto (no desborda el menu) y nombre accesible con el conteo", () => {
  assert.equal(badgeText(1), "1");
  assert.equal(badgeText(BADGE_MAX_VISIBLE), "99");
  assert.equal(badgeText(BADGE_MAX_VISIBLE + 1), "99+");
  assert.equal(badgeText(5000), "99+");

  assert.equal(badgeAriaLabel(1), "1 solicitud de borrado pendiente");
  assert.equal(badgeAriaLabel(3), "3 solicitudes de borrado pendientes");

  assert.equal(navLabel("Solicitudes de borrado", 3), "Solicitudes de borrado, 3 solicitudes de borrado pendientes");
  assert.equal(navLabel("Solicitudes de borrado", 1), "Solicitudes de borrado, 1 solicitud de borrado pendiente");
  assert.equal(navLabel("Solicitudes de borrado", 0), "Solicitudes de borrado");                    // con 0 el nombre es el de siempre
  assert.equal(navLabel("Solicitudes de borrado", null), "Solicitudes de borrado");
});

test("permisos: solo SUPER_ADMIN ve y consulta el indicador; el resto no lo ve ni dispara la lectura", () => {
  assert.equal(canSeeDeletionRequests({ is_super_admin: true }), true);
  assert.equal(canSeeDeletionRequests({ is_super_admin: false }), false);
  assert.equal(canSeeDeletionRequests({}), false);
  assert.equal(canSeeDeletionRequests(null), false);
  assert.equal(canSeeDeletionRequests(undefined), false);
  assert.equal(canSeeDeletionRequests({ is_super_admin: "true" }), false);                            // solo el booleano real

  const hook = source("lib/useDeletionRequestsCount.ts");

  assert.match(hook, /if \(!enabled \|\| !shouldRefetch\(/);                                          // sin permiso no hay llamada
  assert.match(hook, /return enabled \? count : null;/);                                              // ni dato
  // Una sola lectura compartida (contexto del shell) para el menu fijo y el cajon del menu; el menu solo la consume.
  assert.match(source("components/shell/ShellContext.tsx"), /useDeletionRequestsCount\(canSeeDeletionRequests\(appUser\)\)/);
  assert.match(source("components/shell/Sidebar.tsx"), /deletionRequestsCount \} = useShell\(\)/);
  assert.doesNotMatch(source("components/shell/Sidebar.tsx"), /useDeletionRequestsCount/);
});

test("actualizacion: una mutacion avisa por evento; al entrar o salir de /deletion-requests se relee; al volver a la pestana, con minimo entre lecturas", () => {
  const events = [];
  const original = globalThis.window;

  globalThis.window = {
    dispatchEvent(event) {
      events.push(event.type);

      return true;
    },
  };

  try {
    notifyDeletionRequestsChanged();
  } finally {
    globalThis.window = original;
  }

  assert.deepEqual(events, [DELETION_REQUESTS_CHANGED_EVENT]);
  assert.doesNotThrow(() => notifyDeletionRequestsChanged());                                          // fuera del navegador no hace nada

  const hook = source("lib/useDeletionRequestsCount.ts");

  assert.match(hook, /window\.addEventListener\(DELETION_REQUESTS_CHANGED_EVENT, onChanged\)/);
  assert.match(hook, /const touchesRequestsPage = pathname === DELETION_REQUESTS_PATH \|\| previousPath\.current === DELETION_REQUESTS_PATH;/);
  assert.match(hook, /document\.addEventListener\("visibilitychange", onVisible\)/);
  assert.doesNotMatch(hook, /setInterval|setTimeout/);                                                  // sin sondeo agresivo
});

test("minimo entre lecturas: una invalidacion explicita siempre relee; las demas respetan los 30 s", () => {
  const now = 1_000_000;

  assert.equal(shouldRefetch({ lastFetchedAt: null, now, force: false }), true);
  assert.equal(shouldRefetch({ lastFetchedAt: now - 1000, now, force: false }), false);
  assert.equal(shouldRefetch({ lastFetchedAt: now - 1000, now, force: true }), true);
  assert.equal(shouldRefetch({ lastFetchedAt: now - DELETION_REQUESTS_MIN_REFETCH_MS, now, force: false }), true);
});

test("un error al leer el conteo no rompe el menu: conserva el ultimo valor o no muestra nada", () => {
  const hook = source("lib/useDeletionRequestsCount.ts");

  assert.match(hook, /if \(!response\.ok\) \{\s*return;\s*\}/);
  assert.match(hook, /\} catch \{\s*\/\/ Sin conexion o error del servidor: el menu sigue como estaba\./);
  assert.match(hook, /if \(request === latestRequest\.current && next !== null\)/);                      // una respuesta vieja no pisa a una nueva
});

test("el badge del menu: accesible (nombre con conteo, numero solo visual), compacto, sin desborde y para expandido y contraido", () => {
  const sidebar = source("components/shell/Sidebar.tsx");

  assert.match(sidebar, /badge: deletionRequestsCount,/);
  assert.match(sidebar, /canSeeDeletionRequests\(appUser\)\) \{\s*sections\[0\]\.items\.push\(\{\s*label: "Solicitudes de borrado"/);
  assert.match(sidebar, /const hasBadge = shouldShowBadge\(item\.badge\);/);
  assert.match(sidebar, /data-pending-badge="true"\s*aria-hidden="true"/);                                 // el numero es visual; el nombre accesible lo da el enlace
  assert.match(sidebar, /absolute top-1 flex h-4 min-w-4 items-center justify-center rounded-full/);       // en la esquina del icono: no le quita espacio a la etiqueta
  assert.match(sidebar, /collapsed \? "right-1" : "left-\[1\.625rem\]"/);                                    // contraido y expandido
  assert.match(sidebar, /bg-accent[^"]*text-sidebar/);                                                      // tokens del sistema (citron sobre el menu oscuro), no un rojo agresivo
  assert.match(sidebar, /\{badgeText\(item\.badge\)\}/);
});

test("el indicador cuenta lo mismo que la pagina: el endpoint solo lista catalogos con borrado solicitado pendiente", () => {
  const service = source("services/deletionRequests.ts");
  const hook = source("lib/useDeletionRequestsCount.ts");

  assert.match(service, /apiGet<DeletionRequestsResponse>\("\/admin\/deletion-requests"\)/);
  assert.match(hook, /\$\{API_URL\}\/admin\/deletion-requests/);                                           // el mismo endpoint, sin cambios de backend
});

// --- Guarda sincrona de envio (regresion: dos envios en el mismo instante creaban dos catalogos iguales en DEV) -----------------------------------

test("dos envios en el mismo instante arrancan UNA sola solicitud; al terminar se puede volver a enviar", () => {
  const guard = createActionGuard();
  let posts = 0;
  const submit = () => {
    if (!guard.tryStart()) {
      return;
    }

    posts += 1;
  };

  submit();
  submit();                                                                                            // sin esperar a ningun re-render

  assert.equal(posts, 1);

  guard.finish();
  submit();

  assert.equal(posts, 2);
});

test("todo formulario o boton con espera toma la guarda sincrona antes de enviar y la libera en finally", () => {
  const withFinally = [
    "components/NewCatalogForm.tsx",
    "components/DynamicRecordForm.tsx",
    "components/OrganizationForm.tsx",
    "components/AssignRoleForm.tsx",
    "components/access/AddUserDialog.tsx",
    "components/VendorStatusToggle.tsx",
    "components/VigenciaConfigPanel.tsx",
    "components/CreateTableButton.tsx",
    "components/ExportButton.tsx",
    "components/ImportRecordsForm.tsx",
    "components/OrganizationLogoManager.tsx",
    "components/TableSyncGuard.tsx",
  ];

  for (const file of withFinally) {
    const code = source(file);

    assert.match(code, /const submitGuard = useSubmitGuard\(\);/, file);
    assert.match(code, /if \(!submitGuard\.tryStart\(\)\) \{\s*return;\s*\}/, file);
    assert.match(code, /\} finally \{[^}]{0,200}?submitGuard\.finish\(\);/, `${file}: el turno se libera siempre`);
  }

  assert.match(source("components/ImportRecordsForm.tsx"), /const templateGuard = useSubmitGuard\(\);/);                  // la descarga de plantilla tiene su propio turno
  assert.match(source("components/EntityActionDialog.tsx"), /if \(!submitGuard\.tryStart\(\)\) \{\s*return;\s*\}/);
  assert.match(source("components/EntityActionDialog.tsx"), /submitGuard\.finish\(\);\s*setSubmitting\(false\);/);
  assert.match(source("lib/useGuardedAction.ts"), /export function useSubmitGuard\(\)/);
});

test("pista de navegacion en el menu: useLinkStatus de next/link, contenedor de tamano fijo, anuncio solo mientras dura y sin temporizadores", () => {
  const hint = source("components/ui/LinkPendingHint.tsx");

  assert.match(hint, /import \{ useLinkStatus \} from "next\/link";/);
  assert.match(hint, /const \{ pending \} = useLinkStatus\(\);/);
  assert.match(hint, /inline-flex h-4 w-5 shrink-0 items-center justify-center/);                           // siempre existe y no mueve el layout
  assert.match(hint, /\{pending && <AutoInsightsLoader size="sm" decorative \/>\}/);
  assert.match(hint, /<span role="status" className="sr-only">\s*\{pending \? "Cargando…" : ""\}/);          // el lector solo oye «Cargando…» mientras dura
  assert.match(hint, /aria-hidden="true"/);
  assert.doesNotMatch(hint, /setTimeout|setInterval|useEffect|useState/);

  assert.match(source("components/shell/Sidebar.tsx"), /<LinkPendingHint\s+className=/);
  assert.equal((source("components/shell/SidebarCatalogsMenu.tsx").match(/<LinkPendingHint/g) ?? []).length, 3);   // «Catalogos» (contraido y expandido) y cada catalogo del submenu
});
