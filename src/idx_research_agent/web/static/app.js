// Price chart, range tabs and the chat panel.
{
  const fmt = new Intl.NumberFormat("id-ID", { maximumFractionDigits: 0 });
  const months = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"];
  const dataEl = document.getElementById("chart-data");
  const svg = document.getElementById("chart");
  const tabs = document.getElementById("tabs");

  if (dataEl && svg) {
    const liveEl = document.getElementById("chart-live");
    let data, live, n;
    let wanted = 252; // the range the user chose; shorter histories show what they have
    let range;

    const draw = () => {
      const W = svg.clientWidth, H = svg.clientHeight, from = n - range;
      const visible = [data.close, data.ma50, data.ma200]
        .flatMap((series) => series.slice(from)).filter((v) => v !== null);
      if (live) visible.push(live.price);
      const lo = Math.min(...visible) * 0.98, hi = Math.max(...visible) * 1.02;
      const L = 8, R = W < 520 ? 50 : 58, T = 10, B = 24;
      const x = (i) => L + ((i - from) / Math.max(range - 1 + (live ? 1 : 0), 1)) * (W - L - R);
      const y = (v) => T + ((hi - v) / (hi - lo || 1)) * (H - T - B);
      const line = (series) => series.map((v, i) => (v === null || i < from ? "" : `${x(i).toFixed(1)},${y(v).toFixed(1)}`)).filter(Boolean).join(" ");
      const ticks = [0, 1, 2, 3, 4].map((k) => lo + ((hi - lo) * k) / 4);
      const dateTicks = [0, 1, 2, 3].map((k) => from + Math.round(((range - 1) * k) / 3));
      const label = (i) => { const d = new Date(data.dates[i]); return `${d.getDate()} ${months[d.getMonth()]}`; };
      svg.innerHTML =
        `<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#4c8dff" stop-opacity=".28"/><stop offset="1" stop-color="#4c8dff" stop-opacity="0"/></linearGradient></defs>` +
        ticks.map((t) => `<line x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}" stroke="#1e242c"/><text x="${W - R + 6}" y="${y(t) + 4}">${fmt.format(t)}</text>`).join("") +
        dateTicks.map((i, k) => `<text x="${x(i)}" y="${H - 6}" text-anchor="${k === 0 ? "start" : k === 3 ? "end" : "middle"}">${label(i)}</text>`).join("") +
        `<polygon fill="url(#g)" points="${x(from)},${H - B} ${line(data.close)} ${x(n - 1)},${H - B}"/>` +
        `<polyline fill="none" stroke="#e9b949" stroke-width="1.3" points="${line(data.ma200)}"/>` +
        `<polyline fill="none" stroke="#c08cff" stroke-width="1.3" points="${line(data.ma50)}"/>` +
        `<polyline fill="none" stroke="#4c8dff" stroke-width="2" points="${line(data.close)}"/>` +
        `<circle cx="${x(n - 1)}" cy="${y(data.close[n - 1])}" r="4" fill="#4c8dff"/>` +
        // Hollow and unconnected: not a closing price.
        (live ? `<circle id="live-marker" cx="${x(n)}" cy="${y(live.price)}" r="4" fill="#13171d" stroke="#e7eaee" stroke-width="2"><title>Harga live ${live.time}: ${fmt.format(live.price)}</title></circle>` : "");
    };
    const setRange = (sessions) => {
      wanted = sessions;
      range = Math.min(wanted, n);
      tabs.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", Number(b.dataset.n) === range));
      draw();
    };
    const update = () => {
      data = JSON.parse(dataEl.textContent);
      live = JSON.parse(liveEl.textContent);
      n = data.close.length;
      const buttons = [["1B", 21], ["3B", 63], ["6B", 126], ["1T", 252]]
        .filter(([, sessions]) => sessions < n)
        .map(([text, sessions]) => `<button type="button" data-n="${sessions}">${text}</button>`)
        .join("");
      if (tabs.dataset.shown !== buttons) tabs.innerHTML = tabs.dataset.shown = buttons; // keeps focus otherwise
      setRange(wanted);
    };

    tabs.addEventListener("click", (event) => {
      const button = event.target.closest("button");
      if (button) setRange(Number(button.dataset.n));
    });
    update();
    window.priceChart = { update, setRange, range: () => wanted }; // for live.js
    const chartObserver = new ResizeObserver(draw);
    chartObserver.observe(svg);
  }

  // On narrow screens the chat is a drawer; on wide screens CSS keeps it always visible.
  const openButton = document.getElementById("chat-open");
  const setDrawer = (open) => {
    document.body.classList.toggle("chat-is-open", open);
    openButton.setAttribute("aria-expanded", open);
  };
  if (openButton) {
    const closeDrawer = () => { setDrawer(false); openButton.focus(); };
    openButton.addEventListener("click", () => {
      setDrawer(true);
      (document.getElementById("question") ?? document.getElementById("chat-close")).focus();
    });
    document.getElementById("chat-close").addEventListener("click", closeDrawer);
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && document.body.classList.contains("chat-is-open")) closeDrawer();
    });
  }

  const form = document.getElementById("ask-form");
  if (form) {
    // Choosing another stock loads a new page, so the conversation lives in this tab's storage.
    const STORE = "idx-riset-chat";
    const question = document.getElementById("question");
    const send = document.getElementById("ask-send");
    const clear = document.getElementById("chat-clear");
    const log = document.getElementById("chat-log");
    const empty = document.getElementById("chat-empty");
    let messages = [];
    let leaving = false;

    const element = (tag, text, className = "") => {
      const node = document.createElement(tag);
      node.textContent = text;
      node.className = className;
      return node;
    };
    const answerBox = ({ answer, sources, warnings, error }) => {
      const box = element("div", "", "answer");
      if (error) {
        box.append(element("p", error));
        return box;
      }
      box.append(...renderMarkdown(answer));
      const list = element("ul", "", "sources");
      const lines = sources.length ? sources : ["Tidak ada data yang diambil untuk jawaban ini."];
      list.append(...lines.map((line) => element("li", line)));
      box.append(list, ...warnings.map((warning) => element("p", warning, "warn")));
      return box;
    };
    const show = (message) => {
      const node = message.asked ? element("p", message.asked, "asked") : answerBox(message);
      log.append(node);
      return node;
    };
    const add = (message) => {
      messages.push(message);
      sessionStorage.setItem(STORE, JSON.stringify(messages));
      empty.hidden = true;
      return show(message);
    };
    const setBusy = (busy) => { send.disabled = busy; clear.disabled = busy; };
    const restore = () => {
      leaving = false;
      messages = JSON.parse(sessionStorage.getItem(STORE) ?? "[]");
      log.replaceChildren(empty);
      empty.hidden = messages.length > 0;
      messages.forEach(show);
      setBusy(false);
      const last = messages.at(-1);
      if (last?.asked) {
        add({ error: "Jawaban terputus karena halaman berpindah. Pertanyaannya sudah diisi lagi di bawah, tekan Tanya untuk mengulang." });
        question.value = last.asked;
      }
      log.scrollTop = log.scrollHeight;
    };

    // Questions and share codes only: the figures in old answers must be fetched again.
    const pastTurns = () => messages
      .flatMap(({ asked }, i) => {
        const reply = messages[i + 1];
        return asked && reply?.answer ? [{ question: asked, symbols: reply.symbols ?? [] }] : [];
      })
      .slice(-5);

    const ask = async (text, history) => {
      try {
        const response = await fetch("/api/ask", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ question: text, history }),
        });
        const result = await response.json();
        if (!response.ok && !result.error) return { error: `Server menolak pertanyaan (HTTP ${response.status}).` };
        return result.error ? { error: "Asisten gagal menjawab: " + result.error } : result;
      } catch (error) {
        return { error: "Tidak bisa menghubungi server: " + error };
      }
    };

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const text = question.value.trim();
      if (!text || send.disabled) return;
      const history = pastTurns();
      add({ asked: text });
      question.value = "";
      setBusy(true);
      const loading = element("div", "Asisten sedang mengambil data dan menulis jawaban...", "answer loading");
      log.append(loading);
      log.scrollTop = log.scrollHeight;
      const result = await ask(text, history);
      if (leaving) return; // the next page reports the interrupted question
      loading.remove();
      const box = add(result);
      setBusy(false);
      // Scroll to the start of the answer, not its end.
      log.scrollTop += box.getBoundingClientRect().top - log.getBoundingClientRect().top - 16;
    });
    question.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
      event.preventDefault();
      form.requestSubmit();
    });
    form.addEventListener("click", (event) => {
      const chip = event.target.closest("[data-question]");
      if (!chip) return;
      question.value = chip.dataset.question;
      question.focus();
    });
    clear.addEventListener("click", () => {
      sessionStorage.removeItem(STORE);
      restore();
      question.focus();
    });
    window.addEventListener("pagehide", () => { leaving = true; });
    window.addEventListener("pageshow", (event) => { if (event.persisted) restore(); });
    restore();
  }

  // The list scrolls on its own and every row is a new page, so its position has to be kept.
  const list = document.getElementById("list");
  if (list) {
    const LIST_SCROLL = "list-scroll";
    list.scrollTop = Number(sessionStorage.getItem(LIST_SCROLL) ?? 0);
    const row = list.querySelector("tr.on");
    if (row) {
      const box = list.getBoundingClientRect(), at = row.getBoundingClientRect();
      const head = list.querySelector("thead").offsetHeight; // sticky, covers the first rows
      if (at.top < box.top + head || at.bottom > box.bottom) {
        list.scrollTop += at.top - box.top - (box.height - at.height) / 2;
      }
    }
    window.addEventListener("pagehide", () => sessionStorage.setItem(LIST_SCROLL, list.scrollTop));
  }
}
