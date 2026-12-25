export type BadgeVariant = "slate" | "blue" | "emerald" | "amber" | "rose" | "indigo";

export function scopeBadgeVariant(scope: string): BadgeVariant {
  if (scope === "personal") return "indigo";
  if (scope === "project") return "blue";
  return "slate";
}

export function statusBadgeVariant(status: string): BadgeVariant {
  if (status === "active" || status === "resolved") return "emerald";
  if (status === "archived" || status === "dismissed") return "slate";
  if (status === "superseded" || status === "open") return "amber";
  return "rose";
}
