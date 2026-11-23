// Запуск заготовки «внутри проекта» как функции платформы (этап 15): Vercel — export POST/GET,
// Netlify — export default (request, context). Так их вызывает сама платформа: Request → Response.
// node serve_function.mjs путь/к/файлу.js  → http://0.0.0.0:8787/
import http from "node:http";
import { pathToFileURL } from "node:url";

const mod = await import(pathToFileURL(process.argv[2]).href);
const handler = (request) => {
  if (typeof mod.default === "function") return mod.default(request, { ip: "203.0.113.7" }); // Netlify
  return (request.method === "GET" ? mod.GET : mod.POST)(request); // Vercel
};
http.createServer(async (req, res) => {
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  const headers = new Headers(Object.entries(req.headers).map(([k, v]) => [k, String(v)]));
  headers.delete("content-length");
  headers.set("x-forwarded-for", "203.0.113.7");
  const answer = await handler(new Request("http://fn" + req.url, {
    method: req.method, headers, body: ["GET", "HEAD"].includes(req.method) ? undefined : Buffer.concat(chunks),
  }));
  res.writeHead(answer.status, Object.fromEntries(answer.headers));
  res.end(Buffer.from(await answer.arrayBuffer()));
}).listen(8787, "0.0.0.0");
