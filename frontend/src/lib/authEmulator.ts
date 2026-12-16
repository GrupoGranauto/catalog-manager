// Firebase Local Emulator Suite: solo desarrollo, proyecto de demostracion y servidor en este equipo. Modulo puro (sin imports) para probarlo con `npm test`.

export const DEMO_FIREBASE_PROJECT = "demo-catalog-manager-qa";

const LOCAL_EMULATOR = /^http:\/\/(127\.0\.0\.1|localhost):\d{2,5}$/;

export type EmulatorEnv = {
  nodeEnv: string | undefined;
  url: string | undefined;
  projectId: string | undefined;
};

/** URL del emulador a la que conectarse, o null. Una compilacion de produccion nunca conecta, sea cual sea la configuracion. */
export function authEmulatorUrl({ nodeEnv, url, projectId }: EmulatorEnv): string | null {
  const value = url?.trim() ?? "";

  return nodeEnv !== "production" && projectId?.trim() === DEMO_FIREBASE_PROJECT && LOCAL_EMULATOR.test(value) ? value : null;
}

export const isLocalEmulatorUrl = (url: string) => LOCAL_EMULATOR.test(url);
