import { pendingFor, saveCapture, removeCapture } from "./outbox.mjs";

const byId = id => document.getElementById(id);
const preview = byId("preview");
const pause = byId("pause");
pause.checked = sessionStorage.getItem("pause-photo-demo") === "yes";
let state, working = false, pending = [];
let message = "";

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
  };
  const response = await fetch("/api/" + path, options);
  const result = await response.json();
  if (!response.ok) throw Error(result.error || "收件服務暫時無法使用。");
  return result;
}

function draw(item, step, version) {
  const ctx = preview.getContext("2d");
  ctx.fillStyle = step === "slate" ? "#aab6b4" : "#e8d9c0";
  ctx.fillRect(0, 0, 640, 320);
  ctx.save();
  ctx.translate(320, 160);
  ctx.rotate(version % 2 ? -0.035 : 0.025);
  ctx.fillStyle = "#fcfaf0";
  ctx.fillRect(-177, -103, 354, 206);
  ctx.fillStyle = item === "circle" ? "#39746e" : "#be714c";
  if (item === "circle") {
    ctx.beginPath();
    ctx.arc(-43, 0, 72, 0, Math.PI * 2);
    ctx.fill();
  } else {
    ctx.fillRect(-109, -66, 132, 132);
  }
  ctx.fillStyle = "#657a75";
  for (let index = 0; index < 3; index++) ctx.fillRect(62, -27 + index * 22, 58 - index * 9, 7);
  ctx.restore();
}

function currentItem() { return state?.items.find(item => item.mine); }
function lastShot() { return state.versions.find(row => row.item === currentItem()?.id); }
function nextStep() {
  return Object.keys(state.steps).find(step =>
    !state.versions.some(row => row.item === currentItem()?.id && row.step === step));
}
function element(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

function render() {
  byId("notice").textContent = message;
  if (!state) return;
  const held = currentItem();
  const waiting = pending.length > 0;
  byId("operator").textContent = "拍攝者 " + String(state.owner).padStart(2, "0");
  byId("progress").textContent = state.done + " / " + state.total;
  byId("bar").max = state.total;
  byId("bar").value = state.done;
  byId("queue").textContent = "待傳 " + pending.length;
  byId("queue").classList.toggle("pending", waiting);
  byId("pick").hidden = Boolean(held);
  byId("capture").hidden = !held;
  byId("refresh").disabled = working;
  byId("retry").disabled = working || !waiting || pause.checked;
  pause.disabled = working;
  if (!held) {
    const choices = byId("choices");
    choices.replaceChildren();
    for (const item of state.items) {
      const row = element("div", "");
      row.className = "item";
      const label = element("div", "");
      const title = element("strong", item.name);
      const swatch = element("i", "");
      swatch.className = "swatch " + item.id;
      title.prepend(swatch);
      label.append(title, element("small", item.done + " / " + Object.keys(state.steps).length + " 個任務已收件"));
      const button = element("button", item.busy ? "使用中" : "領取");
      button.disabled = working || item.busy || waiting;
      button.setAttribute("aria-label", item.name + " " + button.textContent);
      button.onclick = () => act(async () => { state = await api("claim", {item: item.id}); message = "已領取色卡。"; });
      row.append(label, button);
      choices.append(row);
    }
  } else {
    const next = nextStep(), last = lastShot();
    byId("subject").textContent = held.name;
    byId("instruction").textContent = next ? "下一張使用" + state.steps[next] + "。" : "這張色卡的任務已收齊，可以歸還。";
    draw(held.id, next || last.step, next ? 1 : last.version);
    byId("take").disabled = working || waiting || !next;
    byId("retake").disabled = working || waiting || !last;
    byId("retake").title = last ? "重拍" + state.steps[last.step] : "";
    byId("release").disabled = working || waiting;
  }
  const recent = state.versions.slice(0, 3).map(row => {
    const item = state.items.find(entry => entry.id === row.item);
    return element("li", item.name + " · " + state.steps[row.step] + "　v" + row.version);
  });
  byId("receipts").replaceChildren(...recent);
}

async function act(action) {
  if (working) return;
  working = true;
  render();
  try { await action(); }
  catch (error) { message = (pending.length ? "原圖保留待傳。" : "") + error.message; }
  finally { working = false; render(); }
}

async function synchronize() {
  pending = await pendingFor(state.queue_owner);
  if (pause.checked && pending.length) {
    message = "影像已存入這個瀏覽器，恢復傳送後才計入進度。";
    return;
  }
  for (const record of pending) {
    const ack = await api("photo", record.payload);
    if (ack.attempt !== record.id || ack.version !== record.payload.previous + 1 || ack.digest !== record.digest) {
      throw Error("收件回覆與影像不符。");
    }
    await removeCapture(record.id);
    message = ack.version > 1 ? "重拍已收件，前一版本已保留。" : "已收到影像，進度已更新。";
  }
  pending = await pendingFor(state.queue_owner);
  state = await api("state");
}

async function capture(replace) {
  const item = currentItem().id;
  const last = lastShot();
  const step = replace ? last.step : nextStep();
  const previous = replace ? last.version : 0;
  draw(item, step, previous + 1);
  const image = preview.toDataURL("image/png").split(",")[1];
  const bytes = Uint8Array.from(atob(image), character => character.charCodeAt(0));
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  const digest = Array.from(hash, byte => byte.toString(16).padStart(2, "0")).join("");
  const id = crypto.randomUUID();
  const record = { id, owner: state.queue_owner, saved_at: new Date().toISOString(), digest,
    payload: { attempt: id, item, step, previous, image } };
  await saveCapture(record);
  await synchronize();
}

byId("take").onclick = () => act(() => capture(false));
byId("retake").onclick = () => act(() => capture(true));
byId("refresh").onclick = byId("retry").onclick = () => act(synchronize);
byId("release").onclick = () => act(async () => {
  state = await api("return", {item: currentItem().id});
  message = "已歸還，可由下一位領取。";
});
pause.onchange = () => act(async () => {
  sessionStorage.setItem("pause-photo-demo", pause.checked ? "yes" : "no");
  message = pause.checked ? "已暫停傳送，仍可擷取下一張示意圖。" : "傳送已恢復。";
  await synchronize();
});
window.addEventListener("online", () => { if (state && !pause.checked) act(synchronize); });
act(async () => {
  state = await api("session", {});
  message = state.done ? "已恢復上次的收件進度。" : "尚無收件紀錄。";
  await synchronize();
});
