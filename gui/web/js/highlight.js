/* Tiny syntax highlighter (single regex per language, first match wins; output is escaped).
 * Adapted from keelson's highlight.js (same author, MIT) into a classic script so the prototype opens from file://. */
(function () {
  "use strict";
  const CF = (window.CF = window.CF || {});
  const escapeHtml = CF.esc;

  const PY_KEYWORDS = "and|as|assert|async|await|break|class|continue|def|del|elif|else|except|finally|for|from|global|if|import|in|is|lambda|nonlocal|not|or|pass|raise|return|try|while|with|yield|None|True|False|self";
  const JS_KEYWORDS = "async|await|break|case|catch|class|const|continue|default|delete|do|else|export|extends|finally|for|from|function|if|import|in|instanceof|let|new|null|of|return|static|switch|this|throw|true|false|try|typeof|undefined|var|void|while|yield";
  const SH_KEYWORDS = "if|then|else|elif|fi|for|in|do|done|while|case|esac|function|return|export|cd|echo|set";

  function grammar(comment, keywords) {
    return new RegExp(
      [
        `(?<comment>${comment})`,
        `(?<string>"""[\\s\\S]*?"""|'''[\\s\\S]*?'''|"(?:\\\\.|[^"\\\\\\n])*"|'(?:\\\\.|[^'\\\\\\n])*'|\`(?:\\\\.|[^\`\\\\])*\`)`,
        `(?<number>\\b\\d+(?:\\.\\d+)?\\b)`,
        `(?<keyword>\\b(?:${keywords})\\b)`,
        `(?<func>\\b[A-Za-z_][\\w]*(?=\\())`,
      ].join("|"),
      "g",
    );
  }

  const grammars = {
    python: grammar("#[^\\n]*", PY_KEYWORDS),
    js: grammar("\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/", JS_KEYWORDS),
    bash: grammar("#[^\\n]*", SH_KEYWORDS),
    json: /(?<func>"(?:\\.|[^"\\\n])*"(?=\s*:))|(?<string>"(?:\\.|[^"\\\n])*")|(?<number>-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|(?<keyword>\b(?:true|false|null)\b)/g,
  };

  const aliases = {
    py: "python", python: "python", python3: "python",
    js: "js", javascript: "js", ts: "js", typescript: "js", jsx: "js", tsx: "js",
    sh: "bash", bash: "bash", shell: "bash", zsh: "bash", powershell: "bash", cmd: "bash", console: "bash",
    json: "json", jsonl: "json",
  };

  const languageOf = (nameOrPath) => aliases[String(nameOrPath || "").toLowerCase().split(".").pop()] || null;

  function highlight(code, language) {
    code = String(code == null ? "" : code);
    const pattern = grammars[aliases[String(language || "").toLowerCase()] || language];
    if (!pattern) return escapeHtml(code);
    pattern.lastIndex = 0;
    let out = "";
    let last = 0;
    for (const match of code.matchAll(pattern)) {
      out += escapeHtml(code.slice(last, match.index));
      const kind = Object.keys(match.groups).find((name) => match.groups[name] !== undefined);
      out += `<span class="syn-${kind}">${escapeHtml(match[0])}</span>`;
      last = match.index + match[0].length;
    }
    return out + escapeHtml(code.slice(last));
  }

  CF.hl = { highlight, languageOf };
})();
