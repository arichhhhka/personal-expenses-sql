const pageSize = 20;
let historyOffset = 0;
let historyRequested = false;
let categoriesRequest = 0;
let categoryVersions = {};
let editingVersion = null;
let editingId = null;
let expensesCache = {};
// Независимые номера запросов истории и отчёта.
const latestRequest = {history: 0, report: 0};

function showMessage(text, isError = false) {
  const el = document.getElementById("message");
  el.textContent = text;
  if (isError) {
    el.className = "message error";
  } else {
    el.className = "message ok";
  }
  clearTimeout(showMessage._timer);
  showMessage._timer = setTimeout(function () {
    el.className = "message hidden";
  }, 4000);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function formatDate(date) {
  return escapeHtml(date.split("-").reverse().join("."));
}

// Форматирование сумм в рублях без преобразования денежных строк в Number.
const moneyFormat = new Intl.NumberFormat("ru-RU", {
  style: "currency",
  currency: "RUB"
});

function formatMoney(amount) {
  return moneyFormat.format(amount);
}

function showResult(group, visible) {
  // При скрытии результата предыдущий запрос теряет актуальность.
  if (!visible) {
    latestRequest[group] += 1;
    if (group === "history") {
      historyRequested = false;
    }
  }
  document.getElementById(group + "ResultBox").hidden = !visible;
  document.getElementById(group + "Hide").hidden = !visible;
}

function refreshAfterChange(offset = 0) {
  showResult("report", false);
  const reload = historyRequested;
  showResult("history", false);
  if (reload) {
    return loadExpenses(offset);
  }
}

function manualPeriod(group) {
  showResult(group, false);
  document.getElementById(group + "Period").value = "custom";
}

function choosePeriod(group, period) {
  showResult(group, false);
  const from = document.getElementById(group + "From");
  const to = document.getElementById(group + "To");
  if (period === "custom") {
    from.focus();
    return;
  }
  if (period === "all") {
    from.value = "";
    to.value = "";
  } else {
    const today = new Date();
    const end = new Date(Date.UTC(today.getFullYear(), today.getMonth(), today.getDate()));
    const start = new Date(end);
    if (period === "week") {
      start.setUTCDate(start.getUTCDate() - 6);
    } else {
      // Начало периода — следующий день после границы предыдущего месяца.
      start.setUTCDate(1);
      start.setUTCMonth(start.getUTCMonth() - Number(period) + 1);
      start.setUTCDate(0);
      start.setUTCDate(Math.min(end.getUTCDate(), start.getUTCDate()) + 1);
    }
    from.value = start.toISOString().slice(0, 10);
    to.value = end.toISOString().slice(0, 10);
  }
}

function filters(group) {
  const from = document.getElementById(group + "From").value;
  const to = document.getElementById(group + "To").value;
  const category = document.getElementById(group + "Category").value;
  if (from && to && from > to) {
    throw new Error("Дата начала позже даты окончания");
  }
  const params = new URLSearchParams();
  if (from) {
    params.set("from_date", from);
  }
  if (to) {
    params.set("to_date", to);
  }
  if (category) {
    params.set("category_id", category);
  }
  if (group === "history") {
    const comment = document.getElementById("historyComment").value.trim();
    const amount = document.getElementById("historyAmount");
    if (amount.validity.badInput || amount.validity.stepMismatch || amount.validity.rangeUnderflow) {
      throw new Error("Введите положительную сумму с точностью до копейки");
    }
    if (comment) params.set("comment", comment);
    if (amount.value) params.set("amount", amount.value);
  }
  return params;
}

async function request(url, method = "GET", body) {
  let response;
  try {
    response = await fetch(url, {
      method,
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body)
    });
  } catch {
    throw new Error("Не удалось связаться с сервисом");
  }
  if (!response.ok) {
    const error = await response.json().catch(function () {
      return {};
    });
    if (typeof error.detail === "string") {
      throw new Error(error.detail);
    }
    throw new Error("Проверьте введённые данные");
  }
  return response.json();
}

// Заполнение списка с сохранением ранее выбранной категории.
function fillCategories(id, categories, placeholder) {
  const select = document.getElementById(id);
  const previous = select.value;
  select.innerHTML = "";

  const first = new Option(placeholder, "");
  if (id === "expCategory") {
    first.disabled = true;
    if (categories.length === 0) {
      first.textContent = "Сначала создайте категорию";
    }
  }
  select.add(first);
  select.value = "";

  for (const category of categories) {
    select.add(new Option(category.name, category.id));
    if (String(category.id) === previous) {
      select.value = previous;
    }
  }
}

// Уведомления об изменениях справочника между вкладками приложения.
const categoryChannel = typeof BroadcastChannel === "function"
  ? new BroadcastChannel("expenses-categories")
  : null;

async function categoriesChanged() {
  categoryChannel?.postMessage("changed");
  await loadCategories();
}

async function loadCategories(sync = false) {
  const requestId = ++categoriesRequest;
  try {
    const data = await request(MAIN_API + "/categories");
    if (requestId !== categoriesRequest) {
      return;
    }
    const changed = data.length !== Object.keys(categoryVersions).length ||
      data.some(cat => categoryVersions[cat.id] !== cat.version);
    if (sync && !changed) {
      return;
    }
    const previous = document.getElementById("historyCategory").value;
    const previousReport = document.getElementById("reportCategory").value;
    categoryVersions = {};

    const list = document.getElementById("categoriesList");
    list.innerHTML = "";

    fillCategories("expCategory", data, "Выберите...");
    fillCategories("historyCategory", data, "Все");
    fillCategories("reportCategory", data, "Все");

    for (const cat of data) {
      categoryVersions[cat.id] = cat.version;
      const li = document.createElement("li");
      li.innerHTML =
        "<span>" + escapeHtml(cat.name) + "</span>" +
        '<button class="small secondary" onclick="renameCategory(' + cat.id + ')">Переименовать</button>' +
        '<button class="small danger" onclick="deleteCategory(' + cat.id + ')">Удалить</button>';
      list.appendChild(li);
    }
    if (previous !== document.getElementById("historyCategory").value) {
      refreshAfterChange();
    } else if (sync) {
      refreshAfterChange(historyOffset);
    }
    if (previousReport !== document.getElementById("reportCategory").value) {
      showResult("report", false);
    }
    return data;
  } catch (err) {
    showMessage(err.message, true);
  }
}

async function addCategory() {
  const button = document.getElementById("addCategoryButton");
  if (button.disabled) {
    return;
  }
  const input = document.getElementById("categoryName");
  const name = input.value.trim();
  if (!name) {
    showMessage("Введите название категории", true);
    return;
  }
  button.disabled = true;
  input.disabled = true;
  try {
    await request(MAIN_API + "/categories", "POST", {name});
    input.value = "";
    showMessage("Категория добавлена");
    await categoriesChanged();
  } catch (err) {
    showMessage(err.message, true);
  } finally {
    button.disabled = false;
    input.disabled = false;
  }
}

async function renameCategory(id) {
  const name = prompt("Новое название категории", document.querySelector(`#expCategory option[value="${id}"]`).textContent);
  if (name === null) {
    return;
  }
  if (!name.trim() || name.trim().length > 50) {
    showMessage("Введите название от 1 до 50 символов", true);
    return;
  }
  try {
    await request(MAIN_API + "/categories/" + id + "?version=" + categoryVersions[id], "PUT", {name: name.trim()});
    refreshAfterChange();
    await categoriesChanged();
    showMessage("Категория переименована");
  } catch (err) {
    showMessage(err.message, true);
  }
}

async function deleteCategory(id) {
  if (!confirm("Удалить категорию?")) {
    return;
  }
  try {
    await request(MAIN_API + "/categories/" + id + "?version=" + categoryVersions[id], "DELETE");
    showResult("report", false);
    showResult("history", false);
    showMessage("Категория удалена");
    await categoriesChanged();
  } catch (err) {
    showMessage(err.message, true);
  }
}

// Блокировка формы на время сохранения расхода.
function setFormDisabled(disabled) {
  const controls = ["saveButton", "expAmount", "expDate", "expCategory", "expDescription", "cancelButton"];
  for (const id of controls) {
    document.getElementById(id).disabled = disabled;
  }
}

async function saveExpense() {
  const saveButton = document.getElementById("saveButton");
  if (saveButton.disabled) {
    return;
  }
  const amount = document.getElementById("expAmount").value;
  const date = document.getElementById("expDate").value;
  const category_id = parseInt(document.getElementById("expCategory").value, 10);
  const description = document.getElementById("expDescription").value.trim();

  if (!amount || amount <= 0) {
    showMessage("Сумма должна быть больше 0", true);
    return;
  }
  if (document.getElementById("expAmount").validity.stepMismatch) {
    showMessage("Введите сумму с точностью до копейки", true);
    return;
  }
  if (!date) {
    showMessage("Укажите дату", true);
    return;
  }
  if (!category_id) {
    showMessage("Выберите категорию", true);
    return;
  }

  setFormDisabled(true);
  try {
    const expense = {amount, date, category_id, description};
    expense.category_version = categoryVersions[category_id];
    if (editingId === null) {
      await request(MAIN_API + "/expenses", "POST", expense);
      showMessage("Расход добавлен");
    } else {
      await request(MAIN_API + "/expenses/" + editingId + "?version=" + editingVersion, "PUT", expense);
      showMessage("Расход обновлён");
    }
    resetExpense();
    refreshAfterChange();
  } catch (err) {
    showMessage(err.message, true);
  } finally {
    setFormDisabled(false);
  }
}

function renderExpenses(data) {
  const container = document.getElementById("expensesList");
  container.innerHTML = "";
  expensesCache = {};

  if (!data.length) {
    container.textContent = "По выбранным условиям расходов нет";
    return;
  }

  for (const exp of data) {
    expensesCache[exp.id] = exp;

    const card = document.createElement("div");
    card.className = "expense-item";
    card.id = "expense-" + exp.id;

    let descHtml = "";
    if (exp.description) {
      descHtml = '<div class="expense-desc">' + escapeHtml(exp.description) + "</div>";
    }

    card.innerHTML =
      '<div class="expense-main">' +
        '<div class="expense-meta">' +
          '<span class="category-badge">' + escapeHtml(exp.category_name || "Без категории") + "</span>" +
          "<span>" + formatDate(exp.date) + "</span>" +
        "</div>" +
        descHtml +
      "</div>" +
      '<div class="expense-side">' +
        '<div class="expense-amount">' + formatMoney(exp.amount) + "</div>" +
        '<div class="expense-actions">' +
          '<button class="small secondary" onclick="startEditExpense(' + exp.id + ')">Изменить</button>' +
          '<button class="small danger" onclick="deleteExpense(' + exp.id + ')">Удалить</button>' +
        "</div>" +
      "</div>";

    container.appendChild(card);
  }
}

function startEditExpense(id) {
  if (document.getElementById("saveButton").disabled) {
    return;
  }
  const exp = expensesCache[id];
  editingId = id;
  editingVersion = exp.version;
  document.getElementById("expAmount").value = exp.amount;
  document.getElementById("expDate").value = exp.date;
  document.getElementById("expCategory").value = exp.category_id;
  document.getElementById("expDescription").value = exp.description;
  document.getElementById("expenseTitle").textContent = "Изменить расход";
  document.getElementById("saveButton").textContent = "Сохранить";
  document.getElementById("cancelButton").hidden = false;
  document.getElementById("expAmount").focus();
}

function resetExpense() {
  editingId = null;
  editingVersion = null;
  for (const id of ["expAmount", "expDate", "expCategory", "expDescription"]) {
    document.getElementById(id).value = "";
  }
  document.getElementById("expenseTitle").textContent = "Новый расход";
  document.getElementById("saveButton").textContent = "Добавить расход";
  document.getElementById("cancelButton").hidden = true;
}

async function loadExpenses(offset = 0) {
  historyRequested = true;
  latestRequest.history += 1;
  const requestId = latestRequest.history;
  try {
    const params = filters("history");
    // Дополнительная запись определяет наличие следующей страницы.
    params.set("limit", pageSize + 1);
    params.set("offset", offset);
    const data = await request(MAIN_API + "/expenses?" + params);
    if (requestId !== latestRequest.history) {
      return;
    }
    if (!data.length && offset > 0) {
      return loadExpenses(Math.max(0, offset - pageSize));
    }
    historyOffset = offset;
    renderExpenses(data.slice(0, pageSize));
    document.getElementById("historyPages").hidden = !offset && data.length <= pageSize;
    document.getElementById("previousPage").disabled = offset === 0;
    document.getElementById("nextPage").disabled = data.length <= pageSize;
    document.getElementById("pageNumber").textContent = "Страница " + (offset / pageSize + 1);
    showResult("history", true);
  } catch (err) {
    if (requestId !== latestRequest.history) {
      return;
    }
    showResult("history", false);
    showMessage(err.message, true);
  }
}

async function deleteExpense(id) {
  if (!confirm("Удалить расход?")) {
    return;
  }
  try {
    await request(MAIN_API + "/expenses/" + id + "?version=" + expensesCache[id].version, "DELETE");
    if (editingId === id) {
      resetExpense();
    }
    showMessage("Расход удалён");
    await refreshAfterChange(historyOffset);
  } catch (err) {
    showMessage(err.message, true);
  }
}

async function loadReport() {
  latestRequest.report += 1;
  const requestId = latestRequest.report;
  try {
    const select = document.getElementById("reportCategory");
    const categoryId = select.value;
    const data = await request(REPORTS_API + "/report?" + filters("report"));
    if (requestId !== latestRequest.report) {
      return;
    }
    let categoryName = "Все";
    if (categoryId) {
      const group = data.by_category[0];
      categoryName = select.selectedOptions[0].textContent;
      if (!group || group.category_name !== categoryName) {
        const categories = await loadCategories();
        if (requestId !== latestRequest.report) {
          return;
        }
        if (!categories) {
          showResult("report", false);
          return;
        }
        categoryName = select.selectedOptions[0].textContent;
        if (group && group.category_name !== categoryName) {
          throw new Error("Категория изменилась. Сформируйте отчёт повторно");
        }
      }
    }
    const box = document.getElementById("reportResult");
    // Числовое приближение используется только для процентов на диаграмме.
    const total = Number(data.total_amount);

    let periodLabel = "За всё время";
    if (data.from_date && data.to_date) {
      periodLabel = "Период: " + formatDate(data.from_date) + " — " + formatDate(data.to_date);
    } else if (data.from_date) {
      periodLabel = "С " + formatDate(data.from_date);
    } else if (data.to_date) {
      periodLabel = "По " + formatDate(data.to_date);
    }

    let html =
      '<div class="report-summary-card">' +
        '<span class="report-summary-label">' + periodLabel + " · " + escapeHtml(categoryName) + "</span>" +
        '<span class="report-summary-total">' + formatMoney(data.total_amount) + "</span>" +
      "</div>";

    if (data.by_category && data.by_category.length > 0) {
      html += '<div class="report-categories">';
      for (const item of data.by_category) {
        let barWidth = 0;
        if (total > 0) {
          barWidth = Number(item.total) / total * 100;
        }
        const share = Math.round(barWidth);

        html +=
          '<div class="report-cat-card">' +
            '<div class="report-cat-header">' +
              '<span class="report-cat-name">' + escapeHtml(item.category_name) + "</span>" +
              '<span class="report-cat-value">' +
                formatMoney(item.total) +
                '<span class="report-cat-share">(' + share + "%)</span>" +
              "</span>" +
            "</div>" +
            '<div class="progress-track">' +
              '<div class="progress-fill" style="width: ' + barWidth.toFixed(1) + '%"></div>' +
            "</div>" +
          "</div>";
      }
      html += "</div>";
    }

    box.innerHTML = html;
    showResult("report", true);
  } catch (err) {
    if (requestId !== latestRequest.report) {
      return;
    }
    showResult("report", false);
    showMessage(err.message, true);
  }
}

document.addEventListener("DOMContentLoaded", function () {
  for (const group of ["history", "report"]) {
    document.getElementById(group + "Category").addEventListener("change", function () {
      showResult(group, false);
    });
  }
  if (categoryChannel) {
    categoryChannel.onmessage = () => loadCategories(true);
  }
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      loadCategories(true);
    }
  });
  loadCategories();
});
