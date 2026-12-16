// Проверка обработчиков страницы без подключения к рабочим сервисам.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

function page() {
  const elements = {};
  function element(id) {
    if (!elements[id]) {
      elements[id] = {
        value: "", hidden: true, validity: {}, options: [],
        set innerHTML(text) { this.html = text; this.options = []; },
        get innerHTML() { return this.html; },
        get selectedOptions() {
          return [this.options.find(item => item.value === this.value) || this.placeholder];
        },
        placeholder: {textContent: "Все"},
        add(option) { this.options.push(option); }, appendChild() {}
      };
    }
    return elements[id];
  }
  const app = {
    MAIN_API: "", REPORTS_API: "", URLSearchParams,
    document: {getElementById: element, createElement: () => ({}), addEventListener() {}},
    Option: class {
      constructor(text, value) { this.textContent = text; this.value = String(value); }
    },
    confirm: () => true,
    clearTimeout() {}, setTimeout() {}
  };
  const source = fs.readFileSync(path.join(__dirname, "../frontend/app.js"), "utf8");
  vm.runInNewContext(source, app);
  element("expAmount").value = "10";
  element("expDate").value = "2026-11-01";
  element("expCategory").value = "1";
  return {app, element};
}

const category = {id: 1, name: "Еда", version: 1};
const expense = {id: 1, amount: "10.00", date: "2026-11-01", version: 1};

test("Двойное нажатие и запоздалая история после добавления", async () => {
  const {app, element} = page();
  let finishHistory, finishSave;
  let posts = 0, loads = 0;
  app.request = (url, method, body) => {
    if (url === "/categories") return [category];
    if (method === "POST") {
      posts++;
      assert.equal(body.category_version, 1);
      return new Promise(resolve => { finishSave = resolve; });
    }
    loads++;
    if (loads === 1) return new Promise(resolve => { finishHistory = resolve; });
    return [expense];
  };
  await app.loadCategories();
  const first = app.loadExpenses();
  const save = app.saveExpense();
  await app.saveExpense();
  assert.equal(posts, 1);
  finishSave();
  await save;
  finishHistory([]);
  await first;
  assert.equal(loads, 2);
  assert.equal(element("saveButton").disabled, false);
  assert.equal(element("historyResultBox").hidden, false);
  assert.equal(element("expensesList").textContent, undefined);
});

test("Удаление категории скрывает старую историю", async () => {
  const {app, element} = page();
  app.request = async () => [category, {id: 2, name: "Дом", version: 1}];
  await app.loadCategories();
  element("historyCategory").value = "2";
  app.request = async () => [];
  await app.loadExpenses();
  app.request = async url => url === "/categories" ? [category] : {};
  await app.deleteCategory(2);
  assert.equal(element("historyCategory").value, "");
  assert.equal(element("historyResultBox").hidden, true);
});

test("Поздние ответы истории и отчёта не заменяют новые", async () => {
  const {app, element} = page();
  for (const group of ["history", "report"]) {
    const load = group === "history" ? app.loadExpenses : app.loadReport;
    let finish;
    element(group + "From").value = "2026-10-01";
    app.request = () => new Promise(resolve => { finish = resolve; });
    const old = load();
    element(group + "From").value = "2026-11-01";
    app.request = async () => group === "history" ? [expense] : {total_amount: "10.00"};
    await load();
    finish(group === "history" ? [] : {total_amount: "50.00"});
    await old;
  }
  assert.equal(element("expensesList").textContent, undefined);
  assert.match(element("reportResult").innerHTML, /10,00/);
});

test("Страница истории содержит не более двадцати записей", async () => {
  const {app, element} = page();
  let cards = 0;
  element("expensesList").appendChild = () => cards++;
  app.request = async () => Array(21).fill(expense);
  await app.loadExpenses();
  assert.equal(cards, 20);
  assert.equal(element("nextPage").disabled, false);
  app.request = async url => url.includes("offset=20") ? [expense] : [];
  await app.loadExpenses(20);
  assert.equal(element("nextPage").disabled, true);
  assert.equal(element("pageNumber").textContent, "Страница 2");
});

test("После ошибки старый отчёт скрыт", async () => {
  const {app, element} = page();
  app.request = async () => ({total_amount: "37.34", by_category: []});
  await app.loadReport();
  assert.equal(element("reportResultBox").hidden, false);
  app.request = async () => { throw new Error("Ошибка"); };
  await app.loadReport();
  assert.equal(element("reportResultBox").hidden, true);
  assert.equal(element("message").textContent, "Ошибка");
});

test("Переименование категории в другой вкладке", async () => {
  const {app, element} = page();
  const select = element("reportCategory");
  select.value = "1";
  select.selectedOptions[0].textContent = "Еда";
  app.request = async url => url === "/categories" ? [{...category, name: "Такси", version: 2}] : ({
    total_amount: "100.00",
    by_category: [{category_id: 1, category_name: "Такси", total: "100.00"}]
  });
  await app.loadReport();
  assert.equal(select.selectedOptions[0].textContent, "Такси");
  for (const id of ["expCategory", "historyCategory"]) {
    assert.equal(element(id).options[1].textContent, "Такси");
  }
  assert.equal(element("reportResultBox").hidden, false);
  assert.doesNotMatch(element("reportResult").innerHTML, /Еда/);
  app.request = async url => url === "/categories" ? [category] : {total_amount: "0.00", by_category: []};
  await app.loadReport();
  assert.equal(select.selectedOptions[0].textContent, "Еда");
});

test("Повторное создание категории блокируется до ответа", async () => {
  const {app, element} = page();
  element("categoryName").value = "Еда";
  let posts = 0;
  app.request = async (url, method) => {
    if (method === "POST") posts++;
    return [category];
  };
  await Promise.all([app.addCategory(), app.addCategory()]);
  assert.equal(posts, 1);
  assert.equal(element("addCategoryButton").disabled, false);
  element("categoryName").value = "Еда";
  app.request = async () => { throw new Error("Ошибка"); };
  await app.addCategory();
  assert.equal(element("categoryName").disabled, false);
  assert.equal(element("addCategoryButton").disabled, false);
});

test("При редактировании передаётся версия выбранной категории", async () => {
  const {app, element} = page();
  app.request = async () => [{...category, version: 3}];
  await app.loadCategories();
  element("expAmount").focus = () => {};
  app.renderExpenses([{...expense, category_id: 1, description: ""}]);
  app.startEditExpense(1);
  let saved;
  app.request = async (url, method, body) => { saved = {method, body}; };
  await app.saveExpense();
  assert.equal(saved.method, "PUT");
  assert.equal(saved.body.category_version, 3);
});

test("Поиск в истории не меняет параметры отчёта", () => {
  const {app, element} = page();
  element("historyComment").value = " Метро ";
  element("historyAmount").value = "10.20";
  assert.equal(app.filters("history").get("comment"), "Метро");
  assert.equal(app.filters("history").get("amount"), "10.20");
  assert.equal(app.filters("report").toString(), "");
});

test("После удаления расхода сохраняются вторая страница и фильтры", async () => {
  const {app, element} = page();
  const urls = [];
  element("historyComment").value = "метро";
  app.request = async (url, method) => {
    if (method === "DELETE") return {};
    urls.push(url);
    return urls.length === 1 ? [expense, {...expense, id: 2}] : [expense];
  };
  await app.loadExpenses(20);
  await app.deleteExpense(2);
  assert.equal(element("pageNumber").textContent, "Страница 2");
  assert.equal(urls.length, 2);
  assert.equal(urls[1], urls[0]);
});

test("При удалении последнего расхода третьей страницы открывается вторая", async () => {
  const {app, element} = page();
  const offsets = [];
  app.request = async (url, method) => {
    if (method === "DELETE") return {};
    offsets.push(new URL(url, "http://localhost").searchParams.get("offset"));
    return offsets.length === 2 ? [] : [expense];
  };
  await app.loadExpenses(40);
  await app.deleteExpense(1);
  assert.deepEqual(offsets, ["40", "40", "20"]);
  assert.equal(element("pageNumber").textContent, "Страница 2");
});

test("Синхронизация справочника сохраняет выбор во всех трёх списках", async () => {
  const {app, element} = page();
  app.request = async () => [category];
  await app.loadCategories();
  const ids = ["historyCategory", "expCategory", "reportCategory"];
  for (const id of ids) element(id).value = "1";
  app.request = async () => [{...category, version: 2, name: "Такси"}];
  await app.loadCategories(true);
  for (const id of ids) {
    assert.equal(element(id).value, "1");
    assert.equal(element(id).selectedOptions[0].textContent, "Такси");
  }
  app.request = async () => [];
  await app.loadCategories(true);
  for (const id of ids) assert.equal(element(id).value, "");
});
