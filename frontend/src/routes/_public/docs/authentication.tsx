import { createFileRoute } from "@tanstack/react-router";
import { CodeBlock } from "@/dashboards/public/components/CodeBlock";

export const Route = createFileRoute("/_public/docs/authentication")({
  head: () => ({
    meta: [
      { title: "Authentication — RelayAI Docs" },
      { name: "description", content: "Authenticate machine requests with X-API-Key and scopes." },
    ],
  }),
  component: AuthenticationDocsPage,
});

function AuthenticationDocsPage() {
  return (
    <div className="space-y-8">
      <header className="space-y-3 border-b border-[#E6E3DD] pb-6">
        <div className="font-mono text-xs font-medium uppercase tracking-wider text-[#9C3D32]">
          Guides
        </div>
        <h1 className="text-3xl font-semibold tracking-tight text-[#191919]">Authentication</h1>
        <p className="text-base leading-relaxed text-[#696969]">
          RelayAI authenticates external machine-to-machine requests on{" "}
          <code className="font-mono text-xs">/v1/*</code> using organization-scoped API keys.
        </p>
      </header>

      <section id="api-key-header" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">X-API-Key authentication</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Pass your secret key in the <code className="font-mono text-xs">X-API-Key</code> HTTP
          header. Keys follow the format{" "}
          <code className="font-mono text-xs">relay_&lt;8hex&gt;_&lt;secret&gt;</code>. When a
          request arrives, RelayAI looks up active keys by prefix, verifies the SHA-256 hash, checks
          optional expiration, and binds the request to that key&apos;s organization.
        </p>
        <CodeBlock
          title="HTTP Headers"
          language="http"
          code={`POST /v1/tickets HTTP/1.1
Host: api.relayai.io
Content-Type: application/json
X-API-Key: relay_a1b2c3d4_your_secret_value`}
        />
      </section>

      <section id="scopes" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">Key scopes</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Each API key carries an explicit array of scopes. Endpoints on{" "}
          <code className="font-mono text-xs">/v1/*</code> enforce the required scope and return{" "}
          <code className="font-mono text-xs">403 Forbidden</code> if missing:
        </p>
        <div className="overflow-x-auto rounded-lg border border-[#E6E3DD] bg-white">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-[#E6E3DD] bg-[#F7F6F2] text-xs uppercase tracking-wider text-[#696969]">
              <tr>
                <th className="px-4 py-2.5 font-medium">Scope</th>
                <th className="px-4 py-2.5 font-medium">Permitted operations</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#E6E3DD] text-[#191919]">
              <tr>
                <td className="px-4 py-3 font-mono text-xs">tickets:write</td>
                <td className="px-4 py-3 text-sm text-[#696969]">
                  Required by <code className="font-mono text-xs">POST /v1/tickets</code>
                </td>
              </tr>
              <tr>
                <td className="px-4 py-3 font-mono text-xs">tickets:read</td>
                <td className="px-4 py-3 text-sm text-[#696969]">
                  Required by{" "}
                  <code className="font-mono text-xs">GET /v1/tickets/{"{ticket_id}"}</code>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section id="rotation-revocation" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">Rotation and revocation</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Admins and developers can rotate keys via{" "}
          <code className="font-mono text-xs">POST /api-keys/{"{key_id}"}/rotate</code>, which
          atomically revokes the previous key and issues a new secret with the same name and scopes.
          Admins and developers can permanently revoke a key with{" "}
          <code className="font-mono text-xs">DELETE /api-keys/{"{key_id}"}</code>.
        </p>
      </section>

      <section id="user-vs-machine-auth" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">Machine keys vs. user sessions</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Human workspace members sign in via{" "}
          <code className="font-mono text-xs">POST /auth/login</code> and receive an HS256 JWT
          bearer token (8-hour expiration) for managing settings, keys, and knowledge in the
          authenticated portal. Do not use user JWTs in server-to-server integrations where{" "}
          <code className="font-mono text-xs">X-API-Key</code> is expected.
        </p>
      </section>
    </div>
  );
}
