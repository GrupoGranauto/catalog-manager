import { ChevronRight } from "lucide-react";
import Link from "next/link";

import Card from "@/components/ui/Card";
import { btnRowPrimary } from "@/components/ui/buttons";
import { tableClass, tbodyClass, tdClass, tdWrapClass, theadClass, thClass, trClass } from "@/components/ui/table";
import type { ObjectivePlanSummary } from "@/services/objectivePlans";

// Lista de planes de la pestaña «Planes» de la organización: mismo patrón que la lista de catálogos (nombre enlazado y «Abrir»). Dos columnas caben en móvil, así que no hay vista de tarjetas.
export default function PlanList({ organizationId, plans }: { organizationId: string; plans: ObjectivePlanSummary[] }) {
  return (
    <>
      <h2 className="text-base font-semibold text-ink">
        Planes <span className="font-normal text-muted">({plans.length})</span>
      </h2>

      <Card padded={false} className="overflow-hidden">
        <table className={tableClass} aria-label="Planes de objetivos">
          <thead className={theadClass}>
            <tr>
              <th scope="col" className={thClass}>Plan</th>
              <th scope="col" className={`${thClass} text-right`}>Acciones</th>
            </tr>
          </thead>

          <tbody className={tbodyClass}>
            {plans.map((plan) => {
              const href = `/organizations/${organizationId}/objective-plans/${encodeURIComponent(plan.plan_id)}`;

              return (
                <tr key={plan.plan_id} className={trClass}>
                  <td className={tdWrapClass}>
                    <Link href={href} className="font-medium text-ink hover:text-primary">{plan.nombre}</Link>
                  </td>
                  <td className={`${tdClass} text-right`}>
                    <Link href={href} aria-label={`Abrir ${plan.nombre}`} className={btnRowPrimary}>
                      <ChevronRight className="h-4 w-4" aria-hidden="true" />
                    </Link>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </Card>
    </>
  );
}
