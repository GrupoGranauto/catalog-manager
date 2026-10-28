import { ChevronLeft, ChevronRight } from "lucide-react";

interface PaginationProps {
  page: number;
  totalPages: number;
  onPageChange: (page: number) => void;
}

// 1, páginas vecinas a la actual y la última, con "…" en los huecos.
function pageItems(page: number, totalPages: number): (number | "gap")[] {
  const numbers = Array.from(
    new Set([1, totalPages, page - 1, page, page + 1])
  )
    .filter((n) => n >= 1 && n <= totalPages)
    .sort((a, b) => a - b);

  const items: (number | "gap")[] = [];

  numbers.forEach((n, index) => {
    if (index > 0 && n - numbers[index - 1] > 1) {
      items.push("gap");
    }

    items.push(n);
  });

  return items;
}

const buttonBase =
  "inline-flex h-8 min-w-8 items-center justify-center rounded-md px-2 text-sm font-medium tabular-nums transition-colors duration-100 disabled:cursor-not-allowed disabled:opacity-40";

export default function Pagination({
  page,
  totalPages,
  onPageChange,
}: PaginationProps) {
  if (totalPages <= 1) {
    return null;
  }

  return (
    <nav aria-label="Paginación" className="flex items-center gap-1">
      <button
        type="button"
        onClick={() => onPageChange(page - 1)}
        disabled={page <= 1}
        aria-label="Página anterior"
        className={`${buttonBase} text-muted hover:bg-primary-soft hover:text-primary`}
      >
        <ChevronLeft className="h-4 w-4" aria-hidden="true" />
      </button>

      {pageItems(page, totalPages).map((item, index) =>
        item === "gap" ? (
          <span key={`gap-${index}`} className="px-1 text-muted">
            …
          </span>
        ) : (
          <button
            key={item}
            type="button"
            onClick={() => onPageChange(item)}
            aria-current={item === page ? "page" : undefined}
            className={`${buttonBase} ${
              item === page
                ? "bg-primary text-on-primary"
                : "text-ink hover:bg-hover"
            }`}
          >
            {item}
          </button>
        )
      )}

      <button
        type="button"
        onClick={() => onPageChange(page + 1)}
        disabled={page >= totalPages}
        aria-label="Página siguiente"
        className={`${buttonBase} text-muted hover:bg-primary-soft hover:text-primary`}
      >
        <ChevronRight className="h-4 w-4" aria-hidden="true" />
      </button>
    </nav>
  );
}
