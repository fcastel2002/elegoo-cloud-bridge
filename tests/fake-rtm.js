// Agora's SDK as far as transport.js uses it, connected to fake_elegoo.py.
window.AgoraRTM = {
  RTM: class {
    static users = new Set();
    constructor(appId, user) {
      if (window.AgoraRTM.RTM.users.has(user)) throw { errorCode: -10027 }; // The real one refuses too.
      window.AgoraRTM.RTM.users.add(user);
    }
    listeners = {};
    waiting = new Map();
    number = 0;
    addEventListener(name, listener) { this.listeners[name] = listener; }
    login() {
      return new Promise((resolve, reject) => {
        this.socket = new WebSocket("ws://127.0.0.1:FAKE_PORT/rtm");
        this.socket.onopen = resolve;
        this.socket.onerror = () => reject({ errorCode: -1 });
        this.socket.onmessage = ({ data }) => {
          const { message, accepted, refused, code } = JSON.parse(data);
          if (message) this.listeners.message({ message: new TextEncoder().encode(message) });
          else {
            const { resolve, reject } = this.waiting.get(accepted ?? refused);
            refused ? reject({ errorCode: code }) : resolve();
          }
        };
      });
    }
    async subscribe() {}
    async renewToken() {}
    async logout() { this.socket.close(); }
    publish(channel, text) {
      return new Promise((resolve, reject) => {
        this.waiting.set(++this.number, { resolve, reject });
        this.socket.send(JSON.stringify({ number: this.number, channel, text }));
      });
    }
  },
};
