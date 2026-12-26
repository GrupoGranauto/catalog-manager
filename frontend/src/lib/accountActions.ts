"use client";

// Operaciones de cuenta contra Firebase Auth desde el navegador. El backend vuelve a verificar identidad, correo y telefono en cada peticion.

import {
  EmailAuthProvider,
  OAuthProvider,
  PhoneAuthProvider,
  RecaptchaVerifier,
  linkWithPhoneNumber,
  linkWithPopup,
  reauthenticateWithCredential,
  sendEmailVerification,
  sendPasswordResetEmail,
  signInWithEmailAndPassword,
  signInWithPhoneNumber,
  signInWithPopup,
  signOut,
  updatePassword,
  updatePhoneNumber,
  verifyBeforeUpdateEmail,
  type User,
} from "firebase/auth";

import { MSG_BAD_LOGIN } from "@/lib/authMethods";
import { auth, googleProvider } from "@/lib/firebase";
import { requestEmailChange } from "@/services/me";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

const microsoftProvider = () => new OAuthProvider("microsoft.com");

export const MSG_VERIFY_EMAIL = "Te enviamos un enlace para verificar tu correo. Ábrelo y vuelve a iniciar sesión.";

export const signInWithMicrosoft = () => signInWithPopup(auth, microsoftProvider());

// Correo o nombre de usuario. El nombre se traduce a correo en el backend SOLO si la contrasena es correcta.
export async function signInWithPassword(identifier: string, password: string): Promise<"ok" | "verify-email"> {
  let email = identifier.trim();

  if (!email.includes("@")) {
    const response = await fetch(`${API_URL}/auth/username-login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: email, password }),
    });
    const body = (await response.json().catch(() => null)) as { email?: string; detail?: unknown } | null;

    if (!response.ok || !body?.email) {
      throw new Error(typeof body?.detail === "string" ? body.detail : MSG_BAD_LOGIN);
    }

    email = body.email;
  }

  const credential = await signInWithEmailAndPassword(auth, email, password);

  if (!credential.user.emailVerified) {
    await sendEmailVerification(credential.user);
    await signOut(auth);

    return "verify-email";
  }

  return "ok";
}

export const sendPasswordLink = (email: string) => sendPasswordResetEmail(auth, email.trim());

export const changePassword = (user: User, password: string) => updatePassword(user, password);

// Primer acceso: sustituye la contrasena inicial. Si la nueva abre la cuenta es que es la misma, y no se admite.
export async function replaceInitialPassword(user: User, password: string) {
  const same = await reauthenticateWithCredential(user, EmailAuthProvider.credential(user.email ?? "", password)).then(
    () => true,
    () => false,
  );

  if (same) {
    throw new Error("La contraseña nueva debe ser distinta de la inicial.");
  }

  await updatePassword(user, password);
  await user.getIdToken(true);
}

let verifier: RecaptchaVerifier | null = null;

function recaptcha(containerId: string): RecaptchaVerifier {
  verifier?.clear();
  verifier = new RecaptchaVerifier(auth, containerId, { size: "invisible" });

  return verifier;
}

type Confirm = (code: string) => Promise<void>;

// Entrar (o recuperar la cuenta) con un telefono ya vinculado.
export async function startPhoneSignIn(phone: string, containerId: string): Promise<Confirm> {
  const result = await signInWithPhoneNumber(auth, phone, recaptcha(containerId));

  return async (code) => {
    await result.confirm(code);
  };
}

// Verificar el telefono propio: lo vincula (o sustituye) en la MISMA identidad y renueva el token, que ya lo trae verificado.
export async function startPhoneVerification(user: User, phone: string, containerId: string): Promise<Confirm> {
  const linked = user.providerData.some((provider) => provider.providerId === "phone");

  if (!linked) {
    const result = await linkWithPhoneNumber(user, phone, recaptcha(containerId));

    return async (code) => {
      await result.confirm(code);
      await user.getIdToken(true);
    };
  }

  const verificationId = await new PhoneAuthProvider(auth).verifyPhoneNumber(phone, recaptcha(containerId));

  return async (code) => {
    await updatePhoneNumber(user, PhoneAuthProvider.credential(verificationId, code));
    await user.getIdToken(true);
  };
}

// Vincular otro proveedor a la identidad con sesion iniciada (nunca a partir de un correo escrito).
export const linkProvider = (user: User, provider: "google.com" | "microsoft.com") =>
  linkWithPopup(user, provider === "google.com" ? googleProvider : microsoftProvider());

// El backend valida y recuerda el cambio; Firebase envia el enlace al correo NUEVO y solo al abrirlo cambia.
export async function changeEmail(user: User, email: string) {
  await requestEmailChange(email.trim());
  await verifyBeforeUpdateEmail(user, email.trim());
}
