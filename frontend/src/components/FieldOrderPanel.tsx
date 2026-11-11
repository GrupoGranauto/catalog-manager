"use client";

import { GripVertical } from "lucide-react";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";

import Card from "@/components/ui/Card";
import LoadingButton from "@/components/ui/LoadingButton";
import LoadingOverlay from "@/components/ui/LoadingOverlay";
import MoveButtons from "@/components/ui/MoveButtons";
import { btnSecondary } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { viewNotice, type BatchView } from "@/lib/fieldBuilder";
import { dropOn, hasOrderChanges, idsByOrder, loadedKey, moveById, reconcileOrder, submitReorder, type MoveDirection, type OrderedField } from "@/lib/fieldOrder";
import { useListReorder } from "@/lib/useListReorder";

export interface OrderPanelField {
  campo_id: string;
  nombre_campo: string;
  etiqueta: string;
  orden: number;
}

interface FieldOrderPanelProps {
  catalogId: string;
  // Campos ACTIVOS del catalogo tal como los cargo el servidor (con su `orden` actual): son el `expected` del guardado.
  fields: readonly OrderPanelField[];
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

type Status = "idle" | "saved" | "conflict" | "error";

const MSG_ORDER_RELOADED = "El orden de los campos cambió desde que abriste esta pantalla. Recargamos los campos y se descartaron tus cambios; revisa el orden actual y vuelve a ordenar.";
const MSG_STRUCTURE_RELOADED = "Otra operación está modificando o modificó los campos de este catálogo y no se guardó el orden. Recargamos los campos; tus cambios de orden siguen aquí. Revísalos y vuelve a guardar.";

// Panel de orden de los campos EXISTENTES. Reordenar (arrastrando o con las flechas) solo cambia el estado local; "Guardar orden" envia UNA solicitud `PUT /catalogs/{id}/fields/order` con
// `expected` (lo cargado) y `fields` (lo editado). Un conflicto nunca se reintenta solo: se recarga la estructura y el usuario confirma de nuevo.
export default function FieldOrderPanel({ catalogId, fields }: FieldOrderPanelProps) {
  const router = useRouter();
  const loaded: OrderedField[] = fields.map((field) => ({ campo_id: field.campo_id, orden: field.orden }));
  const key = loadedKey(loaded);

  const [open, setOpen] = useState(false);
  const [expected, setExpected] = useState<OrderedField[]>(loaded);
  const [ids, setIds] = useState<string[]>(() => idsByOrder(loaded));
  const [seenKey, setSeenKey] = useState(key);
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState<Status>("idle");
  const [message, setMessage] = useState<string | null>(null);
  const [viewMessage, setViewMessage] = useState<string | null>(null);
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
  const original = idsByOrder(expected);

  const { dragId, overId, move, dragProps } = useListReorder<string>({
    ids: visibleIds,
    onMove: (id, direction: MoveDirection) => setIds((current) => moveById(current, id, direction)),
    onDrop: (from, to) => setIds((current) => dropOn(current, from, to)),
    disabled: saving,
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

  return (
    <Card className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-ink">Orden de los campos</h2>
          <p className="text-sm text-muted">Arrastra los campos o usa las flechas y guarda el orden una sola vez.</p>
        </div>

        <button type="button" onClick={() => setOpen((value) => !value)} aria-expanded={open} className={btnSecondary}>
          {open ? "Cerrar" : "Reordenar campos"}
        </button>
      </div>

      {open && (
        <>
          <LoadingOverlay active={saving} label="Guardando orden..." description="Puede tardar varios segundos.">
            <ul className="divide-y divide-line rounded-lg border border-line">
              {visibleIds.map((id, index) => {
                const field = byId.get(id) as OrderPanelField;
                const moved = original[index] !== id;
                const dragging = dragId === id;
                const over = overId === id && dragId !== id;

                return (
                  <li
                    key={id}
                    {...dragProps(id)}
                    className={`flex items-center gap-2 px-2 py-2 ${dragging ? "opacity-50" : ""} ${over ? "ring-2 ring-inset ring-primary" : ""}`}
                  >
                    <span className={`flex w-6 shrink-0 justify-center text-muted ${saving ? "" : "cursor-grab"}`} aria-hidden="true" title="Arrastra para reordenar">
                      <GripVertical className="h-4 w-4" />
                    </span>

                    <span className="w-7 shrink-0 text-right text-xs text-muted">{index + 1}.</span>

                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-medium text-ink">{field.nombre_campo}</span>
                      <span className="block truncate text-xs text-muted">{field.etiqueta}</span>
                    </span>

                    {moved && <span className="shrink-0 rounded-full bg-primary-soft px-2 py-0.5 text-xs font-medium text-primary">Movido</span>}

                    <MoveButtons
                      id={id}
                      label={field.nombre_campo}
                      index={index}
                      total={visibleIds.length}
                      disabled={saving}
                      onMove={(target, direction) => move(target as string, direction)}
                    />
                  </li>
                );
              })}
            </ul>
          </LoadingOverlay>

          <p role="status" aria-live="polite" className="text-sm text-muted">
            {status === "saved" && !dirty ? "Orden guardado." : dirty ? "Cambios sin guardar." : "Sin cambios."}
          </p>

          {viewMessage && status === "saved" && (
            <p role="status" className="rounded-lg border border-line bg-surface-alt p-3 text-sm text-secondary">
              {viewMessage}
            </p>
          )}

          {message && (
            <div
              role="alert"
              className={`rounded-lg border p-3 text-sm ${status === "conflict" ? "border-warning-border bg-warning-soft text-warning" : "border-danger/30 bg-danger-soft text-danger"}`}
            >
              {message}
            </div>
          )}

          <div className="flex flex-wrap justify-end gap-3">
            <button type="button" onClick={discard} disabled={!dirty || saving} className={btnSecondary}>
              Descartar cambios
            </button>

            <LoadingButton loading={saving} loadingLabel="Guardando orden..." disabled={!dirty} onClick={save}>
              Guardar orden
            </LoadingButton>
          </div>
        </>
      )}
    </Card>
  );
}
