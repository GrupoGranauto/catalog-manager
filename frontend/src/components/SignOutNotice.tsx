"use client";

import { useEffect, useState } from "react";

import Alert from "@/components/ui/Alert";
import { SIGN_OUT_FAILED_EVENT, SIGN_OUT_FAILED_MESSAGE } from "@/lib/signOut";

// Solo informa (sin botones ni acciones): aparece si el navegador no dejo cerrar la sesion.
export default function SignOutNotice() {
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const show = () => setFailed(true);

    window.addEventListener(SIGN_OUT_FAILED_EVENT, show);

    return () => window.removeEventListener(SIGN_OUT_FAILED_EVENT, show);
  }, []);

  if (!failed) {
    return null;
  }

  return (
    <div className="fixed inset-x-4 bottom-4 z-50 mx-auto max-w-md">
      <Alert tone="danger">{SIGN_OUT_FAILED_MESSAGE}</Alert>
    </div>
  );
}
