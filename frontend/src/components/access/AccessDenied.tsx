import { ShieldAlert } from "lucide-react";

import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";

// «Acceso denegado» de /accesos y de la pagina de cada usuario. El backend responde 403 en cada llamada de /access; esto solo lo presenta.
export default function AccessDenied() {
  return (
    <Card padded={false}>
      <EmptyState
        icon={ShieldAlert}
        title="Acceso denegado"
        description="No tienes permiso para administrar accesos."
      />
    </Card>
  );
}
