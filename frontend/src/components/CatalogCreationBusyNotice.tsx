import Link from "next/link";

import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import {
  MSG_CREATION_BUSY_BODY,
  MSG_CREATION_BUSY_RETRY,
  MSG_CREATION_BUSY_REVIEW,
  MSG_CREATION_BUSY_TITLE,
  catalogListPath,
} from "@/lib/catalogCreationBusy";

interface CatalogCreationBusyNoticeProps {
  organizationId: string;
  // Hay una solicitud de creacion en curso: el reintento queda deshabilitado (el formulario ya tiene su propio indicador de carga).
  retrying: boolean;
  onRetry: () => void;
}

// Aviso de contencion temporal al crear un catalogo. Es una condicion transitoria, no un error del usuario: tono de advertencia (tokens `warning`), `role="alert"` para que se anuncie
// y dos acciones claras. El formulario NO se desmonta, asi que nombre, tabla, dataset y demas datos se conservan.
export default function CatalogCreationBusyNotice({ organizationId, retrying, onRetry }: CatalogCreationBusyNoticeProps) {
  return (
    <div data-catalog-creation-busy role="alert" className="rounded-lg border border-warning-border bg-warning-soft p-4 text-sm text-ink">
      <p className="font-semibold text-warning">{MSG_CREATION_BUSY_TITLE}</p>

      <p className="mt-1">{MSG_CREATION_BUSY_BODY}</p>

      <div className="mt-3 flex flex-col gap-2 sm:flex-row">
        <button type="button" onClick={onRetry} disabled={retrying} aria-disabled={retrying} className={btnPrimary}>
          {MSG_CREATION_BUSY_RETRY}
        </button>

        <Link href={catalogListPath(organizationId)} className={btnSecondary}>
          {MSG_CREATION_BUSY_REVIEW}
        </Link>
      </div>
    </div>
  );
}
