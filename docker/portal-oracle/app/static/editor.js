/* Editor de codigo do portal (sem dependencias externas): textarea transparente sobre um <pre> com realce
 * de sintaxe YAML / Jinja / INI / shell / JSON, numeros de linha, Tab = 2 espacos, Shift+Tab, auto-indentacao,
 * Ctrl+S (guardar), Ctrl+/ (comentar), Ctrl+F (procurar), marcadores de erro por linha.
 *
 *   const ed = new PortalEditor(elemento, {aoGuardar: () => ..., aoMudar: () => ..., aoCursor: (l, c) => ...});
 *   ed.abrir(texto, 'roles/web/tasks/main.yml');  ed.valor();  ed.erros([{linha, msg}]);  ed.irPara(linha);
 */
(function () {
  'use strict';
  const esc = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

  function linguagem(nome) {
    const n = (nome || '').toLowerCase();
    if (/\.(ya?ml)$/.test(n) || /(^|\/)(group_vars|host_vars|defaults|vars|handlers|tasks|meta)\//.test(n) && !/\.\w+$/.test(n)) return 'yaml';
    if (/\.(j2|jinja2?)$/.test(n)) return /\.(ya?ml)\.j2$/.test(n) ? 'yaml' : 'jinja';
    if (/\.(ini|cfg|conf|properties|repo)$/.test(n) || /(^|\/)(hosts|inventory)$/.test(n)) return 'ini';
    if (/\.(sh|bash)$/.test(n)) return 'sh';
    if (/\.json$/.test(n)) return 'json';
    if (/\.py$/.test(n)) return 'py';
    return 'txt';
  }

  /* Realce por marcadores (\x01classe\x02texto\x03) sobre o texto original; so no fim se escapa o HTML,
   * para que nenhuma regra apanhe atributos de <span> inseridos por outra. */
  const mk = (c, t) => `\x01${c}\x02${t}\x03`;
  const fin = s => esc(s).replace(/\x01(\w+)\x02/g, '<span class="hl-$1">').replace(/\x03/g, '</span>');

  function jinja(s) {   /* {{ }}, {% %}, {# #} */
    return s.replace(/(\{\{[\s\S]*?\}\}|\{%[\s\S]*?%\}|\{#[\s\S]*?#\})/g, m => mk(m.startsWith('{#') ? 'com' : 'jin', m));
  }
  const strings = s => s.replace(/"(?:[^"\\\n]|\\.)*"|'[^'\n]*'/g, x => mk('str', x));

  function linhaYaml(raw) {
    if (/^\s*#/.test(raw)) return mk('com', raw);
    if (/^(---|\.\.\.)\s*$/.test(raw)) return mk('doc', raw);
    let l = raw, com = '';
    const m = raw.match(/^(.*?)(\s+#.*)$/);
    if (m && m[1].split('"').length % 2 === 1 && m[1].split("'").length % 2 === 1 && !/\{[{%]/.test(m[2])) { l = m[1]; com = mk('com', m[2]); }
    let ini = '';
    const k = l.match(/^(\s*)(- )?((?:[\w.\-/]+|"[^"]*"|'[^']*')\s*)(:)(?=\s|$)/);
    if (k) { ini = k[1] + (k[2] ? mk('pun', '- ') : '') + mk('key', k[3]) + ':'; l = l.slice(k[0].length); }
    else { const d = l.match(/^(\s*)(- )/); if (d) { ini = d[1] + mk('pun', '- '); l = l.slice(d[0].length); } }
    let val;
    if (/^\s*(true|false|yes|no|null|~|True|False|on|off)\s*$/.test(l)) val = l.replace(/(\S+)/, x => mk('bool', x));
    else if (/^\s*-?\d+(\.\d+)?\s*$/.test(l)) val = l.replace(/(\S+)/, x => mk('num', x));
    else if (/^\s*[|>][-+]?\s*$/.test(l)) val = l.replace(/(\S+)/, x => mk('pun', x));
    else val = jinja(strings(l)).replace(/(!vault|!unsafe|&\w+|\*\w+)/g, x => mk('tag', x));
    return ini + val + com;
  }

  function linhaIni(raw) {
    if (/^\s*[#;]/.test(raw)) return mk('com', raw);
    if (/^\s*\[.*\]\s*$/.test(raw)) return mk('sec', raw);
    return jinja(raw.replace(/^(\s*[\w.\-]+)(\s*=)/, (_, a, b) => mk('key', a) + b)
      .replace(/(\s)([\w]+)(=)/g, (_, a, b, c) => a + mk('key', b) + c));
  }

  function linhaSh(raw, py) {
    if (/^\s*#/.test(raw)) return mk('com', raw);
    const kw = py ? /\b(def|class|import|from|return|if|elif|else|for|while|in|not|and|or|try|except|finally|with|as|None|True|False|lambda|yield|raise|pass)\b/g
                  : /\b(if|then|else|elif|fi|for|while|do|done|case|esac|function|return|in|local|export|set|exit)\b/g;
    /* palavras-chave e variaveis so fora das strings */
    return raw.split(/("(?:[^"\\]|\\.)*"|'[^']*')/).map((p, i) => i % 2 ? mk('str', p)
      : jinja(p.replace(kw, x => mk('kw', x)).replace(/(\$\{?\w+\}?)/g, x => mk('tag', x)))).join('');
  }

  function linhaJson(raw) {
    return raw.split(/("(?:[^"\\]|\\.)*"\s*:?)/).map((p, i) => i % 2 ? mk(/:$/.test(p) ? 'key' : 'str', p)
      : p.replace(/\b(true|false|null)\b/g, x => mk('bool', x)).replace(/(-?\b\d+(?:\.\d+)?\b)/g, x => mk('num', x))).join('');
  }

  function realcar(texto, lang) {
    const linhas = texto.split('\n');
    if (lang === 'txt') return esc(texto);
    if (lang === 'jinja') return fin(jinja(texto));   /* blocos {% %} / {# #} em varias linhas */
    const f = {yaml: linhaYaml, ini: linhaIni, sh: l => linhaSh(l, false), py: l => linhaSh(l, true), json: linhaJson}[lang] || (x => x);
    return linhas.map(l => fin(f(l))).join('\n');
  }

  class PortalEditor {
    constructor(el, op = {}) {
      this.op = op; this.lang = 'txt'; this.marcas = {}; this.so_leitura = false;
      el.classList.add('ped');
      el.innerHTML = `<div class="ped-num" aria-hidden="true"></div><div class="ped-area"><pre class="ped-pre" aria-hidden="true"><code></code></pre>` +
        `<textarea class="ped-ta" spellcheck="false" autocapitalize="off" autocomplete="off" wrap="off" aria-label="Editor"></textarea></div>` +
        `<div class="ped-procurar" hidden><input placeholder="Procurar…" aria-label="Procurar"><span class="ped-n"></span>` +
        `<button type="button" data-p="-1" title="Anterior">↑</button><button type="button" data-p="1" title="Seguinte">↓</button>` +
        `<button type="button" data-p="0" title="Fechar">✕</button></div>`;
      this.el = el; this.num = el.querySelector('.ped-num'); this.pre = el.querySelector('.ped-pre');
      this.code = this.pre.firstChild; this.ta = el.querySelector('.ped-ta'); this.area = el.querySelector('.ped-area');
      this.proc = el.querySelector('.ped-procurar'); this.procIn = this.proc.querySelector('input');
      this.ta.addEventListener('input', () => { this._render(); this.op.aoMudar && this.op.aoMudar(); });
      this.ta.addEventListener('scroll', () => this._scroll());
      this.ta.addEventListener('keydown', e => this._tecla(e));
      ['keyup', 'click', 'select'].forEach(ev => this.ta.addEventListener(ev, () => this._cursor()));
      this.procIn.addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); this.procurar(e.shiftKey ? -1 : 1); }
        if (e.key === 'Escape') { this.proc.hidden = true; this.ta.focus(); }
      });
      this.procIn.addEventListener('input', () => this.procurar(0));
      this.proc.addEventListener('click', e => {
        const b = e.target.closest('button'); if (!b) return;
        const p = +b.dataset.p; if (p) this.procurar(p); else { this.proc.hidden = true; this.ta.focus(); }
      });
    }

    abrir(texto, nome, soLeitura = false) {
      this.lang = linguagem(nome); this.marcas = {}; this.so_leitura = soLeitura;
      this.ta.value = texto.replace(/\r\n/g, '\n'); this.ta.readOnly = soLeitura;
      this.el.classList.toggle('ped-ro', soLeitura);
      this.ta.setSelectionRange(0, 0); this.ta.scrollTop = 0; this.ta.scrollLeft = 0;
      this._render(); this._cursor();
    }
    valor() { return this.ta.value; }
    focar() { this.ta.focus(); }
    erros(lista) {
      this.marcas = {};
      (lista || []).forEach(a => { if (a.linha) this.marcas[a.linha] = (this.marcas[a.linha] ? this.marcas[a.linha] + '\n' : '') + a.msg; });
      this._numeros();
    }
    irPara(linha) {
      const ls = this.ta.value.split('\n'); let pos = 0;
      for (let i = 0; i < Math.min(linha - 1, ls.length); i++) pos += ls[i].length + 1;
      this.ta.focus(); this.ta.setSelectionRange(pos, pos);
      const lh = parseFloat(getComputedStyle(this.ta).lineHeight) || 18;
      this.ta.scrollTop = Math.max(0, (linha - 5) * lh); this._cursor();
    }
    procurar(dir) {
      this.proc.hidden = false;
      const q = this.procIn.value, v = this.ta.value; const n = this.proc.querySelector('.ped-n');
      if (!q) { n.textContent = ''; return; }
      const total = v.split(q).length - 1; n.textContent = total ? `${total}` : '0';
      if (!total) return;
      let de = dir < 0 ? this.ta.selectionStart - 1 : (dir === 0 ? this.ta.selectionStart : this.ta.selectionEnd);
      let i = dir < 0 ? v.lastIndexOf(q, de) : v.indexOf(q, de);
      if (i < 0) i = dir < 0 ? v.lastIndexOf(q) : v.indexOf(q);
      this.ta.setSelectionRange(i, i + q.length);
      const linha = v.slice(0, i).split('\n').length; const lh = parseFloat(getComputedStyle(this.ta).lineHeight) || 18;
      if (linha * lh < this.ta.scrollTop || linha * lh > this.ta.scrollTop + this.ta.clientHeight - lh) this.ta.scrollTop = Math.max(0, (linha - 5) * lh);
      this._cursor();
    }

    _render() {
      const v = this.ta.value;
      this.code.innerHTML = realcar(v, this.lang) + '\n';   /* linha extra: o scroll do pre acompanha o textarea */
      this._numeros(); this._scroll();
    }
    _numeros() {
      const n = this.ta.value.split('\n').length; let h = '';
      for (let i = 1; i <= n; i++) {
        const m = this.marcas[i];
        h += m ? `<div class="ped-err" title="${esc(m)}">${i}</div>` : `<div>${i}</div>`;
      }
      this.num.innerHTML = h;
    }
    _scroll() {
      this.pre.scrollTop = this.ta.scrollTop; this.pre.scrollLeft = this.ta.scrollLeft;
      this.num.scrollTop = this.ta.scrollTop;
    }
    _cursor() {
      const p = this.ta.selectionStart, antes = this.ta.value.slice(0, p);
      const l = antes.split('\n').length, c = p - antes.lastIndexOf('\n');
      this.op.aoCursor && this.op.aoCursor(l, c);
    }
    _subst(ini, fim, texto, selIni, selFim) {   /* mantem o desfazer (Ctrl+Z) do browser quando possivel */
      this.ta.setSelectionRange(ini, fim);
      if (!document.execCommand || !document.execCommand('insertText', false, texto)) {
        this.ta.setRangeText(texto, ini, fim, 'end'); this.ta.dispatchEvent(new Event('input'));
      }
      if (selIni !== undefined) this.ta.setSelectionRange(selIni, selFim === undefined ? selIni : selFim);
    }
    _tecla(e) {
      const ta = this.ta, v = ta.value, s = ta.selectionStart, f = ta.selectionEnd;
      const ctrl = e.ctrlKey || e.metaKey;
      if (ctrl && e.key.toLowerCase() === 's') { e.preventDefault(); this.op.aoGuardar && this.op.aoGuardar(); return; }
      if (ctrl && e.key.toLowerCase() === 'f') { e.preventDefault(); this.proc.hidden = false;
        if (s !== f) this.procIn.value = v.slice(s, f); this.procIn.focus(); this.procIn.select(); return; }
      if (this.so_leitura) return;
      const iniLinha = v.lastIndexOf('\n', s - 1) + 1;
      if (e.key === 'Tab') {
        e.preventDefault();
        if (s === f && !e.shiftKey) { this._subst(s, f, '  '); return; }
        const fimLinha = v.indexOf('\n', f - (f > s && v[f - 1] === '\n' ? 1 : 0)); const fl = fimLinha < 0 ? v.length : fimLinha;
        const bloco = v.slice(iniLinha, fl).split('\n');
        const novo = bloco.map(l => e.shiftKey ? l.replace(/^ {1,2}/, '') : '  ' + l).join('\n');
        this._subst(iniLinha, fl, novo, iniLinha, iniLinha + novo.length); return;
      }
      if (ctrl && e.key === '/') {
        e.preventDefault();
        const fimLinha = v.indexOf('\n', f); const fl = fimLinha < 0 ? v.length : fimLinha;
        const bloco = v.slice(iniLinha, fl).split('\n'); const c = this.lang === 'jinja' ? null : (this.lang === 'ini' ? ';' : '#');
        if (!c) return;
        const todos = bloco.every(l => !l.trim() || l.trimStart().startsWith(c));
        const novo = bloco.map(l => !l.trim() ? l : todos ? l.replace(new RegExp('^(\\s*)\\' + c + ' ?'), '$1') : l.replace(/^(\s*)/, `$1${c} `)).join('\n');
        this._subst(iniLinha, fl, novo, iniLinha, iniLinha + novo.length); return;
      }
      if (e.key === 'Enter' && !ctrl && !e.altKey) {
        e.preventDefault();
        const linha = v.slice(iniLinha, s); let ind = (linha.match(/^\s*/) || [''])[0];
        if (this.lang === 'yaml') {
          if (/:\s*(\||>)?[-+]?\s*$/.test(linha) && !/^\s*#/.test(linha)) ind += '  ';
          else if (/^\s*- \S/.test(linha) && !/:\s/.test(linha.replace(/^\s*- /, ''))) ind += '- ';
          else if (/^\s*- [\w.\-/]+:\s/.test(linha)) ind += '  ';
        } else if (/[{([:]\s*$/.test(linha) || /\b(then|do)\s*$/.test(linha)) ind += '  ';
        this._subst(s, f, '\n' + ind); return;
      }
      if (e.key === 'Backspace' && s === f && s > iniLinha && /^ +$/.test(v.slice(iniLinha, s)) && (s - iniLinha) % 2 === 0) {
        e.preventDefault(); this._subst(s - 2, s, ''); return;
      }
      if (e.key === 'Home' && !e.shiftKey && !ctrl) {
        const ind = (v.slice(iniLinha).match(/^\s*/) || [''])[0].length; const alvo = s === iniLinha + ind ? iniLinha : iniLinha + ind;
        e.preventDefault(); ta.setSelectionRange(alvo, alvo); this._cursor();
      }
    }
  }
  PortalEditor.linguagem = linguagem; PortalEditor.realcar = realcar;
  window.PortalEditor = PortalEditor;
})();
