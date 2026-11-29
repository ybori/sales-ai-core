// アプリに同梱した画面。作業フォルダの準備ができていれば、管理画面を窓に表示する。
const { invoke } = window.__TAURI__.core;
const $ = (id) => document.getElementById(id);

function show(title, message, isError) {
  $("title").textContent = title;
  $("message").textContent = message;
  $("message").className = isError ? "error" : "muted";
  $("actions").hidden = !isError;
}

async function start() {
  const st = await invoke("app_status");
  $("version").textContent = "v" + st.version;
  if (st.workspace) $("where").textContent = "作業フォルダ: " + st.workspace;
  if (!st.ready) {
    show("初回の準備がまだです", "このあとの更新で、ここから準備できるようになります。", false);
    return;
  }
  show("起動しています…", "管理画面を準備しています。少しお待ちください。", false);
  try {
    await invoke("open_admin");
  } catch (e) {
    show("起動できませんでした", String(e), true);
  }
}

$("retry").addEventListener("click", start);
start();
