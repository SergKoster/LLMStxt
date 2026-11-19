const POLL_INTERVAL_MS = 3000;
const ARCHIVE_NAME = "llms.zip";
const MCP_FILE = "MCP-сервер"; // всегда архивом: к mcp.php нужна инструкция
const COPIED_MS = 2000;
const AI_COPY_LABEL = "Скопировать для нейросети"; // кнопка у совета (этап 9.4)
const STATE_KEY = "llms-state"; // состояние страницы до закрытия вкладки (этап 10.1)

// Решения владельца 2026-11-19 (этап 10). Тексты про локальные адреса — те же, что в
// validation.py, менять вместе.
const LOCAL_COMPUTER =
  "Это адрес сайта на вашем компьютере — из интернета его не видно. Сначала опубликуйте сайт, потом введите его адрес.";
const LOCAL_NETWORK =
  "Это адрес внутри вашей домашней или рабочей сети — из интернета его не видно. Введите адрес опубликованного сайта.";
const LOCAL_FILE =
  "Это путь к файлу на вашем компьютере. Сервис проверяет только опубликованные сайты — введите адрес сайта в интернете.";
const MISSING_ANSWERS = "Ответьте на вопросы, отмеченные красным.";
const STALE_NOTE = "Выбор изменился — сгенерируйте заново.";

const $ = (id) => document.getElementById(id);

const analyzeForm = $("analyze-form");
const input = $("url");
const analyzeButton = $("analyze");
const analyzeLoading = $("analyze-loading");
const analyzeError = $("analyze-error");

const result = $("result");
const noAdvice = $("no-advice");
const reportToggle = $("report-toggle");
const adviceCount = $("advice-count");
const adviceList = $("advice"); // весь отчёт: обе группы
const noImportant = $("no-important");
const importantGroup = $("important-group");
const importantList = $("important-list");
const possibleGroup = $("possible-group");
const possibleList = $("possible-list");

const generateForm = $("generate-form");
const filesList = $("files");
const generateButton = $("generate");
const generateLoading = $("generate-loading");
const generateError = $("generate-error");
const doneBox = $("done");
const doneText = $("done-text");
const downloadLink = $("download");
const staleNote = $("stale-note");
const instructionNote = $("instruction-note");
const sitemapNote = $("sitemap-note");
const emptyNote = $("empty-note");
const mcpForm = $("mcp-form");

let analysis = null; // ответ POST /analyze для текущего адреса
let fileRows = []; // {box, status} для каждого файла
let chosen = []; // файлы, выбранные для текущей генерации
let fileUrl = null;
let mcpQuestions = []; // вопросы анкеты MCP из ответа анализа
let currentTask = null; // номер идущей или готовой генерации
let generatedSelection = null; // выбор (файлы и анкета), с которым запущена генерация

function setError(box, text) {
  box.hidden = !text;
  box.textContent = text || "";
}

function element(tag, props = {}, children = []) {
  const node = document.createElement(tag);
  Object.assign(node, props);
  for (const child of children) node.append(child);
  return node;
}

// Плавно показать блок, если он не на экране (этап 10.5).
function reveal(node, block = "nearest") {
  if (!node || node.hidden) return;
  const smooth = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  node.scrollIntoView({ behavior: smooth ? "smooth" : "auto", block });
}

// --- Состояние страницы в браузере (этап 10.1) ---
// Хранилища может не быть (приватный режим, запрет сайтам) — тогда страница просто не восстановится.

function saveState() {
  if (!analysis) return;
  const state = {
    url: input.value,
    analysis,
    files: checkedFiles(),
    mcp: mcpAnswers(),
    task: currentTask,
    chosen,
    generatedSelection,
  };
  try {
    sessionStorage.setItem(STATE_KEY, JSON.stringify(state));
  } catch {
    // не сохранилось — не страшно
  }
}

function clearState() {
  try {
    sessionStorage.removeItem(STATE_KEY);
  } catch {
    // нечего чистить
  }
}

function loadState() {
  try {
    return JSON.parse(sessionStorage.getItem(STATE_KEY) || "null");
  } catch {
    return null;
  }
}

// --- Шаг 1: анализ ---

function checkUrl(value) {
  if (!value) return "Введите адрес сайта.";
  if (/^(?:file:|[a-z]:[\\/]|\\\\|\/)/i.test(value)) return LOCAL_FILE; // C:\…, \\сервер\…, /home/…, file://
  // Без схемы можно: сервер сам подставит https:// или http://
  const hasScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(value);
  if (hasScheme && !/^https?:\/\//i.test(value)) return "Адрес должен начинаться с http:// или https://";
  try {
    const parsed = new URL(hasScheme ? value : `https://${value}`);
    const host = parsed.hostname.toLowerCase();
    if (host === "localhost" || host.endsWith(".localhost") || /^127\./.test(host) || host === "0.0.0.0" || host === "[::1]") {
      return LOCAL_COMPUTER;
    }
    if (/^(?:10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|169\.254\.)/.test(host)) return LOCAL_NETWORK;
    if (!host.includes(".")) return "Адрес записан с ошибкой.";
    // Только обычные порты сайтов — как на сервере (validation.check_port)
    if (parsed.port && !["80", "443"].includes(parsed.port)) return "Укажите адрес сайта без номера порта (без «:8080» и т. п.).";
  } catch {
    return "Адрес записан с ошибкой.";
  }
  return null;
}

function errorText(data) {
  if (data && typeof data.error === "string") return data.error;
  return "Что-то пошло не так. Попробуйте ещё раз.";
}

function setAnalyzing(busy) {
  analyzeLoading.hidden = !busy;
  analyzeButton.disabled = busy;
  input.disabled = busy;
}

function resetResult() {
  analysis = null;
  currentTask = null;
  generatedSelection = null;
  result.hidden = true;
  setGenerating("idle");
  clearState();
}

analyzeForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = input.value.trim();
  const problem = checkUrl(url);
  resetResult();
  setError(analyzeError, problem);
  if (problem) {
    reveal(analyzeError, "center");
    return;
  }

  setAnalyzing(true);
  try {
    const response = await fetch("/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    const data = await response.json();
    if (!response.ok || data.status !== "done") {
      setError(analyzeError, errorText(data));
      reveal(analyzeError, "center");
      return;
    }
    analysis = data;
    showResult(data);
    saveState();
    reveal(result, "start");
  } catch {
    setError(analyzeError, "Не удалось связаться с сервисом. Проверьте интернет и попробуйте ещё раз.");
    reveal(analyzeError, "center");
  } finally {
    setAnalyzing(false);
  }
});

// Адрес поменяли — результат анализа относится к старому сайту.
input.addEventListener("input", () => {
  if (analysis) resetResult();
});

// --- Отчёт с советами ---

function setExpanded(button, panel, expanded) {
  button.setAttribute("aria-expanded", String(expanded));
  panel.hidden = !expanded;
}

function adviceItem(item, index) {
  const panelId = `advice-${index}`;
  const button = element("button", { type: "button", className: "toggle advice-title", textContent: item.title });
  button.setAttribute("aria-controls", panelId);
  const panel = element("div", { id: panelId, className: "advice-details" });
  for (const line of item.details) panel.append(element("p", { textContent: line }));
  if (item.code) panel.append(element("code", { textContent: item.code }));
  if (item.ai_prompt) panel.append(element("p", {}, [copyButton(AI_COPY_LABEL, item.ai_prompt)]));
  setExpanded(button, panel, false);
  button.addEventListener("click", () => setExpanded(button, panel, panel.hidden));
  return element("li", {}, [button, panel]);
}

// Группа советов: «важное» (ошибка очевидна) или «возможное» (могло быть сделано нарочно).
function fillGroup(group, list, items, offset) {
  list.replaceChildren(...items.map((item, i) => adviceItem(item, offset + i)));
  group.hidden = items.length === 0;
  setExpanded(group.querySelector(".group-title"), list, true); // группа сначала развёрнута
}

function showReport(advice) {
  const important = advice.filter((item) => item.group === "important");
  const possible = advice.filter((item) => item.group !== "important");
  fillGroup(importantGroup, importantList, important, 0);
  fillGroup(possibleGroup, possibleList, possible, important.length);
  noImportant.hidden = important.length > 0; // важного нет, но есть возможное
  const any = advice.length > 0;
  noAdvice.hidden = any;
  reportToggle.hidden = !any;
  adviceCount.textContent = any ? `(${advice.length})` : "";
  setExpanded(reportToggle, adviceList, any); // отчёт сначала развёрнут
}

reportToggle.addEventListener("click", () => setExpanded(reportToggle, adviceList, adviceList.hidden));
for (const [group, list] of [[importantGroup, importantList], [possibleGroup, possibleList]]) {
  const button = group.querySelector(".group-title");
  button.addEventListener("click", () => setExpanded(button, list, list.hidden));
}

// --- Шаг 2: выбор файлов ---

function closeTips(except) {
  for (const tip of filesList.querySelectorAll(".info-wrap.open")) if (tip !== except) tip.classList.remove("open");
}

function fileRow(file, index) {
  const box = element("input", { type: "checkbox", name: "files", value: file.name, checked: file.recommended });
  const label = element("label", {}, [box, ` ${file.name}`]);

  // Кнопка с пояснением: подсказка при наведении, фокусе и по нажатию (телефон).
  const tipId = `about-${index}`;
  const tip = element("span", { id: tipId, className: "tip", textContent: file.about });
  tip.setAttribute("role", "tooltip");
  const info = element("button", { type: "button", className: "info", textContent: "?" });
  info.setAttribute("aria-label", `Что такое ${file.name}`);
  info.setAttribute("aria-describedby", tipId);
  const infoWrap = element("span", { className: "info-wrap" }, [info, tip]);
  info.addEventListener("click", () => {
    closeTips(infoWrap);
    infoWrap.classList.toggle("open");
  });
  const children = [label, infoWrap];
  if (file.recommended) children.push(element("span", { className: "badge", textContent: "рекомендуем" }));
  const status = element("span", { className: "status" });
  children.push(status, element("div", { className: "reason", textContent: file.reason }));

  fileRows.push({ box, status });
  if (file.name === MCP_FILE) box.addEventListener("change", () => (mcpForm.hidden = !box.checked));
  return element("li", {}, children);
}

function checkedFiles() {
  return fileRows.filter((row) => row.box.checked).map((row) => row.box.value);
}

function showResult(data) {
  showReport(data.advice);
  fileRows = [];
  filesList.replaceChildren(...data.files.map(fileRow));
  buildMcpForm(data.mcp);
  const mcpRow = fileRows.find((row) => row.box.value === MCP_FILE);
  mcpForm.hidden = !(mcpRow && mcpRow.box.checked);
  result.hidden = false;
}

// --- Анкета MCP-сервера ---

// Запасной способ: через выделение текста. Нужен на странице по http и когда браузер
// не даёт доступ к буферу обмена.
function copyBySelection(text) {
  const area = element("textarea", { value: text });
  document.body.append(area);
  area.select();
  const ok = document.execCommand("copy");
  area.remove();
  return ok ? Promise.resolve() : Promise.reject();
}

function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text).catch(() => copyBySelection(text));
  }
  return copyBySelection(text);
}

// Кнопка, которая копирует text и на пару секунд пишет «Скопировано».
function copyButton(label, text) {
  const button = element("button", { type: "button", className: "copy", textContent: label });
  button.addEventListener("click", () => {
    copyText(text).then(() => {
      button.textContent = "Скопировано";
      setTimeout(() => (button.textContent = label), COPIED_MS);
    }, () => {});
  });
  return button;
}

function aiHint(form) {
  return element("p", { className: "ai-note" }, [`${form.ai_note} `, copyButton(form.copy_button, form.ai_text)]);
}

function questionBlock(form, question) {
  const given = form.prefill[question.id];
  const always = question.always || [];
  const options = question.options.map(([value, text]) => {
    const fixed = always.includes(value);
    const checked = question.type === "radio" ? given === value : fixed || (Array.isArray(given) && given.includes(value));
    const box = element("input", { type: question.type, name: `mcp-${question.id}`, value, checked, disabled: fixed });
    if (fixed) box.dataset.fixed = "1";
    const label = [box, ` ${text}`];
    if (fixed) label.push(element("span", { className: "muted", textContent: ` — ${question.always_note}` }));
    return element("label", { className: "option" }, label);
  });
  const children = [element("legend", { textContent: question.text }), ...options];
  if (question.other) {
    children.push(element("label", { className: "option", textContent: question.other }));
    children.push(element("textarea", { name: `mcp-${question.id}-other`, rows: 3, maxLength: 500 }));
  }
  const block = element("fieldset", { className: "question" }, children);
  block.dataset.id = question.id;
  return block;
}

function questionBlocks() {
  return [...mcpForm.querySelectorAll(".question")];
}

function mcpAnswers() {
  const answers = {};
  for (const block of questionBlocks()) {
    if (block.hidden) continue;
    const id = block.dataset.id;
    const boxes = [...block.querySelectorAll(`input[name="mcp-${id}"]`)];
    if (boxes[0].type === "radio") {
      const picked = boxes.find((box) => box.checked);
      if (picked) answers[id] = picked.value;
    } else {
      answers[id] = boxes.filter((box) => box.checked).map((box) => box.value);
    }
    const other = block.querySelector("textarea");
    if (other) answers[`${id}_other`] = other.value;
  }
  return answers;
}

// Ответы анкеты из сохранённого состояния (этап 10.1). Вопросы без сохранённого ответа не трогаем.
function applyMcpAnswers(answers) {
  for (const block of questionBlocks()) {
    const id = block.dataset.id;
    if (!(id in answers)) continue;
    for (const box of block.querySelectorAll(`input[name="mcp-${id}"]`)) {
      if (box.type === "radio") box.checked = answers[id] === box.value;
      else box.checked = box.dataset.fixed === "1" || answers[id].includes(box.value);
    }
    const other = block.querySelector("textarea");
    if (other) other.value = answers[`${id}_other`] || "";
  }
  updateShown(mcpQuestions);
}

// Вопрос с show_if виден, только если в другом вопросе отмечен один из нужных ответов.
function updateShown(questions) {
  const answers = mcpAnswers();
  for (const question of questions) {
    if (!question.show_if) continue;
    const block = mcpForm.querySelector(`.question[data-id="${question.id}"]`);
    block.hidden = !Object.entries(question.show_if).every(([other, values]) => {
      const given = answers[other];
      return Array.isArray(given) && given.some((value) => values.includes(value));
    });
  }
}

// Неотвеченные видимые вопросы: с одним ответом — всегда, с галочками — если обязательные.
// Отмечает их красной рамкой (этап 10.7) и возвращает список.
function markMissing() {
  const missing = [];
  for (const question of mcpQuestions) {
    const block = mcpForm.querySelector(`.question[data-id="${question.id}"]`);
    const needed = !block.hidden && (question.type === "radio" || question.required === true);
    const empty = needed && ![...block.querySelectorAll("input")].some((box) => box.checked);
    block.classList.toggle("missing", empty);
    if (empty) missing.push(block);
  }
  return missing;
}

function buildMcpForm(form) {
  mcpQuestions = form.questions;
  // Одна кнопка на всю анкету: все вопросы с вариантами — текстом для своей нейросети
  mcpForm.replaceChildren(aiHint(form), ...form.questions.map((question) => questionBlock(form, question)));
  mcpForm.onchange = () => {
    updateShown(form.questions);
    if (mcpForm.querySelector(".missing")) markMissing(); // ответили — рамка уходит
  };
  updateShown(form.questions);
}

document.addEventListener("click", (event) => {
  if (!event.target.closest(".info-wrap")) closeTips(null);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeTips(null);
});

// --- Генерация ---

// Что выбрано сейчас: файлы и, если выбран MCP, ответы анкеты.
function selection() {
  const files = checkedFiles();
  return JSON.stringify({ files, mcp: files.includes(MCP_FILE) ? mcpAnswers() : null });
}

// Выбор поменяли после генерации — результат остаётся, но с припиской (решение владельца 4-B).
function updateStale() {
  const stale = !doneBox.hidden && generatedSelection !== null && selection() !== generatedSelection;
  staleNote.hidden = !stale;
  staleNote.textContent = stale ? STALE_NOTE : "";
}

generateForm.addEventListener("change", () => {
  updateStale();
  saveState();
});
generateForm.addEventListener("input", () => {
  updateStale();
  saveState();
});

// Подпись у каждого выбранного файла: «генерируется», «сгенерирован» или пусто.
function setFileStatus(text) {
  for (const row of fileRows) row.status.textContent = chosen.includes(row.box.value) ? text : "";
}

// state: "idle" | "loading" | "error" | "done"
function setGenerating(state, text) {
  generateLoading.hidden = state !== "loading";
  doneBox.hidden = state !== "done";
  setError(generateError, state === "error" ? text : "");
  const busy = state === "loading";
  generateButton.disabled = busy;
  analyzeButton.disabled = busy;
  input.disabled = busy;
  for (const row of fileRows) row.box.disabled = busy;
  for (const field of mcpForm.querySelectorAll("input, textarea")) {
    field.disabled = busy || field.dataset.fixed === "1"; // «не показываем никогда» не снимается
  }
  if (state === "loading") setFileStatus("генерируется");
  else if (state === "done") setFileStatus("сгенерирован");
  else setFileStatus("");
  updateStale();
  if (state === "error") reveal(generateError, "center");
}

// partialPages — сколько страниц в неполной карте сайта (заголовок X-Sitemap-Partial), иначе null;
// almostEmpty — файлы почти пустые, текст сайта рисуют скрипты (заголовок X-Almost-Empty)
function offerFile(blob, partialPages, almostEmpty) {
  const isArchive = chosen.length > 1 || chosen.includes(MCP_FILE);
  if (fileUrl) URL.revokeObjectURL(fileUrl);
  fileUrl = URL.createObjectURL(blob);
  downloadLink.href = fileUrl;
  downloadLink.download = isArchive ? ARCHIVE_NAME : chosen[0];
  doneText.textContent = isArchive ? "Ваш архив готов" : "Ваш файл готов";
  // Один файл — короткая инструкция прямо здесь (решение владельца 2026-11-19, этап 9.3.5)
  const single = isArchive ? null : analysis.files.find((file) => file.name === chosen[0]);
  instructionNote.textContent = isArchive ? `Инструкция — в файле ${analysis.instruction} внутри архива.` : single?.howto || "";
  instructionNote.hidden = !instructionNote.textContent;
  emptyNote.hidden = !almostEmpty;
  emptyNote.textContent = almostEmpty ? analysis.almost_empty_note : "";
  sitemapNote.hidden = !partialPages;
  sitemapNote.textContent = partialPages ? analysis.sitemap_partial_note.replace("{pages}", partialPages) : "";
  setGenerating("done");
  saveState();
  reveal(doneBox, "center");
}

function failGeneration(text) {
  currentTask = null;
  setGenerating("error", text);
  saveState();
}

async function poll(taskId) {
  if (taskId !== currentTask) return; // начали новый анализ или генерацию — старую не ждём
  let response;
  try {
    response = await fetch(`/status/${taskId}`);
  } catch {
    // Сеть моргнула — пробуем ещё раз на следующем шаге.
    setTimeout(() => poll(taskId), POLL_INTERVAL_MS);
    return;
  }
  if (taskId !== currentTask) return;

  const type = response.headers.get("content-type") || "";
  if (!type.includes("application/json")) {
    if (response.ok) {
      const headers = response.headers;
      offerFile(await response.blob(), headers.get("x-sitemap-partial"), headers.get("x-almost-empty") === "1");
    } else {
      failGeneration(errorText(null));
    }
    return;
  }

  const data = await response.json();
  if (data.status === "processing") {
    setTimeout(() => poll(taskId), POLL_INTERVAL_MS);
  } else {
    failGeneration(errorText(data));
  }
}

generateForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!analysis) return;
  const files = checkedFiles();
  if (!files.length) {
    setGenerating("error", "Выберите, что сгенерировать.");
    return;
  }
  if (files.includes(MCP_FILE)) {
    const missing = markMissing();
    if (missing.length) {
      setGenerating("error", MISSING_ANSWERS);
      reveal(missing[0], "center");
      return;
    }
  }

  chosen = files;
  generatedSelection = selection();
  currentTask = null;
  setGenerating("loading");
  try {
    const response = await fetch("/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // адрес уже со схемой, которую выбрал анализ
      body: JSON.stringify({
        url: analysis.url,
        files,
        platform: analysis.platform, // от неё зависит инструкция в архиве (этап 9.3)
        ...(files.includes(MCP_FILE) ? { mcp: mcpAnswers() } : {}),
      }),
    });
    const data = await response.json();
    if (!response.ok || !data.task_id) {
      failGeneration(errorText(data));
      return;
    }
    currentTask = data.task_id;
    saveState();
    setTimeout(() => poll(data.task_id), POLL_INTERVAL_MS);
  } catch {
    failGeneration("Не удалось связаться с сервисом. Проверьте интернет и попробуйте ещё раз.");
  }
});

// --- Восстановление после перезагрузки (этап 10.1) ---

function restore() {
  const state = loadState();
  if (!state || !state.analysis) return;
  try {
    input.value = state.url;
    analysis = state.analysis;
    showResult(analysis);
    for (const row of fileRows) row.box.checked = state.files.includes(row.box.value);
    mcpForm.hidden = !state.files.includes(MCP_FILE);
    applyMcpAnswers(state.mcp || {});
    if (state.task) {
      chosen = state.chosen || [];
      generatedSelection = state.generatedSelection;
      currentTask = state.task;
      setGenerating("loading");
      poll(state.task); // идёт — ждём дальше; готова — сразу берём файл; удалена — покажем ошибку
    }
  } catch {
    // сохранённое не подошло (например, от старой версии страницы) — начинаем с чистой страницы
    clearState();
    resetResult();
  }
}

restore();
