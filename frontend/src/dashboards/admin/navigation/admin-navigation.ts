import {
  LayoutDashboard, Building2, BarChart2, ScrollText, Settings2,
} from "lucide-react";

export const adminNav = [
  { to: "/platform-admin/",         label: "Overview",       icon: LayoutDashboard, exact: true },
  { to: "/platform-admin/companies",label: "Companies",      icon: Building2 },
  { to: "/platform-admin/plans",    label: "Plans",          icon: Settings2 },
  { to: "/platform-admin/usage",    label: "Platform Usage", icon: BarChart2 },
  { to: "/platform-admin/audit",    label: "Audit Trail",    icon: ScrollText },
] as const;
