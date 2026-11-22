/* ---------- Запуск как функция Supabase (Lovable): supabase/functions/mcp/index.ts ----------
 * Функция должна быть открыта без ключа: в supabase/config.toml —
 *   [functions.mcp]
 *   verify_jwt = false
 * Адрес для ассистента: https://<проект>.supabase.co/functions/v1/mcp
 */

Deno.serve((request) => {
  const ip = (request.headers.get("x-forwarded-for") || "").split(",")[0].trim();
  return handle(request, { ip });
});
