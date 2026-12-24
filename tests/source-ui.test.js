const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

function run(file, code, globals) {
  const src = fs.readFileSync(file, "utf8");
  const context = vm.createContext(globals);
  vm.runInContext(src.replace(/\}\)\(\);\s*$/, code + "\n})();"), context);
  return context;
}

for (const file of ["portal/substore-helper.js", "ui-overrides/metacubexd/substore-helper.js"]) {
  test(file + " observes external changes only, preserves selection and locks all controls", async () => {
    const name = "组合 :: B::C";
    const roles = {
      switch: {}, import: {}, refresh: {}, current: {}, notice: {}, url: { value: "https://example.test/a" },
      "source-select": {
        value: "",
        set innerHTML(value) { this.value = value; },
        appendChild(option) { if (option.selected || !this.value) this.value = option.value; },
      },
    };
    const panel = {
      dataset: { hidden: "false" },
      contains: (el) => el === panel,
      querySelector: (selector) => roles[selector.split("'")[1]],
      querySelectorAll: () => Object.values(roles),
    };
    const requests = [];
    let observer, release, frames = 0;
    const context = run(file, "Object.assign(globalThis, { handleSwitch, handleImport, runPanelAction, ensureQuickPanel, readSelectedSource });", {
      document: {
        getElementById: () => panel,
        addEventListener() {},
        createElement: () => ({}),
      },
      MutationObserver: class {
        constructor(fn) { observer = fn; }
        observe() {}
      },
      window: { addEventListener() {}, requestAnimationFrame() { frames++; }, location: { pathname: "/substore/subs" } },
      async fetch(url, options) {
        requests.push({ url, options });
        let data;
        if (url.endsWith("/sources")) data = { subs: [{ kind: "sub", name: "A" }], collections: [{ kind: "collection", name }] };
        if (url.endsWith("/status")) data = { config: { sourceName: "A", sourceKind: "sub" } };
        if (options.method === "POST") {
          await new Promise((resolve) => { release = resolve; });
          data = { sync: { message: "done" } };
        }
        return { ok: true, json: async () => ({ status: "success", data }) };
      },
    });
    const initialFrames = frames;
    observer([{ target: panel }]);
    assert.equal(frames, initialFrames);
    await context.ensureQuickPanel();
    assert.equal(requests.length, 0);
    roles["source-select"].value = "collection::" + name;
    await context.runPanelAction(panel);
    assert.equal(context.readSelectedSource(panel).name, name);
    const switching = context.handleSwitch(panel);
    await context.handleSwitch(panel);
    await context.handleImport(panel);
    await context.runPanelAction(panel);
    assert.equal(roles.switch.disabled, true);
    assert.equal(roles.refresh.disabled, true);
    assert.equal(requests.length, 3);
    assert.equal(requests[2].url, "/manage-api/source-switch");
    assert.deepEqual(JSON.parse(requests[2].options.body), { kind: "collection", name });
    release();
    await switching;
    assert.equal(roles.switch.disabled, false);
    assert.equal(context.readSelectedSource(panel).name, "A");
    const importing = context.handleImport(panel);
    release();
    await importing;
    assert.deepEqual(requests.filter(r => r.options.method === "POST").map(r => r.url),
                     ["/manage-api/source-switch", "/manage-api/source-url-apply"]);
  });
}

test("subscription overlay prevents re-entry, ignores unrelated progress and refreshes nodes", async () => {
  const controls = [{}];
  const page = { dataset: { open: "true" }, querySelectorAll: () => controls };
  const notices = [];
  let release, refreshed = 0, loads = 0, actions = 0;
  const context = run("ui-overrides/metacubexd/config-helper.js", `
    renderTable = () => {};
    refresh = async message => { recordRefresh(); notices.push(message); };
    renderSyncProgress = sync => { if (sync.sync_id) throw Error("foreign task"); };
    loadCustomGroupEditorData = async () => { recordLoad(); };
    api = mockRequest;
    Object.assign(globalThis, { switchSource, deleteSource, state });
  `, {
    document: { readyState: "loading", addEventListener() {}, getElementById: () => page, querySelector: () => null },
    window: { setTimeout: () => 1, clearTimeout() {} },
    console: { warn: (message) => assert.fail(message) },
    recordRefresh: () => refreshed++, recordLoad: () => loads++, notices,
    async mockRequest(path, options) {
      if (path === "/status") return { sync: { request_id: "other", sync_id: "background" } };
      actions++;
      if (path === "/source-delete") return { active_cleared: false };
      assert.equal(path, "/source-switch");
      assert.ok(JSON.parse(options.body).requestId);
      await new Promise(resolve => { release = resolve; });
      return { sync: { message: "OK", applied: true } };
    },
  });
  const pending = context.switchSource("sub", "A");
  await context.switchSource("sub", "B");
  assert.equal(controls[0].disabled, true);
  assert.equal(actions, 1);
  release();
  await pending;
  assert.equal(refreshed, 1);
  assert.equal(loads, 1);
  assert.equal(context.state.reloadOnClose, true);
  assert.equal(controls[0].disabled, false);
  await context.deleteSource("sub", "B");
  assert.equal(notices.at(-1), "已删除订阅");
});
