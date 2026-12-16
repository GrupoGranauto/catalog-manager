// Guarda del boton Atras/Adelante del navegador para la seccion Campos mientras la tabla fisica este pendiente (docs/campos-tabla-pendiente.md).
// Modulo puro (sin React): recibe el entorno del navegador por parametro para probarlo con `npm test` con un historial simulado.
//
// Next.js App Router NO ofrece una API para interceptar el boton Atras (solo documenta window.history.pushState / replaceState nativos, que se integran con su router y con
// usePathname). Por eso se usa una guarda de historial:
//
//     [ ... pagina anterior ... ][ PISO ][ CENTINELA ]          <- el usuario esta en el CENTINELA (misma URL que el PISO)
//
//   * PISO: la entrada en la que estaba el usuario al activarse la guarda (se le agrega una marca con replaceState).
//   * CENTINELA: una entrada nueva con la misma URL (pushState) que queda encima.
//   * Atras desde el centinela cae en el PISO -> es un intento de SALIR: se vuelve a empujar un centinela (misma URL, el largo del historial no crece porque pushState
//     descarta la entrada "adelante") y se avisa para mostrar el dialogo "Cambios pendientes".
//   * Atras/Adelante que caen en OTRA entrada de la seccion (p. ej. de /fields/new al centinela de /fields) son navegacion legitima dentro de Campos: se dejan pasar.
//   * Si el navegador aterriza FUERA de la seccion (salto de varias entradas desde su menu de historial), se intenta volver con history.forward(), que cae en el PISO y
//     lo resuelve la misma regla. Un salto multiple no se puede impedir antes de que ocurra.
//   * Al sincronizarse la tabla (dispose) se retiran los oyentes y, si el usuario sigue encima del centinela, se baja un paso con history.back() (misma URL) para que el
//     boton Atras vuelva a comportarse con normalidad desde la primera pulsacion.
//
// Los marcadores viajan en history.state junto a los datos internos de Next.js (que su pushState/replaceState conservan).

export const GUARD_MARK = "__camposGuard";
export const FLOOR_MARK = "__camposFloor";

interface MarkedState {
  [key: string]: unknown;
}

export interface PopStateLike {
  state: unknown;
}

export interface BackGuardEnv {
  history: {
    state: unknown;
    pushState(data: unknown, unused: string, url?: string | null): void;
    replaceState(data: unknown, unused: string, url?: string | null): void;
    back(): void;
    forward(): void;
  };
  location: { href: string; pathname: string };
  addEventListener(type: "popstate", listener: (event: PopStateLike) => void): void;
  removeEventListener(type: "popstate", listener: (event: PopStateLike) => void): void;
}

export interface BackGuardOptions {
  // ¿La ruta esta dentro de la seccion Campos? (tableSync.isInsideFieldsSection con la organizacion y el catalogo actuales)
  isInsideSection: (pathname: string) => boolean;
  // Se llama cada vez que se cancela un intento de salir (para mostrar el dialogo).
  onBlocked: () => void;
}

function marked(state: unknown, mark: string): boolean {
  return typeof state === "object" && state !== null && (state as MarkedState)[mark] === true;
}

export function isGuardEntry(state: unknown): boolean {
  return marked(state, GUARD_MARK);
}

export function isFloorEntry(state: unknown): boolean {
  return marked(state, FLOOR_MARK);
}

// Guardas activas por historial (la mas reciente al final). Con dos a la vez (estructura pendiente en Campos + un formulario con cambios sin guardar) comparten el centinela y solo responde
// la mas reciente; `settling` = una se esta retirando y su propio history.back() no es un intento de salir.
interface ActiveGuard {
  ownsFloor: boolean;
}

const active = new WeakMap<object, { guards: ActiveGuard[]; settling: boolean }>();

export function installBackGuard(env: BackGuardEnv, options: BackGuardOptions): { dispose: () => void } {
  const { history, location } = env;
  const shared = active.get(history) ?? { guards: [], settling: false };
  const self: ActiveGuard = { ownsFloor: false };

  active.set(history, shared);
  shared.guards.push(self);

  const pushGuard = () => history.pushState({ [GUARD_MARK]: true }, "", location.href);

  // Activacion. Si ya se esta encima de un centinela (p. ej. se recargo la pagina) no se crea otro piso.
  if (!isGuardEntry(history.state)) {
    const current = typeof history.state === "object" && history.state !== null ? (history.state as MarkedState) : {};

    history.replaceState({ ...current, [FLOOR_MARK]: true }, "", location.href);
    pushGuard();
    self.ownsFloor = true;
  }

  const onPopState = (event: PopStateLike) => {
    if (shared.settling || shared.guards[shared.guards.length - 1] !== self) {
      return;
    }

    // Cayo en un centinela: es la cima protegida (Atras desde una pagina de la seccion, o Adelante hasta ella).
    if (isGuardEntry(event.state)) {
      return;
    }

    const inside = options.isInsideSection(location.pathname);

    // Otra entrada DE LA SECCION que no es el piso: navegacion legitima dentro de Campos.
    if (inside && !isFloorEntry(event.state)) {
      return;
    }

    if (inside) {
      // Cayo en el piso: intento de salir. Se restaura la cima (la misma URL) y se avisa.
      pushGuard();
      options.onBlocked();

      return;
    }

    // Aterrizo fuera de la seccion (salto multiple): se vuelve hacia adelante; el popstate resultante cae en el piso y se resuelve arriba.
    history.forward();
    options.onBlocked();
  };

  env.addEventListener("popstate", onPopState);

  let disposed = false;

  return {
    dispose: () => {
      if (disposed) {
        return;
      }

      disposed = true;
      env.removeEventListener("popstate", onPopState);
      shared.guards.splice(shared.guards.indexOf(self), 1);

      const next = shared.guards[shared.guards.length - 1];

      if (next) {
        if (!isGuardEntry(history.state) || !self.ownsFloor) {
          return;
        }

        // Debajo queda una guarda mas antigua. Si esta se retira estando encima, su piso deja de serlo; si era la otra quien lo usaba, lo hereda.
        if (shared.guards.some((guard) => guard.ownsFloor)) {
          shared.settling = true;

          const onSettled = () => {
            env.removeEventListener("popstate", onSettled);

            if (isFloorEntry(history.state)) {
              history.replaceState({ ...(history.state as MarkedState), [FLOOR_MARK]: false }, "", location.href);
            }

            shared.settling = false;
          };

          env.addEventListener("popstate", onSettled);
          history.back();
        } else {
          next.ownsFloor = true;
        }

        return;
      }

      // Sin oyente ya, bajar del centinela al piso (misma URL) deja el historial como estaba antes de la guarda.
      if (isGuardEntry(history.state)) {
        history.back();
      }
    },
  };
}
