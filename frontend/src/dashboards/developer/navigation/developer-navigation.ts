import {
  LayoutDashboard, Key, BookOpen, Settings, Zap, Users, Activity, Plug,
} from "lucide-react";

export const developerNav = [
  { to: "/dashboard",      label: "Overview",        icon: LayoutDashboard, exact: true },
  { to: "/api-keys",       label: "API Keys",         icon: Key },
  { to: "/knowledge-base", label: "Knowledge",        icon: BookOpen },
  { to: "/usage",          label: "Usage & Activity", icon: Activity },
  { to: "/integrations",   label: "Integrations",     icon: Plug },
  { to: "/team",           label: "Team",             icon: Users },
  { to: "/settings",       label: "Settings",         icon: Settings },
] as const;

export const PORTAL_BRAND = {
  name: "RelayAI",
  subtitle: "Developer Portal",
  Icon: Zap,
} as const;
