"use client";

import { onIdTokenChanged, signOut, type User } from "firebase/auth";
import { signOutSafely } from "@/lib/signOut";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

import {
  ACCESS_DENIED_EVENT,
  isAccessNotAuthorizedResponse,
  isPasswordChangeRequired,
  type Bootstrap,
} from "@/lib/accessGate";
import { auth } from "@/lib/firebase";
import { shouldRecheck } from "@/lib/navigation";

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

interface AppUser {
  usuario_id: string;
  email: string;
  nombre: string;
  is_super_admin: boolean;
  // Pista para el menu (ADMIN o SUPER_ADMIN): el backend decide cada peticion a /access.
  can_manage_access?: boolean;
  roles: { organizacion_id: string; rol: string }[];
}

async function syncSessionCookie(user: User | null) {
  if (!user) {
    // La cookie sigue viva 1 h si el borrado falla: un reintento (keepalive sobrevive a una navegacion) y nunca un rechazo sin capturar.
    const remove = () => fetch("/api/session", { method: "DELETE", keepalive: true }).then((r) => r.ok, () => false);
    if (!(await remove()) && !(await remove())) {
      console.warn("No se pudo borrar la cookie de sesion");
    }
    return;
  }

  const token = await user.getIdToken();

  const response = await fetch("/api/session", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token }),
  });

  // Sin cookie las paginas del servidor no ven la sesion: un rechazo (403 de origen u otro) no puede pasar en silencio.
  if (!response.ok) {
    throw new Error("No se pudo crear la sesion");
  }
}

interface AuthContextValue {
  // Autenticado por Firebase (Google acepto a la persona).
  user: User | null;
  // Autorizado en Catalog Manager (el backend respondio 200 a /auth/me). La aplicacion interna depende de este.
  appUser: AppUser | null;
  initialized: boolean;
  bootstrap: Bootstrap;
  // El backend rechazo la cuenta (403 ACCESS_NOT_AUTHORIZED); sobrevive al cierre de sesion para mostrar el mensaje en /login.
  accessDenied: boolean;
  clearAccessDenied: () => void;
  retry: () => void;
  // Vuelve a preguntar los permisos sin desmontar la aplicacion (como mucho una vez por minuto).
  recheck: () => void;
  getToken: () => Promise<string | null>;
  // uid de la sesion de Firebase en este instante (no el del ultimo render): sirve para saber si la cuenta cambio en otra ventana.
  getUid: () => string | null;
}

const AuthContext = createContext<AuthContextValue>({
  user: null,
  appUser: null,
  initialized: false,
  bootstrap: "checking",
  accessDenied: false,
  clearAccessDenied: () => {},
  retry: () => {},
  recheck: () => {},
  getToken: async () => null,
  getUid: () => null,
});

// Fuera del componente: identidad estable para usarlo dentro de efectos.
const getUid = () => auth.currentUser?.uid ?? null;

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [appUser, setAppUser] = useState<AppUser | null>(null);
  const [initialized, setInitialized] = useState(false);
  const [bootstrap, setBootstrap] = useState<Bootstrap>("checking");
  const [accessDenied, setAccessDenied] = useState(false);

  // uid ya autorizado: en un refresco horario del token se vuelve a comprobar sin desmontar la aplicacion.
  const authorizedUid = useRef<string | null>(null);

  const lastCheckedAt = useRef(0);

  // Mientras se pide la contrasena propia, renovar el token no desmonta el formulario.
  const changingPassword = useRef(false);

  // `periodic`: comprobacion de fondo; un fallo pasajero (red, 503) no expulsa a nadie. Un 401 o la falta de acceso se aplican siempre.
  const verifyAccess = useCallback(async (current: User, silent: boolean, periodic = false) => {
    lastCheckedAt.current = Date.now();

    if (!silent && !changingPassword.current) {
      setBootstrap("checking");
    }

    try {
      // La cookie de sesion (la usan las paginas del servidor) se publica antes de la primera consulta.
      // En una renovacion silenciosa un fallo de la cookie no desmonta la aplicacion (se perderia lo capturado): decide /auth/me.
      await syncSessionCookie(current).catch((error) => {
        if (!silent) {
          throw error;
        }
      });

      const token = await current.getIdToken();

      const response = await fetch(`${API_URL}/auth/me`, {
        headers: { Authorization: `Bearer ${token}` },
      });

      if (response.ok) {
        changingPassword.current = false;
        authorizedUid.current = current.uid;
        setAppUser(await response.json());
        setBootstrap("authorized");
        return;
      }

      if (periodic && response.status !== 401 && response.status !== 403) {
        return;
      }

      authorizedUid.current = null;
      setAppUser(null);

      changingPassword.current = await isPasswordChangeRequired(response);

      if (changingPassword.current) {
        setBootstrap("password");
        return;
      }

      if (response.status === 401) {
        // El backend rechazó el token (vencido, revocado o cuenta deshabilitada): se cierra la sesión local
        // para volver a pedir autenticación. signOut dispara onIdTokenChanged(null), que limpia la cookie y
        // no vuelve a llamar a /auth/me, así que no hay bucle de refresco.
        setBootstrap("checking");

        // Si el navegador no deja cerrar la sesion, se muestra el estado de error (con «Reintentar») en vez de quedarse verificando.
        if (!(await signOutSafely(() => signOut(auth)))) {
          setBootstrap("error");
        }

        return;
      }

      if (await isAccessNotAuthorizedResponse(response)) {
        // Identidad válida pero sin autorización en Catalog Manager: no se monta la aplicación, se cierra la sesión de
        // Firebase (esto también borra la cookie) y el usuario queda en /login con el mensaje.
        setAccessDenied(true);
        setBootstrap("denied");
        await signOutSafely(() => signOut(auth));
        return;
      }

      setBootstrap("error");
    } catch {
      if (periodic) {
        return;
      }

      authorizedUid.current = null;
      setAppUser(null);
      setBootstrap("error");
    }
  }, []);

  useEffect(() => {
    return onIdTokenChanged(auth, async (current) => {
      setUser(current);
      setInitialized(true);

      if (!current) {
        changingPassword.current = false;
        authorizedUid.current = null;
        setAppUser(null);
        void syncSessionCookie(null);
        return;
      }

      await verifyAccess(current, authorizedUid.current === current.uid);
    });
  }, [verifyAccess]);

  // authFetch avisa cuando una llamada posterior recibe el 403 de acceso a la plataforma (p. ej. se revocó el último acceso).
  useEffect(() => {
    function handleDenied() {
      authorizedUid.current = null;
      setAppUser(null);
      setAccessDenied(true);
      setBootstrap("denied");
      void signOutSafely(() => signOut(auth));
    }

    window.addEventListener(ACCESS_DENIED_EVENT, handleDenied);

    return () => window.removeEventListener(ACCESS_DENIED_EVENT, handleDenied);
  }, []);

  const retry = useCallback(() => {
    if (auth.currentUser) {
      void verifyAccess(auth.currentUser, false);
    }
  }, [verifyAccess]);

  const recheck = useCallback(() => {
    const current = auth.currentUser;

    if (current && authorizedUid.current === current.uid && shouldRecheck(lastCheckedAt.current, Date.now())) {
      void verifyAccess(current, true, true);
    }
  }, [verifyAccess]);

  const clearAccessDenied = useCallback(() => setAccessDenied(false), []);

  async function getToken() {
    if (!auth.currentUser) {
      return null;
    }

    return auth.currentUser.getIdToken();
  }

  return (
    <AuthContext.Provider
      value={{
        user,
        appUser,
        initialized,
        bootstrap,
        accessDenied,
        clearAccessDenied,
        retry,
        recheck,
        getToken,
        getUid,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  return useContext(AuthContext);
}
