import type { SVGProps } from "react";

export type IconName =
  | "activity"
  | "arrowUp"
  | "bot"
  | "check"
  | "chevronDown"
  | "chevronRight"
  | "clock"
  | "close"
  | "edit"
  | "file"
  | "folder"
  | "hash"
  | "layers"
  | "link"
  | "messageSquare"
  | "moon"
  | "panelLeft"
  | "panelRight"
  | "plus"
  | "refresh"
  | "search"
  | "send"
  | "settings"
  | "smartphone"
  | "spark"
  | "sun"
  | "terminal"
  | "trash"
  | "user"
  | "x";

const paths: Record<IconName, string[]> = {
  activity: ["M3 12h4l2-8 4 16 2-8h6"],
  arrowUp: ["M12 19V5", "m6 11 6-6 6 6"],
  bot: ["M12 8V4", "M8 12h.01", "M16 12h.01", "M8 16h8", "M7 8h10a3 3 0 0 1 3 3v5a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3v-5a3 3 0 0 1 3-3Z", "M10 4h4"],
  check: ["m5 12 4 4L19 6"],
  chevronDown: ["m6 9 6 6 6-6"],
  chevronRight: ["m9 18 6-6-6-6"],
  clock: ["M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z", "M12 7v5l3 2"],
  close: ["m6 6 12 12", "M18 6 6 18"],
  edit: ["M12 20h9", "M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z"],
  file: ["M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z", "M14 2v6h6", "M8 13h8", "M8 17h6"],
  folder: ["M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"],
  hash: ["M10 3 8 21", "m16 3-2 18", "M4 9h17", "M3 15h17"],
  layers: ["m12 3 9 5-9 5-9-5 9-5Z", "m3 12 9 5 9-5", "m3 16 9 5 9-5"],
  link: ["M10 13a5 5 0 0 0 7.54.54l2-2a5 5 0 0 0-7.07-7.07l-1.14 1.14", "M14 11a5 5 0 0 0-7.54-.54l-2 2a5 5 0 0 0 7.07 7.07l1.14-1.14"],
  messageSquare: ["M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2Z"],
  moon: ["M20.8 15.5A8.5 8.5 0 0 1 8.5 3.2 8.5 8.5 0 1 0 20.8 15.5Z"],
  panelLeft: ["M3 5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z", "M9 3v18"],
  panelRight: ["M3 5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z", "M15 3v18"],
  plus: ["M12 5v14", "M5 12h14"],
  refresh: ["M20 11a8 8 0 0 0-14.9-3L3 11", "M3 5v6h6", "M4 13a8 8 0 0 0 14.9 3L21 13", "M21 19v-6h-6"],
  search: ["M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16Z", "m21 21-4.3-4.3"],
  send: ["m22 2-7 20-4-9-9-4Z", "M22 2 11 13"],
  settings: ["M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Z", "M19.4 15a1.7 1.7 0 0 0 .34 1.88l.06.06-1.5 1.5-.06-.06a1.7 1.7 0 0 0-1.88-.34 1.7 1.7 0 0 0-1.03 1.56V20h-2.12v-.4a1.7 1.7 0 0 0-1.03-1.56 1.7 1.7 0 0 0-1.88.34l-.06.06-1.5-1.5.06-.06A1.7 1.7 0 0 0 9.1 15a1.7 1.7 0 0 0-1.56-1.03H7v-2.12h.54A1.7 1.7 0 0 0 9.1 10.8a1.7 1.7 0 0 0-.34-1.88l-.06-.06 1.5-1.5.06.06a1.7 1.7 0 0 0 1.88.34 1.7 1.7 0 0 0 1.03-1.56V6h2.12v.2a1.7 1.7 0 0 0 1.03 1.56 1.7 1.7 0 0 0 1.88-.34l.06-.06 1.5 1.5-.06.06a1.7 1.7 0 0 0-.34 1.88 1.7 1.7 0 0 0 1.56 1.03H20v2.12h-.6A1.7 1.7 0 0 0 19.4 15Z"],
  smartphone: ["M7 2h10a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2Z", "M11 18h2"],
  spark: ["m12 2 1.45 6.55L20 10l-6.55 1.45L12 18l-1.45-6.55L4 10l6.55-1.45Z", "m19 17 .6 2.4L22 20l-2.4.6L19 23l-.6-2.4L16 20l2.4-.6Z"],
  sun: ["M12 4V2", "M12 22v-2", "m4.93 4.93-1.42-1.42", "m20.49 20.49-1.42-1.42", "M4 12H2", "M22 12h-2", "m4.93 19.07-1.42 1.42", "m20.49 3.51-1.42 1.42", "M12 17a5 5 0 1 0 0-10 5 5 0 0 0 0 10Z"],
  terminal: ["m4 17 6-5-6-5", "M12 19h8"],
  trash: ["M4 7h16", "M10 11v6", "M14 11v6", "M6 7l1 14h10l1-14", "M9 7V4h6v3"],
  user: ["M20 21a8 8 0 0 0-16 0", "M12 13a4 4 0 1 0 0-8 4 4 0 0 0 0 8Z"],
  x: ["M5 5 19 19", "M19 5 5 19"],
};

export function Icon({
  name,
  size = 16,
  strokeWidth = 1.5,
  className,
  ...props
}: { name: IconName; size?: number; strokeWidth?: number; className?: string } & Omit<SVGProps<SVGSVGElement>, "name">) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={strokeWidth}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      {paths[name].map((path, index) => <path key={index} d={path} />)}
    </svg>
  );
}
