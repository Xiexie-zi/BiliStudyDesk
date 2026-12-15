"use strict";

// 本地 SVG 路径，图标装饰不依赖字体或外部资源。
const iconPaths = {
  home:"M3 10 12 3l9 7v9a2 2 0 0 1-2 2h-5v-7h-4v7H5a2 2 0 0 1-2-2Z",
  library:"M3 4v16M7 4v16M11 8v12m3-15 4-1 4 15-4 1Z",
  layers:"m3 7 9-4 9 4-9 4ZM3 12l9 4 9-4M3 17l9 4 9-4",
  queue:"M9 6h12M9 12h12M9 18h12M3 5l1.5 1.5L7 4M3 12h2m-2 6h2",
  book:"M12 6C9 4 5 4 2 5v14c3-1 7-1 10 1 3-2 7-2 10-1V5c-3-1-7-1-10 1Zm0 0v14",
  settings:"m10 2-.6 2.4-2.3 1.3-2.4-.6-2 3.5 1.8 1.8v3.2l-1.8 1.8 2 3.5 2.4-.6 2.3 1.3L10 22h4l.6-2.4 2.3-1.3 2.4.6 2-3.5-1.8-1.8v-3.2l1.8-1.8-2-3.5-2.4.6-2.3-1.3L14 2ZM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0",
  box:"M3 4h18v4H3zm2 4v12h14V8m-9 4h4",
  link:"M9.5 14.5a5 5 0 0 0 7.1 0l3-3a5 5 0 0 0-7.1-7.1L11 6m2 12-1.5 1.6a5 5 0 0 1-7.1-7.1l3-3a5 5 0 0 1 7.1 0",
  upload:"M12 16V3m-5 5 5-5 5 5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4",
  download:"M12 3v13m5-5-5 5-5-5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4",
  text:"M5 3h10l4 4v14H5ZM14 3v5h5M8 12h8m-8 4h6",
  spark:"M10 4c.8 6 2.7 8 8 9-5.3 1-7.2 3-8 9-.8-6-2.7-8-8-9 5.3-1 7.2-3 8-9Zm9-2v6m-3-3h6",
  arrow:"M4 12h16m-6-6 6 6-6 6",
  right:"m9 6 6 6-6 6",
  down:"m6 9 6 6 6-6",
  up:"m6 15 6-6 6 6",
  search:"M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM16 16l5 5",
  refresh:"M3.5 11A8.5 8.5 0 0 1 19 7l1 2m0-5v5h-5m5.5 4A8.5 8.5 0 0 1 5 17l-1-2m0 5v-5h5",
  plus:"M5 12h14M12 5v14",
  cpu:"M5 5h14v14H5Zm4 4h6v6H9ZM9 2v3m6-3v3m-6 14v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3",
  network:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM3 12h18m-9-9q-8 9 0 18 8-9 0-18Z",
  star:"m12 2 3 6.5 7 .9-5.2 5.1 1.4 7L12 18l-6.2 3.5 1.4-7L2 9.4l7-.9Z",
  play:"M4 4.5h16a1.5 1.5 0 0 1 1.5 1.5v12a1.5 1.5 0 0 1-1.5 1.5H4A1.5 1.5 0 0 1 2.5 18V6A1.5 1.5 0 0 1 4 4.5ZM10 8.5v7l5.5-3.5Z",
  check:"m4 12 5 5L20 6",
  close:"M6 6l12 12M6 18 18 6",
  trash:"M3 6h18M9 6V3h6v3m-10 0 1 15h12l1-15m-9 4v7m4-7v7",
  clock:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3 2",
};
function icon(name) {
  return `<svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true" class="icon i-${name}" fill="none" stroke="currentColor"
    stroke-width="1.75" stroke-linejoin="round" stroke-linecap="round"><path d="${iconPaths[name]}"/></svg>`;
}
document.querySelectorAll("[data-icon]").forEach(el => { el.outerHTML = icon(el.dataset.icon); });
