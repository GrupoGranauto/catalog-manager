"use client";

import { ArrowLeft } from "lucide-react";
import { useState } from "react";

import AccessManager from "@/components/access/AccessManager";
import AddUserAction from "@/components/access/AddUserAction";
import UserAccessDetail from "@/components/access/UserAccessDetail";
import { btnSecondary, btnSmall } from "@/components/ui/buttons";
import { requestLeave } from "@/lib/unsavedChanges";

// Accesos dentro de Configuración: la misma lista y la misma configuración de usuario que /accesos, sin salir de la pantalla.
export default function AccessPanel() {
  const [userId, setUserId] = useState<string | null>(null);
  const back = () => requestLeave(() => setUserId(null));

  if (userId) {
    return (
      <div className="space-y-4">
        <button type="button" onClick={back} className={`${btnSecondary} ${btnSmall}`}>
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          Volver a Accesos
        </button>

        <UserAccessDetail userId={userId} onBack={back} />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <AddUserAction />
      <AccessManager onConfigure={setUserId} />
    </div>
  );
}
