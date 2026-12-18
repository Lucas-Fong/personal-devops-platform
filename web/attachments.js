"use strict";
// Pending files stay in this tab until submission. The keys prevent cross-project drafts.
const intake = (() => {
  const pending = new Map();
  const newKey = () => "new:" + selected;
  const replyKey = () => "reply:" + current;
  const keyFor = field => field === "prompt" ? newKey() : replyKey();
  const entries = key => pending.get(key) || [];
  const limit = 20 * 1024 * 1024;
  const size = value => value < 1024 ? value + " B" :
    value < 1048576 ? Math.ceil(value/1024) + " KB" : (value/1048576).toFixed(1) + " MB";
  const image = type => /^image\/(png|jpe?g|gif|webp)$/i.test(type);
  const name = item => item.file?.name || item.name || "粘贴的图片.png";
  function choose(field) {
    return '<button type="button" class="btn flat pick-file" data-pick="' + field +
      '" title="选择文件、拖入文件或粘贴截图。每次最多 10 个，合计 20 MB" aria-label="添加附件">' + icon("clip") +
      '<span>附件</span></button><input type="file" hidden multiple data-files="' + field + '" aria-label="选择附件">';
  }
  function card(item, job) {
    const file = item.file || item, title = name(item);
    const url = job ? "/api/attachment/" + job.id + "/" + item.id : item.url;
    const caption = (job ? item.source + " · " : "") + size(file.size);
    const picture = image(file.type);
    const badge = picture ? '<img alt="" src="' + esc(url) + '">' :
      '<span class="file-ext">' + esc((title.match(/\.([A-Za-z0-9]{1,6})$/)?.[1] || "文件").toUpperCase()) + '</span>';
    const content = badge + '<span class="file-info"><b>' + esc(title) + '</b><small>' + esc(caption) + '</small></span>';
    const link = picture ? '<button type="button" class="file-main" data-preview="' + esc(url) +
      '" title="' + esc(title) + '" aria-label="预览 ' + esc(title) + '">' + content + '</button>' :
      '<a class="file-main" href="' + esc(url) + '" title="' + esc(title) +
      '" download="' + esc(title) + '" aria-label="下载 ' + esc(title) + '">' + content + '</a>';
    const action = job ? '<a class="file-action" href="' + esc(url) + '" download="' + esc(title) +
      '" title="下载原件" aria-label="下载原件 ' + esc(title) + '">' + icon("download") + '</a>' :
      '<button type="button" class="file-action" data-remove="' + item.id +
      '" aria-label="移除 ' + esc(title) + '" title="移除附件">' + icon("close") + '</button>';
    return '<div class="file-card">' + link + action + '</div>';
  }
  function saved(job) {
    if (!job.attachments?.length) return "";
    return '<div class="file-grid">' + job.attachments.map(item => card(item, job)).join("") + '</div>';
  }
  function render(field) {
    const slot = $(field + "-files");
    if (!slot) return;
    const list = entries(keyFor(field));
    const manual = (field === "prompt" ? currentProject() : activeJob())?.kind === "manual";
    slot.hidden = list.length === 0;
    slot.innerHTML = list.length ? '<div class="file-grid">' + list.map(item => card(item)).join("") +
      '</div><div class="file-hint">' + list.length + ' 个附件 · ' +
      size(list.reduce((n, x) => n + x.file.size, 0)) +
      ' / 20 MB · ' + (manual ? '保存在本机' : '供 Codex 读取') + '，附件不同步到 Notion</div>' : "";
  }
  function changed(field) {
    if (field === "prompt") input.dispatchEvent(new Event("input"));
    render(field);
  }
  function add(field, files) {
    if (!files.length || !$(field)) return;
    const key = keyFor(field), list = entries(key);
    if (files.length + list.length > 10) return toast("每次最多上传 10 个附件");
    if (files.some(f => !f.size)) return toast("请移除空文件或文件夹后重新选择");
    if (files.reduce((n,f)=>n+f.size,0) + list.reduce((n,x)=>n+x.file.size,0) > limit)
      return toast("每次附件合计不能超过 20 MB");
    pending.set(key, list.concat(files.map(file => ({
      file, id:crypto.randomUUID(),
      url:URL.createObjectURL(image(file.type) ? file : file.slice(0,file.size,"application/octet-stream"))
    }))));
    changed(field);
  }
  function discard(key, items) {
    const remaining = entries(key).filter(x => !items.includes(x));
    if (remaining.length) pending.set(key, remaining);
    else pending.delete(key);
    for (const item of items) URL.revokeObjectURL(item.url);
  }
  function batch(field) {
    const key = keyFor(field), items = entries(key).slice();
    return {
      length:items.length,
      async encode() {
        return Promise.all(items.map(item => new Promise((resolve,reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve({name:name(item), data:reader.result.split(",")[1]});
          reader.onerror = reader.onabort = () => reject(Error("无法读取附件，请检查原文件后重新选择"));
          reader.readAsDataURL(item.file);
        })));
      },
      clear() {
        discard(key, items);
        if (key === keyFor(field)) render(field);
      }
    };
  }
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-pick],[data-remove],[data-preview],[data-close-image]");
    if (!button) return;
    const {pick, remove, preview} = button.dataset;
    if (pick) document.querySelector('[data-files="' + pick + '"]').click();
    else if (remove) {
      const field = button.closest("#composer") ? "prompt" : "feedback", key = keyFor(field);
      discard(key, entries(key).filter(item => item.id === remove));
      changed(field);
    } else if (preview) {
      const dialog = $("image-viewer");
      dialog.querySelector("img").src = preview;
      dialog.querySelector("strong").textContent = button.title;
      dialog.showModal();
    } else $("image-viewer").close();
  });
  document.addEventListener("change", event => {
    const field = event.target.dataset.files;
    if (!field) return;
    add(field, Array.from(event.target.files));
    event.target.value = "";
  });
  document.addEventListener("paste", event => {
    const field = event.target.id;
    if (!["prompt", "feedback"].includes(field)) return;
    const data = event.clipboardData;
    if (data?.files.length) {
      event.preventDefault();
      add(field, Array.from(data.files));
    } else if (data?.getData("text/uri-list").startsWith("file://")) {
      event.preventDefault();
      toast("剪贴板只有文件路径，请拖入文件或点击「附件」");
    }
  });
  for (const type of ["dragenter","dragover","dragleave","drop"]) {
    document.addEventListener(type, event => {
      const transfer = event.dataTransfer;
      if (!transfer?.types.includes("Files")) return;
      event.preventDefault();
      const zone = event.target.closest("#composer, .reply-compose");
      if (type === "dragleave" && zone?.contains(event.relatedTarget)) return;
      document.querySelectorAll(".drop-ready").forEach(n => n.classList.remove("drop-ready"));
      if (!zone) { if (type === "drop") toast("请将文件拖到需求输入框"); return; }
      if (type === "drop") add(zone.id === "composer" ? "prompt" : "feedback", Array.from(transfer.files));
      else if (type !== "dragleave") { transfer.dropEffect = "copy"; zone.classList.add("drop-ready"); }
    });
  }
  return {choose,render,saved,batch};
})();
