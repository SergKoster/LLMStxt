/* ---------- Запуск в Cloudflare Workers ---------- */

/** Кэш страниц: память экземпляра + кэш Cloudflare. На адресах *.workers.dev кэш Cloudflare не работает
 * (так в документации) — тогда остаётся память: страницы держатся, пока жив экземпляр сервера. */
function cloudflareStore() {
  const fast = memoryStore();
  const cacheKey = (name) => new Request("https://site-mcp.cache/" + encodeURIComponent(name));
  return {
    async get(name) {
      const value = await fast.get(name);
      if (value !== null) return value;
      try {
        const hit = await caches.default.match(cacheKey(name));
        return hit ? await hit.json() : null;
      } catch {
        return null;
      }
    },
    async put(name, value, ttlSeconds) {
      await fast.put(name, value, ttlSeconds);
      try {
        await caches.default.put(cacheKey(name), new Response(JSON.stringify(value), {
          headers: { "Content-Type": "application/json", "Cache-Control": `max-age=${ttlSeconds}` },
        }));
      } catch {
        // кэш Cloudflare недоступен — хватит памяти
      }
    },
  };
}

export default {
  async fetch(request) {
    return handle(request, {
      ip: request.headers.get("cf-connecting-ip") || "",
      store: cloudflareStore(),
      light: true, // бесплатный тариф: 10 мс процессора на запрос (core.js, refresh)
    });
  },
};
