"""The two pages remote play serves: the player, and the one shown to a browser that has no key. They are plain
strings with no outside files, so a phone on the network needs nothing but this PC"""

STYLE = """
* { box-sizing: border-box; }
html, body { margin: 0; height: 100%; background: #0b0b10; color: #e6e6ee; overscroll-behavior: none;
  font: 14px ui-monospace, "SF Mono", Menlo, Consolas, "DejaVu Sans Mono", monospace; }
button, input { font: inherit; color: inherit; background: #17171f; border: 1px solid #2c2c3a; border-radius: 3px;
  padding: 8px 12px; min-height: 40px; }
button:active { background: #23233a; }
button:focus-visible, input:focus-visible { outline: 2px solid #19e3d6; outline-offset: 1px; }
.muted { color: #8a8aa0; }
.title { font-weight: 700; letter-spacing: .08em; text-shadow: -1px 0 #ff2bd6, 1px 0 #19e3d6; }
"""

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<title>Androidbox</title>
<style>""" + STYLE + """
body { display: flex; flex-direction: column; }
header { display: flex; gap: 8px; align-items: center; padding: 8px; flex-wrap: wrap; }
header .title { margin-right: 8px; }
#instances { display: flex; gap: 6px; flex-wrap: wrap; flex: 1; }
#instances button[aria-pressed=true] { border-color: #19e3d6; }
main { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: center; padding: 0 8px; }
#screen { max-width: 100%; max-height: 100%; background: #000; border-radius: 3px; touch-action: none;
  user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; cursor: pointer; }
#message { position: absolute; text-align: center; padding: 16px; }
footer { display: flex; gap: 6px; padding: 8px; flex-wrap: wrap; }
footer input { flex: 1; min-width: 120px; }
</style></head><body>
<header><span class="title">ANDROIDBOX</span><div id="instances"></div></header>
<main><img id="screen" alt="屏幕" draggable="false" hidden><div id="message" class="muted">正在查找运行中的实例…</div></main>
<footer>
<button data-key="BACK" aria-label="返回">返回</button>
<button data-key="HOME" aria-label="主页">主页</button>
<button data-key="APP_SWITCH" aria-label="最近应用">最近</button>
<input id="text" type="text" placeholder="在这里输入 按回车发送" autocomplete="off" autocapitalize="off">
<button id="send">发送</button>
<button data-key="BACKSPACE" aria-label="删除">删除</button>
</footer>
<script>
"use strict";
const screen = document.getElementById("screen"), message = document.getElementById("message");
const list = document.getElementById("instances");
let current = sessionStorage.getItem("instance"), known = "", watching = null;

function say(text) { message.textContent = text; message.hidden = !text; }

async function refresh() {
  let reply;
  try { reply = await fetch("/api/instances", {cache: "no-store"}); } catch (e) { say("连不上 Androidbox"); return; }
  if (reply.status === 403) { say("这个链接已失效 请到 Androidbox 里获取新链接"); return; }
  const items = (await reply.json()).instances;
  const signature = JSON.stringify(items);
  if (signature !== known) {
    known = signature;
    list.replaceChildren();
    for (const item of items) {
      const chip = document.createElement("button");
      chip.textContent = item.name;
      chip.dataset.id = item.id;
      chip.onclick = () => choose(item.id);
      list.append(chip);
    }
  }
  if (!items.some(item => item.id === current)) current = items.length ? items[0].id : null;
  show();
}

function choose(id) { current = id; sessionStorage.setItem("instance", id); show(); }

function show() {
  for (const chip of list.children) chip.setAttribute("aria-pressed", chip.dataset.id === current);
  if (!current) {
    watching = null; screen.hidden = true; screen.removeAttribute("src");
    say("没有正在运行的实例 请在 Androidbox 里启动一个"); return;
  }
  say(""); screen.hidden = false;
  if (watching !== current) { watching = current; screen.src = "/screen/" + encodeURIComponent(current) + "?" + Date.now(); }
}

// The stream ends when the instance stops or the link changes. Look again shortly instead of showing a dead picture
screen.onerror = () => { watching = null; setTimeout(refresh, 1000); };

// Input is sent in order, one request at a time, so a touch up never overtakes its moves
let queue = [], sending = false, moves = new Map(), flushTimer = 0;
async function flush() {
  flushTimer = 0;
  for (const event of moves.values()) queue.push(event);
  moves.clear();
  if (sending || !queue.length || !current) return;
  sending = true;
  const events = queue.splice(0, 100);
  try {
    await fetch("/input/" + encodeURIComponent(current), {method: "POST", body: JSON.stringify({events}),
      headers: {"Content-Type": "application/json"}, keepalive: true});
  } catch (e) {}
  sending = false;
  if (queue.length) flush();
}
function push(event) { queue.push(event); flush(); }
function later() { if (!flushTimer) flushTimer = setTimeout(flush, 20); }

const slots = new Map();
function point(event) {
  const box = screen.getBoundingClientRect();
  const clamp = value => Math.min(1, Math.max(0, value));
  return {x: clamp((event.clientX - box.left) / box.width), y: clamp((event.clientY - box.top) / box.height)};
}
screen.addEventListener("pointerdown", event => {
  if (slots.size >= 5) return;
  let slot = 0; while ([...slots.values()].includes(slot)) slot++;
  slots.set(event.pointerId, slot);
  screen.setPointerCapture(event.pointerId);
  push({t: "down", id: slot, ...point(event)});
  event.preventDefault();
});
screen.addEventListener("pointermove", event => {
  if (!slots.has(event.pointerId)) return;
  const slot = slots.get(event.pointerId);
  moves.set(slot, {t: "move", id: slot, ...point(event)});
  later();
});
function lift(event) {
  if (!slots.has(event.pointerId)) return;
  const slot = slots.get(event.pointerId);
  slots.delete(event.pointerId);
  moves.delete(slot);
  push({t: "up", id: slot, ...point(event)});
}
screen.addEventListener("pointerup", lift);
screen.addEventListener("pointercancel", lift);
screen.addEventListener("contextmenu", event => event.preventDefault());

for (const key of document.querySelectorAll("[data-key]")) key.onclick = () => push({t: "key", name: key.dataset.key});
const box = document.getElementById("text");
function sendText() {
  if (box.value) { push({t: "text", text: box.value.slice(0, 500)}); box.value = ""; }
  else push({t: "key", name: "ENTER"});
}
document.getElementById("send").onclick = sendText;
box.addEventListener("keydown", event => { if (event.key === "Enter") { event.preventDefault(); sendText(); } });

refresh(); setInterval(refresh, 4000);
</script></body></html>
"""

REFUSAL = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Androidbox</title><style>""" + STYLE + """
body { display: flex; align-items: center; justify-content: center; padding: 24px; text-align: center; }
</style></head><body><div><p class="title">ANDROIDBOX</p>
<p class="muted">这个页面需要用链接打开 请打开 Androidbox 里 远程游玩 下显示的链接</p></div>
<script>
// The key comes after the # in the link, which the browser keeps to itself. Hand it over once, to set a cookie
const match = /^#k=([^&]+)$/.exec(location.hash);
if (match && !location.search) location.replace("/?k=" + match[1]);
</script></body></html>
"""
