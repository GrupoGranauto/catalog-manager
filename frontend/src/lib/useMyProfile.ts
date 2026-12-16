"use client";

import { useEffect, useSyncExternalStore } from "react";

import { useAuth } from "@/context/AuthContext";
import type { MyProfile } from "@/lib/profile";
import { getMyPhoto, getMyProfile, putLastOrganization } from "@/services/me";

// Perfil del usuario en sesion, compartido por el menu, el dialogo y el selector de organizaciones. Vive en memoria y se descarta (con su fotografia) al cambiar de usuario.

let entry: { userId: string; profile: MyProfile | null } | null = null;
// Fotografia ya descargada: ligada al usuario y a su version, nunca se reutiliza para otra persona.
let photo: { userId: string; version: string; url: string } | null = null;
const listeners = new Set<() => void>();

function publish(next: typeof entry) {
  entry = next;
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);

  return () => {
    listeners.delete(listener);
  };
}

const snapshot = () => entry;
const serverSnapshot = () => null;

function dropPhoto() {
  if (photo) {
    URL.revokeObjectURL(photo.url);
    photo = null;
  }
}

async function loadPhoto(userId: string, version: string) {
  const blob = await getMyPhoto().catch(() => null);

  // La sesion o la fotografia pudieron cambiar mientras llegaba.
  if (!blob || entry?.userId !== userId || entry.profile?.foto_version !== version) {
    return;
  }

  dropPhoto();
  photo = { userId, version, url: URL.createObjectURL(blob) };
  publish({ userId, profile: { ...entry.profile, foto: photo.url } });
}

export function saveMyProfile(userId: string, profile: MyProfile) {
  const known = photo?.userId === userId && photo.version === profile.foto_version ? photo.url : null;

  if (!known) {
    dropPhoto();
  }

  publish({ userId, profile: { ...profile, foto: known } });

  if (profile.foto_version && !known) {
    void loadPhoto(userId, profile.foto_version);
  }
}

export function useMyProfile() {
  const { appUser } = useAuth();
  const userId = appUser?.usuario_id ?? null;
  const current = useSyncExternalStore(subscribe, snapshot, serverSnapshot);

  useEffect(() => {
    if (entry && entry.userId !== userId) {
      dropPhoto();
      entry = null;
    }

    if (!userId || entry?.userId === userId) {
      return;
    }

    publish({ userId, profile: null });
    getMyProfile().then(
      (profile) => {
        if (entry?.userId === userId) {
          saveMyProfile(userId, profile);
        }
      },
      () => {
        // Sin perfil la aplicacion funciona igual; un nuevo montaje lo reintenta.
        if (entry?.userId === userId) {
          entry = null;
        }
      }
    );
  }, [userId]);

  return current && current.userId === userId ? current.profile : null;
}

export function rememberOrganization(organizationId: string) {
  const profile = entry?.profile;

  if (!entry || !profile?.available || profile.ultima_organizacion_id === organizationId) {
    return;
  }

  publish({ userId: entry.userId, profile: { ...profile, ultima_organizacion_id: organizationId } });
  void putLastOrganization(organizationId).catch(() => {
    // Es una preferencia: un fallo no interrumpe la navegacion.
  });
}
