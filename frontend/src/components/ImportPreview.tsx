// Piezas del importador avanzado: columnas elegidas, muestra de datos y resultado de la revision. Sin llamadas a la API.

import { CalendarClock, Equal, Minus, Pencil, Plus, RotateCcw } from "lucide-react";

import Alert from "@/components/ui/Alert";
import MoveButtons from "@/components/ui/MoveButtons";
import StatCard from "@/components/ui/StatCard";
import { tableCompactClass, tbodyClass, tdCompactClass, thCompactClass, trClass } from "@/components/ui/table";
import { FIELD_NAME_MAX_LENGTH } from "@/lib/fieldNames";
import { moveItem } from "@/lib/fieldOrder";
import { FIELD_TYPES, fieldTypeShort } from "@/lib/fieldTypes";
import { zoneLabel } from "@/lib/importZone";
import { columnProblem, SYNC_LABELS, type ImportColumn, type ImportValidation, type Sample, type SyncDetail, type SyncKind } from "@/lib/importPreview";

const CONTROL = "rounded-lg border border-line bg-surface px-2 py-1 text-sm text-ink outline-none focus:border-primary focus:ring-2 focus:ring-primary/20 disabled:opacity-60";

const SYNC_ICONS = { alta: Plus, cambio: CalendarClock, correccion: Pencil, reingreso: RotateCcw, baja: Minus, sin_cambios: Equal };

// Lo que haria (o hizo) una actualizacion de un historico con el archivo.
export function SyncSummary({ detail }: { detail: SyncDetail }) {
  const kinds = Object.keys(SYNC_LABELS) as (SyncKind | "sin_cambios")[];

  return (
    <div data-sync-summary className="space-y-3">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {kinds.map((kind) => (
          <StatCard key={kind} label={SYNC_LABELS[kind]} value={detail.cuentas[kind]} tone={kind === "baja" ? "warning" : kind === "alta" ? "success" : "primary"} icon={SYNC_ICONS[kind]} />
        ))}
      </div>

      {detail.filas.length > 0 && (
        <div className="relative max-h-[min(20rem,26dvh)] overflow-auto rounded-lg border border-line">
          <table className={tableCompactClass}>
            <thead>
              <tr>
                {["Movimiento", "Fila", "Registro", "Detalle"].map((title) => (
                  <th key={title} className={thCompactClass}>{title}</th>
                ))}
              </tr>
            </thead>
            <tbody className={tbodyClass}>
              {detail.filas.map((item, index) => (
                <tr key={index} className={trClass}>
                  <td className={tdCompactClass}>{SYNC_LABELS[item.tipo]}</td>
                  <td className={tdCompactClass}>{item.fila ?? "—"}</td>
                  <td className={tdCompactClass}>{item.registro}</td>
                  <td className={tdCompactClass}>{item.detalle}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {detail.total_filas_detalle > detail.filas.length && <p className="text-sm text-muted">Se muestran {detail.filas.length} de {detail.total_filas_detalle} movimientos.</p>}
    </div>
  );
}

export function ColumnsEditor({ columns, disabled, onChange }: { columns: ImportColumn[]; disabled: boolean; onChange: (columns: ImportColumn[]) => void }) {
  const update = (index: number, patch: Partial<ImportColumn>) => onChange(columns.map((column, i) => (i === index ? { ...column, ...patch } : column)));

  return (
    <div data-import-columns className="relative max-h-96 overflow-auto rounded-lg border border-line">
      <table className={tableCompactClass}>
        <thead>
          <tr>
            {["Importar", "Columna del archivo", "Nombre del campo", "Tipo", "Orden"].map((title) => (
              <th key={title} className={thCompactClass}>{title}</th>
            ))}
          </tr>
        </thead>
        <tbody className={tbodyClass}>
          {columns.map((column, index) => {
            const problem = columnProblem(columns, column);
            const label = column.original || `columna ${column.indice + 1}`;

            return (
              <tr key={column.indice} className={trClass}>
                <td className={tdCompactClass}>
                  <input
                    type="checkbox"
                    checked={column.incluir}
                    disabled={disabled}
                    onChange={(event) => update(index, { incluir: event.target.checked })}
                    aria-label={`Importar ${label}`}
                    className="h-4 w-4 rounded border-line accent-primary"
                  />
                </td>
                <td className={tdCompactClass}>
                  {label}
                  {column.duplicado && <span className="ml-2 text-xs text-warning">Encabezado repetido</span>}
                </td>
                <td className={tdCompactClass}>
                  <input
                    type="text"
                    value={column.nombre}
                    disabled={disabled || !column.incluir}
                    maxLength={FIELD_NAME_MAX_LENGTH}
                    onChange={(event) => update(index, { nombre: event.target.value.toUpperCase() })}
                    aria-label={`Nombre del campo para ${label}`}
                    aria-invalid={problem !== null}
                    aria-describedby={problem ? `import-column-error-${column.indice}` : undefined}
                    className={CONTROL}
                  />
                  {problem && <p id={`import-column-error-${column.indice}`} className="mt-1 text-xs text-danger">{problem}</p>}
                </td>
                <td className={tdCompactClass}>
                  <select
                    value={column.tipo}
                    disabled={disabled || !column.incluir}
                    onChange={(event) => update(index, { tipo: event.target.value })}
                    aria-label={`Tipo de ${label}`}
                    className={CONTROL}
                  >
                    {FIELD_TYPES.map((type) => (
                      <option key={type} value={type}>{fieldTypeShort(type)}</option>
                    ))}
                  </select>
                </td>
                <td className={tdCompactClass}>
                  <MoveButtons
                    id={column.indice}
                    label={label}
                    index={index}
                    total={columns.length}
                    disabled={disabled}
                    onMove={(_, direction) => onChange(moveItem(columns, index, index + direction))}
                  />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function SampleTable({ headers, rows }: { headers: string[]; rows: Sample }) {
  if (headers.length === 0 || rows.length === 0) return null;

  return (
    <div data-import-sample>
      <p className="mb-1 text-xs text-muted">Primeras {rows.length} filas, como se importarán.</p>
      <div className="relative max-h-72 overflow-auto rounded-lg border border-line">
        <table className={tableCompactClass}>
          <thead>
            <tr>
              {headers.map((header, index) => (
                <th key={index} className={thCompactClass}>{header}</th>
              ))}
            </tr>
          </thead>
          <tbody className={tbodyClass}>
            {rows.map((row, i) => (
              <tr key={i} className={trClass}>
                {row.map((value, j) => (
                  <td key={j} className={tdCompactClass}>{value ?? ""}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function ValidationSummary({ validation }: { validation: ImportValidation }) {
  const problems = [...validation.errores, ...validation.duplicados];
  const updates = validation.registros_a_actualizar > 0 ? `, ${validation.registros_a_actualizar} por actualizar` : "";

  return (
    <div data-import-validation role="status">
      <Alert tone={validation.bloqueado ? "danger" : problems.length > 0 ? "warning" : "info"}>
        <p>
          {validation.bloqueado
            ? "No se importará ninguna fila: corrige el archivo o la configuración."
            : `${validation.registros_a_insertar} por insertar${updates}, ${validation.filas_omitidas} con error, ${validation.duplicados_omitidos} duplicadas.`}
        </p>

        {validation.zona_origen && (
          <p className="mt-2">
            Las fechas y horas sin desfase se leen como {zoneLabel(validation.zona_origen.zona)}
            {validation.zona_origen.origen === "archivo" ? ", según indica el archivo" : ""}.
          </p>
        )}

        {problems.length > 0 && (
          <ul className="mt-2 max-h-48 list-disc space-y-1 overflow-auto pl-5">
            {problems.slice(0, 100).map((problem, index) => (
              <li key={index}>{problem}</li>
            ))}
          </ul>
        )}
      </Alert>
    </div>
  );
}
