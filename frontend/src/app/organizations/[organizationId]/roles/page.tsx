import { ShieldAlert, Users } from "lucide-react";

import AssignRoleForm from "@/components/AssignRoleForm";
import RevokeRoleButton from "@/components/RevokeRoleButton";
import Badge, { type BadgeTone } from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import SectionCard from "@/components/ui/SectionCard";
import {
  tableClass,
  tbodyClass,
  tdClass,
  tdMutedClass,
  theadClass,
  thClass,
  trClass,
} from "@/components/ui/table";
import { getOrganizationRoles, type OrganizationRolesResponse } from "@/services/users";
import { isRedirectError } from "@/services/api";

interface RolesPageProps {
  params: Promise<{
    organizationId: string;
  }>;
}

const MSG_PENDING = "Aún no ha iniciado sesión (el nombre se completa en su primer inicio de sesión)";

const ROLE_TONES: Record<string, BadgeTone> = {
  ADMIN: "success",
  EDITOR: "primary",
  VIEWER: "neutral",
};

export default async function RolesPage({
  params,
}: RolesPageProps) {
  const { organizationId } = await params;

  let response: OrganizationRolesResponse | null = null;
  let forbidden = false;

  try {
    response = await getOrganizationRoles(organizationId);
  } catch (error) {
    if (isRedirectError(error)) {
      throw error;
    }
    // M9-N4: el 403 ya redirige en services/api; un fallo del servidor o de red no se presenta como falta de permiso.
    if (!(error instanceof Error && error.message.startsWith("Error API: 404"))) {
      throw error;
    }
    forbidden = true;
  }

  return (
    <PageContainer>
      <PageHeader
        title="Roles y usuarios"
        description="Consulta los usuarios y sus roles dentro de esta organización."
        meta={
          <p className="text-sm text-muted">
            Aquí solo se concede ADMIN (a quien aún no ha entrado, lo tendrá en cuanto inicie sesión con Google); VIEWER y EDITOR, con sus catálogos, se administran desde Accesos.
          </p>
        }
      />

      {forbidden ? (
        <Card padded={false}>
          <EmptyState
            icon={ShieldAlert}
            title="No tienes permiso para administrar roles en esta organización."
          />
        </Card>
      ) : (
        <>
          <Card>
            <SectionCard title="Asignar rol a un usuario" layout="stack">
              <AssignRoleForm organizationId={organizationId} />
            </SectionCard>
          </Card>

          <SectionCard
            flush
            title={`Usuarios con acceso${
              response ? ` (${response.total})` : ""
            }`}
          >
            {!response || response.total === 0 ? (
              <EmptyState
                icon={Users}
                title="Nadie tiene un rol asignado en esta organización todavía."
              />
            ) : (
              <div className="overflow-x-auto">
                <table className={tableClass} aria-label="Usuarios y roles de la organización">
                  <thead className={theadClass}>
                    <tr>
                      <th scope="col" className={thClass}>Usuario</th>
                      <th scope="col" className={thClass}>Correo</th>
                      <th scope="col" className={thClass}>Rol</th>
                      <th scope="col" className={thClass}>Acciones</th>
                    </tr>
                  </thead>

                  <tbody className={tbodyClass}>
                    {response.data.map((role) => (
                      <tr key={role.usuario_organizacion_id} className={trClass}>
                        <td className={`${tdClass} font-medium`}>
                          <div className="flex items-center gap-3">
                            <span
                              aria-hidden="true"
                              className="flex h-8 w-8 items-center justify-center rounded-full bg-primary-soft text-xs font-bold text-primary"
                            >
                              {(role.nombre || role.email || "?")
                                .charAt(0)
                                .toUpperCase()}
                            </span>

                            {role.nombre}

                            {role.nombre === role.email && (
                              <span tabIndex={0} data-tooltip={MSG_PENDING} className="inline-flex rounded-full">
                                <Badge tone="neutral">
                                  Pendiente
                                  <span className="sr-only">: {MSG_PENDING}</span>
                                </Badge>
                              </span>
                            )}
                          </div>
                        </td>

                        <td className={tdMutedClass}>{role.email}</td>

                        <td className={tdClass}>
                          <Badge tone={ROLE_TONES[role.rol] || "neutral"}>
                            {role.rol}
                          </Badge>
                        </td>

                        <td className={tdClass}>
                          <RevokeRoleButton
                            usuarioOrganizacionId={role.usuario_organizacion_id}
                            usuarioId={role.usuario_id}
                            rol={role.rol}
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </SectionCard>
        </>
      )}
    </PageContainer>
  );
}
