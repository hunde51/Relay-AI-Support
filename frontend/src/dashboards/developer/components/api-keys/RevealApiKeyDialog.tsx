import { useState } from "react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Copy, Eye, EyeOff, CheckCircle2 } from "lucide-react";
import { toast } from "sonner";

interface RevealApiKeyDialogProps {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  apiKey: string;
  keyName: string;
  /** Hands the secret to the page's API console (kept in memory only). */
  onUseInConsole?: (apiKey: string) => void;
}

export function RevealApiKeyDialog({
  open,
  onOpenChange,
  apiKey,
  keyName,
  onUseInConsole,
}: RevealApiKeyDialogProps) {
  const [visible, setVisible] = useState(false);
  const [copied, setCopied] = useState(false);

  function copyKey() {
    navigator.clipboard.writeText(apiKey).then(() => {
      setCopied(true);
      toast.success("API key copied to clipboard");
      setTimeout(() => setCopied(false), 2000);
    });
  }

  return (
    <Dialog open={open} onOpenChange={(v) => { if (!v) setVisible(false); onOpenChange(v); }}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Save your API key</DialogTitle>
          <DialogDescription>
            <strong className="text-foreground">{keyName}</strong> is shown only once. Copy it now.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          <div className="relative">
            <Input
              readOnly
              type={visible ? "text" : "password"}
              value={apiKey}
              className="font-mono text-xs pr-20"
            />
            <div className="absolute right-2 top-1/2 -translate-y-1/2 flex gap-1">
              <Button
                type="button"
                size="icon"
                variant="ghost"
                className="h-7 w-7"
                onClick={() => setVisible(!visible)}
                aria-label={visible ? "Hide key" : "Show key"}
              >
                {visible ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
              </Button>
              <Button
                type="button"
                size="icon"
                variant="ghost"
                className="h-7 w-7"
                onClick={copyKey}
                aria-label="Copy key"
              >
                {copied ? (
                  <CheckCircle2 className="h-3.5 w-3.5 text-green-600" />
                ) : (
                  <Copy className="h-3.5 w-3.5" />
                )}
              </Button>
            </div>
          </div>

          <div className="rounded-md bg-muted p-3 text-xs font-mono text-muted-foreground leading-relaxed">
            <span className="text-foreground">X-API-Key: </span>
            {visible ? apiKey : "••••••••••••••••••••••••"}
          </div>
        </div>

        <div className="flex justify-end gap-2">
          {onUseInConsole && (
            <Button
              variant="outline"
              onClick={() => {
                onUseInConsole(apiKey);
                setVisible(false);
                onOpenChange(false);
              }}
            >
              Try it in the API console
            </Button>
          )}
          <Button onClick={() => { setVisible(false); onOpenChange(false); }}>
            I've saved it
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
