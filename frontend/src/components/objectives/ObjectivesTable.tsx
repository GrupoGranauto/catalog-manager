import Card from "@/components/ui/Card";
import { numClass, tableClass, tbodyClass, tdClass, tdMutedClass, tdWrapClass, thClass, trClass } from "@/components/ui/table";
import { columnTotal, type ViewColumn, type ViewRow } from "@/lib/objectiveView";

interface ObjectivesTableProps {
  dimensions: readonly string[];
  columns: readonly ViewColumn[];
  rows: readonly ViewRow[];
  filtered: boolean;
}

// Cuadricula de valores vigentes publicados. Sin valor publicado se muestra «—», nunca un cero.
export default function ObjectivesTable({ dimensions, columns, rows, filtered }: ObjectivesTableProps) {
  const totals = columns.map((column) => columnTotal(rows, column));

  return (
    <Card padded={false} className="overflow-x-auto">
      <table className={tableClass} aria-label="Objetivos publicados">
        <thead>
          <tr>
            {dimensions.map((dimension) => <th key={dimension} scope="col" className={thClass}>{dimension}</th>)}
            {columns.map((column) => <th key={column.key} scope="col" className={`${thClass} ${numClass}`}>{column.label}</th>)}
          </tr>
        </thead>
        <tbody className={totals.some(Boolean) ? undefined : tbodyClass}>
          {rows.map((row) => (
            <tr key={row.id} className={trClass}>
              {row.labels.map((label, index) => <td key={index} className={tdWrapClass}>{label}</td>)}
              {columns.map((column) => (
                <td key={column.key} className={`${row.values[column.key] === undefined ? tdMutedClass : tdClass} ${numClass}`}>{row.values[column.key] ?? "—"}</td>
              ))}
            </tr>
          ))}
        </tbody>
        {totals.some(Boolean) && (
          <tfoot className="font-semibold">
            <tr>
              <th scope="row" colSpan={Math.max(dimensions.length, 1)} className={`${tdClass} text-left`}>{filtered ? "Total filtrado" : "Total"}</th>
              {totals.map((value, index) => (
                <td key={columns[index].key} className={`${tdClass} ${numClass}`}>
                  {value === null ? "" : (value.value ?? "—")}
                  {value !== null && value.value !== null && value.missing > 0 && <span className="block text-xs font-normal whitespace-normal text-warning">Incompleto: {value.missing === 1 ? "falta 1" : `faltan ${value.missing}`}</span>}
                </td>
              ))}
            </tr>
          </tfoot>
        )}
      </table>
    </Card>
  );
}
