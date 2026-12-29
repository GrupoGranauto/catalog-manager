"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import PlanConfigForm from "@/components/objectives/PlanConfigForm";
import PlanWorkspace from "@/components/objectives/PlanWorkspace";
import Alert from "@/components/ui/Alert";
import SegmentedControl from "@/components/ui/SegmentedControl";
import { useAuth } from "@/context/AuthContext";
import { objectivePlansApi } from "@/lib/objectivePlanApi";
import { can, type PlanDetail } from "@/lib/objectivePlans";
import { requestLeave } from "@/lib/unsavedChanges";
import { effectiveRole } from "@/lib/uiPermissions";

export function NewPlan({ organizationId }: { organizationId: string }) {
  const router = useRouter();
  const { appUser } = useAuth();

  if (!appUser) return null;

  return (
    <PlanConfigForm
      port={objectivePlansApi}
      organizationId={organizationId}
      userId={appUser.usuario_id}
      onSaved={(planId) => router.push(`/organizations/${organizationId}/objective-plans/${planId}`)}
    />
  );
}

export function Plan({ organizationId, planId }: { organizationId: string; planId: string }) {
  const { appUser } = useAuth();
  const initial = useSearchParams()?.get("vista") === "configuracion" ? "configuracion" : "captura";
  const [view, setView] = useState<"captura" | "configuracion">(initial);
  const [detail, setDetail] = useState<PlanDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const [names, setNames] = useState<ReadonlyMap<string, string>>(new Map());

  useEffect(() => {
    let live = true;

    objectivePlansApi.detail(planId).then(
      (next) => live && setDetail(next),
      (failure) => live && setError(failure instanceof Error ? failure.message : "No se pudo cargar el plan."),
    );

    return () => {
      live = false;
    };
  }, [planId, version]);

  const configures = detail !== null && can(detail.capacidades, "configurar");

  // Los nombres solo se piden con permiso de configurar; si fallan, la cuadricula sigue sin ellos.
  useEffect(() => {
    if (!configures) return;

    let live = true;

    objectivePlansApi.people(organizationId).then(
      (people) => live && setNames(new Map(people.map((person) => [person.id, person.label]))),
      () => {},
    );

    return () => {
      live = false;
    };
  }, [configures, organizationId]);

  if (!appUser) return null;

  const role = effectiveRole(appUser, organizationId);
  const personName = (id: string) => (id === appUser.usuario_id ? appUser.nombre : (names.get(id) ?? "otra persona"));

  return (
    <div className="space-y-4">
      {error && <Alert tone="danger">{error}</Alert>}
      {configures && (
        <SegmentedControl<"captura" | "configuracion">
          ariaLabel="Vista del plan"
          value={view}
          // Cambiar de vista desmonta la otra: si tiene algo sin guardar, ella pregunta primero.
          onChange={(next) => requestLeave(() => setView(next))}
          options={[{ value: "captura", label: "Captura" }, { value: "configuracion", label: "Configuración" }]}
        />
      )}
      {view === "configuracion" && detail && configures ? (
        <PlanConfigForm
          key={detail.configuracion.version}
          port={objectivePlansApi}
          organizationId={organizationId}
          userId={appUser.usuario_id}
          plan={detail}
          onSaved={() => {
            // La version anterior no se reutiliza en la cuadricula: se vuelve a leer el plan.
            setDetail(null);
            setVersion((current) => current + 1);
            setView("captura");
          }}
        />
      ) : detail ? (
        <PlanWorkspace key={version} port={objectivePlansApi} planId={planId} userId={appUser.usuario_id} canViewHistory={role === "ADMIN" || role === "SUPER_ADMIN"} personName={personName} initialDetail={detail} onDetail={setDetail} />
      ) : (
        !error && <p className="text-sm text-muted" role="status">Cargando el plan…</p>
      )}
    </div>
  );
}
