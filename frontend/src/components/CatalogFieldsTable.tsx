"use client";

import { GripVertical, Pencil, RotateCcw, Save } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";

import { useRole } from "@/components/Can";
import DeleteCatalogFieldButton from "@/components/DeleteCatalogFieldButton";
import ReferenceKeyButton, { type KeyMessage } from "@/components/ReferenceKeyButton";
import Badge from "@/components/ui/Badge";
import CalculatedBadge from "@/components/ui/CalculatedBadge";
import Card from "@/components/ui/Card";
import FieldTypeBadge from "@/components/ui/FieldTypeBadge";
import { FieldProtectionBadge } from "@/components/ui/FieldProtection";
import ButtonGroup from "@/components/ui/ButtonGroup";
import LoadingButton from "@/components/ui/LoadingButton";
import LoadingOverlay from "@/components/ui/LoadingOverlay";
import MoveButtons from "@/components/ui/MoveButtons";
import { RowActionButtons } from "@/components/ui/RowActionsMenu";
import { btnRowPrimary, btnSecondary } from "@/components/ui/buttons";
import { tableClass, tbodyClass, tdClass, tdMutedClass, theadClass, thClass } from "@/components/ui/table";
import { authFetch } from "@/lib/authFetch";
import { viewNotice, type BatchView } from "@/lib/fieldBuilder";
import type { KeyAction } from "@/lib/referenceFields";
import { dropOn, hasOrderChanges, idsByOrder, loadedKey, moveById, reconcileOrder, submitReorder, type MoveDirection, type OrderedField } from "@/lib/fieldOrder";
import type { FieldProtection } from "@/lib/imageProtection";
import { can } from "@/lib/uiPermissions";
import { useListReorder } from "@/lib/useListReorder";
import Alert from "@/components/ui/Alert";

// Datos ya resueltos por la pagina (servidor): el componente no calcula nada de negocio, solo dibuja y ordena.
export interface FieldTableRow {
  campo_id: string;
  nombre_campo: string;
  etiqueta: string;
  tipo: string;
  obligatorio: boolean;
  // Orden guardado en el servidor (puede tener huecos si se elimino algun campo). La interfaz muestra la POSICION (1..n); el siguiente guardado de orden normaliza a 1..n.
  orden: number;
  calculado: boolean;
  // Resumen legible de la formula (solo ADMIN y SUPER_ADMIN la reciben).
  formulaText: string | null;
  referenceText?: string | null;
  // CAT-LOOKUP: accion de llave de referencia de esta fila (null o ausente: sin boton).
  keyAction?: KeyAction;
  // Proteccion contra eliminacion que ya aplica el backend (candado); NO es una posicion fija: un campo protegido se puede mover.
  protection: FieldProtection | null;
}

interface CatalogFieldsTableProps {
  organizationId: string;
  catalogId: string;
  fields: readonly FieldTableRow[];
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

type Status = "idle" | "saved" | "conflict" | "error";

export const MSG_ORDER_CHANGED = "El orden de los campos cambió mientras estabas editando.";
export const MSG_ORDER_RELOADED = `${MSG_ORDER_CHANGED} Recargamos los campos y se descartaron tus cambios de orden; revisa el orden actual y vuelve a ordenar si lo deseas.`;
export const MSG_STRUCTURE_RELOADED = "Otra operación está modificando o modificó los campos de este catálogo y no se guardó el orden. Recargamos los campos; tus cambios de orden siguen aquí. Revísalos y vuelve a guardar.";

// Celdas compactas en pantallas angostas (375 px): la fila entera debe caber sin scroll horizontal; el numero de posicion pasa a un prefijo del nombre y las acciones se aprietan.
const CELL = "border-b border-line px-2 py-3 text-sm sm:px-4";
const NAME_CELL = `${CELL} [overflow-wrap:anywhere] font-medium text-ink`;
const NUMBER_CELL = `${CELL} hidden whitespace-nowrap text-muted sm:table-cell`;

// Marca de destino mientras se arrastra: una linea del color primario en el borde por donde entrara la fila (debajo si se arrastra hacia abajo, encima si hacia arriba).
const DROP_BELOW = "[&>td]:shadow-[inset_0_-2px_0_0_var(--color-primary)]";
const DROP_ABOVE = "[&>td]:shadow-[inset_0_2px_0_0_var(--color-primary)]";

// Lista de campos del catalogo. Para quien administra campos (MANAGE_FIELDS) la MISMA lista se reordena: se arrastra la fila desde su asa o se usan las flechas (alternativa accesible y metodo
// confiable en movil). El orden depende solo de la posicion: no hay numeros que escribir, y tras cada movimiento posicion 1 = orden 1, posicion 2 = orden 2... Mover es LOCAL hasta que se
// pulsa «Guardar orden», que envia UNA solicitud `PUT /catalogs/{id}/fields/order` con `expected` (lo cargado) y `fields` (lo visible). Un conflicto nunca se reintenta solo.
export default function CatalogFieldsTable({ organizationId, catalogId, fields }: CatalogFieldsTableProps) {
  const router = useRouter();
  const canManage = can(useRole(organizationId), "MANAGE_FIELDS");
  const canManageKey = can(useRole(organizationId), "MANAGE_CATALOG");
  const [keyMessage, setKeyMessage] = useState<KeyMessage | null>(null);

  const loaded: OrderedField[] = fields.map((field) => ({ campo_id: field.campo_id, orden: field.orden }));
  const key = loadedKey(loaded);

  const [expected, setExpected] = useState<OrderedField[]>(loaded);
  const [ids, setIds] = useState<string[]>(() => idsByOrder(loaded));
  const [seenKey, setSeenKey] = useState(key);
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState<Status>("idle");
  const [message, setMessage] = useState<string | null>(null);
  const [viewMessage, setViewMessage] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState("");
  // Solo el asa inicia el arrastre (la fila no se arrastra por accidente al seleccionar texto o pulsar un enlace).
  const [armedId, setArmedId] = useState<string | null>(null);
  const busy = useRef(false);

  // El servidor entrego otro estado (tras guardar o recargar): se actualiza `expected` y se conserva el orden local de los campos que siguen existiendo.
  if (seenKey !== key) {
    const dirtyBefore = hasOrderChanges(expected, ids);

    setSeenKey(key);
    setExpected(loaded);
    setIds(dirtyBefore ? reconcileOrder(ids, idsByOrder(loaded)) : idsByOrder(loaded));
  }

  const byId = new Map(fields.map((field) => [field.campo_id, field]));
  const visibleIds = ids.filter((id) => byId.has(id));
  const dirty = hasOrderChanges(expected, ids);
  const total = visibleIds.length;

  function announce(id: string, nextIds: readonly string[]) {
    const field = byId.get(id);
    const position = nextIds.indexOf(id) + 1;

    if (field && position > 0) {
      setAnnouncement(`${field.nombre_campo} movido a la posición ${position} de ${nextIds.length}.`);
    }
  }

  function applyMove(id: string, direction: MoveDirection) {
    const next = moveById(ids, id, direction);

    setIds(next);
    announce(id, next);
  }

  function applyDrop(from: string, to: string) {
    const next = dropOn(ids, from, to);

    setIds(next);
    announce(from, next);
    setArmedId(null);
  }

  const { dragId, overId, move, dragProps } = useListReorder<string>({
    ids: visibleIds,
    onMove: applyMove,
    onDrop: applyDrop,
    disabled: saving || !canManage,
  });

  function discard() {
    setIds(idsByOrder(expected));
    setStatus("idle");
    setMessage(null);
  }

  async function save() {
    if (busy.current || !dirty) {
      return;
    }

    busy.current = true;
    setSaving(true);
    setMessage(null);
    setViewMessage(null);

    try {
      const result = await submitReorder(expected, ids, (body) =>
        authFetch(`${API_URL}/catalogs/${catalogId}/fields/order`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }),
      );

      if (result.outcome === "saved") {
        // El estado confirmado pasa a ser el nuevo `expected`.
        setExpected(result.confirmed);
        setIds(idsByOrder(result.confirmed));
        setViewMessage(result.view ? (viewNotice(result.view as BatchView)?.text ?? null) : null);
        setStatus("saved");
        router.refresh();
        return;
      }

      if (result.outcome === "conflict") {
        // Rollback visual si la pantalla estaba desactualizada; si fue una operacion concurrente, el orden local se conserva. En ambos casos se recarga y el usuario confirma de nuevo.
        if (result.kind === "order") {
          setIds(idsByOrder(expected));
        }

        setStatus("conflict");
        setMessage(result.kind === "order" ? MSG_ORDER_RELOADED : MSG_STRUCTURE_RELOADED);
        router.refresh();
        return;
      }

      if (result.outcome === "error") {
        setStatus("error");
        setMessage(result.message);
      }
    } finally {
      busy.current = false;
      setSaving(false);
    }
  }

  const dragIndex = dragId === null ? -1 : visibleIds.indexOf(dragId);

  return (
    <div className="space-y-3">
      <Card padded={false} className="overflow-hidden">
        <LoadingOverlay active={saving} label="Guardando orden..." description="Puede tardar varios segundos.">
          <table className={tableClass} aria-label="Campos del catálogo">
            <thead className={theadClass}>
              <tr>
                {canManage && (
                  <th scope="col" className={`${thClass} w-8 !px-1 sm:!px-2`}>
                    <span className="sr-only">Arrastrar para cambiar el orden</span>
                  </th>
                )}
                <th scope="col" className={`${thClass} hidden w-12 sm:table-cell`}>Orden</th>
                <th scope="col" className={`${thClass} !px-2 sm:!px-4`}>Campo</th>
                <th scope="col" className={`${thClass} hidden lg:table-cell`}>Etiqueta</th>
                <th scope="col" className={`${thClass} hidden sm:table-cell`}>Tipo</th>
                <th scope="col" className={`${thClass} hidden lg:table-cell`}>Obligatorio</th>
                {canManage && <th scope="col" className={`${thClass} !px-1 sm:!px-4`}>Acciones</th>}
              </tr>
            </thead>

            <tbody className={tbodyClass}>
              {visibleIds.map((id, index) => {
                const field = byId.get(id) as FieldTableRow;
                const dragging = dragId === id;
                const overIndex = overId === null ? -1 : visibleIds.indexOf(overId);
                const showDrop = canManage && overId === id && dragId !== null && dragId !== id;
                const drop = showDrop ? (dragIndex < overIndex ? DROP_BELOW : DROP_ABOVE) : "";
                // Solo el asa arma el arrastre: al terminar (soltar o cancelar) la fila vuelve a no ser arrastrable.
                const rowProps = canManage
                  ? (() => {
                      const base = dragProps(id);

                      return {
                        ...base,
                        draggable: armedId === id,
                        onDragEnd: () => {
                          setArmedId(null);
                          base.onDragEnd();
                        },
                      };
                    })()
                  : {};

                return (
                  <tr
                    key={id}
                    data-row-id={id}
                    {...rowProps}
                    className={`transition-colors duration-100 hover:bg-hover ${dragging ? "opacity-50" : ""} ${drop}`.trim()}
                  >
                    {canManage && (
                      <td className="w-8 border-b border-line px-0.5 py-2 align-middle sm:px-2">
                        <span
                          data-drag-handle="true"
                          title="Arrastrar para cambiar el orden"
                          aria-hidden="true"
                          onMouseDown={() => !saving && setArmedId(id)}
                          onMouseUp={() => setArmedId(null)}
                          className={`inline-flex h-8 w-6 items-center justify-center rounded text-muted transition-colors duration-100 hover:text-ink ${saving ? "cursor-not-allowed opacity-50" : "cursor-grab active:cursor-grabbing"}`}
                        >
                          <GripVertical className="h-4 w-4" strokeWidth={1.75} />
                        </span>
                      </td>
                    )}

                    <td className={NUMBER_CELL}>
                      <span aria-hidden="true">{index + 1}</span>
                    </td>

                    <td className={NAME_CELL}>
                      <span aria-hidden="true" className="mr-1.5 text-xs font-normal text-muted sm:hidden">
                        {index + 1}.
                      </span>
                      {field.nombre_campo}
                      <span className="sr-only">
                        , posición {index + 1} de {total}
                      </span>

                      {field.protection && (
                        <span className="ml-2 align-middle">
                          <FieldProtectionBadge protection={field.protection} />
                        </span>
                      )}

                      {field.keyAction === "declared" && (
                        <span className="ml-2 align-middle">
                          <Badge tone="primary">Llave</Badge>
                        </span>
                      )}

                      {/* La formula solo la reciben ADMIN y SUPER_ADMIN (VIEWER y EDITOR reciben solo `calculado`). */}
                      {field.formulaText && <span className="block text-xs font-normal text-muted">{field.formulaText}</span>}
                      {field.referenceText && <span className="block text-xs font-normal text-muted">{field.referenceText}</span>}

                      {/* En pantallas angostas la etiqueta y el tipo van bajo el nombre. */}
                      <span className="mt-0.5 block text-xs font-normal text-muted lg:hidden">{field.etiqueta}</span>
                      <span className="mt-1 flex flex-wrap items-center gap-1.5 sm:hidden">
                        <FieldTypeBadge tipo={field.tipo} />
                        {field.calculado && <CalculatedBadge />}
                      </span>
                    </td>

                    <td className={`${tdMutedClass} hidden lg:table-cell`}>{field.etiqueta}</td>

                    <td className={`${tdClass} hidden sm:table-cell`}>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <FieldTypeBadge tipo={field.tipo} />
                        {field.calculado && <CalculatedBadge />}
                      </div>
                    </td>

                    <td className={`${tdClass} hidden lg:table-cell`}>
                      <Badge tone={field.obligatorio ? "primary" : "neutral"}>{field.obligatorio ? "Sí" : "No"}</Badge>
                    </td>

                    {canManage && (
                      <td className={`${CELL} pl-0 pr-1 sm:px-4`}>
                        <div className="flex items-center gap-0.5 sm:gap-1">
                          {total > 1 && (
                            <MoveButtons
                              id={id}
                              label={field.nombre_campo}
                              index={index}
                              total={total}
                              disabled={saving}
                              onMove={(target, direction) => move(target as string, direction)}
                            />
                          )}

                          <Link
                            href={`/organizations/${organizationId}/catalogs/${catalogId}/fields/${field.campo_id}/edit`}
                            data-tooltip="Editar campo"
                            aria-label={`Editar campo ${field.nombre_campo}`}
                            className={btnRowPrimary}
                          >
                            <Pencil className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
                            <span className="hidden lg:inline">Editar</span>
                          </Link>

                          {canManageKey && field.keyAction && (
                            <ReferenceKeyButton
                              catalogId={catalogId}
                              campoId={field.campo_id}
                              name={field.nombre_campo}
                              label={field.etiqueta}
                              declared={field.keyAction === "declared"}
                              disabled={saving}
                              onResult={setKeyMessage}
                            />
                          )}

                          {/* El campo sigue visible y se puede mover; solo se oculta la accion que el backend rechazaria (ultimo IMAGEN o campo de nombre de imagen). */}
                          {!field.protection && (
                            <RowActionButtons label={`Acciones de ${field.nombre_campo}`}>
                              <DeleteCatalogFieldButton catalogId={catalogId} campoId={field.campo_id} asMenuItem />
                            </RowActionButtons>
                          )}
                        </div>
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </LoadingOverlay>

      {/* Region viva: anuncia la nueva posicion tras cada movimiento (lector de pantalla). */}
      <p role="status" aria-live="polite" className="sr-only">
        {announcement}
      </p>

      {keyMessage && <Alert tone={keyMessage.tone}>{keyMessage.text}</Alert>}

      {canManage && (
        <div className="space-y-3 border-t border-line p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p role="status" aria-live="polite" className={`text-sm ${dirty ? "font-medium text-ink" : "text-muted"}`}>
              {dirty ? "Cambios de orden sin guardar" : status === "saved" ? "Orden guardado" : total > 1 ? "Arrastra una fila por su asa o usa las flechas para cambiar el orden." : ""}
            </p>

            {total > 1 && (
              <ButtonGroup>
                <button type="button" onClick={discard} disabled={!dirty || saving} className={btnSecondary}>
                  <RotateCcw className="h-4 w-4" aria-hidden="true" />
                  Descartar cambios
                </button>

                <LoadingButton icon={<Save className="h-4 w-4" aria-hidden="true" />} loading={saving} loadingLabel="Guardando orden..." disabled={!dirty} onClick={save}>
                  Guardar orden
                </LoadingButton>
              </ButtonGroup>
            )}
          </div>

          {viewMessage && status === "saved" && (
            <p role="status" className="rounded-lg border border-line bg-surface-alt p-3 text-sm text-secondary">
              {viewMessage}
            </p>
          )}

          {message && (
            <Alert tone={status === "conflict" ? "warning" : "danger"} role="alert">
              {message}
            </Alert>
          )}
        </div>
      )}
      </Card>
    </div>
  );
}
