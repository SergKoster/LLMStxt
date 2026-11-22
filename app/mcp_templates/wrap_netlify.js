/* ---------- Запуск как функция Netlify: файл netlify/functions/mcp.mjs в проекте ----------
 * Адрес для ассистента: https://ваш-сайт/mcp
 */

export default (request, context) => handle(request, { ip: (context && context.ip) || "" });

export const config = { path: "/mcp" };
