import { useCallback, useEffect, useRef, useState, type RefObject } from "react";

import { installBackGuard } from "@/lib/backGuard";
import { isPlainNavigationClick } from "@/lib/tableSync";
import { leavesPage, registerLeaveGuard, snapshotOf } from "@/lib/unsavedChanges";

// La guarda de historial se retira con un history.back() asincrono: se navega cuando ya termino.
const RELEASE_MS = 400;

interface UnsavedOptions {
  // Hay datos capturados que se perderian.
  dirty: boolean;
  // Operacion en curso: no se puede salir hasta conocer su resultado.
  busy?: boolean;
}

export interface UnsavedDialogState {
  open: boolean;
  busy: boolean;
  onLeave: () => void;
  onStay: () => void;
}

// Protege un formulario o dialogo contra la perdida de lo capturado: enlaces internos, Atras, recargar o cerrar la pestana y, con `request`, sus propios cierres (Cancelar, X, Escape, fondo).
export function useUnsavedChanges({ dirty, busy = false }: UnsavedOptions) {
  // Salida pedida mientras habia algo que perder; el dialogo decide.
  const [pending, setPending] = useState<{ run: () => void } | null>(null);
  const [epoch, setEpoch] = useState(0);
  const state = useRef({ dirty, busy });
  const leaving = useRef(false);
  const dispose = useRef<(() => void) | null>(null);
  const alive = useRef(false);
  const unwatch = useRef<(() => void) | null>(null);

  useEffect(() => {
    state.current = { dirty, busy };
  }, [dirty, busy]);

  useEffect(() => {
    alive.current = true;

    return () => {
      alive.current = false;
      unwatch.current?.();
    };
  }, []);

  // Si despues de salir la pantalla sigue abierta, la proteccion vuelve con lo siguiente que se capture (o se guarde).
  // Nunca por tiempo: armar la guarda escribe en el historial y el enrutador cancela la navegacion que aun no llega.
  const rearm = useCallback(() => {
    unwatch.current?.();

    if (leaving.current && alive.current) {
      leaving.current = false;
      setEpoch((value) => value + 1);
    }
  }, []);

  useEffect(() => {
    if (busy) {
      rearm();
    }
  }, [busy, rearm]);

  // Sale de verdad (tras confirmar, o tras guardar): retira la proteccion y entonces ejecuta la accion.
  const leave = useCallback((action: () => void) => {
    setPending(null);

    const release = dispose.current;

    if (!release) {
      action();
      return;
    }

    leaving.current = true;
    dispose.current = null;

    let done = false;
    const finish = () => {
      if (done) {
        return;
      }

      done = true;
      window.removeEventListener("popstate", finish);
      action();

      if (alive.current) {
        document.addEventListener("input", rearm, true);
        document.addEventListener("change", rearm, true);
        unwatch.current = () => {
          document.removeEventListener("input", rearm, true);
          document.removeEventListener("change", rearm, true);
          unwatch.current = null;
        };
      }
    };

    window.addEventListener("popstate", finish);
    window.setTimeout(finish, RELEASE_MS);
    release();
  }, [rearm]);

  // Cierre propio del formulario. Guardando no se cierra: su resultado debe verse.
  const request = useCallback((action: () => void) => {
    if (state.current.busy) {
      return;
    }

    if (state.current.dirty) {
      setPending({ run: action });
      return;
    }

    action();
  }, []);

  useEffect(() => registerLeaveGuard({ active: () => !leaving.current && (state.current.dirty || state.current.busy), request }), [request]);

  const armed = dirty || busy;

  // Ya no hay nada que perder (p. ej. el guardado termino con el aviso abierto): la salida pendiente se descarta y el aviso se cierra.
  if (pending && !armed) {
    setPending(null);
  }

  useEffect(() => {
    if (!armed || leaving.current) {
      return;
    }

    const path = window.location.pathname;
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      if (!leaving.current) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    // En la fase de captura del documento, antes que el enrutador.
    const onClick = (event: MouseEvent) => {
      const anchor = (event.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;

      if (
        leaving.current ||
        event.defaultPrevented ||
        !anchor ||
        !isPlainNavigationClick(event, { target: anchor.target, hasDownload: anchor.hasAttribute("download") }) ||
        !leavesPage(anchor.href, window.location)
      ) {
        return;
      }

      event.preventDefault();
      event.stopImmediatePropagation();
      // Al confirmar se repite el clic: lo resuelve el enrutador (o la guarda de Campos) como siempre.
      setPending({ run: () => (anchor.isConnected ? anchor.click() : window.location.assign(anchor.href)) });
    };

    const guard = installBackGuard(window, {
      isInsideSection: (current) => current === path,
      onBlocked: () => setPending({ run: () => window.history.back() }),
    });

    dispose.current = guard.dispose;
    window.addEventListener("beforeunload", onBeforeUnload);
    document.addEventListener("click", onClick, true);

    return () => {
      window.removeEventListener("beforeunload", onBeforeUnload);
      document.removeEventListener("click", onClick, true);
      dispose.current = null;
      guard.dispose();
    };
  }, [armed, epoch]);

  const dialog: UnsavedDialogState = {
    open: pending !== null,
    busy,
    onLeave: () => pending && leave(pending.run),
    onStay: () => setPending(null),
  };

  return { request, leave, dialog };
}

// ¿El formulario cambio respecto de como se abrio? `check` se llama en cada cambio (tambien de un control que no es nativo).
export function useFormDirty(form: RefObject<HTMLFormElement | null>) {
  const baseline = useRef<string | null>(null);
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    if (form.current) {
      baseline.current = snapshotOf(new FormData(form.current));
    }
  }, [form]);

  const check = () => {
    // Despues de que React aplique el valor del control.
    window.setTimeout(() => {
      if (form.current && baseline.current !== null) {
        setDirty(snapshotOf(new FormData(form.current)) !== baseline.current);
      }
    }, 0);
  };

  return { dirty, check };
}
