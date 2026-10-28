const { JSDOM } = require("jsdom");
const base = process.argv[2];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let passed = 0, total = 0;
const check = (label, ok, detail = "") => { total++; passed += ok ? 1 : 0; console.log(`[${ok ? "OK  " : "FAIL"}] ${label}${detail ? "  " + detail : ""}`); };
async function waitFor(fn, timeout = 8000, label = "condition") {
  const end = Date.now() + timeout;
  while (Date.now() < end) { try { const v = fn(); if (v) return v; } catch (e) { } await sleep(50); }
  return null;
}

(async () => {
  const errors = [];
  const dom = await JSDOM.fromURL(base + "/", {
    runScripts: "dangerously", resources: "usable", pretendToBeVisual: true,
    beforeParse(window) {
      window.fetch = (url, opts) => fetch(new URL(url, base), opts);
      window.confirm = () => true;
      window.URL.createObjectURL = () => "blob:x";
      window.addEventListener("error", (e) => errors.push(e.message));
    },
  });
  const w = dom.window, d = w.document, $ = (s) => d.querySelector(s);
  const toasts = () => [...d.querySelectorAll(".toast")].map((t) => t.textContent);
  const cardOf = (name) => [...d.querySelectorAll(".card")].find((c) => c.querySelector(".name").textContent === name);
  const click = (node) => node.dispatchEvent(new w.Event("click", { bubbles: true }));
  const setVal = (node, v) => { node.value = v; node.dispatchEvent(new w.Event("input", { bubbles: true })); };
  const submitAdd = async () => { $("#add-form").requestSubmit(); await sleep(400); };

  check("live indicator turns on (WebSocket connected)", !!(await waitFor(() => $("#live").textContent.includes("live"))));
  check("empty state is shown", !!(await waitFor(() => /Nu urmărești nimic/.test($("#list").textContent))));
  check("key panel is open when no key is stored", !$("#key-panel").hidden);

  setVal($("#f-name"), "Fara cheie"); await submitAdd();
  check("adding without a key is blocked with a clear message", toasts().some((t) => /cheia API/i.test(t)));

  click($("#key-create")); await waitFor(() => w.localStorage.getItem("pricehawk_api_key"));
  check("API key created and stored in the browser", /^phk_/.test(w.localStorage.getItem("pricehawk_api_key") || ""));

  setVal($("#f-name"), "Laptop"); setVal($("#f-price"), "3500"); await submitAdd();
  let laptop = await waitFor(() => cardOf("Laptop"));
  check("manual asset card appears with its first price", !!laptop && /3\.500,00 RON/.test(laptop.querySelector(".price").textContent), laptop && laptop.querySelector(".price").textContent);
  check("first price badge", /primul preț/.test(laptop.textContent));

  const pricesIn = laptop.querySelectorAll(".actions input")[0], saveBtn = laptop.querySelectorAll(".actions button")[0];
  setVal(pricesIn, "3300"); click(saveBtn);
  await waitFor(() => /3\.300,00 RON/.test(cardOf("Laptop").querySelector(".price").textContent));
  laptop = cardOf("Laptop");
  check("new price saved: green down badge with amount and percent", !!laptop.querySelector(".badge.down") && /−200,00 RON \(5,71%\)/.test(laptop.querySelector(".badge.down").textContent), laptop.querySelector(".badge").textContent);

  const sel = laptop.querySelector(".actions select"), thr = laptop.querySelectorAll(".actions input")[1];
  sel.value = "below"; setVal(thr, "3000"); click([...laptop.querySelectorAll(".actions button")].find((b) => b.textContent === "+ Alertă"));
  await waitFor(() => cardOf("Laptop").querySelector(".rule"));
  check("alert rule chip is shown", /sub 3\.000,00/.test(cardOf("Laptop").querySelector(".rule").textContent));
  setVal(cardOf("Laptop").querySelectorAll(".actions input")[0], "2900"); click(cardOf("Laptop").querySelectorAll(".actions button")[0]);
  const alertToast = await waitFor(() => toasts().find((t) => /a trecut sub/.test(t)));
  check("alert.triggered arrives live over WebSocket as a toast", !!alertToast, alertToast || "");
  laptop = cardOf("Laptop");
  await waitFor(() => cardOf("Laptop").querySelector(".rule.met"));
  check("rule chip and badges reflect the met alert + lowest price", !!cardOf("Laptop").querySelector(".rule.met") && /cel mai mic preț/.test(cardOf("Laptop").textContent) && /alertă îndeplinită/.test(cardOf("Laptop").textContent));

  click([...cardOf("Laptop").querySelectorAll(".actions button")].find((b) => b.textContent === "Istoric"));
  const rows = await waitFor(() => { const r = cardOf("Laptop").querySelectorAll(".history .h"); return r.length === 3 ? r : null; });
  check("history shows 3 prices, newest first, with arrows", !!rows && /2\.900,00/.test(rows[0].textContent) && !!rows[0].querySelector(".g"), rows && rows[0].textContent);

  setVal($("#f-name"), "Sim"); $("#f-source").value = "simulator"; $("#f-source").dispatchEvent(new w.Event("change"));
  setVal($("#f-start"), "100"); setVal($("#f-vol"), "5"); setVal($("#f-refresh"), "1"); await submitAdd();
  check("simulated asset is created (form maps to source_ref '100@0.05')", !!(await waitFor(() => cardOf("Sim"))));
  const seen = new Set();
  await waitFor(() => { const c = cardOf("Sim"); if (c && c.querySelector(".price").dataset.value) seen.add(c.querySelector(".price").dataset.value); return seen.size >= 3; }, 15000);
  check("simulated price changes on its own, live (>=3 distinct prices)", seen.size >= 3, [...seen].join(", "));
  check("simulated card shows source label", /simulat · la 1s/.test(cardOf("Sim").textContent) && cardOf("Sim").querySelector(".actions button").hidden);

  setVal($("#f-name"), "Sim 2"); $("#f-source").value = "simulator"; $("#f-source").dispatchEvent(new w.Event("change"));
  setVal($("#f-start"), "100"); setVal($("#f-vol"), "5"); await submitAdd();
  check("duplicate source shows the server's message", toasts().some((t) => /already exists/i.test(t)));

  click([...cardOf("Sim").querySelectorAll(".actions button")].find((b) => b.textContent === "Șterge"));
  check("deleting removes the card", !!(await waitFor(() => !cardOf("Sim"))));
  check("no JavaScript errors happened", errors.length === 0, errors.join(" | "));

  console.log(`\nUI CHECK: ${passed}/${total} OK`);
  process.exit(passed === total ? 0 : 1);
})();
