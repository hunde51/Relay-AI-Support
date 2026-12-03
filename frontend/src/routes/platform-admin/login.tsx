import { createFileRoute, useNavigate, redirect } from "@tanstack/react-router";
import { useState } from "react";
import { Shield } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { adminApi, getAdminErrorMessage } from "@/lib/api/adminClient";

export const Route = createFileRoute("/platform-admin/login")({
  head: () => ({ meta: [{ title: "Platform Admin Login — RelayAI" }] }),
  beforeLoad: () => {
    // Already authenticated — go straight to the dashboard
    if (typeof window !== "undefined" && localStorage.getItem("PLATFORM_ADMIN_TOKEN")) {
      throw redirect({ to: "/platform-admin/" });
    }
  },
  component: AdminLoginPage,
});

function AdminLoginPage() {
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const res = await adminApi.login(email, password);
      localStorage.setItem("PLATFORM_ADMIN_TOKEN", res.access_token);
      localStorage.setItem("PLATFORM_ADMIN_ID", res.admin_id);
      localStorage.setItem("PLATFORM_ADMIN_NAME", res.name);
      navigate({ to: "/platform-admin/" });
    } catch (err) {
      setError(getAdminErrorMessage(err, "Invalid email or password."));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-background px-4">
      <div className="w-full max-w-sm space-y-6">
        {/* Header */}
        <div className="text-center space-y-2">
          <div className="inline-flex h-12 w-12 items-center justify-center rounded-xl bg-destructive/10 text-destructive mx-auto">
            <Shield className="h-6 w-6" />
          </div>
          <h1 className="text-xl font-semibold">Platform Admin</h1>
          <p className="text-sm text-muted-foreground">RelayAI operator access only</p>
        </div>

        {/* Form */}
        <form onSubmit={handleSubmit} className="rounded-xl border border-border bg-card p-6 space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="admin-email">Email</Label>
            <Input
              id="admin-email"
              type="email"
              autoComplete="username"
              placeholder="operator@relayai.io"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
              disabled={loading}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="admin-password">Password</Label>
            <Input
              id="admin-password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              disabled={loading}
            />
          </div>

          {error && (
            <p className="text-sm text-destructive rounded-md bg-destructive/10 px-3 py-2">
              {error}
            </p>
          )}

          <Button type="submit" className="w-full" disabled={loading}>
            {loading ? "Signing in…" : "Sign in"}
          </Button>
        </form>

        <p className="text-center text-xs text-muted-foreground">
          This portal is for RelayAI platform operators only.{" "}
          <a href="/login" className="underline hover:text-foreground">
            Customer developer accounts →
          </a>
        </p>
      </div>
    </div>
  );
}
