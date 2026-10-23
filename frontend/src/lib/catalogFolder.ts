// Nombre de la carpeta de imagenes de un catalogo (docs/carpetas-imagenes-catalogo.md). Modulo puro (sin React) para probarlo con `npm test`.
//
// REPITE en el navegador la regla del backend (app/services/catalog_folders.py) para avisar antes de enviar; la fuente de verdad es el backend, que valida igual una peticion
// directa. El frontend manda SOLO el nombre ("Gerentes generales"), nunca una ruta: el backend arma la ruta dentro de la carpeta FTP de la organizacion.
//
//   * letras ASCII, numeros, espacios internos simples, guion (-) y guion bajo (_); maximo 60 caracteres
//   * sin espacios al inicio, al final ni dobles (no se recortan: se avisa), sin puntos, separadores, ":" ni caracteres de control
//   * los nombres que empiezan con "_" estan reservados para carpetas del sistema
//   * acentos y ñ: todavia no (el cliente FTP habla latin-1 y el servidor podria crear otro nombre)

export const FOLDER_MAX_LENGTH = 60;

export const MSG_FOLDER_REQUIRED = "Escribe el nombre de la carpeta de imágenes.";
export const MSG_FOLDER_INVALID = `El nombre de la carpeta no es válido. Usa letras, números, espacios, guion (-) y guion bajo (_), sin espacios al inicio o al final y hasta ${FOLDER_MAX_LENGTH} caracteres.`;

const FOLDER_PATTERN = /^[A-Za-z0-9_-]+(?: [A-Za-z0-9_-]+)*$/;

// null si el nombre es valido; si no, el mensaje. Un texto vacio es "obligatorio" (se muestra al enviar, no mientras se escribe).
export function folderNameError(value: string): string | null {
  if (value === "") {
    return MSG_FOLDER_REQUIRED;
  }

  if (value !== value.trim() || value.length > FOLDER_MAX_LENGTH || !FOLDER_PATTERN.test(value) || value.startsWith("_")) {
    return MSG_FOLDER_INVALID;
  }

  return null;
}

// Mientras se escribe solo se avisa de un nombre invalido (vacio no es un error todavia).
export function folderNameLiveError(value: string): string | null {
  return value === "" ? null : folderNameError(value);
}
