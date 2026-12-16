// Foto de un registro: los MISMOS limites que el servidor (backend/app/services/image_service.py), comprobados antes de guardar. El servidor sigue siendo la validacion definitiva.

export const RECORD_IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp"];
export const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
export const MAX_IMAGE_SIDE = 10_000;
export const MAX_IMAGE_PIXELS = 30_000_000;

export const MSG_IMAGE_TYPE = "La foto debe ser JPG, PNG o WEBP.";
export const MSG_IMAGE_SIZE = "La foto supera el límite de 5 MB.";
export const MSG_IMAGE_PIXELS = "La foto es demasiado grande: máximo 10 000 px por lado y 30 megapíxeles.";
export const MSG_IMAGE_UNREADABLE = "No pudimos leer la foto: el archivo está dañado o no es una imagen.";

export function recordImageProblem(file: { type: string; size: number }): string | null {
  if (!RECORD_IMAGE_TYPES.includes(file.type)) {
    return MSG_IMAGE_TYPE;
  }

  // Un archivo de 0 bytes llega al formulario igual que «sin foto»: se rechaza al elegirlo para que no se guarde el registro sin ella en silencio.
  if (file.size === 0) {
    return MSG_IMAGE_UNREADABLE;
  }

  return file.size > MAX_IMAGE_BYTES ? MSG_IMAGE_SIZE : null;
}

export function dimensionsProblem(width: number, height: number): string | null {
  return width > MAX_IMAGE_SIDE || height > MAX_IMAGE_SIDE || width * height > MAX_IMAGE_PIXELS ? MSG_IMAGE_PIXELS : null;
}

// Abre la imagen en el navegador para conocer sus dimensiones. Sin soporte no opina: decide el servidor.
export async function decodedImageProblem(file: Blob): Promise<string | null> {
  if (typeof createImageBitmap !== "function") {
    return null;
  }

  let bitmap: ImageBitmap;

  try {
    bitmap = await createImageBitmap(file);
  } catch {
    return MSG_IMAGE_UNREADABLE;
  }

  const problem = dimensionsProblem(bitmap.width, bitmap.height);

  bitmap.close();

  return problem;
}
