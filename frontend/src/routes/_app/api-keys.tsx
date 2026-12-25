import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useApiKeys } from "@/lib/queries";
import { ApiKeyTable } from "@/dashboards/developer/components/api-keys/ApiKeyTable";
import { CreateApiKeyDialog } from "@/dashboards/developer/components/api-keys/CreateApiKeyDialog";
import { RevealApiKeyDialog } from "@/dashboards/developer/components/api-keys/RevealApiKeyDialog";
import { ApiGuide } from "@/dashboards/developer/components/api-keys/ApiGuide";
import { keyStatus } from "@/dashboards/developer/components/api-keys/ApiKeyTable";

export const Route = createFileRoute("/_app/api-keys")({
  head: () => ({
    meta: [
      { title: "API Keys — RelayAI" },
      { name: "description", content: "Manage RelayAI API keys." },
    ],
  }),
  component: ApiKeysPage,
});

function ApiKeysPage() {
  const { data: apiKeys = [], isLoading } = useApiKeys();
  const [createOpen, setCreateOpen] = useState(false);
  const [revealData, setRevealData] = useState<{ key: string; name: string } | null>(null);
  // The API console's key: in memory for this tab only, never stored.
  const [consoleKey, setConsoleKey] = useState("");

  function handleCreated(key: string, name: string) {
    setRevealData({ key, name });
  }

  return (
    <div className="mx-auto max-w-[1680px] space-y-4 px-3 py-4 md:px-4 md:py-5 xl:px-5">
      <header className="flex items-center justify-between gap-3">
        <h1 className="text-xl font-semibold tracking-tight md:text-2xl">API Keys</h1>
        <Button onClick={() => setCreateOpen(true)} size="sm" className="shrink-0">
          <Plus className="h-4 w-4 mr-1.5" />
          Create key
        </Button>
      </header>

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

      <ApiGuide
        apiKey={consoleKey}
        onApiKeyChange={setConsoleKey}
        onCreateKey={() => setCreateOpen(true)}
        activeKeys={apiKeys.filter((k) => keyStatus(k) === "active").length}
      />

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
          onUseInConsole={(key) => {
            setConsoleKey(key);
            document.getElementById("api-guide")?.scrollIntoView({ behavior: "smooth" });
          }}
        />
      )}
    </div>
  );
}
