"use client";

import { UserPlus, X } from "lucide-react";
import { useState, type FormEvent } from "react";

import FormField, { inputClass } from "@/components/ui/FormField";
import Modal from "@/components/ui/Modal";
import { btnSecondary } from "@/components/ui/buttons";
import ButtonGroup from "@/components/ui/ButtonGroup";
import LoadingButton from "@/components/ui/LoadingButton";
import { AccessApiError, createAccessUser } from "@/services/access";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import Alert from "@/components/ui/Alert";

interface AddUserDialogProps {
  open: boolean;
  onClose: () => void;
  // Despues de agregar (o encontrar) al usuario se abre la concesion de acceso: agregar solo NO da entrada.
  onCreated: (user: { usuario_id: string; email: string; domain_allowed: boolean }) => void;
}

export default function AddUserDialog({ open, onClose, onCreated }: AddUserDialogProps) {
  const [email, setEmail] = useState("");
  const [saving, setSaving] = useState(false);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);

  function close() {
    setEmail("");
    setError(null);
    onClose();
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();

    if (!submitGuard.tryStart()) {
      return;
    }

    setSaving(true);
    setError(null);

    try {
      const result = await createAccessUser(email.trim());

      setEmail("");
      onCreated({ usuario_id: result.usuario_id, email: result.email, domain_allowed: result.domain_allowed });
    } catch (err) {
      setError(err instanceof AccessApiError ? err.message : "Ocurrió un error inesperado.");
    } finally {
      submitGuard.finish();
      setSaving(false);
    }
  }

  return (
    <Modal
      open={open}
      title="Agregar usuario"
      description="Registra a una persona que aún no ha entrado. No tendrá acceso hasta que le concedas una organización, un rol y, si es VIEWER o EDITOR, al menos un catálogo."
      onClose={close}
    >
      <form onSubmit={handleSubmit} className="space-y-4">
        <FormField label="Correo" htmlFor="new_user_email" required>
          <input
            id="new_user_email"
            type="email"
            required
            data-autofocus
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            placeholder="persona@grupogranauto.mx"
            className={inputClass}
          />
        </FormField>

        {error && <Alert tone="danger">{error}</Alert>}

        <ButtonGroup className="pt-2">
          <button type="button" onClick={close} disabled={saving} className={btnSecondary}>
            <X className="h-4 w-4" aria-hidden="true" />
            Cancelar
          </button>

          <LoadingButton type="submit" icon={<UserPlus className="h-4 w-4" aria-hidden="true" />} loading={saving} loadingLabel="Agregando..." disabled={!email.trim()}>
            Agregar usuario
          </LoadingButton>
        </ButtonGroup>
      </form>
    </Modal>
  );
}
