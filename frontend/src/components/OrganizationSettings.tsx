"use client";

import { ShieldAlert } from "lucide-react";
import Link from "next/link";

import { useRole } from "@/components/Can";
import OrganizationCalendarTable from "@/components/OrganizationCalendarTable";
import OrganizationDomains from "@/components/OrganizationDomains";
import OrganizationForm from "@/components/OrganizationForm";
import OrganizationLogoManager from "@/components/OrganizationLogoManager";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import { btnSecondary } from "@/components/ui/buttons";
import { organizationSettingsSections } from "@/lib/uiPermissions";
import type { Organization } from "@/types/organization";

// Configuracion de la organizacion en una sola pantalla: informacion general, dominios de correo y logo. Cada seccion se dibuja solo si el rol puede usarla; el backend vuelve a
// autorizar cada peticion. Nada de aqui amplia permisos: son los mismos componentes (y los mismos endpoints) que antes vivian en la pagina principal.
export default function OrganizationSettings({ organization }: { organization: Organization }) {
  const organizationId = organization.organizacion_id;
  const sections = organizationSettingsSections(useRole(organizationId));

  if (!sections.any) {
    return (
      <Card padded={false}>
        <EmptyState
          icon={ShieldAlert}
          title="No tienes acceso a esta sección."
          description="La configuración de la organización es solo para administradores."
          action={
            <Link href={`/organizations/${organizationId}`} className={btnSecondary}>
              Volver a la organización
            </Link>
          }
        />
      </Card>
    );
  }

  return (
    <div className="space-y-6">
      {sections.general && <OrganizationForm organization={organization} />}

      {sections.general && <OrganizationCalendarTable organizationId={organizationId} />}

      {sections.domains && <OrganizationDomains organizationId={organizationId} />}

      {sections.logo && <OrganizationLogoManager organizationId={organizationId} organizationName={organization.nombre} listedLogo={organization.tiene_logo} />}

      {!sections.general && (
        <div className="flex justify-end">
          <Link href={`/organizations/${organizationId}`} className={btnSecondary}>
            Volver a {organization.nombre}
          </Link>
        </div>
      )}
    </div>
  );
}
