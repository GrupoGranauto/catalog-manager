// E3.2: alta con fotografia de guardado diferido. Logica pura (sin React ni red propia): las llamadas al backend llegan como funciones, asi se prueba con un servidor simulado.
//
// Reglas (docs/adr-e3-alta-con-fotografia.md, "Diseno E3.2"):
// - La clave vive SOLO en memoria de esta pestana: nada sensible se guarda en el navegador. Entre dispositivos la recupera el backend, previa autenticacion.
// - Mismos datos y misma foto = misma clave (reintento, doble pulsacion, respuesta incierta). Cambia algo = clave nueva y `Replaces-Key` con la anterior, para que el backend sustituya el envio previo.
// - "Recibido" no es "guardado": se espera el estado hasta un limite y, si sigue en curso, se avisa que sigue guardandose (sin volver a enviar).

export interface PhotoIdentity {
  name: string;
  size: number;
  lastModified: number;
}

export type DeferredView =
  | { state: "received" | "in_progress" | "incomplete" | "not_found" | "closed" }
  | { state: "succeeded"; registroId?: string }
  | { state: "retryable"; action: "retry" | "edit"; code: string; message: string }
  | { state: "failed"; code: string; message: string };

export type DeferredOutcome =
  | { kind: "saved"; registroId: string }
  | { kind: "pending"; message: string }
  | { kind: "retryable"; action: "retry" | "edit"; message: string; key: string }
  | { kind: "failed"; message: string }
  | { kind: "rejected"; message: string; status: number };

export const MSG_STILL_SAVING = "Recibimos tu registro y tu foto y se siguen guardando. Puedes salir: no necesitas volver a enviarlo.";
export const MSG_CHECK_LATER = "No pudimos confirmar el guardado todavía. Tus datos y tu foto están recibidos: revisa el catálogo en unos minutos antes de volver a capturarlos.";

export const POLL_INTERVAL_MS = 2000;
export const POLL_LIMIT_MS = 90_000;

export function newOperationKey(now: () => number = Date.now, random: () => string = () => crypto.randomUUID()): string {
  return `${now()}.${random()}`;
}

export function fingerprint(values: Record<string, unknown>, photo: PhotoIdentity): string {
  const sorted = Object.keys(values).sort().map((name) => [name, values[name] ?? null]);

  return JSON.stringify([sorted, photo.name, photo.size, photo.lastModified]);
}

/** Claves de una pestana. Solo memoria. */
export class ImageCreateKeys {
  private current: { key: string; print: string } | null = null;
  private previousKey: string | null = null;
  private recovered: string | null = null;

  constructor(private readonly generate: () => string = newOperationKey) {}

  /** Un formulario recuperado de otro envio: el siguiente guardado sustituira a ese envio. */
  adoptRecovered(key: string, print: string): void {
    this.recovered = key;
    this.current = { key, print };
  }

  /** Clave y, si el envio cambio, la que debe sustituirse. */
  next(print: string): { key: string; replaces: string | null } {
    if (this.current && this.current.print === print) {
      return { key: this.current.key, replaces: this.previousKey };
    }

    const replaces = this.current ? this.current.key : null;
    this.previousKey = replaces;
    this.current = { key: this.generate(), print };
    this.recovered = null;

    return { key: this.current.key, replaces };
  }

  /** Despues de confirmar o de un rechazo definitivo no queda nada que sustituir. */
  clear(): void {
    this.current = this.recovered = this.previousKey = null;
  }
}

export interface DeferredApi {
  send(key: string, replaces: string | null): Promise<{ status: number; body: unknown }>;
  status(key: string): Promise<DeferredView>;
  sleep(ms: number): Promise<void>;
  now(): number;
}

function messageOf(body: unknown, fallback: string): string {
  const detail = (body as { detail?: unknown } | null)?.detail;

  if (typeof detail === "string") {
    return detail;
  }

  const message = (detail as { message?: unknown } | null)?.message;

  return typeof message === "string" && message ? message : fallback;
}

/** Envia y espera. Un fallo de red al consultar nunca reenvia: la clave se conserva y se avisa que se revise. */
export async function submitDeferred(api: DeferredApi, key: string, replaces: string | null): Promise<DeferredOutcome> {
  let sent: { status: number; body: unknown };

  try {
    sent = await api.send(key, replaces);
  } catch {
    return { kind: "pending", message: MSG_CHECK_LATER };       // incierta: la misma clave se reutiliza al reintentar
  }

  if (sent.status === 200) {
    const id = (sent.body as { registro_id?: unknown }).registro_id;

    return typeof id === "string" && id ? { kind: "saved", registroId: id } : { kind: "pending", message: MSG_CHECK_LATER };
  }

  if (sent.status !== 202) {
    if ([408, 425, 429, 500, 502, 503, 504].includes(sent.status)) {
      return { kind: "pending", message: messageOf(sent.body, MSG_CHECK_LATER) };
    }

    return { kind: "rejected", status: sent.status, message: messageOf(sent.body, "No se pudo guardar el registro.") };
  }

  const started = api.now();

  for (;;) {
    let view: DeferredView;

    try {
      view = await api.status(key);
    } catch {
      view = { state: "received" };
    }

    if (view.state === "succeeded") {
      return { kind: "saved", registroId: view.registroId ?? "" };
    }

    if (view.state === "retryable") {
      return { kind: "retryable", action: view.action, message: view.message, key };
    }

    if (view.state === "failed") {
      return { kind: "failed", message: view.message };
    }

    if (view.state === "closed" || view.state === "not_found") {
      return { kind: "pending", message: MSG_CHECK_LATER };
    }

    if (api.now() - started >= POLL_LIMIT_MS) {
      return { kind: "pending", message: MSG_STILL_SAVING };
    }

    await api.sleep(POLL_INTERVAL_MS);
  }
}

export function parseView(body: unknown): DeferredView {
  const data = (body ?? {}) as { operation?: Record<string, unknown>; registro_id?: unknown };
  const operation = data.operation ?? {};
  const state = String(operation.state ?? "received");

  if (state === "succeeded") {
    return { state, registroId: typeof data.registro_id === "string" ? data.registro_id : undefined };
  }

  if (state === "retryable") {
    return { state, action: operation.action === "edit" ? "edit" : "retry", code: String(operation.code ?? ""), message: String(operation.message ?? "") };
  }

  if (state === "failed") {
    return { state, code: String(operation.code ?? ""), message: String(operation.message ?? "") };
  }

  if (["received", "in_progress", "incomplete", "not_found", "closed"].includes(state)) {
    return { state } as DeferredView;
  }

  return { state: "received" };
}
