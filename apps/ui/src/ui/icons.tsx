/** Inline stroke icons (no icon font, no network). Decorative unless a label is passed by the caller. */
import type { SVGProps } from "react";

type P = SVGProps<SVGSVGElement> & { size?: number };
const base = (size: number, props: SVGProps<SVGSVGElement>) => ({
  width: size,
  height: size,
  viewBox: "0 0 24 24",
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 2,
  strokeLinecap: "round" as const,
  strokeLinejoin: "round" as const,
  "aria-hidden": true,
  ...props,
});

export const Grip = ({ size = 12, ...p }: P) => (
  <svg width={size} height={size} viewBox="0 0 12 12" fill="currentColor" aria-hidden {...p}>
    {[2, 6, 10].flatMap((y) => [<circle key={`a${y}`} cx="3" cy={y} r="1.2" />, <circle key={`b${y}`} cx="9" cy={y} r="1.2" />])}
  </svg>
);
export const More = ({ size = 16, ...p }: P) => (
  <svg {...base(size, p)} fill="currentColor" stroke="none">
    <circle cx="5" cy="12" r="1.8" />
    <circle cx="12" cy="12" r="1.8" />
    <circle cx="19" cy="12" r="1.8" />
  </svg>
);
export const Plus = ({ size = 18, ...p }: P) => (
  <svg {...base(size, p)}>
    <path d="M12 5v14M5 12h14" />
  </svg>
);
export const Close = ({ size = 14, ...p }: P) => (
  <svg {...base(size, p)}>
    <path d="M6 6l12 12M18 6 6 18" />
  </svg>
);
export const Bell = ({ size = 16, ...p }: P) => (
  <svg {...base(size, p)}>
    <path d="M6 9a6 6 0 0 1 12 0c0 5 2 6.5 2 6.5H4S6 14 6 9" />
    <path d="M10 19a2 2 0 0 0 4 0" />
  </svg>
);
export const Mic = ({ size = 18, ...p }: P) => (
  <svg {...base(size, p)} strokeWidth={2.2}>
    <rect x="9" y="3" width="6" height="12" rx="3" />
    <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
  </svg>
);
export const Send = ({ size = 18, ...p }: P) => (
  <svg {...base(size, p)}>
    <path d="M5 12h14M13 6l6 6-6 6" />
  </svg>
);
export const Square = ({ size = 14, ...p }: P) => (
  <svg {...base(size, p)} fill="currentColor">
    <rect x="6" y="6" width="12" height="12" rx="2" />
  </svg>
);
export const Video = ({ size = 15, ...p }: P) => (
  <svg {...base(size, p)}>
    <rect x="2" y="6" width="13" height="12" rx="2" />
    <path d="m15 10 6-3v10l-6-3" />
  </svg>
);
export const Power = ({ size = 15, ...p }: P) => (
  <svg {...base(size, p)}>
    <path d="M12 3v8" />
    <path d="M6.3 7.5a8 8 0 1 0 11.4 0" />
  </svg>
);
export const Widgets = ({ size = 15, ...p }: P) => (
  <svg {...base(size, p)}>
    <rect x="3" y="3" width="7" height="7" rx="1.5" />
    <rect x="14" y="3" width="7" height="7" rx="1.5" />
    <rect x="3" y="14" width="7" height="7" rx="1.5" />
    <path d="M17.5 14v7M14 17.5h7" />
  </svg>
);
export const Narrower = ({ size = 14, ...p }: P) => (
  <svg {...base(size, p)}>
    <path d="M3 6l6 6-6 6M21 6l-6 6 6 6" />
  </svg>
);
export const Wider = ({ size = 14, ...p }: P) => (
  <svg {...base(size, p)}>
    <path d="M9 6 3 12l6 6M15 6l6 6-6 6" />
  </svg>
);
export const ArrowLeft = ({ size = 14, ...p }: P) => (
  <svg {...base(size, p)}>
    <path d="M15 6l-6 6 6 6" />
  </svg>
);
export const ArrowRight = ({ size = 14, ...p }: P) => (
  <svg {...base(size, p)}>
    <path d="M9 6l6 6-6 6" />
  </svg>
);

export const Logo = ({ size = 30 }: { size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 30 30" aria-hidden>
    <rect width="30" height="30" rx="9" fill="var(--accent)" />
    <path d="M8 20V10l7 7 7-7v10" fill="none" stroke="var(--bg)" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);
