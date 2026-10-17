// Placeholder de logo: iniciales de la organización (aún no hay logos reales).
function initialsOf(name: string): string {
  const words = name
    .trim()
    .split(/\s+/)
    .filter(Boolean);

  if (words.length === 0) {
    return "?";
  }

  if (words.length === 1) {
    return words[0].slice(0, 2).toUpperCase();
  }

  return (words[0][0] + words[1][0]).toUpperCase();
}

export default function OrgAvatar({
  name,
  size = "md",
}: {
  name: string;
  size?: "md" | "lg";
}) {
  return (
    <span
      aria-hidden="true"
      className={`flex shrink-0 items-center justify-center rounded-xl bg-primary-soft font-bold text-primary ${
        size === "lg" ? "h-16 w-16 text-xl" : "h-12 w-12 text-base"
      }`}
    >
      {initialsOf(name)}
    </span>
  );
}
