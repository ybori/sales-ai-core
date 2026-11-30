// アプリに同梱した画面。準備ができていれば管理画面を窓に表示し、まだなら初回の準備を案内する。
const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;
const $ = (id) => document.getElementById(id);

let steps = [];
let current = null;
// アプリを更新したあとの、本体の入れ替え中か（終わったら、そのまま管理画面を開く）
let updating = false;

function boot(title, message, isError) {
  $("setup").hidden = true;
  $("boot").hidden = false;
  $("title").textContent = title;
  if (!isError) {
    const sp = document.createElement("span");
    sp.className = "spinner";
    sp.setAttribute("aria-hidden", "true");
    $("title").prepend(sp);
  }
  $("message").textContent = message;
  $("message").className = isError ? "error" : "muted";
  $("boot-actions").hidden = !isError;
}

function renderSteps() {
  const ol = $("steps");
  ol.textContent = "";
  const idx = steps.findIndex(([id]) => id === current);
  steps.forEach(([id, label], i) => {
    const li = document.createElement("li");
    li.textContent = label;
    li.dataset.id = id;
    if (idx >= 0 && i < idx) li.className = "done";
    if (i === idx) li.className = "now";
    ol.appendChild(li);
  });
}

function log(text) {
  const pre = $("log");
  pre.textContent += text + "\n";
  pre.scrollTop = pre.scrollHeight;
}

async function openAdmin() {
  boot("起動しています…", "管理画面を準備しています。少しお待ちください。", false);
  try {
    await invoke("open_admin");
  } catch (e) {
    boot("起動できませんでした", String(e), true);
  }
}

function showSetup(st) {
  $("boot").hidden = true;
  $("setup").hidden = false;
  $("where").textContent = st.workspace || "（ホームのフォルダが見つかりません）";
  $("sleep-mac").hidden = st.os !== "macos";
  $("sleep-win").hidden = st.os !== "windows";
  steps = st.steps;
  renderSteps();
  if (!st.has_bundle) {
    $("setup-error").hidden = false;
    $("setup-error").textContent = "アプリに営業AI の本体が入っていません。配布のページからアプリを入れ直してください。";
    $("start").hidden = true;
  }
}

async function startSetup() {
  $("setup-error").hidden = true;
  $("start").disabled = true;
  $("start").textContent = "準備しています…";
  $("log").textContent = "";
  try {
    await invoke("start_setup");
  } catch (e) {
    failed(String(e));
  }
}

function failed(message) {
  const li = document.querySelector(`#steps li[data-id="${current}"]`);
  if (li) li.className = "failed";
  $("setup-error").hidden = false;
  $("setup-error").textContent = message;
  $("log-box").open = true;
  $("start").hidden = false;
  $("start").disabled = false;
  $("start").textContent = "もう一度試す";
  // 入れ替えが止まっても、前の版のまま使えることが多い
  $("open-anyway").hidden = !updating;
}

async function runUpdate(st) {
  updating = true;
  showSetup(st);
  $("setup-title").textContent = `新しい版（v${st.update_to}）に入れ替えています`;
  $("setup-intro").textContent =
    "アプリを更新したので、営業AI の中身も新しい版にします。データ・営業の設定・パスワードはそのまま残ります。数分お待ちください。";
  $("setup-where").hidden = true;
  $("setup-night").hidden = true;
  $("start").hidden = true;
  await startSetup();
}

listen("setup", ({ payload }) => {
  if (payload.kind === "step") {
    current = payload.id;
    renderSteps();
  } else if (payload.kind === "line") {
    log(payload.text);
  } else if (payload.kind === "done") {
    current = null;
    document.querySelectorAll("#steps li").forEach((li) => (li.className = "done"));
    $("start").hidden = true;
    if (updating) {
      updating = false;
      openAdmin();
      return;
    }
    $("open").hidden = false;
  } else if (payload.kind === "failed") {
    failed(payload.message);
  }
});

async function start() {
  const st = await invoke("app_status");
  $("version").textContent = "v" + st.version;
  $("where").textContent = st.workspace || "（ホームのフォルダが見つかりません）";
  if (st.ready && st.update_to) {
    await runUpdate(st);
  } else if (st.ready) {
    await openAdmin();
  } else {
    showSetup(st);
  }
}

$("retry").addEventListener("click", start);
$("start").addEventListener("click", startSetup);
$("open").addEventListener("click", openAdmin);
$("open-anyway").addEventListener("click", openAdmin);
start();
