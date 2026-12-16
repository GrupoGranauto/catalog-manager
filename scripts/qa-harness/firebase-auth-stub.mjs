// Sustituto de `firebase/auth` SOLO para el arnes de QA (ver README.md). Sin red: la "sesion" es el rol guardado en localStorage (`qa_role`), enviado como token al backend simulado.
const role = () => (typeof localStorage === "undefined" ? "admin" : localStorage.getItem("qa_role") || "admin");

const user = () => ({ uid: `qa-${role()}`, email: `${role()}@qa.invalid`, displayName: `QA ${role()}`, getIdToken: async () => `qa-${role()}` });

export const auth = { get currentUser() { return typeof localStorage !== "undefined" && localStorage.getItem("qa_signed_out") ? null : user(); } };

export function getAuth() {
  return auth;
}

export class GoogleAuthProvider {}

export function onIdTokenChanged(_auth, callback) {
  queueMicrotask(() => callback(auth.currentUser));

  return () => {};
}

export async function signOut() {
  localStorage.setItem("qa_signed_out", "1");
}

export async function signInWithPopup() {
  localStorage.removeItem("qa_signed_out");

  return { user: user() };
}
