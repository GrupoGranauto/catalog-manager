import ConfirmDialog from "@/components/ui/ConfirmDialog";
import { LABEL_UNSAVED_LEAVE, LABEL_UNSAVED_STAY, MSG_UNSAVED_BODY, MSG_UNSAVED_TITLE } from "@/lib/unsavedChanges";
import type { UnsavedDialogState } from "@/lib/useUnsavedChanges";

// Aviso unico de «cambios sin guardar» (useUnsavedChanges). Si se intenta salir mientras guarda, espera el resultado.
export default function UnsavedChangesDialog({ open, busy, onLeave, onStay }: UnsavedDialogState) {
  return (
    <ConfirmDialog
      open={open}
      title={MSG_UNSAVED_TITLE}
      description={MSG_UNSAVED_BODY}
      confirmLabel={LABEL_UNSAVED_LEAVE}
      cancelLabel={LABEL_UNSAVED_STAY}
      loading={busy}
      loadingLabel="Guardando..."
      onConfirm={onLeave}
      onCancel={onStay}
    />
  );
}
