"use client";

import { Database } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";

import FavoriteStar from "@/components/dashboard/FavoriteStar";
import { dateTimeLabel, formatCount } from "@/lib/dashboard";
import type { DashboardCard } from "@/types/dashboard";

// Tarjeta compacta de un catalogo en Inicio: abre el catalogo y lleva la estrella. Al fijar o quitar, el servidor vuelve a dibujar Inicio (favoritos y frecuentes sin duplicarse).
export default function DashboardCatalogCard({
  organizationId,
  card,
  favorite,
  favoritesAvailable,
}: {
  organizationId: string;
  card: DashboardCard;
  favorite: boolean;
  favoritesAvailable: boolean;
}) {
  const router = useRouter();
  const href = `/organizations/${organizationId}/catalogs/${card.catalogo_id}`;

  return (
    <li className="flex items-start gap-2 rounded-lg border border-line bg-surface p-3 transition-colors hover:border-primary-soft-border">
      <Link href={href} className="group flex min-w-0 flex-1 items-start gap-3">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary-soft text-primary">
          <Database className="h-[18px] w-[18px]" aria-hidden="true" />
        </span>

        <span className="min-w-0">
          <span className="block truncate font-medium text-ink group-hover:text-primary">{card.nombre}</span>

          <span className="mt-0.5 block text-xs text-muted">
            {card.disponible ? `${formatCount(card.registros)} registros` : "Catálogo no disponible por ahora"}
            {card.modificado ? ` · Actualizado ${dateTimeLabel(card.modificado)}` : ""}
          </span>
        </span>
      </Link>

      {favoritesAvailable && (
        <FavoriteStar
          organizationId={organizationId}
          catalogId={card.catalogo_id}
          catalogName={card.nombre}
          initial={favorite}
          onChange={() => router.refresh()}
        />
      )}
    </li>
  );
}
