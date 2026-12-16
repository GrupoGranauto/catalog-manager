// Sustituto de `firebase/auth` SOLO para el arnes de QA (ver README.md). Sin red: la "sesion" es el rol guardado en localStorage (`qa_role`), enviado como token al backend simulado.
const role = () => (typeof localStorage === "undefined" ? "admin" : localStorage.getItem("qa_role") || "admin");

const user = () => ({ providerData: [{ providerId: "google.com" }], uid: `qa-${role()}`, email: `${role()}@qa.invalid`, displayName: `QA ${role()}`, getIdToken: async () => `qa-${role()}` });

export const auth = { get currentUser() { return typeof localStorage !== "undefined" && localStorage.getItem("qa_signed_out") ? null : user(); } };

export function getAuth() {
  return auth;
}

export class GoogleAuthProvider {}

const listeners = new Set();
const announce = () => queueMicrotask(() => listeners.forEach((callback) => callback(auth.currentUser)));

export function onIdTokenChanged(_auth, callback) {
  listeners.add(callback);
  queueMicrotask(() => callback(auth.currentUser));

  return () => listeners.delete(callback);
}

export async function signOut() {
  localStorage.setItem("qa_signed_out", "1");
  announce();
}

export async function signInWithPopup() {
  localStorage.removeItem("qa_signed_out");
  announce();

  return { user: user() };
}

// Metodos alternativos de acceso (microsoft, contrasena, telefono): sin red, solo para que la copia de QA compile y responda.
export class OAuthProvider {}
export class RecaptchaVerifier { clear() {} }
export class PhoneAuthProvider { static credential() { return {}; } async verifyPhoneNumber() { return "qa-verificacion"; } }
const confirmation = { confirm: async () => ({ user: user() }) };
export const signInWithPhoneNumber = async () => confirmation;
export const linkWithPhoneNumber = async () => confirmation;
export const linkWithPopup = async () => ({ user: user() });
export const signInWithEmailAndPassword = async () => ({ user: { ...user(), emailVerified: true } });
export const sendEmailVerification = async () => {};
export const sendPasswordResetEmail = async () => {};
export const updatePassword = async () => {};
export const updatePhoneNumber = async () => {};
export const verifyBeforeUpdateEmail = async () => {};
