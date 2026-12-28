// E2E MANUAL de las mejoras UI/UX 2026-09-24 con Chrome real por CDP (Node >=22, sin dependencias).
// Requisitos: 'python mock_server.py' en 127.0.0.1:5000 (reiniciarlo tras editar templates/).
// Uso: node tests/e2e/e2e_ui_ux.js → imprime OK/FALLA por escenario; exit 1 si alguno falla.
// Solo acciones de interfaz: ningún escenario llama endpoints que actúen sobre hardware.
const { launch, sleep } = require('./cdp.js');
const URL = 'http://127.0.0.1:5000/';
let fails = 0;
const check = (name, ok, detail) => { if (!ok) fails++; console.log(`[${ok ? 'OK' : 'FALLA'}] ${name}${detail ? ' — ' + detail : ''}`); };

(async () => {
  const { page: p, close } = await launch();
  const lastToast = () => p.ev(`(()=>{const t=[...document.querySelectorAll('.toast-title')];return t.length?t[t.length-1].textContent:null;})()`);
  try {
    await p.send('Emulation.setDeviceMetricsOverride', { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
    await p.goto(URL, 3000);
    // El portapapeles de Chrome headless no persiste: se espía lo que el código le entrega
    // (navigator.clipboard.writeText en contexto seguro, execCommand('copy') en el fallback).
    await p.ev(`void (window._clip=null, navigator.clipboard.writeText=t=>{window._clip=t;return Promise.resolve();},
      document.execCommand=c=>{if(c==='copy')window._clip='EXEC:'+document.activeElement.value;return true;})`);

    // T1 Copiar terminal (contexto seguro → navigator.clipboard)
    await p.ev(`document.getElementById('CopyTerminal').click()`); await sleep(500);
    const clip = await p.ev(`window._clip`);
    const lines = clip.split('\n');
    check('T1 copiar terminal: cabecera con reactor', /^Chi\.Bio Nexus — Terminal M\d$/.test(lines[0]), JSON.stringify(lines[0]));
    check('T1 hora y mensaje en la misma línea', lines.slice(1).filter(l => !l.startsWith('[')).every(l => /^\S+ {2}\S/.test(l)) && lines.length > 2, JSON.stringify(lines.slice(0, 4)));
    check('T1 toast de éxito', (await lastToast()) === 'Terminal copiada ✓');

    // T2 Fallback HTTP (LAN 192.168.7.2 no es contexto seguro): execCommand('copy')
    await p.ev(`void (window._clip=null, Object.defineProperty(window,'isSecureContext',{value:false,configurable:true}))`);
    await p.ev(`document.getElementById('CopyTerminal').click()`); await sleep(500);
    const clip2 = await p.ev(`window._clip`);
    check('T2 fallback execCommand copia el mismo texto', clip2 === 'EXEC:' + clip, JSON.stringify(clip2.slice(0, 60)));
    check('T2 sin textarea huérfano', (await p.ev(`document.querySelectorAll('body > textarea').length`)) === 0);

    // T3 Terminal vacía → aviso, no copia el placeholder
    await p.ev(`(()=>{renderTerminal([]);document.getElementById('CopyTerminal').click();})()`); await sleep(300);
    check('T3 terminal vacía avisa', (await lastToast()) === 'Terminal vacía');

    // F1..F4 Colapsar / expandir todas las tarjetas FP
    await p.goto(URL, 300);
    await p.ev(`['1','2','3'].forEach(n=>localStorage.setItem('fp-collapsed-'+n,'0'))`);
    await p.goto(URL, 2500);
    const state = () => p.ev(`({label:document.getElementById('ToggleAllFP').getAttribute('aria-label'),
      col:['1','2','3'].map(n=>document.getElementById('fp-card-'+n).classList.contains('fp-collapsed')),
      ls:['1','2','3'].map(n=>localStorage.getItem('fp-collapsed-'+n))})`);
    let s = await state();
    check('F1 inicio expandidas → "Colapsar todas"', s.label === 'Colapsar todas las tarjetas' && s.col.every(c => !c), JSON.stringify(s));
    await p.ev(`document.getElementById('fp-card-2').querySelector('.fp-head').click()`); // colapsa solo FP2
    s = await state();
    check('F2 una colapsada a mano → sigue "Colapsar todas"', s.label === 'Colapsar todas las tarjetas' && s.col[1] && !s.col[0], JSON.stringify(s));
    await p.ev(`document.getElementById('ToggleAllFP').click()`);
    s = await state();
    check('F3 clic → las 3 colapsadas y persistidas', s.label === 'Expandir todas las tarjetas' && s.col.every(c => c) && s.ls.every(v => v === '1'), JSON.stringify(s));
    await p.goto(URL, 2500);
    s = await state();
    check('F3b tras recargar sigue "Expandir todas"', s.label === 'Expandir todas las tarjetas' && s.col.every(c => c), JSON.stringify(s));
    await p.ev(`document.getElementById('ToggleAllFP').click()`);
    s = await state();
    check('F4 clic → las 3 expandidas', s.label === 'Colapsar todas las tarjetas' && s.col.every(c => !c) && s.ls.every(v => v === '0'), JSON.stringify(s));

    // L1..L3 Pastilla "Sin enlace" cuando el sondeo de /getSysdata/ falla
    await p.goto(URL, 3000);
    const link = () => p.ev(`({show:document.getElementById('link-pill').classList.contains('show'),
      txt:document.getElementById('link-pill-text').textContent,
      stale:document.getElementById('exp-pill').classList.contains('stale')})`);
    let l = await link();
    check('L1 con enlace: pastilla oculta', !l.show && !l.stale, JSON.stringify(l));
    const net = offline => p.send('Network.emulateNetworkConditions', { offline, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
    await net(true); await sleep(9000);
    l = await link();
    check('L2 sin red: "Sin enlace · N s" y experimento atenuado', l.show && /^Sin enlace · \d+ s$/.test(l.txt) && l.stale, JSON.stringify(l));
    const logsOffline = p.logs.length;
    await net(false);
    await p.ev(`document.getElementById('link-pill').click()`); await sleep(2000);
    l = await link();
    check('L3 vuelve la red + clic reintentar → pastilla oculta', !l.show && !l.stale, JSON.stringify(l));
    p.logs.splice(0, logsOffline); // errores de red emulados durante L2 son esperados

    // A1..A3 Copiar código en Architect (contexto seguro, fallback HTTP, sin código)
    await p.goto('http://127.0.0.1:5000/architect', 2500);
    const archToast = () => p.ev(`(()=>{const t=[...document.querySelectorAll('#toasts .toast')];return t.length?t[t.length-1].textContent.trim():null;})()`);
    await p.ev(`void (window._clip=null, navigator.clipboard.writeText=t=>{window._clip=t;return Promise.resolve();},
      document.execCommand=c=>{if(c==='copy')window._clip='EXEC:'+document.activeElement.value;return true;})`);
    await p.ev(`copyCode()`); await sleep(300);
    check('A1 sin código compilado avisa', (await archToast()) === 'No hay código compilado' && (await p.ev('window._clip')) === null);
    await p.ev(`rawPythonCode='print(1)'; copyCode()`); await sleep(300);
    check('A2 contexto seguro copia el código', (await p.ev('window._clip')) === 'print(1)' && (await archToast()) === 'Código copiado ✓');
    await p.ev(`void (window._clip=null, Object.defineProperty(window,'isSecureContext',{value:false,configurable:true}), copyCode())`); await sleep(300);
    check('A3 fallback HTTP copia el código', (await p.ev('window._clip')) === 'EXEC:print(1)' && (await archToast()) === 'Código copiado ✓');

    check('consola sin errores', p.logs.length === 0, JSON.stringify(p.logs));
  } catch (e) { fails++; console.log('[FALLA] excepción:', e.message); }
  finally { close(); process.exit(fails ? 1 : 0); }
})();
