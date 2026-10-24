"use client";

import { toggleId, type AccessCatalog } from "@/lib/accessAdmin";
import { handleCheckboxKeyDown } from "@/lib/checkboxKeys";

interface CatalogPickerProps {
  catalogs: AccessCatalog[];
  selected: string[];
  onChange: (ids: string[]) => void;
  // Catalogos ya asignados: se muestran marcados y deshabilitados (agregar nunca duplica).
  disabledIds?: string[];
  idPrefix: string;
}

// Seleccion multiple de los catalogos de UNA organizacion; la lista es la que devolvio el backend.
export default function CatalogPicker({ catalogs, selected, onChange, disabledIds = [], idPrefix }: CatalogPickerProps) {
  if (catalogs.length === 0) {
    return <p className="text-sm text-muted">Esta organización no tiene catálogos activos.</p>;
  }

  return (
    <ul className="max-h-52 space-y-1 overflow-y-auto rounded-lg border border-line p-2">
      {catalogs.map((catalog) => {
        const assigned = disabledIds.includes(catalog.catalogo_id);
        const id = `${idPrefix}-${catalog.catalogo_id}`;

        return (
          <li key={catalog.catalogo_id}>
            <label htmlFor={id} className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm text-ink hover:bg-primary-soft">
              <input
                id={id}
                type="checkbox"
                checked={assigned || selected.includes(catalog.catalogo_id)}
                disabled={assigned}
                onChange={() => onChange(toggleId(selected, catalog.catalogo_id))}
                onKeyDown={handleCheckboxKeyDown}
                className="h-4 w-4 rounded border-line accent-primary"
              />

              <span className="min-w-0 flex-1 truncate">{catalog.nombre}</span>

              {assigned && <span className="text-xs text-muted">Asignado</span>}
            </label>
          </li>
        );
      })}
    </ul>
  );
}
