import { Fragment, useState, type ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import { formatDistanceToNow } from "date-fns";
import {
  AlertTriangle,
  ArrowRight,
  BarChart3,
  BookOpen,
  Bot,
  Building2,
  Check,
  ChevronRight,
  Clock,
  Cog,
  FileText,
  Key,
  MessageSquareCheck,
  Network,
  Search,
  Ticket,
  Upload,
  UserPlus,
  Users,
  UserX,
  Webhook,
  XCircle,
  Zap,
} from "lucide-react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { cn } from "@/lib/utils";
import type { ActivityItem, DashboardOverview, DashboardPeriod } from "@/lib/api/client";

// One series: validated on the card surface (#141518). Red stays reserved for the brand.
const SERIES = "#338ced";
const PERIODS: DashboardPeriod[] = [7, 30, 90];

// ── Icon tones ───────────────────────────────────────────────────────────────

/** Product areas, each with one muted hue (defined in styles.css under .portal-theme). */
type Tone =
  | "api"
  | "knowledge"
  | "team"
  | "company"
  | "tickets"
  | "ai"
  | "search"
  | "warning"
  | "danger";

function IconTile({
  Icon,
  tone,
  size = "md",
}: {
  Icon: typeof Key;
  tone: Tone;
  size?: "sm" | "md";
}) {
  const color = `var(--tone-${tone})`;
  return (
    <span
      className={cn(
        "flex shrink-0 items-center justify-center rounded-md",
        size === "sm" ? "h-6 w-6" : "h-7 w-7",
      )}
      style={{
        color,
        backgroundColor: `color-mix(in oklab, ${color} 13%, transparent)`,
        boxShadow: `inset 0 0 0 1px color-mix(in oklab, ${color} 20%, transparent)`,
      }}
      aria-hidden="true"
    >
      <Icon className={size === "sm" ? "h-3.5 w-3.5" : "h-4 w-4"} />
    </span>
  );
}

// ── Formatting ───────────────────────────────────────────────────────────────

/** Backend timestamps are UTC; older rows may carry no offset. */
function utcDate(iso: string): Date {
  return new Date(/([zZ]|[+-]\d\d:\d\d)$/.test(iso) ? iso : `${iso}Z`);
}

function shortDay(iso: string): string {
  return new Date(`${iso.slice(0, 10)}T00:00:00`).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
  });
}

function longDate(iso: string): string {
  return utcDate(iso).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

function plural(n: number, one: string, many = `${one}s`) {
  return `${n.toLocaleString()} ${n === 1 ? one : many}`;
}

// ── Building blocks ──────────────────────────────────────────────────────────

export function Panel({
  title,
  description,
  action,
  children,
  className,
  bodyClassName,
}: {
  title: string;
  description?: string;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
}) {
  return (
    <section
      className={cn("flex h-full flex-col rounded-lg border border-border bg-card", className)}
    >
      <header className="flex items-start justify-between gap-3 px-4 pt-4">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold">{title}</h2>
          {description && <p className="mt-0.5 text-xs text-muted-foreground">{description}</p>}
        </div>
        {action}
      </header>
      <div className={cn("flex-1 p-4", bodyClassName)}>{children}</div>
    </section>
  );
}

function PeriodPicker({
  value,
  onChange,
}: {
  value: DashboardPeriod;
  onChange: (p: DashboardPeriod) => void;
}) {
  return (
    <div
      role="group"
      aria-label="Date range"
      className="inline-flex shrink-0 rounded-md border border-border p-0.5"
    >
      {PERIODS.map((p) => (
        <button
          key={p}
          type="button"
          aria-pressed={value === p}
          onClick={() => onChange(p)}
          className={cn(
            "rounded px-2 py-0.5 text-xs transition-colors",
            value === p
              ? "bg-accent font-medium text-foreground"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          {p}d
        </button>
      ))}
    </div>
  );
}

// ── Welcome ──────────────────────────────────────────────────────────────────

export function Welcome({ company, userName }: { company: string; userName?: string }) {
  const first = userName?.trim().split(/\s+/)[0];
  return (
    <header>
      <p className="text-xs font-medium text-muted-foreground">{company}</p>
      <h1 className="mt-1 text-xl font-semibold tracking-tight md:text-2xl">
        {first ? `Welcome back, ${first}` : "Welcome back"}
      </h1>
    </header>
  );
}

// ── Needs attention ──────────────────────────────────────────────────────────

export function AttentionStrip({ data }: { data: DashboardOverview }) {
  const { tickets, ai, attention } = data;
  const items = [
    {
      key: "overdue",
      count: tickets.overdue,
      label: "tickets past their SLA",
      to: "/tickets",
      Icon: Clock,
    },
    {
      key: "unassigned",
      count: tickets.unassigned,
      label: "open tickets unassigned",
      to: "/tickets",
      Icon: UserX,
    },
    {
      key: "approvals",
      count: ai.pending_approvals,
      label: "AI actions awaiting approval",
      to: "/tickets",
      Icon: Bot,
    },
    {
      key: "docs",
      count: attention.knowledge_failed,
      label: "documents failed to process",
      to: "/knowledge-base",
      Icon: FileText,
    },
    {
      key: "webhooks",
      count: attention.webhooks_disabled,
      label: "webhook endpoints disabled",
      to: "/integrations",
      Icon: Webhook,
    },
    {
      key: "deliveries",
      count: attention.webhook_deliveries_failed,
      label: "webhook deliveries failed",
      to: "/integrations",
      Icon: Webhook,
    },
    {
      key: "keys",
      count: attention.api_keys_expiring,
      label: "API keys expire within 7 days",
      to: "/api-keys",
      Icon: Key,
    },
  ].filter((i) => i.count > 0);
  if (items.length === 0) return null;

  return (
    <section
      aria-label="Needs attention"
      className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border border-border bg-card px-4 py-2.5"
    >
      <span className="flex items-center gap-1.5 text-xs font-medium">
        <AlertTriangle className="h-3.5 w-3.5 text-amber-500" aria-hidden="true" />
        Needs attention
      </span>
      {items.map(({ key, count, label, to, Icon }) => (
        <Link
          key={key}
          to={to}
          className="inline-flex items-center gap-1.5 text-xs text-muted-foreground hover:text-foreground"
        >
          <Icon className="h-3.5 w-3.5" aria-hidden="true" />
          <span className="font-semibold tabular-nums text-foreground">{count}</span>
          {label}
        </Link>
      ))}
    </section>
  );
}

// ── Company metrics ──────────────────────────────────────────────────────────

function Metric({
  label,
  Icon,
  tone,
  value,
  children,
  to,
}: {
  label: string;
  Icon: typeof Key;
  tone: Tone;
  value: ReactNode;
  children: ReactNode;
  to?: string;
}) {
  const body = (
    <>
      <div className="flex items-start justify-between gap-2">
        <span className="pt-1 text-xs text-muted-foreground">{label}</span>
        <IconTile Icon={Icon} tone={tone} />
      </div>
      <div className="mt-1 text-2xl font-semibold tabular-nums tracking-tight">{value}</div>
      <div className="mt-1 text-xs text-muted-foreground">{children}</div>
    </>
  );
  const cls = "block rounded-lg border border-border bg-card p-4";
  return to ? (
    <Link to={to} className={cn(cls, "transition-colors hover:border-input")}>
      {body}
    </Link>
  ) : (
    <div className={cls}>{body}</div>
  );
}

function StatusValue({ company }: { company: DashboardOverview["company"] }) {
  const suspended = company.status === "suspended";
  const label = suspended ? "Suspended" : company.closure_requested ? "Closing" : "Active";
  return (
    <span className="inline-flex items-center gap-2">
      <span
        className={cn(
          "h-2 w-2 rounded-full",
          suspended ? "bg-destructive" : company.closure_requested ? "bg-amber-500" : "bg-success",
        )}
        aria-hidden="true"
      />
      {label}
    </span>
  );
}

export function MetricCards({ data }: { data: DashboardOverview }) {
  const { company, usage, knowledge, team } = data;
  const change = usage.month_change;
  return (
    <section aria-label="Company metrics" className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <Metric
        label="Company status"
        Icon={Building2}
        tone={
          company.status === "suspended"
            ? "danger"
            : company.closure_requested
              ? "warning"
              : "company"
        }
        value={<StatusValue company={company} />}
      >
        {company.status === "suspended" && company.suspended_at
          ? `Since ${longDate(company.suspended_at)}`
          : company.active_since
            ? `Since ${longDate(company.active_since)}`
            : "—"}
      </Metric>
      <Metric
        label="API requests this month"
        Icon={Zap}
        tone="api"
        value={usage.month_requests.toLocaleString()}
        to="/usage"
      >
        {change === null ? (
          "No data for last month"
        ) : (
          <span>
            <span className="text-foreground">
              {change > 0 ? "+" : change < 0 ? "−" : ""}
              {Math.abs(Math.round(change * 100))}%
            </span>{" "}
            vs last month
          </span>
        )}
      </Metric>
      <Metric
        label="Knowledge documents"
        Icon={BookOpen}
        tone="knowledge"
        value={knowledge.total.toLocaleString()}
        to="/knowledge-base"
      >
        {knowledge.total === 0
          ? "None uploaded yet"
          : knowledge.processing || knowledge.failed
            ? [
                knowledge.processing ? `${knowledge.processing} processing` : null,
                knowledge.failed ? `${knowledge.failed} failed` : null,
              ]
                .filter(Boolean)
                .join(" · ")
            : "All processed"}
      </Metric>
      <Metric
        label="Team members"
        Icon={Users}
        tone="team"
        value={team.members.toLocaleString()}
        to="/team"
      >
        {team.pending_invitations
          ? plural(team.pending_invitations, "pending invitation")
          : "No pending invitations"}
        {team.limit !== null && ` · ${team.used}/${team.limit} seats`}
      </Metric>
    </section>
  );
}

// ── Get started ──────────────────────────────────────────────────────────────

type Step = { title: string; to: string; action: string; done: boolean };

function onboardingSteps(o: DashboardOverview["onboarding"]): Step[] {
  return [
    {
      title: "Set up an API key",
      to: "/api-keys",
      action: "Create key",
      done: o.api_key,
    },
    {
      title: "Upload knowledge",
      to: "/knowledge-base",
      action: "Upload",
      done: o.knowledge_uploaded,
    },
    o.ai_enabled
      ? {
          title: "Configure RAG",
          to: "/knowledge-base",
          action: "View documents",
          done: o.rag_ready,
        }
      : {
          title: "Configure RAG",
          to: "/settings",
          action: "Turn on AI",
          done: false,
        },
    {
      title: "Start using the API",
      to: "/usage",
      action: "View activity",
      done: o.first_request,
    },
  ];
}

export function GetStarted({ onboarding }: { onboarding: DashboardOverview["onboarding"] }) {
  const steps = onboardingSteps(onboarding);
  const done = steps.filter((s) => s.done).length;
  const next = steps.findIndex((s) => !s.done);

  return (
    <Panel
      title="Get started"
      description={done === steps.length ? "Complete" : `${done} of ${steps.length} complete`}
      action={
        <div
          className="mt-1.5 h-1 w-24 overflow-hidden rounded-full bg-muted"
          role="progressbar"
          aria-label="Setup progress"
          aria-valuemin={0}
          aria-valuemax={steps.length}
          aria-valuenow={done}
        >
          <div
            className="h-full bg-foreground/70"
            style={{ width: `${(done / steps.length) * 100}%` }}
          />
        </div>
      }
    >
      <ol className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-4">
        {steps.map((s, i) => (
          <li key={s.title}>
            <Link
              to={s.to}
              className={cn(
                "flex h-full flex-col rounded-md border p-3 transition-colors",
                i === next ? "border-primary/60" : "border-border",
                s.done && "bg-background/40",
                "hover:border-input hover:bg-accent/40",
              )}
            >
              <div className="flex items-center gap-2">
                <span
                  className={cn(
                    "flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[11px] font-medium",
                    s.done
                      ? "bg-success/15 text-success"
                      : "border border-input text-muted-foreground",
                  )}
                  aria-hidden="true"
                >
                  {s.done ? <Check className="h-3 w-3" /> : i + 1}
                </span>
                <span className={cn("text-sm font-medium", s.done && "text-muted-foreground")}>
                  {s.title}
                </span>
                <span className="sr-only">{s.done ? "(done)" : "(to do)"}</span>
              </div>
              <span
                className={cn(
                  "mt-3 inline-flex items-center gap-1 text-xs",
                  s.done ? "text-muted-foreground" : "font-medium text-foreground",
                )}
              >
                {s.done ? "Done" : s.action}
                {!s.done && <ArrowRight className="h-3 w-3" aria-hidden="true" />}
              </span>
            </Link>
          </li>
        ))}
      </ol>
    </Panel>
  );
}

// ── Quick actions ────────────────────────────────────────────────────────────

const QUICK_ACTIONS: { label: string; to: string; Icon: typeof Key; tone: Tone }[] = [
  { label: "Manage API keys", to: "/api-keys", Icon: Key, tone: "api" },
  { label: "Upload documents", to: "/knowledge-base", Icon: Upload, tone: "knowledge" },
  { label: "Invite team", to: "/team", Icon: UserPlus, tone: "team" },
  { label: "View usage", to: "/usage", Icon: BarChart3, tone: "search" },
];

export function QuickActions() {
  return (
    <Panel title="Quick actions" bodyClassName="px-2 pb-2 pt-2">
      <ul>
        {QUICK_ACTIONS.map(({ label, to, Icon, tone }) => (
          <li key={to + label}>
            <Link
              to={to}
              className="flex items-center gap-2.5 rounded-md px-2 py-1.5 text-sm hover:bg-accent"
            >
              <IconTile Icon={Icon} tone={tone} size="sm" />
              <span className="flex-1">{label}</span>
              <ChevronRight className="h-3.5 w-3.5 text-muted-foreground" aria-hidden="true" />
            </Link>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

// ── Usage overview ───────────────────────────────────────────────────────────

type Point = { day: string; requests: number; label: string };

/** Daily up to a month; weekly buckets ending today beyond, so bars stay readable. */
function toBuckets(daily: DashboardOverview["usage"]["daily"]): {
  points: Point[];
  weekly: boolean;
} {
  if (daily.length <= 31)
    return { points: daily.map((p) => ({ ...p, label: shortDay(p.day) })), weekly: false };
  const points: Point[] = [];
  for (let end = daily.length; end > 0; end -= 7) {
    const slice = daily.slice(Math.max(0, end - 7), end);
    points.unshift({
      day: slice[0].day,
      label: `Week of ${shortDay(slice[0].day)}`,
      requests: slice.reduce((n, p) => n + p.requests, 0),
    });
  }
  return { points, weekly: true };
}

function UsageTooltip({ active, payload }: { active?: boolean; payload?: { payload: Point }[] }) {
  if (!active || !payload?.length) return null;
  const p = payload[0].payload;
  return (
    <div className="rounded-md border border-border bg-popover px-2.5 py-1.5 text-xs shadow-md">
      <div className="text-muted-foreground">{p.label}</div>
      <div className="font-medium tabular-nums">{plural(p.requests, "request")}</div>
    </div>
  );
}

export function UsageOverview({
  data,
  days,
  onDaysChange,
}: {
  data: DashboardOverview;
  days: DashboardPeriod;
  onDaysChange: (d: DashboardPeriod) => void;
}) {
  const [asTable, setAsTable] = useState(false);
  const { usage, api } = data;
  const { points, weekly } = toBuckets(usage.daily);

  return (
    <Panel title="API requests" action={<PeriodPicker value={days} onChange={onDaysChange} />}>
      <div className="flex items-end justify-between gap-3">
        <div className="text-2xl font-semibold tabular-nums tracking-tight">
          {usage.requests.toLocaleString()}
        </div>
        {usage.requests > 0 && (
          <button
            type="button"
            onClick={() => setAsTable((v) => !v)}
            aria-pressed={asTable}
            className="text-xs text-muted-foreground hover:text-foreground"
          >
            {asTable ? "Show chart" : "Show table"}
          </button>
        )}
      </div>

      {usage.requests === 0 ? (
        <div className="flex h-48 flex-col items-center justify-center gap-1 text-center">
          <p className="text-sm text-muted-foreground">No API requests in the last {days} days.</p>
          {!data.onboarding.api_key && (
            <Link to="/api-keys" className="text-xs text-primary hover:underline">
              Create an API key
            </Link>
          )}
        </div>
      ) : asTable ? (
        <div className="mt-3 max-h-48 overflow-auto">
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-card text-xs text-muted-foreground">
              <tr>
                <th className="py-1 text-left font-medium">{weekly ? "Week" : "Day"}</th>
                <th className="py-1 text-right font-medium">Requests</th>
              </tr>
            </thead>
            <tbody className="tabular-nums">
              {[...points].reverse().map((p) => (
                <tr key={p.day} className="border-t border-border">
                  <td className="py-1">{p.label}</td>
                  <td className="py-1 text-right">{p.requests.toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="mt-3 h-48">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart
              data={points}
              margin={{ top: 4, right: 0, bottom: 0, left: -20 }}
              barCategoryGap="15%"
            >
              <CartesianGrid stroke="var(--border)" vertical={false} />
              <XAxis
                dataKey="day"
                tickFormatter={shortDay}
                tick={{ fontSize: 11, fill: "var(--muted-foreground)" }}
                tickLine={false}
                axisLine={{ stroke: "var(--border)" }}
                minTickGap={28}
                interval="preserveStartEnd"
              />
              <YAxis
                allowDecimals={false}
                domain={[0, (max: number) => Math.max(1, max)]}
                tick={{ fontSize: 11, fill: "var(--muted-foreground)" }}
                tickLine={false}
                axisLine={false}
                width={44}
              />
              <Tooltip
                content={<UsageTooltip />}
                cursor={{ fill: "var(--muted-foreground)", fillOpacity: 0.08 }}
              />
              <Bar
                dataKey="requests"
                fill={SERIES}
                radius={[3, 3, 0, 0]}
                maxBarSize={18}
                isAnimationActive={false}
              />
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}

      {api && (
        <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 border-t border-border pt-3 text-xs text-muted-foreground">
          <span>
            Error rate{" "}
            <span className="tabular-nums text-foreground">
              {api.error_rate === null ? "—" : `${(api.error_rate * 100).toFixed(1)}%`}
            </span>
          </span>
          <span>
            Avg latency{" "}
            <span className="tabular-nums text-foreground">
              {api.avg_latency_ms === null ? "—" : `${api.avg_latency_ms} ms`}
            </span>
          </span>
        </div>
      )}
    </Panel>
  );
}

// ── Top features ─────────────────────────────────────────────────────────────

export function TopFeatures({ data }: { data: DashboardOverview }) {
  const rows = data.usage.features.filter((f) => f.key !== "other" || f.requests > 0);
  const total = rows.reduce((n, f) => n + f.requests, 0);
  const max = Math.max(1, ...rows.map((f) => f.requests));
  const sorted = [...rows].sort((a, b) => b.requests - a.requests);

  return (
    <Panel title="Top features">
      {total === 0 ? (
        <p className="flex h-40 items-center justify-center text-center text-sm text-muted-foreground">
          No API requests yet.
        </p>
      ) : (
        <ul className="space-y-3">
          {sorted.map((f) => (
            <li key={f.key}>
              <div className="flex items-baseline justify-between text-sm">
                <span className={cn(f.requests === 0 && "text-muted-foreground")}>{f.label}</span>
                <span className="tabular-nums">
                  {f.requests.toLocaleString()}
                  <span className="ml-1.5 text-xs text-muted-foreground">
                    {Math.round((f.requests / total) * 100)}%
                  </span>
                </span>
              </div>
              <div className="mt-1 h-1.5 rounded-full bg-muted" aria-hidden="true">
                <div
                  className="h-full rounded-full"
                  style={{ width: `${(f.requests / max) * 100}%`, background: SERIES }}
                />
              </div>
            </li>
          ))}
        </ul>
      )}
      <div className="mt-4 flex items-center justify-between border-t border-border pt-3 text-sm">
        <span className="text-muted-foreground">AI responses generated</span>
        <span className="tabular-nums">{data.ai.completed.toLocaleString()}</span>
      </div>
    </Panel>
  );
}

// ── Recent activity ──────────────────────────────────────────────────────────

const ACTIVITY_ICONS: Record<string, [typeof Key, Tone]> = {
  "api_key.created": [Key, "api"],
  "api_key.rotated": [Key, "api"],
  "api_key.revoked": [Key, "api"],
  "invitation.created": [UserPlus, "team"],
  "invitation.accepted": [Users, "team"],
  "member.role_changed": [Users, "team"],
  "member.removed": [Users, "team"],
  "knowledge.document_deleted": [FileText, "knowledge"],
  "document.uploaded": [Upload, "knowledge"],
  "document.processed": [FileText, "knowledge"],
  "document.failed": [XCircle, "danger"],
  ticket_created: [Ticket, "tickets"],
  ticket_escalated: [Ticket, "warning"],
};

function ActivityRow({ item }: { item: ActivityItem }) {
  const [Icon, tone] = ACTIVITY_ICONS[item.kind] ?? [FileText, "knowledge"];
  const content = (
    <>
      <span className="mt-0.5">
        <IconTile Icon={Icon} tone={tone} size="sm" />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline justify-between gap-2">
          <span className="truncate text-sm">{item.title}</span>
          <time dateTime={item.created_at} className="shrink-0 text-[11px] text-muted-foreground">
            {formatDistanceToNow(utcDate(item.created_at), { addSuffix: true })}
          </time>
        </div>
        {(item.detail || item.actor) && (
          <div className="truncate text-xs text-muted-foreground">
            {item.detail}
            {item.detail && item.actor && " · "}
            {item.actor && `by ${item.actor}`}
          </div>
        )}
      </div>
    </>
  );
  const cls = "flex gap-2.5 rounded-md px-2 py-2";
  return item.link ? (
    <Link to={item.link} className={cn(cls, "hover:bg-accent")}>
      {content}
    </Link>
  ) : (
    <div className={cls}>{content}</div>
  );
}

export function RecentActivity({ items }: { items: ActivityItem[] }) {
  return (
    <Panel title="Recent activity" bodyClassName="px-2 pb-2 pt-2">
      {items.length === 0 ? (
        <p className="px-2 py-8 text-center text-sm text-muted-foreground">
          Activity from your team will show up here.
        </p>
      ) : (
        <ul>
          {items.map((i) => (
            <li key={i.id}>
              <ActivityRow item={i} />
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

// ── RelayAI workflow ─────────────────────────────────────────────────────────

type StageState = "done" | "processing" | "failed" | "idle";

type Stage = { name: string; detail: string; Icon: typeof Key; state: StageState };

/** Each stage's state comes from real counts only; nothing is shown as running unless it is. */
function stages(w: DashboardOverview["workflow"], days: number): Stage[] {
  const ingested = Math.max(0, w.documents - w.processing - w.failed);
  const recent = (n: number, one: string, many?: string) => `${plural(n, one, many)} · ${days}d`;
  return [
    {
      name: "Your Documents",
      Icon: FileText,
      state: w.documents ? "done" : "idle",
      detail: plural(w.documents, "document"),
    },
    {
      name: "Ingestion & Chunking",
      Icon: Cog,
      state: w.failed ? "failed" : w.processing ? "processing" : ingested ? "done" : "idle",
      detail: w.failed
        ? `${w.failed} failed`
        : w.processing
          ? `${w.processing} in progress`
          : `${ingested.toLocaleString()} processed`,
    },
    {
      name: "Embedding (Gemini)",
      Icon: Network,
      state: w.chunks ? "done" : w.processing ? "processing" : "idle",
      detail: plural(w.chunks, "chunk"),
    },
    {
      name: "RAG Search (Qdrant)",
      Icon: Search,
      state: w.searches || w.chunks ? "done" : "idle",
      detail: recent(w.searches, "search", "searches"),
    },
    {
      name: "AI Agent (LangGraph)",
      Icon: Bot,
      state: w.ai_running ? "processing" : w.ai_failed ? "failed" : w.ai_runs ? "done" : "idle",
      detail: w.ai_running
        ? `${w.ai_running} running`
        : w.ai_failed
          ? `${w.ai_failed} failed`
          : recent(w.ai_runs, "run"),
    },
    {
      name: "Smart Response",
      Icon: MessageSquareCheck,
      state: w.responses ? "done" : "idle",
      detail: recent(w.responses, "response"),
    },
  ];
}

const STATE_LABEL: Record<StageState, string> = {
  done: "complete",
  processing: "processing",
  failed: "needs attention",
  idle: "not started",
};

/** Small mark on the node's corner: green check, accent dot, red cross, or a hollow ring. */
function StageMark({ state }: { state: StageState }) {
  const base =
    "absolute -right-1.5 -top-1.5 flex h-3.5 w-3.5 items-center justify-center rounded-full ring-2 ring-card";
  if (state === "done")
    return (
      <span className={cn(base, "bg-success text-background")} aria-hidden="true">
        <Check className="h-2.5 w-2.5" strokeWidth={3} />
      </span>
    );
  if (state === "failed")
    return (
      <span className={cn(base, "bg-destructive text-background")} aria-hidden="true">
        <XCircle className="h-2.5 w-2.5" strokeWidth={3} />
      </span>
    );
  if (state === "processing")
    return (
      <span className={cn(base, "bg-card")} aria-hidden="true">
        <span className="h-2 w-2 rounded-full bg-primary" />
      </span>
    );
  return <span className={cn(base, "border border-input bg-card")} aria-hidden="true" />;
}

function StageNode({ stage }: { stage: Stage }) {
  const { Icon } = stage;
  return (
    <div
      className={cn(
        "relative flex flex-1 items-center gap-2 rounded-sm border bg-background px-2.5 py-2.5",
        stage.state === "failed" ? "border-destructive/50" : "border-border",
      )}
    >
      <Icon
        className="h-4 w-4 shrink-0 text-muted-foreground"
        strokeWidth={1.75}
        aria-hidden="true"
      />
      <div className="min-w-0">
        <div className="whitespace-nowrap text-xs font-medium">{stage.name}</div>
        <div className="whitespace-nowrap text-[11px] text-muted-foreground">{stage.detail}</div>
      </div>
      <StageMark state={stage.state} />
      <span className="sr-only">({STATE_LABEL[stage.state]})</span>
    </div>
  );
}

/** Thin arrow; tinted with the accent when it leads into a stage that is working right now. */
function Connector({ active }: { active: boolean }) {
  return (
    <svg
      viewBox="0 0 16 8"
      className={cn("h-2 w-4 shrink-0", active ? "text-primary" : "text-muted-foreground/45")}
      aria-hidden="true"
    >
      <path d="M0 4h15" stroke="currentColor" strokeWidth="1" />
      <path d="M12 1l3 3-3 3" fill="none" stroke="currentColor" strokeWidth="1" />
    </svg>
  );
}

export function Workflow({ data, days }: { data: DashboardOverview; days: DashboardPeriod }) {
  const list = stages(data.workflow, days);
  return (
    <Panel
      title="RelayAI Workflow"
      description="From your company's knowledge to intelligent responses — powered by RelayAI."
    >
      {/* One row; scrolls sideways on narrow screens instead of squeezing the nodes. */}
      <div className="-mx-4 overflow-x-auto px-4 pb-1 pt-1.5">
        <ol className="flex min-w-max items-center gap-1">
          {list.map((stage, i) => (
            <Fragment key={stage.name}>
              {i > 0 && (
                <li aria-hidden="true" className="flex shrink-0">
                  <Connector active={stage.state === "processing"} />
                </li>
              )}
              {/* Equal widths (basis-0), never narrower than the node's own content. */}
              <li className="flex flex-1 basis-0">
                <StageNode stage={stage} />
              </li>
            </Fragment>
          ))}
        </ol>
      </div>
    </Panel>
  );
}
