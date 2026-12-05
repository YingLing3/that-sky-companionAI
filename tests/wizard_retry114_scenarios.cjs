const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const file = path.join(__dirname, "../app/web/wizard.js");
const source = fs.readFileSync(file, "utf8").replace(
  'if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);\n  else boot();',
  'window.test = {bindAction, refresh};');
const nodes = new Map();
function el(id) {
  if (!nodes.has(id)) nodes.set(id, {
    hidden: true, disabled: false, textContent: "", dataset: {},
    classList: {contains: name => name === "wz-result" && id === "wz-starter-msg"},
    addEventListener: (name, fn) => { el(id)[name] = fn; }
  });
  return nodes.get(id);
}
const window = {addEventListener() {}};
const document = {getElementById: el};
vm.runInNewContext(source, {
  window, document, setTimeout, clearTimeout, AbortController,
  fetch: async (route) => {
    throw new Error("synthetic details: connection reset");
  }
});
(async () => {
  const {bindAction, refresh} = window.test;
  const button = el("wz-starter-plan");
  button.textContent = "查看下载大小";
  let count = 0;
  bindAction("wz-starter-plan", async () => {
    if (++count === 1) {
      button.disabled = true;
      throw new Error("masked stack");
    }
    return true;
  }, "wz-starter-msg");
  await button.click();
  assert.equal(button.disabled, false);
  assert.match(button.textContent, /^重试/);
  assert.match(el("wz-starter-msg").textContent, /重试/);
  assert.doesNotMatch(el("wz-starter-msg").textContent, /masked stack/);
  await button.click();
  assert.equal(button.textContent, "查看下载大小");
  assert.equal(count, 2);
  assert.equal((await refresh()).ok, false);
  assert.equal(el("wz-summary-error").hidden, false);
  assert.match(el("wz-summary-error-text").textContent, /重试读取向导/);
})().catch(error => { console.error(error); process.exitCode = 1; });
