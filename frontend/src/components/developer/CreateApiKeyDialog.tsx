import { useState } from "react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { toast } from "sonner";
import { useCreateApiKey } from "@/lib/queries";
import { getApiErrorMessage } from "@/lib/api/client";

const AVAILABLE_SCOPES = [
  { value: "tickets:read",   label: "tickets:read" },
  { value: "tickets:write",  label: "tickets:write" },
  { value: "knowledge:read", label: "knowledge:read" },
  { value: "knowledge:write",label: "knowledge:write" },
];

interface CreateApiKeyDialogProps {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  /** Called with the newly created full key so the parent can show RevealApiKeyDialog */
  onCreated: (key: string, name: string) => void;
}

export function CreateApiKeyDialog({ open, onOpenChange, onCreated }: CreateApiKeyDialogProps) {
  const [name, setName] = useState("");
  const [environment, setEnvironment] = useState("production");
  const [description, setDescription] = useState("");
  const [expiresInDays, setExpiresInDays] = useState("");
  const [selectedScopes, setSelectedScopes] = useState<string[]>(["tickets:read"]);
  const create = useCreateApiKey();

  function toggleScope(scope: string) {
    setSelectedScopes((prev) =>
      prev.includes(scope) ? prev.filter((s) => s !== scope) : [...prev, scope]
    );
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    try {
      const result = await create.mutateAsync({
        name: name.trim(),
        environment,
        description: description.trim() || undefined,
        scopes: selectedScopes,
        expires_in_days: expiresInDays ? parseInt(expiresInDays, 10) : undefined,
      });
      onCreated(result.key, result.name);
      onOpenChange(false);
      setName("");
      setDescription("");
      setExpiresInDays("");
      setSelectedScopes(["tickets:read"]);
      setEnvironment("production");
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Create API key</DialogTitle>
          <DialogDescription>
            Use this key in your server-side backend only. Never embed it in browser or mobile code.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="key-name">Name</Label>
            <Input
              id="key-name"
              placeholder="e.g. Production backend"
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
              maxLength={120}
            />
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="key-env">Environment</Label>
            <Select value={environment} onValueChange={setEnvironment}>
              <SelectTrigger id="key-env">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="production">Production</SelectItem>
                <SelectItem value="test">Test</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="key-desc">Description <span className="text-muted-foreground">(optional)</span></Label>
            <Input
              id="key-desc"
              placeholder="What is this key used for?"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              maxLength={300}
            />
          </div>

          <div className="space-y-2">
            <Label>Scopes</Label>
            <div className="grid grid-cols-2 gap-2">
              {AVAILABLE_SCOPES.map((s) => (
                <label key={s.value} className="flex items-center gap-2 text-sm cursor-pointer">
                  <input
                    type="checkbox"
                    className="rounded border-border"
                    checked={selectedScopes.includes(s.value)}
                    onChange={() => toggleScope(s.value)}
                  />
                  <code className="text-xs">{s.label}</code>
                </label>
              ))}
            </div>
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="key-expiry">Expires in days <span className="text-muted-foreground">(optional)</span></Label>
            <Input
              id="key-expiry"
              type="number"
              min={1}
              max={3650}
              placeholder="e.g. 365"
              value={expiresInDays}
              onChange={(e) => setExpiresInDays(e.target.value)}
            />
          </div>

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={create.isPending || !name.trim()}>
              {create.isPending ? "Creating…" : "Create key"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
