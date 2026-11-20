import Link from "next/link";

import Alert from "@/components/ui/Alert";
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

// Aviso de contencion temporal al crear un catalogo. Es una condicion transitoria, no un error del usuario: Alert en tono de advertencia, con `role="alert"` para que se anuncie y dos
// acciones claras. El formulario NO se desmonta, asi que nombre, tabla, dataset y demas datos se conservan.
export default function CatalogCreationBusyNotice({ organizationId, retrying, onRetry }: CatalogCreationBusyNoticeProps) {
  return (
    <Alert
      tone="warning"
      role="alert"
      data-catalog-creation-busy
      title={MSG_CREATION_BUSY_TITLE}
      actions={
        <>
          <button type="button" onClick={onRetry} disabled={retrying} aria-disabled={retrying} className={btnPrimary}>
            {MSG_CREATION_BUSY_RETRY}
          </button>

          <Link href={catalogListPath(organizationId)} className={btnSecondary}>
            {MSG_CREATION_BUSY_REVIEW}
          </Link>
        </>
      }
    >
      <p>{MSG_CREATION_BUSY_BODY}</p>
    </Alert>
  );
}
