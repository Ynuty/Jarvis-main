/* ============================================================
   Один процесс на машину. Блокировка Electron при запуске
   electron.exe из исходников на Windows не срабатывает, и каждое
   открытие поднимало новое окно и новое ядро.
   Замок — файл в папке данных плюс локальный сокет: второй запуск
   просит первый показать окно и сразу выходит.
   ============================================================ */

const fs = require("fs");
const net = require("net");
const os = require("os");
const path = require("path");

let server = null;
let lockFile = "";
let ownedPid = 0;

function dataHome() {
  if (process.env.JARVIS_HOME) return process.env.JARVIS_HOME;
  if (process.platform === "win32") return path.join(process.env.APPDATA || os.homedir(), "Jarvis");
  if (process.platform === "darwin") return path.join(os.homedir(), "Library", "Application Support", "Jarvis");
  return path.join(process.env.XDG_DATA_HOME || path.join(os.homedir(), ".local", "share"), "jarvis");
}

function pidAlive(pid) {
  if (!pid || pid === process.pid) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return e.code === "EPERM";
  }
}

function readLock() {
  try {
    const info = JSON.parse(fs.readFileSync(lockFile, "utf8"));
    if (!info || typeof info.pid !== "number") return null;
    return info;
  } catch {
    return null;
  }
}

function askToShow(port) {
  return new Promise((resolve) => {
    let settled = false;
    const done = (ok) => { if (!settled) { settled = true; resolve(ok); } };
    const sock = net.connect({ port, host: "127.0.0.1" });
    sock.setTimeout(400);
    sock.on("connect", () => sock.end("show"));
    sock.on("timeout", () => { sock.destroy(); done(false); });
    sock.on("error", () => done(false));
    sock.on("close", () => done(true));
  });
}

/** true — мы единственный экземпляр. false — уже работает, окно попросили показать. */
async function claimInstance(onShow) {
  const dir = dataHome();
  fs.mkdirSync(dir, { recursive: true });
  lockFile = path.join(dir, "instance.lock");
  for (let attempt = 0; attempt < 40; attempt++) {
    let fd = null;
    try {
      fd = fs.openSync(lockFile, "wx");
    } catch (e) {
      if (e.code !== "EEXIST") throw e;
    }
    if (fd != null) {
      const srv = net.createServer((sock) => {
        sock.setTimeout(400, () => sock.destroy());
        sock.on("data", (buf) => {
          if (String(buf).includes("show")) onShow();
          sock.end();
        });
      });
      await new Promise((resolve, reject) => {
        srv.once("error", reject);
        srv.listen(0, "127.0.0.1", resolve);
      });
      const port = srv.address().port;
      fs.writeFileSync(fd, JSON.stringify({ pid: process.pid, port }));
      fs.closeSync(fd);
      server = srv;
      ownedPid = process.pid;
      return true;
    }
    let info = readLock();
    if (!info || !info.port) {
      await new Promise((r) => setTimeout(r, 50));
      info = readLock();
    }
    if (info && pidAlive(info.pid) && info.port) {
      const shown = await askToShow(info.port);
      if (shown) return false;
    }
    if (!info || !pidAlive(info.pid)) {
      try { fs.unlinkSync(lockFile); } catch { /* файл уже забрали */ }
    }
  }
  return false;
}

function releaseInstance() {
  if (server) {
    server.close();
    server = null;
  }
  if (!lockFile || ownedPid !== process.pid) return;
  try {
    const info = readLock();
    if (info && info.pid === process.pid) fs.unlinkSync(lockFile);
  } catch { /* уже удалён */ }
  ownedPid = 0;
}

module.exports = { claimInstance, releaseInstance, dataHome };
