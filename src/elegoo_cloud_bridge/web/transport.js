// Runs Agora's RTM SDK for the plugin: signs in, publishes commands and passes on what arrives. See link.py.
(function () {
  "use strict";

  // Browsers slow down the timers of hidden pages to one a minute, which would drop the connection. The timers of
  // a worker keep their pace. This has to happen before the SDK loads.
  const clock = new Worker(URL.createObjectURL(new Blob([`
    const running = new Map();
    onmessage = ({ data: { op, id, delay } }) => {
      if (op === "clear") { const stop = running.get(id); running.delete(id); if (stop) stop(); return; }
      if (op === "interval") { const t = setInterval(() => postMessage(id), delay); running.set(id, () => clearInterval(t)); }
      else { const t = setTimeout(() => { running.delete(id); postMessage(id); }, delay); running.set(id, () => clearTimeout(t)); }
    };`], { type: "text/javascript" })));
  const callbacks = new Map();
  let lastTimer = 1e9; // Far from the browser's own numbers.
  clock.onmessage = ({ data: id }) => {
    const entry = callbacks.get(id);
    if (!entry) return;
    if (entry.once) callbacks.delete(id);
    entry.run();
  };
  function schedule(op, run, delay, args) {
    const id = ++lastTimer;
    callbacks.set(id, { run: () => run(...args), once: op === "timeout" });
    clock.postMessage({ op, id, delay: Math.max(0, Number(delay) || 0) });
    return id;
  }
  function clear(id) {
    if (callbacks.delete(id)) clock.postMessage({ op: "clear", id });
  }
  window.setTimeout = (run, delay, ...args) => schedule("timeout", run, delay, args);
  window.setInterval = (run, delay, ...args) => schedule("interval", run, delay, args);
  window.clearTimeout = window.clearInterval = clear;

  let socket, attempt = 0;
  let rtm = null;
  const clients = new Map(); // The SDK allows one instance per user, which can sign in and out again and again.

  const tell = (message) => {
    if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
  };
  const codeOf = (error) => (error && (error.errorCode ?? error.code)) ?? String(error);

  function create(appId, user) {
    const client = new AgoraRTM.RTM(appId, user, { logLevel: "none", logUpload: false });
    client.addEventListener("message", ({ message }) => {
      tell({ op: "message", text: typeof message === "string" ? message : new TextDecoder().decode(message) });
    });
    client.addEventListener("linkState", ({ currentState, reasonCode }) => {
      // The SDK recovers from DISCONNECTED by itself, but not from these.
      if (currentState === "FAILED" || currentState === "SUSPENDED") tell({ op: "state", attempt, state: "failed", code: reasonCode });
    });
    client.addEventListener("tokenPrivilegeWillExpire", () => tell({ op: "renew" }));
    return client;
  }

  async function disconnect() {
    attempt = 0;
    try {
      if (rtm) await rtm.logout();
    } catch (_) { /* It was not signed in any more. */ }
  }

  async function connect({ appId, user, token, channel, attempt: number }) {
    await disconnect();
    attempt = number;
    try {
      if (!clients.has(user)) clients.set(user, create(appId, user));
      rtm = clients.get(user);
      await rtm.login({ token });
      await rtm.subscribe(channel, { withMessage: true, withPresence: true });
      if (attempt === number) tell({ op: "state", attempt, state: "connected" });
    } catch (error) {
      if (attempt === number) tell({ op: "state", attempt, state: "failed", code: codeOf(error) });
    }
  }

  async function publish({ id, channel, text }) {
    try {
      await rtm.publish(channel, text, { channelType: "USER", customType: "PlainText" });
    } catch (error) {
      tell({ op: "refused", id, code: codeOf(error) });
    }
  }

  function open() {
    socket = new WebSocket(`ws://${location.host}/bridge/transport`);
    socket.onmessage = ({ data }) => {
      const message = JSON.parse(data);
      if (message.op === "connect") connect(message);
      else if (message.op === "publish") publish(message);
      else if (message.op === "disconnect") disconnect();
      else if (message.op === "renew" && rtm) rtm.renewToken(message.token).catch(() => {});
    };
    socket.onclose = () => {
      disconnect();
      setTimeout(open, 3000);
    };
  }
  window.addEventListener("load", open);

  // Only in the plugin's own panel: OrcaSlicer asks for permissions on its main thread, and a message from this
  // page is how the plugin gets there.
  window.addEventListener("load", () => {
    if (window.orca) {
      window.orca.onMessage((message) => window.orca.postMessage(message));
      window.orca.postMessage({ op: "ready" });
    }
  });
})();
