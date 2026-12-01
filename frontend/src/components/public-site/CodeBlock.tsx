import { useState, type ReactNode } from "react";
import { Check, Copy } from "lucide-react";
import { cn } from "@/lib/utils";

type CodeBlockProps = {
  code: string;
  language?: "bash" | "python" | "javascript" | "json" | "http";
  title?: string;
  className?: string;
};

type TokenKind = "plain" | "comment" | "string" | "keyword" | "number" | "punctuation";

const KEYWORDS = new Set([
  "import",
  "from",
  "const",
  "let",
  "await",
  "async",
  "return",
  "def",
  "True",
  "False",
  "true",
  "false",
  "null",
  "None",
  "curl",
  "POST",
  "GET",
  "PATCH",
  "DELETE",
]);

function tokenizeLine(line: string, language: CodeBlockProps["language"]): Array<{ text: string; kind: TokenKind }> {
  const trimmed = line.trimStart();
  if (
    (language === "python" || language === "bash") &&
    trimmed.startsWith("#")
  ) {
    return [{ text: line, kind: "comment" }];
  }
  if ((language === "javascript" || language === "http") && trimmed.startsWith("//")) {
    return [{ text: line, kind: "comment" }];
  }

  const tokens: Array<{ text: string; kind: TokenKind }> = [];
  const pattern = /("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b|[{}[\]():,])|(\s+|.)/g;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(line)) !== null) {
    const seg = match[0];
    if (seg.startsWith('"') || seg.startsWith("'")) {
      tokens.push({ text: seg, kind: "string" });
    } else if (/^\d+(?:\.\d+)?$/.test(seg)) {
      tokens.push({ text: seg, kind: "number" });
    } else if (KEYWORDS.has(seg)) {
      tokens.push({ text: seg, kind: "keyword" });
    } else if (/^[{}[\]():,]$/.test(seg)) {
      tokens.push({ text: seg, kind: "punctuation" });
    } else {
      tokens.push({ text: seg, kind: "plain" });
    }
  }
  return tokens;
}

const TOKEN_CLASSES: Record<TokenKind, string> = {
  plain: "text-[#EAE7E0]",
  comment: "text-[#8A857C] italic",
  string: "text-[#A7D7B8]",
  keyword: "text-[#F09A89]",
  number: "text-[#E6C78A]",
  punctuation: "text-[#9C978E]",
};

export function CodeBlock({ code, language = "bash", title, className }: CodeBlockProps) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // ignore clipboard restrictions
    }
  };

  const lines = code.split("\n");

  return (
    <div
      className={cn(
        "rounded-lg border border-[#2B2B2B] bg-[#171717] text-[#EAE7E0] overflow-hidden",
        className,
      )}
    >
      <div className="flex items-center justify-between border-b border-[#262626] px-4 py-2 text-xs text-[#9C978E]">
        <span className="font-mono uppercase tracking-wider text-[11px]">
          {title ?? language}
        </span>
        <button
          type="button"
          onClick={handleCopy}
          aria-label={copied ? "Copied code to clipboard" : "Copy code to clipboard"}
          className="inline-flex items-center gap-1.5 rounded border border-[#2F2F2F] bg-[#1F1F1F] px-2.5 py-1 text-[11px] font-medium text-[#D6D2C9] transition-colors hover:border-[#444] hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32]"
        >
          {copied ? (
            <>
              <Check className="h-3 w-3 text-[#4ADE80]" />
              <span>Copied</span>
            </>
          ) : (
            <>
              <Copy className="h-3 w-3" />
              <span>Copy</span>
            </>
          )}
        </button>
      </div>
      <div className="overflow-x-auto p-4 font-mono text-[13px] leading-relaxed">
        <pre className="m-0">
          <code>
            {lines.map((line, lineIdx): ReactNode => (
              <div key={lineIdx} className="whitespace-pre">
                {line.length === 0 ? (
                  "\n"
                ) : (
                  tokenizeLine(line, language).map((tok, i) => (
                    <span key={i} className={TOKEN_CLASSES[tok.kind]}>
                      {tok.text}
                    </span>
                  ))
                )}
              </div>
            ))}
          </code>
        </pre>
      </div>
    </div>
  );
}
