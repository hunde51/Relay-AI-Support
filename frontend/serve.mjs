// Production server for the Docker image. dist/server/server.js only renders pages: the built
// CSS, JavaScript and images in dist/client have to be sent from here.
import { join, normalize } from "node:path";
import app from "./dist/server/server.js";

const root = join(import.meta.dir, "dist/client");

const server = Bun.serve({
  port: Number(process.env.PORT ?? 3000),
  hostname: "0.0.0.0",
  async fetch(request) {
    if (request.method === "GET" || request.method === "HEAD") {
      let path = "/";
      try {
        path = normalize(decodeURIComponent(new URL(request.url).pathname));
      } catch {
        return new Response("Bad request", { status: 400 });
      }
      const full = join(root, path);
      if (full.startsWith(root + "/")) {
        const file = Bun.file(full);
        if (await file.exists()) {
          // Names under /assets contain a hash of the content, so they never change.
          const cache = path.startsWith("/assets/") ? "public, max-age=31536000, immutable" : "public, max-age=3600";
          return new Response(file, { headers: { "cache-control": cache } });
        }
      }
      if (path.startsWith("/assets/")) return new Response("Not found", { status: 404 });
    }
    return app.fetch(request, process.env, {});
  },
});

console.log(`frontend listening on ${server.port}`);
