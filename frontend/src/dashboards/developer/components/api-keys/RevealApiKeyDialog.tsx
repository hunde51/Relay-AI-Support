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
}

export function RevealApiKeyDialog({
  open,
  onOpenChange,
  apiKey,
  keyName,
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
      {/* min-w-0 below: the dialog is a grid, and a long unbroken key would otherwise widen its column. */}
      <DialogContent className="max-w-[calc(100vw-2rem)] sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Save your API key</DialogTitle>
          <DialogDescription>
            <strong className="text-foreground">{keyName}</strong> is shown only once. Copy it now.
          </DialogDescription>
        </DialogHeader>

        <div className="min-w-0 space-y-3">
          <div className="relative min-w-0">
            <Input
              readOnly
              type={visible ? "text" : "password"}
              value={apiKey}
              aria-label="API key"
              spellCheck={false}
              className="min-w-0 text-ellipsis pr-[4.75rem] font-mono text-xs md:text-xs"
            />
            <div className="absolute right-1 top-1/2 flex -translate-y-1/2 gap-0.5 rounded-md bg-background">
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

          <div className="min-w-0 break-all rounded-md bg-muted p-3 font-mono text-xs leading-relaxed text-muted-foreground">
            <span className="text-foreground">X-API-Key: </span>
            {visible ? apiKey : "••••••••••••••••••••••••"}
          </div>
        </div>

        <div className="flex justify-end gap-2">
          <Button onClick={() => { setVisible(false); onOpenChange(false); }}>
            I've saved it
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
