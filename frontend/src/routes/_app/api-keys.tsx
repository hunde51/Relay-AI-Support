import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { Key, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useApiKeys } from "@/lib/queries";
import { ApiKeyTable } from "@/dashboards/developer/components/api-keys/ApiKeyTable";
import { CreateApiKeyDialog } from "@/dashboards/developer/components/api-keys/CreateApiKeyDialog";
import { RevealApiKeyDialog } from "@/dashboards/developer/components/api-keys/RevealApiKeyDialog";

export const Route = createFileRoute("/_app/api-keys")({
  head: () => ({
    meta: [
      { title: "API Keys — RelayAI" },
      { name: "description", content: "Create and manage scoped API keys for your RelayAI integration." },
    ],
  }),
  component: ApiKeysPage,
});

function ApiKeysPage() {
  const { data: apiKeys = [], isLoading } = useApiKeys();
  const [createOpen, setCreateOpen] = useState(false);
  const [revealData, setRevealData] = useState<{ key: string; name: string } | null>(null);

  function handleCreated(key: string, name: string) {
    setRevealData({ key, name });
  }

  return (
    <div className="px-3 md:px-8 py-4 md:py-8 space-y-6 max-w-5xl mx-auto">
      <header className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          <h1 className="text-xl md:text-2xl font-semibold tracking-tight flex items-center gap-2">
            <Key className="h-5 w-5 text-muted-foreground" />
            API Keys
          </h1>
          <p className="text-sm text-muted-foreground mt-1">
            Scoped keys for authenticating your server-side API requests.
          </p>
        </div>
        <Button onClick={() => setCreateOpen(true)} size="sm" className="shrink-0">
          <Plus className="h-4 w-4 mr-1.5" />
          Create key
        </Button>
      </header>

      <div className="rounded-xl border border-border bg-card p-4 text-sm space-y-1.5">
        <p className="font-medium">Security notice</p>
        <p className="text-muted-foreground text-xs leading-relaxed">
          API keys grant access to your company's RelayAI resources. Use them only in your server-side
          backend — never in browser JavaScript, mobile app bundles, or public repositories. Secrets are
          shown exactly once at creation and cannot be retrieved again.
        </p>
      </div>

      <section>
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-sm font-semibold">
            {isLoading ? "Keys" : `${apiKeys.length} key${apiKeys.length !== 1 ? "s" : ""}`}
          </h2>
        </div>
        <ApiKeyTable
          keys={apiKeys}
          loading={isLoading}
          onRevealRotated={(key, name) => setRevealData({ key, name })}
        />
      </section>

      <section className="rounded-xl border border-border bg-card p-5 space-y-3">
        <h2 className="text-sm font-semibold">Using your key</h2>
        <p className="text-xs text-muted-foreground">Pass the key in the <code className="bg-muted rounded px-1">X-API-Key</code> header on every request from your backend.</p>
        <pre className="text-xs bg-muted rounded-lg p-3 overflow-x-auto leading-relaxed">
{`# Example with curl
curl -X POST https://api.relayai.dev/v1/tickets \\
  -H "X-API-Key: $RELAYAI_API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"title": "Login issue", "message": "Cannot sign in", "priority": "high"}'`}
        </pre>
        <p className="text-xs text-muted-foreground">
          Store the key in an environment variable (<code className="bg-muted rounded px-1">RELAYAI_API_KEY</code>), not in source code.
        </p>
      </section>

      <CreateApiKeyDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        onCreated={handleCreated}
      />

      {revealData && (
        <RevealApiKeyDialog
          open={Boolean(revealData)}
          onOpenChange={(v) => !v && setRevealData(null)}
          apiKey={revealData.key}
          keyName={revealData.name}
        />
      )}
    </div>
  );
}
