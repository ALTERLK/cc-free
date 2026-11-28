/* Small Markdown renderer for model output. Model text is untrusted: everything is escaped first, then only tags written here are
 * added back; links are limited to http(s) and in-page "#". Based on keelson's markdown.js, extended with nested lists,
 * strikethrough and code-block chrome. Classic script. */
(function () {
  "use strict";
  const CF = (window.CF = window.CF || {});
  const esc = CF.esc;

  function inline(text) {
    const slots = [];
    let s = esc(text).replace(/`([^`\n]+)`/g, (_, c) => {
      slots.push("<code>" + c + "</code>");
      return "\u0000" + (slots.length - 1) + "\u0000";
    });
    s = s
      .replace(/\*\*([^*\n]+?)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[\s(（\[;\u0080-￿])\*([^*\s](?:[^*\n]*?[^*\s])?)\*(?=[\s).,;:!?\]&\u0080-￿]|$)/g, "$1<em>$2</em>")   // also next to CJK text / punctuation
      .replace(/~~([^~\n]+?)~~/g, "<del>$1</del>")
      .replace(/\[([^\]\n]+)\]\(((?:https?:\/\/|#)[^\s)]*)\)/g, (m, t, u) => '<a href="' + u + '" target="_blank" rel="noopener noreferrer">' + t + "</a>");
    return s.replace(/\u0000(\d+)\u0000/g, (_, i) => slots[+i]);
  }

  const LI = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
  const TABLE_RULE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;

  function tableCells(line) {
    const cells = [];
    let cell = "", code = false;
    for (const c of line.trim().replace(/^\|/, "").replace(/\|$/, "")) {
      if (c === "`") code = !code;
      if (c === "|" && !code) { cells.push(cell.trim()); cell = ""; } else cell += c;
    }
    cells.push(cell.trim());
    return cells;
  }

  function buildList(items) {
    let pos = 0;
    function parse(level) {
      const first = items[pos];
      const tag = first.ordered ? "ol" : "ul";
      const start = first.ordered && first.num > 1 ? ' start="' + first.num + '"' : "";
      let out = "<" + tag + start + ">";
      while (pos < items.length && items[pos].level === level && items[pos].ordered === first.ordered) {
        const it = items[pos++];
        let li = inline(it.text);
        while (pos < items.length && items[pos].level > level) li += parse(items[pos].level);
        out += "<li>" + li + "</li>";
      }
      return out + "</" + tag + ">";
    }
    let html = "";
    while (pos < items.length) html += parse(items[pos].level);
    return html;
  }

  function codeBlock(lang, body) {
    return (
      '<div class="code"><div class="code-head"><span>' + esc(lang || "text") + '</span><button type="button" class="copy" data-copy>复制</button></div>' +
      "<pre><code>" + CF.hl.highlight(body, lang) + "</code></pre></div>"
    );
  }

  function render(source) {
    const lines = String(source || "").replace(/\r\n?/g, "\n").split("\n");
    const html = [];
    let para = [];
    const flush = () => {
      if (para.length) html.push("<p>" + para.map(inline).join("<br>") + "</p>");
      para = [];
    };
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];

      const fence = line.match(/^\s*```\s*([\w+-]*)\s*$/);
      if (fence) {
        flush();
        const body = [];
        i++;
        while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) body.push(lines[i++]);
        html.push(codeBlock(fence[1], body.join("\n")));
        continue;
      }
      if (!line.trim()) { flush(); continue; }

      const heading = line.match(/^(#{1,6})\s+(.*)$/);
      if (heading) {
        flush();
        const level = Math.min(heading[1].length + 1, 6);
        html.push("<h" + level + ">" + inline(heading[2]) + "</h" + level + ">");
        continue;
      }

      if (line.includes("|") && i + 1 < lines.length && lines[i + 1].includes("|") && TABLE_RULE.test(lines[i + 1])) {
        flush();
        const head = tableCells(line);
        const rows = [];
        i += 2;
        while (i < lines.length && lines[i].trim() && lines[i].includes("|")) rows.push(tableCells(lines[i++]));
        i--;
        const row = (cells, tag) => "<tr>" + head.map((_, k) => "<" + tag + ">" + inline(cells[k] == null ? "" : cells[k]) + "</" + tag + ">").join("") + "</tr>";
        html.push('<div class="table-wrap"><table><thead>' + row(head, "th") + "</thead><tbody>" + rows.map((r) => row(r, "td")).join("") + "</tbody></table></div>");
        continue;
      }

      if (/^\s*(-{3,}|\*{3,})\s*$/.test(line)) { flush(); html.push("<hr>"); continue; }

      if (/^\s*>/.test(line)) {
        flush();
        const quote = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) quote.push(lines[i++].replace(/^\s*>\s?/, ""));
        i--;
        html.push("<blockquote>" + quote.map(inline).join("<br>") + "</blockquote>");
        continue;
      }

      if (LI.test(line)) {
        flush();
        const items = [];
        while (i < lines.length) {
          const m = lines[i].match(LI);
          if (m) {
            items.push({ level: Math.floor(m[1].replace(/\t/g, "  ").length / 2), ordered: /^\d/.test(m[2]), num: parseInt(m[2], 10) || 1, text: m[3] });
            i++;
          } else if (!lines[i].trim()) {
            let j = i + 1;
            while (j < lines.length && !lines[j].trim()) j++;
            if (j < lines.length && LI.test(lines[j])) i = j; else break;
          } else if (/^\s{2,}\S/.test(lines[i]) && items.length) {
            items[items.length - 1].text += " " + lines[i].trim();
            i++;
          } else break;
        }
        i--;
        html.push(buildList(items));
        continue;
      }
      para.push(line);
    }
    flush();
    return html.join("");
  }

  CF.md = { render, inline };
})();
