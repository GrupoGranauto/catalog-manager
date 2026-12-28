import { badgeAriaLabel, badgeText, shouldShowBadge } from "@/lib/deletionRequestsBadge";

// Contador de solicitudes de borrado pendientes. Con 0 o sin dato no se dibuja; el nombre accesible lo dice quien lo contiene.
export default function PendingBadge({ count, className = "" }: { count: number | null | undefined; className?: string }) {
  if (!shouldShowBadge(count)) {
    return null;
  }

  return (
    <span
      data-pending-badge="true"
      aria-hidden="true"
      title={badgeAriaLabel(count)}
      className={`flex h-4 min-w-4 items-center justify-center rounded-full bg-accent px-1 text-[10px] font-semibold leading-none text-sidebar ${className}`}
    >
      {badgeText(count)}
    </span>
  );
}
