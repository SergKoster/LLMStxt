const POLL_INTERVAL_MS = 3000;
const ARCHIVE_NAME = "llms.zip";
const COPIED_MS = 2000;
const STATE_KEY = "llms-state"; // состояние страницы до закрытия вкладки (этап 10.1)
const RUN_QUESTION = "run"; // «Где будет работать MCP-сервер?» — варианты зависят от ответа «Как сделан сайт» (этап 11)
const PLATFORM_QUESTION = "platform";
const AUTO_RUN = "auto";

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
const NO_CONNECTION = "Не удалось связаться с сервисом. Проверьте интернет и попробуйте ещё раз.";

const $ = (id) => document.getElementById(id);

const analyzeForm = $("analyze-form");
const input = $("url");
const analyzeButton = $("analyze");
const analyzeLoading = $("analyze-loading");
const analyzeError = $("analyze-error");

const result = $("result");
const report = $("report");
const tabs = [$("tab-check"), $("tab-mcp")];
const noAdvice = $("no-advice");
const reportToggle = $("report-toggle");
const adviceCount = $("advice-count");
const adviceList = $("advice"); // весь отчёт: обе группы
const noImportant = $("no-important");
const importantGroup = $("important-group");
const importantList = $("important-list");
const possibleGroup = $("possible-group");
const possibleList = $("possible-list");
const passedGroup = $("passed-group");
const passedToggle = $("passed-toggle");
const passedCount = $("passed-count");
const passedList = $("passed-list");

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

const mcpOffer = $("mcp-offer");
const mcpWarning = $("mcp-warning");
const wixGuide = $("wix-guide");
const mcpGenerateForm = $("mcp-generate-form");
const mcpForm = $("mcp-form");
const mcpButton = $("mcp-generate");
const mcpLoading = $("mcp-loading");
const mcpError = $("mcp-error");
const mcpDone = $("mcp-done");
const mcpDownload = $("mcp-download");
const mcpStale = $("mcp-stale");
const mcpNote = $("mcp-note");
const mcpReady = $("mcp-ready");
const mcpEndpoint = $("mcp-endpoint");
const mcpAnalysisTip = $("mcp-analysis-tip");
const mcpCheckButton = $("mcp-check-button");
const mcpCheckLoading = $("mcp-check-loading");
const mcpCheckError = $("mcp-check-error");
const mcpCheckResult = $("mcp-check-result");

let analysis = null; // ответ POST /analyze для текущего адреса
let baseForm = null; // ответ GET /form: файлы и анкета до анализа (этап 13)
let page = null; // что показано сейчас: analysis или baseForm
let filesTouched = false; // человек сам менял галочки файлов — анализ их не перезаписывает
const mcpTouched = new Set(); // вопросы анкеты, на которые человек ответил сам
let mcpUrl = ""; // адрес, для которого собран архив MCP
let fileRows = []; // {box, status} для каждого файла
let chosen = []; // файлы, выбранные для текущей генерации
let fileUrl = null;
let mcpQuestions = []; // вопросы анкеты MCP из ответа анализа
let currentTask = null; // номер идущей или готовой генерации
let generatedSelection = null; // выбор файлов, с которым запущена генерация
let mcpGenerated = null; // ответы анкеты, с которыми собран архив MCP (строкой)
let mcpFileUrl = null;
let mcpBusy = false;
let mcpRequest = 0;
let mcpEndpointEdited = false;
let mcpAnalysisDismissed = false;
let mcpChecked = null;
let mcpCheckRequest = null;
let tipCounter = 0;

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
  const state = {
    url: input.value,
    analysis,
    filesTouched,
    mcpTouched: [...mcpTouched],
    mcpUrl,
    tab: tabs.findIndex((tab) => tab.getAttribute("aria-selected") === "true"),
    files: checkedFiles(),
    mcp: mcpAnswers(),
    task: currentTask,
    chosen,
    generatedSelection,
    mcpGenerated,
    mcpEndpoint: mcpEndpoint.value,
    mcpEndpointEdited,
    mcpAnalysisDismissed,
    mcpChecked,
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

// Новый адрес или новый анализ: прежние генерации и отчёт — от старого сайта. Отмеченное человеком
// (галочки, ответы анкеты) остаётся (этап 13).
function resetResult() {
  mcpRequest++;
  const hadAnalysis = analysis !== null;
  analysis = null;
  currentTask = null;
  generatedSelection = null;
  mcpGenerated = null;
  setGenerating("idle");
  setMcpState("idle");
  if (hadAnalysis && baseForm) render(baseForm);
  else if (hadAnalysis) result.hidden = true;
}

analyzeForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = input.value.trim();
  const problem = checkUrl(url);
  resetResult();
  saveState();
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
    render(data);
    refreshMcpCheck();
    selectTab(0);
    saveState();
    reveal(result, "start");
  } catch {
    setError(analyzeError, NO_CONNECTION);
    reveal(analyzeError, "center");
  } finally {
    setAnalyzing(false);
  }
});

// Адрес поменяли — анализ и готовые файлы относятся к старому сайту.
input.addEventListener("input", () => {
  mcpEndpointEdited = false;
  clearMcpCheck();
  if (mcpBusy || analysis || currentTask || generatedSelection !== null || mcpGenerated !== null) {
    resetResult();
  }
  refreshMcpCheck();
  saveState();
});

// --- Вкладки «Проверка сайта» и «MCP-сервер» (этап 11.1) ---

function selectTab(index, focus = false) {
  tabs.forEach((tab, i) => {
    const selected = i === index;
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
    $(tab.getAttribute("aria-controls")).hidden = !selected;
  });
  if (focus) tabs[index].focus();
}

tabs.forEach((tab, i) => {
  tab.addEventListener("click", () => {
    selectTab(i);
    saveState();
  });
  tab.addEventListener("keydown", (event) => {
    const moves = { ArrowRight: 1, ArrowLeft: -1, Home: -i, End: tabs.length - 1 - i };
    if (!(event.key in moves)) return;
    event.preventDefault();
    selectTab((i + moves[event.key] + tabs.length) % tabs.length, true);
    saveState();
  });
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

// «Что в порядке»: пройденные проверки и серым — что проверить не удалось (этап 11.2, свёрнут)
function showPassed(passed, skipped) {
  passedList.replaceChildren(
    ...passed.map((text) => element("li", { className: "passed", textContent: text })),
    ...skipped.map((text) => element("li", { className: "skipped", textContent: text })),
  );
  passedCount.textContent = `(${passed.length})`;
  passedGroup.hidden = passed.length + skipped.length === 0;
  setExpanded(passedToggle, passedList, false);
}

function showReport(data) {
  const advice = data.advice;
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
  showPassed(data.passed || [], data.skipped || []);
}

reportToggle.addEventListener("click", () => setExpanded(reportToggle, adviceList, adviceList.hidden));
passedToggle.addEventListener("click", () => setExpanded(passedToggle, passedList, passedList.hidden));
for (const [group, list] of [[importantGroup, importantList], [possibleGroup, possibleList]]) {
  const button = group.querySelector(".group-title");
  button.addEventListener("click", () => setExpanded(button, list, list.hidden));
}

// --- Кнопка «?» с подсказкой: при наведении, фокусе и по нажатию (телефон) ---

function closeTips(except) {
  for (const tip of document.querySelectorAll(".info-wrap.open")) if (tip !== except) tip.classList.remove("open");
}

function infoButton(label, text) {
  const tipId = `tip-${++tipCounter}`;
  const tip = element("span", { id: tipId, className: "tip", textContent: text });
  tip.setAttribute("role", "tooltip");
  const info = element("button", { type: "button", className: "info", textContent: "?" });
  info.setAttribute("aria-label", label);
  info.setAttribute("aria-describedby", tipId);
  const wrap = element("span", { className: "info-wrap" }, [info, tip]);
  info.addEventListener("click", (event) => {
    event.preventDefault(); // «?» внутри подписи варианта не должен выбирать вариант
    closeTips(wrap);
    wrap.classList.toggle("open");
  });
  return wrap;
}

document.addEventListener("click", (event) => {
  if (!event.target.closest(".info-wrap")) closeTips(null);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeTips(null);
});

// --- Шаг 2: выбор файлов ---

function fileRow(file) {
  const box = element("input", { type: "checkbox", name: "files", value: file.name, checked: file.recommended });
  const label = element("label", {}, [box, ` ${file.name}`]);
  const children = [label, infoButton(`Что такое ${file.name}`, file.about)];
  if (file.recommended) children.push(element("span", { className: "badge", textContent: "рекомендуем" }));
  const status = element("span", { className: "status" });
  children.push(status, element("div", { className: "reason", textContent: file.reason }));
  fileRows.push({ box, status });
  return element("li", {}, children);
}

function checkedFiles() {
  return fileRows.filter((row) => row.box.checked).map((row) => row.box.value);
}

// Ответы анкеты только на те вопросы, на которые человек ответил сам.
function touchedMcpAnswers() {
  const answers = mcpAnswers();
  const kept = {};
  for (const id of mcpTouched) {
    if (id in answers) kept[id] = answers[id];
    if (`${id}_other` in answers) kept[`${id}_other`] = answers[`${id}_other`];
  }
  return kept;
}

// Показать файлы, анкету и (после анализа) отчёт. data — ответ /analyze или /form (этап 13).
function render(data) {
  const keptFiles = filesTouched && fileRows.length ? checkedFiles() : null;
  const keptMcp = mcpQuestions.length ? touchedMcpAnswers() : {};
  page = data;
  report.hidden = data !== analysis;
  if (data === analysis) showReport(data);
  fileRows = [];
  filesList.replaceChildren(...data.files.map(fileRow));
  if (keptFiles) for (const row of fileRows) row.box.checked = keptFiles.includes(row.box.value);
  buildMcpTab(data.mcp);
  applyMcpAnswers(keptMcp);
  result.hidden = false;
}

function setMcpCheckBusy(busy) {
  mcpCheckButton.disabled = busy;
  mcpCheckLoading.hidden = !busy;
}

function renderMcpCheck() {
  mcpCheckResult.replaceChildren();
  if (!mcpChecked) return;
  const labels = { passed: "В порядке", issue: "Нужно проверить", skipped: "Не проверено" };
  const rows = mcpChecked.rows.map((row) => element("li", {}, [
    element("strong", { textContent: `${labels[row.state]} — ${row.title}. ` }),
    document.createTextNode(`${row.detail} `),
    element("a", { href: row.link, textContent: row.source, target: "_blank", rel: "noopener noreferrer" }),
  ]));
  mcpCheckResult.append(
    element("p", {}, [element("strong", { textContent: mcpChecked.address })]),
    element("p", { textContent: mcpChecked.scope }),
    element("ul", {}, rows),
  );
}

function clearMcpCheck() {
  mcpCheckRequest?.abort();
  mcpCheckRequest = null;
  mcpChecked = null;
  setMcpCheckBusy(false);
  setError(mcpCheckError, "");
  renderMcpCheck();
  updateStale();
}

function refreshMcpCheck() {
  mcpAnalysisTip.hidden = mcpAnalysisDismissed || Boolean(analysis);
  if (mcpEndpointEdited) return;
  const address = analysis?.mcp?.wix?.address || input.value.trim();
  if (mcpEndpoint.value !== address) {
    mcpEndpoint.value = address;
    clearMcpCheck();
  }
}

$("mcp-analysis-dismiss").addEventListener("click", () => {
  mcpAnalysisDismissed = true;
  refreshMcpCheck();
  mcpEndpoint.focus();
  saveState();
});

mcpEndpoint.addEventListener("input", () => {
  mcpEndpointEdited = true;
  clearMcpCheck();
  saveState();
});

$("mcp-check-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = mcpEndpoint.value.trim();
  const problem = url ? checkUrl(url) : "Введите адрес MCP-сервера.";
  clearMcpCheck();
  if (problem) {
    setError(mcpCheckError, problem);
    mcpEndpoint.focus();
    saveState();
    return;
  }
  const controller = new AbortController();
  const site = input.value.trim();
  mcpCheckRequest = controller;
  setMcpCheckBusy(true);
  saveState();
  try {
    const response = await fetch("/check-mcp", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
      signal: controller.signal,
    });
    const data = await response.json();
    if (controller !== mcpCheckRequest) return;
    if (!response.ok) {
      setError(mcpCheckError, errorText(data));
      return;
    }
    if (site && site !== input.value.trim()) return;
    mcpChecked = { ...data, site };
    renderMcpCheck();
    updateStale();
    saveState();
  } catch {
    if (controller === mcpCheckRequest) setError(mcpCheckError, NO_CONNECTION);
  } finally {
    if (controller === mcpCheckRequest) {
      mcpCheckRequest = null;
      setMcpCheckBusy(false);
    }
  }
});

// --- Копирование ---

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

// --- Вкладка «MCP-сервер» ---

function showOffer(form) {
  const children = [form.reason, infoButton("Что такое MCP-сервер", form.about)];
  if (form.recommended) children.push(element("span", { className: "badge", textContent: "рекомендуем" }));
  mcpOffer.replaceChildren(...children);
  mcpWarning.textContent = form.js_warning || "";
  mcpWarning.hidden = !form.js_warning;
}

// Гайд по встроенному MCP Wix (ответ владельца 6) и пояснение, зачем свой сервер (ответ 15)
function showWixGuide(guide) {
  wixGuide.hidden = !guide;
  if (!guide) {
    wixGuide.replaceChildren();
    return;
  }
  const [lead, url] = guide.help.split(/(https?:\/\/\S+)$/);
  wixGuide.replaceChildren(
    element("p", { textContent: guide.intro }),
    element("ol", {}, guide.steps.map((step) => element("li", { textContent: step }))),
    element("p", {}, [lead, element("a", { href: url, textContent: url, target: "_blank", rel: "noopener" })]),
    element("p", { className: "own", textContent: guide.own }),
  );
}

function optionLabel(question, option, fixed) {
  const [value, text, hint] = option;
  const box = element("input", { type: question.type, name: `mcp-${question.id}`, value, disabled: fixed });
  if (fixed) box.dataset.fixed = "1";
  const parts = [box, ` ${text}`];
  if (fixed) parts.push(element("span", { className: "muted", textContent: ` — ${question.always_note}` }));
  if (hint) parts.push(infoButton(`Подсказка: ${text}`, hint));
  const label = element("label", { className: "option" }, parts);
  label.dataset.value = value;
  return label;
}

function questionBlock(form, question) {
  const given = form.prefill[question.id];
  const always = question.always || [];
  const options = question.options.map((option) => {
    const fixed = always.includes(option[0]);
    const label = optionLabel(question, option, fixed);
    const box = label.querySelector("input");
    box.checked = question.type === "radio" ? given === option[0] : fixed || (Array.isArray(given) && given.includes(option[0]));
    return label;
  });
  const legend = element("legend", { textContent: question.text });
  if (question.hint) legend.append(infoButton(`Подсказка: ${question.text}`, question.hint));
  const children = [legend, ...options];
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

function blockOf(id) {
  return mcpForm.querySelector(`.question[data-id="${id}"]`);
}

function mcpAnswers() {
  const answers = {};
  for (const block of questionBlocks()) {
    if (block.hidden) continue;
    const id = block.dataset.id;
    const boxes = [...block.querySelectorAll(`input[name="mcp-${id}"]`)];
    if (boxes[0].type === "radio") {
      const picked = boxes.find((box) => box.checked && !box.closest(".option").hidden);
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
  updateShown();
}

// «Где будет работать MCP-сервер?»: только способы, подходящие ответу «Как сделан сайт», первый —
// «проще всего»; пока на тот вопрос нет ответа, вопрос скрыт (этап 11, ответ 9).
function updateRunOptions(question) {
  const block = blockOf(RUN_QUESTION);
  const platform = (blockOf(PLATFORM_QUESTION).querySelector("input:checked") || {}).value;
  const allowed = platform ? question.by_platform[platform] : null;
  block.hidden = !allowed;
  if (!allowed) return;
  const labels = [...block.querySelectorAll(".option")];
  for (const label of labels) {
    const value = label.dataset.value;
    label.hidden = value !== AUTO_RUN && !allowed.includes(value);
    label.querySelector(".simplest")?.remove();
    if (value === allowed[0]) {
      const badge = element("span", { className: "badge simplest", textContent: question.simplest });
      const hint = label.querySelector(".info-wrap");
      if (hint) hint.before(badge);
      else label.append(badge);
    }
  }
  // порядок — как в списке способов для этой платформы, «Не знаю» — в конце
  const order = [...allowed, AUTO_RUN];
  labels.sort((a, b) => order.indexOf(a.dataset.value) - order.indexOf(b.dataset.value));
  block.append(...labels);
  const picked = block.querySelector("input:checked");
  if (!picked || picked.closest(".option").hidden) {
    for (const box of block.querySelectorAll("input")) box.checked = box.value === allowed[0];
  }
}

// Вопрос с show_if виден, только если в другом вопросе отмечен один из нужных ответов.
function updateShown() {
  for (const question of mcpQuestions) {
    if (question.id === RUN_QUESTION) updateRunOptions(question);
    if (!question.show_if) continue;
    const answers = mcpAnswers();
    blockOf(question.id).hidden = !Object.entries(question.show_if).every(([other, values]) => {
      const given = typeof answers[other] === "string" ? [answers[other]] : answers[other]; // один вариант — строка
      return Array.isArray(given) && given.some((value) => values.includes(value));
    });
  }
}

// Неотвеченные видимые вопросы: с одним ответом — всегда, с галочками — если обязательные.
// Отмечает их красной рамкой (этап 10.7) и возвращает список.
function markMissing() {
  const missing = [];
  for (const question of mcpQuestions) {
    const block = blockOf(question.id);
    const needed = !block.hidden && (question.type === "radio" || question.required === true);
    const empty = needed && ![...block.querySelectorAll("input")].some((box) => box.checked && !box.closest(".option").hidden);
    block.classList.toggle("missing", empty);
    if (empty) missing.push(block);
  }
  return missing;
}

function buildMcpTab(form) {
  mcpQuestions = form.questions;
  const analyzed = form === analysis?.mcp;
  showOffer(form);
  mcpOffer.hidden = !analyzed; // до анализа нечего советовать (ответ владельца 1-A)
  showWixGuide(analyzed ? form.wix : null);
  // Одна кнопка на всю анкету: все вопросы с вариантами — текстом для своей нейросети
  const aiHint = element("p", { className: "ai-note" }, [`${form.ai_note} `, copyButton(form.copy_button, form.ai_text)]);
  mcpForm.replaceChildren(aiHint, ...form.questions.map((question) => questionBlock(form, question)));
  updateShown();
  setMcpState("idle");
}

// Какой вопрос анкеты затронул человек: name — «mcp-<вопрос>» или «mcp-<вопрос>-other»
function touchQuestion(event) {
  const name = event.target.name || "";
  if (name.startsWith("mcp-")) mcpTouched.add(name.slice(4).replace(/-other$/, ""));
}

mcpGenerateForm.addEventListener("change", (event) => {
  touchQuestion(event);
  updateShown();
  if (mcpForm.querySelector(".missing")) markMissing(); // ответили — рамка уходит
  updateMcpStale();
  saveState();
});
mcpGenerateForm.addEventListener("input", (event) => {
  touchQuestion(event);
  updateMcpStale();
  saveState();
});

// --- Генерация MCP-сервера: архив сразу в ответе, попытки не тратит (этап 11.1.2) ---

function mcpSelection() {
  return JSON.stringify(mcpAnswers());
}

function updateMcpStale() {
  const stale = !mcpDone.hidden && mcpGenerated !== null && mcpSelection() !== mcpGenerated;
  mcpStale.hidden = !stale;
  mcpStale.textContent = stale ? STALE_NOTE : "";
  // Архив — от прежних ответов: скачать его больше нельзя (этап 13); вернул ответы — снова можно
  mcpReady.hidden = stale;
  mcpNote.hidden = stale;
}

// state: "idle" | "loading" | "error" | "done"
function setMcpState(state, text) {
  mcpBusy = state === "loading";
  mcpLoading.hidden = !mcpBusy;
  mcpButton.disabled = mcpBusy;
  mcpDone.hidden = state !== "done";
  setError(mcpError, state === "error" ? text : "");
  updateMcpStale();
  if (state === "error") reveal(mcpError, "center");
}

async function requestMcp(answers, url, quiet = false) {
  const request = ++mcpRequest;
  setMcpState("loading");
  try {
    const response = await fetch("/generate-mcp", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        mcp: answers,
        // всё ниже — из анализа; без анализа (этап 13) сервер считает по одному адресу
        js_only: Boolean(analysis?.mcp.js_warning),
        site_base: analysis?.site_base || null, // корень домена или папка сайта (этап 12.1)
      }),
    });
    if (!response.ok) {
      let data = null;
      try {
        data = await response.json();
      } catch {
        // не JSON
      }
      if (request !== mcpRequest) return;
      mcpGenerated = null;
      setMcpState(quiet ? "idle" : "error", errorText(data));
      return;
    }
    const name = (/filename="([^"]+)"/.exec(response.headers.get("content-disposition") || "") || [])[1] || "mcp-server.zip";
    const blob = await response.blob();
    if (request !== mcpRequest) return;
    if (mcpFileUrl) URL.revokeObjectURL(mcpFileUrl);
    mcpFileUrl = URL.createObjectURL(blob);
    mcpDownload.href = mcpFileUrl;
    mcpDownload.download = name;
    mcpNote.textContent = name.startsWith("site-mcp") ? page.mcp.plugin_note : page.mcp.archive_note;
    mcpGenerated = JSON.stringify(answers);
    mcpUrl = url;
    setMcpState("done");
    saveState();
    if (!quiet) reveal(mcpDone, "center");
  } catch {
    if (request !== mcpRequest) return;
    mcpGenerated = null;
    setMcpState(quiet ? "idle" : "error", NO_CONNECTION);
  }
}

// Адрес для генерации: после анализа — тот, что выбрал анализ (со схемой), до анализа — из поля.
// null — адрес с ошибкой: текст ошибки уже показан в box.
function generationUrl(box) {
  if (analysis) return analysis.url;
  const url = input.value.trim();
  const problem = checkUrl(url);
  setError(box, problem);
  if (problem) reveal(box, "center");
  return problem ? null : url;
}

mcpGenerateForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (mcpBusy) return;
  const missing = markMissing();
  if (missing.length) {
    setMcpState("error", MISSING_ANSWERS);
    reveal(missing[0], "center");
    return;
  }
  const url = generationUrl(mcpError);
  if (url) requestMcp(mcpAnswers(), url);
});

// --- Генерация файлов ---

// Что выбрано сейчас: файлы.
function selection() {
  const files = checkedFiles();
  const mcpCheckId = files.includes("отчёт.txt") && mcpChecked?.id;
  return JSON.stringify(mcpCheckId ? { files, mcpCheckId } : { files });
}

// Выбор поменяли после генерации — результат остаётся, но с припиской (решение владельца 4-B).
function updateStale() {
  const stale = !doneBox.hidden && generatedSelection !== null && selection() !== generatedSelection;
  staleNote.hidden = !stale;
  staleNote.textContent = stale ? STALE_NOTE : "";
}

generateForm.addEventListener("change", () => {
  filesTouched = true;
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
  if (state === "loading") setFileStatus("генерируется");
  else if (state === "done") setFileStatus("сгенерирован");
  else setFileStatus("");
  updateStale();
  if (state === "error") reveal(generateError, "center");
}

// partialPages — сколько страниц в неполной карте сайта (заголовок X-Sitemap-Partial), иначе null;
// almostEmpty — файлы почти пустые, текст сайта рисуют скрипты (заголовок X-Almost-Empty)
function offerFile(blob, partialPages, almostEmpty, root) {
  const isArchive = chosen.length > 1;
  if (fileUrl) URL.revokeObjectURL(fileUrl);
  fileUrl = URL.createObjectURL(blob);
  downloadLink.href = fileUrl;
  downloadLink.download = isArchive ? ARCHIVE_NAME : chosen[0];
  doneText.textContent = isArchive ? "Ваш архив готов" : "Ваш файл готов";
  // Один файл — короткая инструкция прямо здесь (решение владельца 2026-11-19, этап 9.3.5)
  const single = isArchive ? null : page.files.find((file) => file.name === chosen[0]);
  instructionNote.textContent = isArchive ? `Инструкция — в файле ${page.instruction} внутри архива.` : single?.howto.replaceAll("{site_root}", root || "") || "";
  instructionNote.hidden = !instructionNote.textContent;
  emptyNote.hidden = !almostEmpty;
  emptyNote.textContent = almostEmpty ? page.almost_empty_note : "";
  sitemapNote.hidden = !partialPages;
  sitemapNote.textContent = partialPages ? page.sitemap_partial_note.replace("{pages}", partialPages) : "";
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
      offerFile(await response.blob(), headers.get("x-sitemap-partial"), headers.get("x-almost-empty") === "1", headers.get("x-site-root"));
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
  const files = checkedFiles();
  if (!files.length) {
    setGenerating("error", "Выберите, что сгенерировать.");
    return;
  }
  const url = generationUrl(generateError);
  if (!url) return;

  chosen = files;
  generatedSelection = selection();
  currentTask = null;
  setGenerating("loading");
  try {
    const response = await fetch("/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // после анализа адрес уже со схемой, которую он выбрал; до анализа схему выберет генерация
      body: JSON.stringify({
        url,
        files,
        mcp_check_id: files.includes("отчёт.txt") ? mcpChecked?.id : undefined,
        platform: analysis?.platform || null, // от неё зависит инструкция в архиве (этап 9.3)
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
    failGeneration(NO_CONNECTION);
  }
});

// --- Восстановление после перезагрузки (этап 10.1) ---

function restore() {
  const state = loadState();
  if (!state) {
    if (baseForm) render(baseForm);
    return;
  }
  try {
    input.value = state.url || "";
    analysis = state.analysis || null;
    mcpEndpoint.value = state.mcpEndpoint || "";
    mcpEndpointEdited = Boolean(state.mcpEndpointEdited);
    mcpAnalysisDismissed = Boolean(state.mcpAnalysisDismissed);
    mcpChecked = state.mcpChecked || null;
    filesTouched = Boolean(state.filesTouched);
    for (const id of state.mcpTouched || []) mcpTouched.add(id);
    if (!analysis && !baseForm) return; // показывать нечего: список до анализа не загрузился
    render(analysis || baseForm);
    refreshMcpCheck();
    renderMcpCheck();
    selectTab(state.tab === 1 ? 1 : 0);
    for (const row of fileRows) row.box.checked = state.files.includes(row.box.value);
    applyMcpAnswers(state.mcp || {});
    if (state.task) {
      chosen = state.chosen || [];
      generatedSelection = state.generatedSelection;
      currentTask = state.task;
      setGenerating("loading");
      poll(state.task); // идёт — ждём дальше; готова — сразу берём файл; удалена — покажем ошибку
    }
    // Архив MCP на сервере не хранится — собираем заново с теми же ответами (это мгновенно)
    if (state.mcpGenerated) requestMcp(JSON.parse(state.mcpGenerated), state.mcpUrl || analysis?.url || input.value.trim(), true);
  } catch {
    // сохранённое не подошло (например, от старой версии страницы) — начинаем с чистой страницы
    clearState();
    analysis = null;
    mcpEndpointEdited = false;
    mcpAnalysisDismissed = false;
    clearMcpCheck();
    refreshMcpCheck();
    resetResult();
    if (baseForm) render(baseForm);
  }
}

// Файлы и анкета до анализа (этап 13). Не загрузились — страница работает как раньше: после анализа.
async function start() {
  try {
    const response = await fetch("/form");
    if (response.ok) baseForm = await response.json();
  } catch {
    // без списка до анализа
  }
  restore();
}

start();
