// What the plugin adds to Elegoo's printer page: the connection problem, the file being sent, and its settings.
(function () {
  "use strict";
  const page = JSON.parse(document.getElementById("elegoo-cloud-page").textContent);
  const style = `
    :host { all: initial }
    * { box-sizing: border-box; font: 13px/1.45 "HarmonyOS Sans", "Segoe UI", system-ui, sans-serif }
    .corner { position: fixed; right: 16px; bottom: 16px; z-index: 2147483000; width: 320px; display: flex; flex-direction: column;
      align-items: flex-end; gap: 8px; color: #e8e8ea; pointer-events: none }
    .corner > * { pointer-events: auto }
    .card { width: 100%; padding: 12px 14px; border-radius: 8px; background: #2b2c30; border: 1px solid #45464c; box-shadow: 0 6px 20px #0008 }
    .card.bad { border-color: #b4534b }
    .title { font-weight: 600 }
    .quiet { color: #a5a6ad; overflow-wrap: anywhere }
    .row { display: flex; align-items: center; gap: 8px; margin-top: 10px }
    .row.end { justify-content: flex-end }
    .bar { height: 6px; margin-top: 10px; border-radius: 3px; background: #45464c; overflow: hidden }
    .bar i { display: block; height: 100%; width: 0; background: #0079d1; transition: width .4s }
    button { padding: 5px 12px; border-radius: 6px; border: 1px solid #55565d; background: none; color: inherit; cursor: pointer }
    button:hover { background: #3a3b41 }
    button.main { background: #0079d1; border-color: #0079d1; color: #fff }
    button.main:hover { background: #0a8ae6 }
    button:focus-visible, select:focus-visible, input:focus-visible { outline: 2px solid #55b0f2; outline-offset: 1px }
    button:disabled { opacity: .5; cursor: default }
    select { flex: 1; min-width: 0; padding: 4px 6px; border-radius: 6px; border: 1px solid #55565d; background: #1f2023; color: inherit }
    label { display: flex; align-items: center; gap: 8px; margin-top: 8px }
    .dot { flex: none; width: 16px; height: 16px; border-radius: 50%; border: 1px solid #fff6 }
    .group { margin-top: 12px; color: #a5a6ad }
    .pill { opacity: .75; background: #2b2c30 }
    .pill:hover { opacity: 1 }
    [hidden] { display: none !important }`;

  let state = null, dismissed = Number(sessionStorage.getItem("elegoo-cloud-dismissed")), menuOpen = false, shown = {};

  const root = document.createElement("div").attachShadow({ mode: "closed" });
  const make = (tag, properties = {}, ...children) => {
    const element = Object.assign(document.createElement(tag), properties);
    element.append(...children);
    return element;
  };
  const problem = make("div", { className: "card bad", hidden: true });
  const job = make("div", { className: "card", hidden: true });
  const menu = make("div", { className: "card", hidden: true });
  const pill = make("button", { className: "pill", type: "button", onclick: () => { menuOpen = !menuOpen; shown.menu = ""; render(); } });
  root.append(make("style", { textContent: style }), make("div", { className: "corner" }, problem, job, menu, pill));

  async function post(path, body) {
    const answer = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
    });
    await update();
    return answer;
  }
  const button = (text, run, main) => make("button", {
    type: "button", textContent: text, className: main ? "main" : "",
    onclick: async (event) => {
      const pressed = event.currentTarget;
      pressed.disabled = true;
      try { await run(); } finally { pressed.disabled = false; }
    },
  });

  // Draw a card again only when what it shows changed, so that it does not close a list the user has open.
  function draw(card, name, content, build) {
    const key = JSON.stringify(content);
    if (shown[name] === key) return;
    shown[name] = key;
    card.hidden = !content;
    card.replaceChildren(...(content ? build() : []));
  }

  function drawProblem() {
    const { problem: text, canReconnect, texts } = state;
    draw(problem, "problem", text && { text, canReconnect }, () => [
      make("div", { textContent: text }),
      ...(canReconnect ? [make("div", { className: "row end" }, button(texts.reconnect, () => post("/bridge/reconnect"), true))] : []),
    ]);
  }

  function drawJob() {
    const { texts } = state;
    const current = state.job && state.job.id !== dismissed ? state.job : null;
    const { progress, ...content } = current || {};
    draw(job, "job", current && content, () => {
      job.classList.toggle("bad", current.stage === "failed");
      const parts = [make("div", { className: "title", textContent: current.title }), make("div", { className: "quiet", textContent: current.name })];
      if (current.detail) parts.push(make("div", { className: "row", textContent: current.detail }));
      const buttons = make("div", { className: "row end" });
      if (current.stage === "choosing") {
        const lists = current.tools.map((tool, index) => {
          const list = make("select", { ariaLabel: `T${tool.t + 1} ${tool.name}` });
          list.append(make("option", { value: "", textContent: texts.choose_slot }));
          current.trays.forEach((tray, i) => list.append(make("option", {
            value: i, textContent: `${texts.slot} ${tray.tray_id + 1}: ${tray.name || tray.type} ${tray.color}`,
          })));
          list.value = current.choice[index] ?? "";
          const dot = make("span", { className: "dot" });
          const paint = () => { dot.style.background = list.value ? current.trays[list.value].color.replace("0x", "#") : "none"; };
          paint();
          const wanted = make("span", { className: "dot" });
          wanted.style.background = tool.color.replace("0x", "#");
          parts.push(make("div", { className: "row" }, wanted, make("span", { textContent: `${tool.name} →` }), dot, list));
          list.addEventListener("change", () => { paint(); check(); });
          return list;
        });
        const print = button(texts.print, () => post("/bridge/job/answer", { trays: lists.map((list) => Number(list.value)) }), true);
        const check = () => { print.disabled = lists.some((list) => list.value === ""); };
        buttons.append(button(texts.cancel, () => post("/bridge/job/cancel")), print);
        check();
      } else if (current.finished) {
        buttons.append(button(texts.close, async () => { dismissed = current.id; sessionStorage.setItem("elegoo-cloud-dismissed", dismissed); render(); }));
      } else {
        if (progress != null) parts.push(make("div", { className: "bar" }, make("i")));
        buttons.append(button(texts.cancel, () => post("/bridge/job/cancel")));
      }
      return [...parts, buttons];
    });
    const bar = job.querySelector(".bar i");
    if (bar && progress != null) bar.style.width = `${Math.round(progress * 100)}%`;
  }

  function drawMenu() {
    const { texts, settings, printers, account, serial } = state;
    const save = (changes) => post("/bridge/settings", changes);
    draw(menu, "menu", menuOpen && { settings, printers, account, serial }, () => {
      const parts = [];
      if (printers.length > 1) {
        const list = make("select", { onchange: () => save({ serial: list.value }) });
        printers.forEach((printer) => list.append(make("option", { value: printer.serial, textContent: printer.name })));
        list.value = serial;
        parts.push(make("label", {}, texts.printer, list));
      }
      parts.push(make("div", { className: parts.length ? "group" : "quiet", textContent: texts.when_printing }));
      for (const name of ["bed_leveling", "timelapse", "always_ask"]) {
        const box = make("input", { type: "checkbox", checked: settings[name], onchange: () => save({ [name]: box.checked }) });
        parts.push(make("label", {}, box, texts[name]));
      }
      const plate = make("select", { onchange: () => save({ plate: plate.value }) },
        make("option", { value: "A", textContent: texts.plate_a }), make("option", { value: "B", textContent: texts.plate_b }));
      plate.value = settings.plate;
      parts.push(make("label", {}, texts.plate, plate));
      parts.push(make("div", { className: "row" }, make("span", { className: "quiet", textContent: `${texts.account}: ${account}`, style: "flex:1" }),
        button(texts.sign_out, async () => { await post("/bridge/sign-out"); location.replace("/"); })));
      return parts;
    });
  }

  function render() {
    if (!state) return;
    pill.textContent = state.texts.settings;
    pill.ariaExpanded = String(menuOpen);
    drawProblem();
    drawJob();
    drawMenu();
  }

  async function update() {
    try {
      const answer = await fetch("/bridge/state" + (document.hidden ? "" : "?visible"));
      state = await answer.json();
    } catch (_) {
      return; // OrcaSlicer is closing or the plugin was turned off.
    }
    if (!state.signedIn || (state.serial && state.serial !== page.serial)) {
      location.replace("/");
      return;
    }
    render();
  }

  async function keepUpdating() {
    await update();
    setTimeout(keepUpdating, document.hidden ? 5000 : 1000);
  }

  window.addEventListener("load", () => {
    document.body.append(root.host);
    // A second way to reach the cloud, for when the plugin's own panel is closed.
    document.body.append(make("iframe", { src: "/bridge/transport.html", hidden: true, title: "Elegoo Cloud" }));
    keepUpdating();
  });
})();
