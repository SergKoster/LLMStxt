/* ---------- Запуск на своём сервере: node mcp.mjs (нужен Node.js 18 или новее) ---------- */

import http from "node:http";

const PORT = Number(process.env.PORT || 8787);
const HOST = process.env.HOST || "127.0.0.1"; // снаружи — через Caddy или nginx с https

/** IP клиента. За своим прокси на этом же сервере — из X-Forwarded-For (последний адрес ставит прокси). */
function clientIp(request) {
  const direct = request.socket.remoteAddress || "";
  const local = direct === "127.0.0.1" || direct === "::1" || direct === "::ffff:127.0.0.1";
  const forwarded = String(request.headers["x-forwarded-for"] || "").split(",").map((part) => part.trim()).filter(Boolean);
  return local && forwarded.length ? forwarded[forwarded.length - 1] : direct;
}

const store = memoryStore();

http.createServer(async (request, response) => {
  try {
    const chunks = [];
    let size = 0;
    for await (const chunk of request) {
      size += chunk.length;
      if (size > MAX_BODY_BYTES + 1) break; // больше не читаем — handle() ответит «слишком большой»
      chunks.push(chunk);
    }
    const headers = new Headers();
    for (const [name, value] of Object.entries(request.headers)) {
      headers.set(name, Array.isArray(value) ? value.join(", ") : String(value));
    }
    const hasBody = !["GET", "HEAD"].includes(request.method);
    const answer = await handle(new Request(`http://${HOST}:${PORT}${request.url}`, {
      method: request.method,
      headers,
      body: hasBody ? Buffer.concat(chunks) : undefined,
    }), { ip: clientIp(request), store });
    response.writeHead(answer.status, Object.fromEntries(answer.headers));
    response.end(Buffer.from(await answer.arrayBuffer()));
  } catch {
    response.writeHead(500, { "Content-Type": "text/plain; charset=utf-8" });
    response.end("Внутренняя ошибка MCP-сервера.\n");
  }
}).listen(PORT, HOST, () => {
  console.log(`MCP-сервер слушает http://${HOST}:${PORT}/ — откройте этот адрес в браузере для проверки.`);
});
