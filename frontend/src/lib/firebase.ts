import { initializeApp, getApps, getApp } from "firebase/app";
import { connectAuthEmulator, getAuth, GoogleAuthProvider } from "firebase/auth";

import { authEmulatorUrl } from "@/lib/authEmulator";

const firebaseConfig = {
  apiKey: process.env.NEXT_PUBLIC_FIREBASE_API_KEY,
  authDomain: process.env.NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN,
  projectId: process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID,
  storageBucket: process.env.NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET,
  messagingSenderId: process.env.NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID,
  appId: process.env.NEXT_PUBLIC_FIREBASE_APP_ID,
};

export const firebaseApp = getApps().length
  ? getApp()
  : initializeApp(firebaseConfig);

export const auth = getAuth(firebaseApp);

// Solo en desarrollo con el proyecto de demostracion (docs/firebase-qa.md). Sin reCAPTCHA externo: el emulador no envia SMS.
const emulator = authEmulatorUrl({
  nodeEnv: process.env.NODE_ENV,
  url: process.env.NEXT_PUBLIC_FIREBASE_AUTH_EMULATOR_URL,
  projectId: firebaseConfig.projectId,
});

if (emulator && !auth.emulatorConfig) {
  connectAuthEmulator(auth, emulator);
  auth.settings.appVerificationDisabledForTesting = true;
}
export const googleProvider = new GoogleAuthProvider();
