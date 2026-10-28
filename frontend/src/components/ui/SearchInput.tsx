import { Search } from "lucide-react";
import type { InputHTMLAttributes } from "react";

export default function SearchInput({
  className = "",
  inputClassName = "",
  ...rest
}: Omit<InputHTMLAttributes<HTMLInputElement>, "type"> & {
  // Clases extra del <input> (p. ej. una altura común en una barra de filtros).
  inputClassName?: string;
}) {
  return (
    <div className={`relative w-full max-w-sm ${className}`}>
      <Search
        className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted"
        aria-hidden="true"
      />

      <input
        type="text"
        className={`min-h-10 w-full rounded-md border border-line-strong bg-surface py-2 pl-9 pr-3 text-sm text-ink placeholder:text-muted outline-none transition-colors duration-100 hover:border-muted focus:border-primary focus:ring-1 focus:ring-primary ${inputClassName}`}
        {...rest}
      />
    </div>
  );
}
