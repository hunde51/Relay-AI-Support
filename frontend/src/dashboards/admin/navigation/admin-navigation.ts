import {
  LayoutDashboard,
  Building2,
  BarChart2,
  ScrollText,
  Settings2,
  Users,
  CheckSquare,
  KeyRound,
} from "lucide-react";

export const adminNav = [
  { to: "/platform-admin/", label: "Overview", icon: LayoutDashboard, exact: true },
  { to: "/platform-admin/companies", label: "Companies", icon: Building2 },
  { to: "/platform-admin/plans", label: "Plans", icon: Settings2 },
  { to: "/platform-admin/usage", label: "Platform Usage", icon: BarChart2 },
  { to: "/platform-admin/audit", label: "Audit Trail", icon: ScrollText, permission: "audit.read" },
  // Doc 20: superadmin pages (hidden for other roles) and the admin's own security settings.
  { to: "/platform-admin/admins", label: "Admins", icon: Users, permission: "admins.manage" },
  {
    to: "/platform-admin/approvals",
    label: "Approvals",
    icon: CheckSquare,
    permission: "approvals",
  },
  { to: "/platform-admin/security", label: "Security", icon: KeyRound },
] as const;
