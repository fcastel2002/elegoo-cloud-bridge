// Stands in for the slicer that Elegoo's pages expect around them. They send requests through
// window.wx.postMessage (renamed __elegooCloud while serving) and read the answers in window.HandleStudio.
(function () {
  "use strict";
  const page = JSON.parse(document.getElementById("elegoo-cloud-page").textContent);

  if (page.signIn) {
    const agent = navigator.userAgent + " ElegooSlicer/1.3.0";
    Object.defineProperty(navigator, "userAgent", { get: () => agent });
  } else {
    // The printer page reads its parameters from the address when it starts. It only speaks English and Chinese.
    history.replaceState(null, "", "/?" + new URLSearchParams({ sn: page.serial, ip: location.host, lang: "en_US" }));
  }

  async function post(path, body) {
    const answer = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
    });
    if (!answer.ok) throw new Error(await answer.text());
    return answer.json();
  }

  function openInBrowser(url) {
    if (!/^https:\/\//.test(url || "")) return;
    window.open(url, "_blank"); // OrcaSlicer hands new windows to the default browser.
  }

  const requests = {
    // Sign-in page
    "report.getClientUserInfo": async () => ({}),
    "report.notLogged": async () => ({}),
    "report.refreshToken": async () => ({}),
    "report.websiteOpen": async (params) => openInBrowser(params && params.url),
    "report.userInfo": async (info) => {
      await post("/bridge/sign-in", info);
      location.replace("/");
    },
    // Printer page
    getRtcToken: async () => {
      const answer = await fetch("/bridge/video");
      if (!answer.ok) throw new Error(await answer.text());
      return answer.json();
    },
    get_sn: async () => ({ sn: page.serial }),
  };

  window.__elegooCloud = {
    async postMessage(text) {
      const { id, method, type, params } = JSON.parse(text);
      if (type !== "request") return;
      const answer = { id, method, type: "response", code: 0, message: "success", data: null };
      try {
        answer.data = requests[method] ? await requests[method](params) : null;
      } catch (error) {
        answer.code = 1;
        answer.message = error.message;
      }
      window.HandleStudio(answer);
    },
  };
})();
