import type { ReactNode } from "react";

import TableSyncGuard from "@/components/TableSyncGuard";

// Seccion Campos (lista, nuevo y editar): mientras la tabla fisica este pendiente de crearse o actualizarse no se puede salir de ella (docs/campos-tabla-pendiente.md).
export default async function FieldsLayout({
  children,
  params,
}: {
  children: ReactNode;
  params: Promise<{ organizationId: string; catalogId: string }>;
}) {
  const { organizationId, catalogId } = await params;

  return (
    <TableSyncGuard organizationId={organizationId} catalogId={catalogId}>
      {children}
    </TableSyncGuard>
  );
}
