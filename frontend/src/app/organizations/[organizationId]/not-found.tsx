import { SearchX } from "lucide-react";
import Link from "next/link";

import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import { btnSecondary } from "@/components/ui/buttons";

// Se muestra cuando una página llama a notFound() (p. ej. un campo u
// organización que ya no existe), con el mismo estilo que error.tsx.
export default function OrganizationSectionNotFound() {
  return (
    <PageContainer narrow>
      <Card padded={false}>
        <EmptyState
          icon={SearchX}
          title="No se encontró lo que buscabas."
          action={
            <Link href="/" className={btnSecondary}>
              Volver a organizaciones
            </Link>
          }
        />
      </Card>
    </PageContainer>
  );
}
