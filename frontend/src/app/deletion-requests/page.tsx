import { ShieldAlert } from "lucide-react";
import Link from "next/link";

import DeletionRequestsList, {
  DELETION_REQUESTS_DESCRIPTION,
  DeletionRequestsHelp,
  deletionPendingLabel,
} from "@/components/access/DeletionRequestsList";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { btnSecondary } from "@/components/ui/buttons";
import { isRedirectError } from "@/services/api";
import {
  getDeletionRequests,
  getUserDeletionRequests,
  type DeletionRequestsResponse,
  type UserDeletionRequest,
} from "@/services/deletionRequests";

export default async function DeletionRequestsPage() {
  let response: DeletionRequestsResponse | null = null;
  let forbidden = false;

  try {
    response = await getDeletionRequests();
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

  // Aparte: si fallara, las solicitudes de catalogos se siguen mostrando.
  let users: UserDeletionRequest[] = [];
  // Si esa lectura falla no se presenta como «no hay solicitudes».
  let usersFailed = false;

  if (!forbidden) {
    try {
      users = (await getUserDeletionRequests()).data;
    } catch (error) {
      if (isRedirectError(error)) {
        throw error;
      }

      usersFailed = true;
    }
  }

  if (forbidden || !response) {
    return (
      <PageContainer narrow>
        <Card padded={false}>
          <EmptyState
            icon={ShieldAlert}
            title="No tienes permiso para ver esto."
            description="Esta vista es solo para SUPER_ADMIN."
            action={
              <Link href="/" className={btnSecondary}>
                Volver al inicio
              </Link>
            }
          />
        </Card>
      </PageContainer>
    );
  }

  return (
    <PageContainer>
      <PageHeader
        title="Solicitudes de borrado definitivo"
        status={
          <Badge tone={response.total + users.length > 0 ? "warning" : "neutral"}>
            {deletionPendingLabel(response.total + users.length, usersFailed)}
          </Badge>
        }
        description={DELETION_REQUESTS_DESCRIPTION}
        meta={<DeletionRequestsHelp />}
      />

      <DeletionRequestsList response={response} users={users} usersFailed={usersFailed} />
    </PageContainer>
  );
}
