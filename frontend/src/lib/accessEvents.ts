// «Agregar usuario» vive en el PageHeader de /accesos pero el diálogo y su estado siguen en la lista (AccessManager): la cabecera solo avisa con este evento y la lista abre SU diálogo
// (sin duplicar estado ni lógica de negocio).
export const ADD_USER_REQUEST_EVENT = "access:add-user-request";

export function requestAddUser(): void {
  window.dispatchEvent(new Event(ADD_USER_REQUEST_EVENT));
}
