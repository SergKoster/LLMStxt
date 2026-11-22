/* ---------- Запуск как функция Vercel: файл api/mcp.js в проекте ----------
 * Адрес для ассистента: https://ваш-сайт/api/mcp
 * Если проект на Next.js (папка app): положите файл как app/api/mcp/route.js — экспорт тот же.
 */

function vercelIp(request) {
  return (request.headers.get("x-forwarded-for") || "").split(",")[0].trim();
}

export function GET(request) {
  return handle(request, { ip: vercelIp(request) });
}

export function POST(request) {
  return handle(request, { ip: vercelIp(request) });
}
