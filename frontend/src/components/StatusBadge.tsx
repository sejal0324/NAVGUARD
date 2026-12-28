import React from "react";

export type StatusTone = "healthy" | "warning" | "critical" | "info" | "neutral";

const TONE_CLASSES: Record<StatusTone, string> = {
  healthy: "bg-[#12261c] text-[#56d364] border-[#235634]",
  warning: "bg-[#272010] text-[#e3b341] border-[#5e4716]",
  critical: "bg-[#2a1315] text-[#ff7b72] border-[#6e2426]",
  info: "bg-[#132234] text-[#74a9d8] border-[#2d4f73]",
  neutral: "bg-[#161c24] text-[#8b949e] border-[#283240]",
};

export function StatusBadge({
  tone,
  children,
  className = "",
}: {
  tone: StatusTone;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 font-mono text-[10px] leading-tight font-medium uppercase tracking-wider ${TONE_CLASSES[tone]} ${className}`}
    >
      {children}
    </span>
  );
}
