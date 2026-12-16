/* Fases de um upgrade do sistema (dnf/yum/apt) a partir do output em direto do agente.
   PortalUpgrade.fases(texto) -> {passos: [{k, nome, estado}], atual, nome, pct, detalhe, pacote, x, n} */
(function () {
  const T = s => (window.t || String)(s);
  const PASSOS = [
    ['prep', 'Preparar'],          // espaco, cache, kernels antigos
    ['repos', 'Repositórios'],     // metadados
    ['deps', 'Dependências'],      // resolver / resumo da transacao
    ['down', 'Descarregar'],       // (x/N): pacote.rpm  |  Get:x
    ['teste', 'Teste da transação'],
    ['inst', 'Instalar'],          // Upgrading/Installing/Cleanup x/N  |  Unpacking/Setting up
    ['verif', 'Verificar'],        // Verifying x/N
    ['fim', 'Concluído']
  ];
  const ORD = Object.fromEntries(PASSOS.map((p, i) => [p[0], i]));
  // peso de cada fase na barra (%)
  const PESO = {prep: [0, 3], repos: [3, 8], deps: [8, 12], down: [12, 45], teste: [45, 50], inst: [50, 92], verif: [92, 99], fim: [100, 100]};

  function fases(txt) {
    const ls = (txt || '').split('\n').map(l => l.replace(/^\[[\d:]+\]\s?/, ''));
    let f = 'prep', x = 0, n = 0, pacote = '', total = 0, baixar = 0, desc = 0, apt = false, nInst = 0, nConf = 0;
    for (const l of ls) {
      if (/^\$ (apt-get|apt)\b/.test(l)) apt = true;
      if (/^\$ (dnf|yum)\b.*\b(upgrade|update|install)\b/.test(l) || /^\$ apt-get .*(upgrade|install)/.test(l)) { if (ORD[f] < ORD.repos) f = 'repos'; }
      // dnf/yum
      if (/Last metadata expiration|Loaded plugins|Loading mirror speeds|^Updating Subscription|Reading package lists|^Hit:|^Ign:/.test(l)) { if (ORD[f] < ORD.repos) f = 'repos'; }
      if (/^Dependencies resolved|^Resolving Dependencies|^Transaction Summary|Calculating upgrade|Building dependency tree/.test(l)) { if (ORD[f] < ORD.deps) f = 'deps'; }
      let m = l.match(/^\s*(Upgrade|Install|Update|Downgrade|Reinstall)\s+(\d+)\s+Packages?/i);
      if (m) total += +m[2];
      m = l.match(/^(\d+) upgraded, (\d+) newly installed/);
      if (m) { total = +m[1] + +m[2]; }
      m = l.match(/Need to get ([\d.,]+ \w+)/);
      if (m) baixar = m[1];
      if (/^Downloading Packages|^Downloading packages/.test(l)) f = 'down';
      m = l.match(/^\((\d+)\/(\d+)\): (\S+)/);
      if (m && ORD[f] <= ORD.down) { f = 'down'; x = +m[1]; n = +m[2]; pacote = m[3]; }
      m = l.match(/^Get:(\d+) \S+ \S+ \S+ (\S+)/);
      if (m) { f = 'down'; desc = +m[1]; x = desc; n = total || 0; pacote = m[2]; }
      if (/^Running transaction check|^Transaction check succeeded|^Running transaction test|^Transaction test succeeded/.test(l)) f = 'teste';
      if (/^Running transaction$|^Running transaction\s*$/.test(l)) f = 'inst';
      m = l.match(/^\s*(Upgrading|Installing|Updating|Cleanup|Erasing|Obsoleting|Reinstalling|Downgrading|Running scriptlet)\s*:\s*(\S+)\s+(\d+)\/(\d+)\s*$/);
      if (m) { f = 'inst'; x = +m[3]; n = +m[4]; pacote = m[2]; }
      m = l.match(/^\s*Verifying\s*:\s*(\S+)\s+(\d+)\/(\d+)\s*$/);
      if (m) { f = 'verif'; x = +m[2]; n = +m[3]; pacote = m[1]; }
      // apt: Unpacking / Setting up
      m = l.match(/^Unpacking (\S+)/);
      if (m) { f = 'inst'; nInst++; x = nInst; n = total * 2 || 0; pacote = m[1]; }
      m = l.match(/^Setting up (\S+)/);
      if (m) { f = 'inst'; nConf++; x = Math.min((total || nConf) + nConf, total * 2 || nConf); n = total * 2 || 0; pacote = m[1]; }
      if (/^Complete!|^Concluído|^codigo de saida 0|^Nothing to do|^0 upgraded, 0 newly installed/.test(l)) { f = 'fim'; pacote = ''; }
    }
    const [a, b] = PESO[f];
    const frac = n ? Math.min(1, x / n) : 0;
    const pct = f === 'fim' ? 100 : Math.round(a + (b - a) * frac);
    const nomeF = T(PASSOS[ORD[f]][1]);
    let detalhe = '';
    if (f === 'down') detalhe = n ? `${x}/${n}` : (baixar ? `${T('a descarregar')} ${baixar}` : '');
    else if (f === 'inst' || f === 'verif') detalhe = n ? `${x}/${n}` : '';
    else if (f === 'deps' && total) detalhe = `${total} ${T('pacote(s)')}`;
    return {
      passos: PASSOS.map(([k, nome]) => ({k, nome: T(nome), estado: ORD[k] < ORD[f] || f === 'fim' ? 'done' : k === f ? 'cur' : ''})),
      atual: f, nome: nomeF, pct, detalhe, pacote, x, n, total, apt
    };
  }
  window.PortalUpgrade = {fases};
})();
