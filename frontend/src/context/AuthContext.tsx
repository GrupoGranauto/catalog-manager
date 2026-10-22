"use client";

import { onIdTokenChanged, signOut, type User } from "firebase/auth";
import {
  createContext,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";

import { auth } from "@/lib/firebase";

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

interface AppUser {
  usuario_id: string;
  email: string;
  nombre: string;
  is_super_admin: boolean;
  roles: { organizacion_id: string; rol: string }[];
}

async function syncSessionCookie(user: User | null) {
  if (!user) {
    await fetch("/api/session", { method: "DELETE" });
    return;
  }

  const token = await user.getIdToken();

  await fetch("/api/session", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token }),
  });
}

interface AuthContextValue {
  user: User | null;
  appUser: AppUser | null;
  loading: boolean;
  getToken: () => Promise<string | null>;
}

const AuthContext = createContext<AuthContextValue>({
  user: null,
  appUser: null,
  loading: true,
  getToken: async () => null,
});

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [appUser, setAppUser] = useState<AppUser | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    return onIdTokenChanged(auth, async (current) => {
      setUser(current);
      setLoading(false);
      syncSessionCookie(current);

      if (!current) {
        setAppUser(null);
        return;
      }

      try {
        const token = await current.getIdToken();

        const response = await fetch(`${API_URL}/auth/me`, {
          headers: { Authorization: `Bearer ${token}` },
        });

        if (response.ok) {
          setAppUser(await response.json());
        } else if (response.status === 401) {
          // El backend rechazó el token (vencido, revocado o cuenta deshabilitada): se cierra la sesión local
          // para volver a pedir autenticación. signOut dispara onIdTokenChanged(null), que limpia la cookie y
          // no vuelve a llamar a /auth/me, así que no hay bucle de refresco.
          setAppUser(null);
          await signOut(auth);
        }
      } catch {
        setAppUser(null);
      }
    });
  }, []);

  async function getToken() {
    if (!auth.currentUser) {
      return null;
    }

    return auth.currentUser.getIdToken();
  }

  return (
    <AuthContext.Provider value={{ user, appUser, loading, getToken }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  return useContext(AuthContext);
}
