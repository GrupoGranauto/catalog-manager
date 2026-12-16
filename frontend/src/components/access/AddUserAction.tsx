"use client";

import { Briefcase, UserPlus } from "lucide-react";
import { useState } from "react";

import JobTitlesDialog from "@/components/access/JobTitlesDialog";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { useAuth } from "@/context/AuthContext";
import { canSeeAccessMenu } from "@/lib/accessAdmin";
import { requestAddUser } from "@/lib/accessEvents";

// Acciones de /accesos (AI DS: van en el Page Header). Mismo permiso (administradores): «Puestos» abre el catalogo global y «Agregar usuario» el dialogo de la lista.
export default function AddUserAction() {
  const { appUser } = useAuth();
  const [titlesOpen, setTitlesOpen] = useState(false);

  if (!canSeeAccessMenu(appUser)) {
    return null;
  }

  return (
    <div className="flex flex-wrap gap-2">
      <button type="button" onClick={() => setTitlesOpen(true)} className={btnSecondary}>
        <Briefcase className="h-4 w-4" aria-hidden="true" />
        Puestos
      </button>

      <button type="button" onClick={requestAddUser} className={btnPrimary}>
        <UserPlus className="h-4 w-4" aria-hidden="true" />
        Agregar usuario
      </button>

      <JobTitlesDialog open={titlesOpen} onClose={() => setTitlesOpen(false)} />
    </div>
  );
}
