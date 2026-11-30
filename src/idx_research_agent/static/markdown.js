// Turns the assistant's Markdown into DOM nodes: tables, headings, lists, bold, italic, code.
// Model text is untrusted: it only ever becomes text nodes, never HTML. Links stay plain text,
// because a source URL must come from our own source list and not from the model.
const renderMarkdown = (() => {
  const RULE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/; // the |---|---:| line under a table header
  const HEADING = /^\s*#{1,6}\s+(.+?)\s*#*\s*$/;
  const DIVIDER = /^\s*([-*_])(\s*\1){2,}\s*$/;
  const ITEM = /^\s*(?:[-*+•]|(\d+)[.)])\s+(.+)$/;
  const INLINE = /(`[^`]+`|\*\*(?=\S).+?\*\*|\*(?=[^\s*])[^*]*[^\s*]\*(?!\w)|<br\s*\/?>|\d{4}-\d{2}-\d{2})/i;
  const NUMBER = /^(?:Rp|IDR)?\s*[+\-−]?\s*(?:Rp|IDR)?\s*\d[\d.,]*\s*(?:%|x|IDR|lembar)?$/i;
  const MISSING = /^(?:|[-–—]|n\/a|null|tidak tersedia|not available)$/i;

  const make = (tag, text = "") => {
    const node = document.createElement(tag);
    if (text) inline(node, text);
    return node;
  };

  const inline = (node, text) => {
    text.split(INLINE).forEach((part, i) => {
      if (i % 2 === 0) node.append(part);
      else if (part[0] === "<") node.append(document.createElement("br"));
      else if (part[0] === "`") {
        const code = document.createElement("code");
        code.textContent = part.slice(1, -1);
        node.append(code);
      } else if (part[0] !== "*") {
        const date = document.createElement("span");
        date.className = "date"; // CSS keeps a date on one line
        date.textContent = part;
        node.append(date);
      } else if (part.startsWith("**")) node.append(make("strong", part.slice(2, -2)));
      else node.append(make("em", part.slice(1, -1)));
    });
  };

  // "\|" is a literal pipe inside a cell, not a column border.
  const cells = (line) =>
    line.trim().replace(/^\|/, "").replace(/(?<!\\)\|$/, "").split(/(?<!\\)\|/)
      .map((cell) => cell.trim().replaceAll("\\|", "|"));
  const startsTable = (lines, i) =>
    lines[i].includes("|") && RULE.test(lines[i + 1] ?? "") && lines[i + 1].includes("|")
    && cells(lines[i]).length === cells(lines[i + 1]).length;
  const plain = (cell) => cell.replace(/[*`]/g, "").trim();

  const table = (names, rows) => {
    // A row with more cells than the header still shows all of them.
    const header = Array.from({ length: Math.max(names.length, ...rows.map((row) => row.length)) }, (_, k) => names[k] ?? "");
    // Alignment follows the content, so number columns line up whatever the model asked for.
    const numeric = header.map((_, column) => {
      const values = rows.map((row) => plain(row[column] ?? "")).filter((v) => !MISSING.test(v));
      return values.length > 0 && values.every((v) => NUMBER.test(v));
    });
    const line = (tag, row) => {
      const tr = make("tr");
      header.forEach((_, column) => {
        const cell = make(tag, row[column] || (tag === "td" ? "-" : ""));
        if (tag === "th") cell.scope = "col";
        if (numeric[column]) cell.className = "num";
        tr.append(cell);
      });
      return tr;
    };
    const head = make("thead"), body = make("tbody"), node = make("table"), box = make("div");
    head.append(line("th", header));
    body.append(...rows.map((row) => line("td", row)));
    node.append(head, body);
    if (header.length > 3) node.className = "wide";
    box.className = "md-table";
    box.tabIndex = 0; // wide tables scroll sideways, also from the keyboard
    box.append(node);
    return box;
  };

  return (text) => {
    const lines = text.replaceAll("\r\n", "\n").split("\n")
      .filter((line) => !/^\s*```\w*\s*$/.test(line)); // some models wrap a table in a code fence
    const nodes = [];
    let i = 0;
    const startsBlock = (k) =>
      !lines[k].trim() || HEADING.test(lines[k]) || DIVIDER.test(lines[k]) || ITEM.test(lines[k]) || startsTable(lines, k);

    while (i < lines.length) {
      const heading = lines[i].match(HEADING);
      const item = lines[i].match(ITEM);
      if (!lines[i].trim()) i += 1;
      else if (startsTable(lines, i)) {
        const header = cells(lines[i]), rows = [];
        for (i += 2; i < lines.length && lines[i].includes("|") && lines[i].trim().startsWith("|") === lines[i - 1].trim().startsWith("|"); i += 1) rows.push(cells(lines[i]));
        nodes.push(table(header, rows));
      } else if (heading) {
        nodes.push(make("h3", heading[1]));
        i += 1;
      } else if (DIVIDER.test(lines[i])) {
        nodes.push(make("hr"));
        i += 1;
      } else if (item) {
        const list = make(item[1] ? "ol" : "ul");
        if (item[1]) list.start = Number(item[1]);
        for (let next = item; next && Boolean(next[1]) === Boolean(item[1]); next = lines[i]?.match(ITEM)) {
          let content = next[2];
          for (i += 1; i < lines.length && !startsBlock(i); i += 1) content += " " + lines[i].trim();
          list.append(make("li", content));
        }
        nodes.push(list);
      } else {
        const paragraph = [lines[i]];
        for (i += 1; i < lines.length && !startsBlock(i); i += 1) paragraph.push(lines[i]);
        nodes.push(make("p", paragraph.join("\n")));
      }
    }
    return nodes;
  };
})();
