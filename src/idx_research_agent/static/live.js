// Keeps the page current without a reload: asks /api/live for the sections that changed and
// updates only the parts of the page that differ, so nothing the user is doing is disturbed.
// All numbers and texts come from the server; this file only displays them.
{
  const page = document.body.dataset;
  const VIEW = "idx-riset-view"; // what to restore after the page reloads itself
  const RETRY_SECONDS = [15, 30, 60, 120, 300];
  const TEXT_FIELDS = "input, textarea, select";
  const calm = matchMedia("(prefers-reduced-motion: reduce)");
  const notice = document.getElementById("update-notice");
  const sectionOf = (name) => document.querySelector(`[data-section="${name}"]`);
  const openPanels = (root) => [...root.querySelectorAll("details")].map((panel) => panel.open);
  const restorePanels = (root, open) =>
    root.querySelectorAll("details").forEach((panel, i) => { panel.open = open[i] ?? false; });

  // ---- Changing a section in place ------------------------------------------------------

  const flash = (node) => {
    if (calm.matches) return;
    node.animate([{ backgroundColor: "rgb(76 141 255 / .35)" }, { backgroundColor: "transparent" }], 1200);
  };
  const copyAttributes = (from, to) => {
    // What the user did to an element (an open panel, typed text) is not the server's to set.
    const kept = { DETAILS: "open", INPUT: "value" }[to.nodeName];
    for (const { name, value } of from.attributes)
      if (name !== kept && to.getAttribute(name) !== value) to.setAttribute(name, value);
    for (const { name } of [...to.attributes])
      if (name !== kept && !from.hasAttribute(name)) to.removeAttribute(name);
  };
  // Elements that stay the same are kept, so focus and open panels survive.
  const morph = (from, to) => {
    const before = [...to.childNodes];
    const after = [...from.childNodes];
    after.forEach((next, i) => {
      const old = before[i];
      if (!old) to.append(next);
      else if (old.nodeName !== next.nodeName) old.replaceWith(next);
      else if (next.nodeType === Node.ELEMENT_NODE) {
        copyAttributes(next, old);
        morph(next, old);
      } else if (old.data !== next.data) {
        old.data = next.data;
        const number = old.parentElement?.closest(".num");
        if (number) flash(number);
      }
    });
    before.slice(after.length).forEach((node) => node.remove());
  };
  const put = (section, { version, html }) => {
    section.dataset.version = version;
    if (section.nodeName === "SCRIPT") {
      section.textContent = html; // JSON for the chart
      window.priceChart?.update();
      return;
    }
    const template = document.createElement("template");
    template.innerHTML = html;
    const open = openPanels(section);
    morph(template.content, section);
    restorePanels(section, open);
  };

  // ---- Waiting while the user is busy in a section ----------------------------------------

  const waiting = new Map();
  const inUse = (section) => {
    const focused = document.activeElement;
    if (focused?.matches(TEXT_FIELDS) && section.contains(focused)) return true;
    const selection = getSelection();
    return !selection.isCollapsed && selection.containsNode(section, true);
  };
  const apply = (name, update) => {
    const section = sectionOf(name);
    if (!section) return;
    if (inUse(section)) waiting.set(name, update);
    else put(section, update);
  };
  const applyWaiting = () => {
    const updates = [...waiting];
    waiting.clear();
    updates.forEach(([name, update]) => apply(name, update));
  };
  document.addEventListener("focusout", () => setTimeout(applyWaiting));
  document.addEventListener("selectionchange", () => { if (getSelection().isCollapsed) applyWaiting(); });

  // ---- Reloading for a new version of the app -----------------------------------------------

  let reloadReason = "";
  let reloading = false; // a second reload() would restart the page load
  const isIdle = () => {
    const fields = [...document.querySelectorAll(TEXT_FIELDS)].filter((field) => field.type !== "hidden");
    return !document.activeElement?.matches(TEXT_FIELDS)
      && fields.every((field) => field.value === field.defaultValue)
      && !document.getElementById("ask-send")?.disabled // an answer is on its way
      && !document.body.classList.contains("chat-is-open")
      && getSelection().isCollapsed;
  };
  const reload = () => {
    if (reloading) return;
    reloading = true;
    history.scrollRestoration = "manual"; // restoreView() does it, after the panels are open
    const log = document.getElementById("chat-log");
    const panels = Object.fromEntries(
      [...document.querySelectorAll("[data-section]")].map((section) => [section.dataset.section, openPanels(section)]));
    const view = { url: location.href, panels, scroll: scrollY, chatScroll: log?.scrollTop, range: window.priceChart?.range() };
    sessionStorage.setItem(VIEW, JSON.stringify(view));
    location.reload();
  };
  const restoreView = () => {
    const view = JSON.parse(sessionStorage.getItem(VIEW) ?? "null");
    sessionStorage.removeItem(VIEW);
    history.scrollRestoration = "auto";
    if (view?.url !== location.href) return;
    for (const [name, open] of Object.entries(view.panels)) {
      const section = sectionOf(name);
      if (section) restorePanels(section, open);
    }
    if (view.range) window.priceChart?.setRange(view.range);
    scrollTo(0, view.scroll);
    const log = document.getElementById("chat-log");
    if (log) log.scrollTop = view.chatScroll;
  };
  const reloadWhenIdle = () => {
    if (!reloadReason) return;
    if (isIdle()) return reload();
    notice.textContent = `${reloadReason}, muat ulang`;
    notice.hidden = false;
  };
  notice.addEventListener("click", reload);

  // ---- Asking the server ---------------------------------------------------------------------

  let nextPoll = Date.now() + page.poll * 1000;
  let polling = false;
  let failures = 0;
  const showFailure = () => {
    const pill = sectionOf("status");
    const text = pill.querySelector(".status-text");
    const time = text.dataset.priceTime;
    pill.dataset.version = ""; // so the next answer replaces this message
    pill.querySelector(".dot").className = "dot warn";
    text.textContent = "Pembaruan gagal" + (time ? `, data ${time}` : "");
    text.title = "Server tidak bisa dihubungi, akan dicoba lagi";
  };
  const update = (live) => {
    waiting.clear(); // this answer is newer
    Object.entries(live.sections).forEach(([name, section]) => apply(name, section));
    if (live.app_version !== page.appVersion) reloadReason = "Versi baru tersedia";
    else reloadReason = live.has_detail && page.detail === "no" ? "Data sudah tersedia" : "";
    if (!reloadReason) notice.hidden = true;
  };
  const poll = async () => {
    polling = true;
    try {
      const have = [...document.querySelectorAll("[data-section]")]
        .map((section) => `${section.dataset.section}:${section.dataset.version}`).join(",");
      const query = new URLSearchParams({ symbol: page.symbol, cari: page.search, have });
      const response = await fetch(`/api/live?${query}`, { cache: "no-store", signal: AbortSignal.timeout(60_000) });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const live = await response.json();
      update(live);
      failures = 0;
      nextPoll = Date.now() + live.poll_seconds * 1000;
    } catch (error) {
      console.warn("Update failed:", error);
      showFailure();
      nextPoll = Date.now() + RETRY_SECONDS[Math.min(failures, RETRY_SECONDS.length - 1)] * 1000;
      failures += 1;
    } finally {
      polling = false;
    }
  };
  const pollSoon = () => { nextPoll = 0; };
  document.addEventListener("visibilitychange", pollSoon);
  window.addEventListener("online", pollSoon);
  window.addEventListener("pageshow", (event) => { if (event.persisted) pollSoon(); });

  // Same rule as insights.umur().
  const ageText = (moment) => {
    const minutes = Math.floor((Date.now() - new Date(moment)) / 60_000);
    if (minutes < 1) return "baru saja";
    if (minutes < 60) return `${minutes} menit lalu`;
    return minutes < 24 * 60 ? `${Math.floor(minutes / 60)} jam lalu` : "lebih dari sehari lalu";
  };
  const updateAges = () => document.querySelectorAll("time[data-age]").forEach((time) => {
    const text = ageText(time.dateTime);
    if (time.textContent !== text) time.textContent = text;
  });

  // One clock on wall time instead of a long timer, which would lag after the computer sleeps.
  setInterval(() => {
    if (document.hidden) return;
    updateAges();
    reloadWhenIdle();
    if (!polling && Date.now() >= nextPoll) poll();
  }, 1000);
  restoreView();
}
