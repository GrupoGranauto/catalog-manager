"use client";

import { useCallback, useEffect, useReducer, useRef } from "react";

import { authFetch } from "@/lib/authFetch";
import { datasetOptionsPath, datasetReducer, initialDatasetState, type DatasetState } from "@/lib/catalogDataset";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export interface CatalogDatasets {
  state: DatasetState;
  select: (dataset: string) => void;
  // Vuelve a pedir las opciones (boton Reintentar o tras un rechazo del servidor). `requireChoice`: tras un rechazo no se vuelve a elegir por el usuario cuando hay varios.
  reload: (requireChoice?: boolean) => void;
}

// Opciones de dataset de UNA organizacion (GET /organizations/{id}/catalog-datasets). Sin cache: cada organizacion o recarga es una peticion nueva. Al cambiar de organizacion el estado se
// reinicia (sin dataset previo) y una respuesta tardia de la organizacion anterior se ignora (el reductor compara la organizacion).
export function useCatalogDatasets(organizationId: string): CatalogDatasets {
  const [state, dispatch] = useReducer(datasetReducer, organizationId, initialDatasetState);

  const load = useCallback(
    (requireChoice: boolean) => {
      let cancelled = false;

      dispatch({ type: "load", organizationId });

      authFetch(`${API_URL}${datasetOptionsPath(organizationId)}`)
        .then(async (response) => {
          const body = await response.json().catch(() => null);

          if (!cancelled) {
            dispatch({ type: "loaded", organizationId, status: response.status, body, requireChoice });
          }
        })
        .catch(() => {
          if (!cancelled) {
            dispatch({ type: "failed", organizationId });
          }
        });

      return () => {
        cancelled = true;
      };
    },
    [organizationId],
  );

  const cancel = useRef<(() => void) | null>(null);

  useEffect(() => {
    cancel.current = load(false);

    return () => cancel.current?.();
  }, [load]);

  const reload = useCallback(
    (requireChoice = false) => {
      cancel.current?.();
      cancel.current = load(requireChoice);
    },
    [load],
  );

  const select = useCallback((dataset: string) => dispatch({ type: "select", organizationId, dataset }), [organizationId]);

  // Si la organizacion cambio y el reductor aun no reinicio el estado, se muestra cargando (nunca el dataset de otra organizacion).
  return { state: state.organizationId === organizationId ? state : initialDatasetState(organizationId), select, reload };
}
