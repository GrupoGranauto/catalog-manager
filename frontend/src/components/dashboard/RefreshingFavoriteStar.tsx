"use client";

import { useRouter } from "next/navigation";
import type { ComponentProps } from "react";

import FavoriteStar from "@/components/dashboard/FavoriteStar";

// La estrella del resumen: al fijar o quitar un favorito el servidor vuelve a dibujar la pagina (favoritos y frecuentes sin duplicarse).
export default function RefreshingFavoriteStar(props: Omit<ComponentProps<typeof FavoriteStar>, "onChange">) {
  const router = useRouter();

  return <FavoriteStar {...props} onChange={() => router.refresh()} />;
}
