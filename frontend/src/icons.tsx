// Iconos propios: rejilla de 24, trazo 1.75, sin dependencias.
const PATHS: Record<string, string> = {
  dashboard: "M4 4h7v7H4zM13 4h7v4h-7zM13 10h7v10h-7zM4 13h7v7H4z",
  campaigns: "M4 10v4l11 5V5zM15 9a3 3 0 0 1 0 6M7 15v4h3l-1-3.5",
  studio: "M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4M15 9.5h.01",
  trends: "M4 18l5-6 4 3 7-9M15 6h5v5M4 21h16",
  crm: "M4 5h16v4H4zM6 9v10h12V9M9 13h6M9 16h4",
  whatsapp: "M5 19l1.2-3.6A7.5 7.5 0 1 1 9 18.4zM9.5 9.5c.5 2 2 3.5 4 4",
  agenda: "M4 6h16v14H4zM4 10h16M8 3v5M16 3v5M8 14h2M8 17h2M13 14h3",
  analytics: "M4 20V10M10 20V4M16 20v-7M21 20H3",
  integrations: "M9 7V3M15 7V3M7 7h10v4a5 5 0 0 1-10 0zM12 16v5",
  calendar: "M4 6h16v14H4zM4 10h16M8 3v5M16 3v5M8 14h3M13 17h3",
  agents: "M9 9h6v6H9zM7 7h10v10H7zM10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4",
  company: "M5 20V5h9v15M14 10h5v10M3 20h18M8 9h3M8 13h3",
  catalog: "M4 7l8-4 8 4-8 4zM4 7v10l8 4 8-4V7M12 11v10",
  approvals: "M12 3l8 3v6c0 4.500-3.5 7.7-8 9-4.5-1.300-8-4.500-8-9V6zM8.500 12l2.500 2.500 4.500-5",
  team: "M9 11a3.500 3.500 0 1 0 0-7 3.500 3.500 0 0 0 0 7zM3 20c.6-3.600 3-5.500 6-5.500s5.400 1.900 6 5.500M16 5a3 3 0 0 1 0 5.800M17.500 14.800c2 .7 3.200 2.500 3.500 5.200",
  settings: "M4 7h10M18 7h2M16 5v4M4 17h2M10 17h10M8 15v4",
  sun: "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM12 2v2M12 20v2M4.900 4.900l1.400 1.400M17.700 17.700l1.400 1.400M2 12h2M20 12h2M4.900 19.100l1.400-1.400M17.700 6.300l1.400-1.400",
  moon: "M20 14.500A8 8 0 0 1 9.500 4a8 8 0 1 0 10.500 10.500z",
  logout: "M10 4H5v16h5M14 8l4 4-4 4M18 12H9",
  menu: "M4 6h16M4 12h16M4 18h16",
  collapse: "M4 4h16v16H4zM9 4v16M16 9l-3 3 3 3",
  plus: "M12 5v14M5 12h14",
  search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM20 20l-4-4",
  grid: "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z",
  rows: "M4 6h16M4 12h16M4 18h16M4 3.500h.01",
  back: "M19 12H5M11 6l-6 6 6 6",
};

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 18 }: { name: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d={PATHS[name] ?? ""} />
    </svg>
  );
}
