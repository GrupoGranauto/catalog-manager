"use client";

import { Menu } from "lucide-react";

import Breadcrumbs from "@/components/shell/Breadcrumbs";
import UserBadge from "@/components/UserBadge";

export default function Topbar({ onOpenMenu }: { onOpenMenu: () => void }) {
  return (
    <header className="sticky top-0 z-30 flex h-16 items-center justify-between gap-4 border-b border-line bg-surface px-4 sm:px-6 lg:px-8">
      <div className="flex min-w-0 items-center gap-3">
        <button
          type="button"
          onClick={onOpenMenu}
          aria-label="Abrir menú"
          className="rounded-md p-2 text-ink hover:bg-hover lg:hidden"
        >
          <Menu className="h-5 w-5" aria-hidden="true" />
        </button>

        <Breadcrumbs />
      </div>

      <UserBadge />
    </header>
  );
}
