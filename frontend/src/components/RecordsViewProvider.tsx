"use client";

import {
  createContext,
  useContext,
  useState,
  type ReactNode,
} from "react";

import type { ListScope, RecordState } from "@/lib/catalogVigencia";
import type { ColumnFilter } from "@/lib/columnFilters";

interface RecordsViewValue {
  search: string;
  setSearch: (value: string) => void;
  filters: ColumnFilter[];
  setFilters: (filters: ColumnFilter[]) => void;
  // Activos / Inactivos / Todos (solo catalogos que conservan bajas).
  recordState: RecordState;
  setRecordState: (state: RecordState) => void;
  // Estado actual / Bajas / Todas las versiones (solo historicos).
  listScope: ListScope;
  setListScope: (scope: ListScope) => void;
}

const RecordsViewContext = createContext<RecordsViewValue | null>(null);

// Comparte buscador y filtros entre la tabla de registros y el botón
// Exportar, para que exportar sea exactamente "lo que ves en pantalla".
export function RecordsViewProvider({ children }: { children: ReactNode }) {
  const [search, setSearch] = useState("");
  const [filters, setFilters] = useState<ColumnFilter[]>([]);
  const [recordState, setRecordState] = useState<RecordState>("activos");
  const [listScope, setListScope] = useState<ListScope>("actual");

  return (
    <RecordsViewContext.Provider
      value={{ search, setSearch, filters, setFilters, recordState, setRecordState, listScope, setListScope }}
    >
      {children}
    </RecordsViewContext.Provider>
  );
}

export function useRecordsView(): RecordsViewValue {
  const value = useContext(RecordsViewContext);

  if (!value) {
    throw new Error("useRecordsView debe usarse dentro de RecordsViewProvider");
  }

  return value;
}
