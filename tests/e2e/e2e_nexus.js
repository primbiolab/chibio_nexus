// E2E MANUAL del panel Nexus con Chrome real por CDP (sin dependencias; Node >=22).
// Requisitos: 'python mock_server.py' en 127.0.0.1:5000 (reiniciarlo tras editar templates/) y Chrome instalado.
// Uso: node tests/e2e/e2e_nexus.js   → imprime evidencia por flujo (S1..S12). No es parte de pytest.
// Artefactos del mock (no son bugs de la UI): no valida ni recorta valores; SetOutputOn siempre voltea; Experiment/1 fija Custom.ON.
const { launch, sleep } = require('./cdp.js');
const URL = 'http://127.0.0.1:5000/';
const XRW = "{method:'POST',headers:{'X-Requested-With':'XMLHttpRequest'}}";
const out = [];
const say = (...a) => { console.log(...a); };

(async () => {
  const { page: p, newPage, close } = await launch();
  const post = u => p.ev(`fetch('${u}',${XRW}).then(r=>r.status)`);
  const sys = () => p.ev(`fetch('/getSysdata/').then(r=>r.json())`);
  // Lee /getSysdata/ con el _selM PROPIO de esa pestaña (lo que su poll real pediría),
  // no el flag global — así el helper refleja lo mismo que la UI de esa pestaña.
  const sysOwn = pg => pg.ev(`fetch('/getSysdata/'+_selM).then(r=>r.json())`);
  const reset = async () => { await p.goto(URL, 300); await post('/ExperimentReset'); await post('/changeDevice/M0'); await p.goto(URL, 2500); p.logs.length = 0; p.dialogs.length = 0; };
  const toasts = () => p.ev(`[...document.querySelectorAll('.toast-title')].map(e=>e.textContent)`);
  try {
    await p.send('Emulation.setDeviceMetricsOverride', { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false, screenWidth: 1920, screenHeight: 1080 });
    await reset();
    say('[S0] carga inicial: consola=', JSON.stringify(p.logs), 'ruta=', await p.ev('location.pathname'));

    // S1 doble clic Iniciar
    await reset(); let m = p.mark();
    await p.ev(`(()=>{const b=document.getElementById('ExperimentStart'); b.click(); b.click();})()`);
    await sleep(2500);
    let s = await sys();
    say('[S1] doble clic Iniciar → Experiment.ON=', s.Experiment.ON, ' Custom.ON=', s.Custom.ON, ' dialogos=', JSON.stringify(p.dialogs));
    say('     ' + p.fmt(p.since(m)));
    await reset(); m = p.mark();
    await p.ev(`document.getElementById('ExperimentStart').click()`); await sleep(2500);
    s = await sys(); say('[S1b] un clic Iniciar → Experiment.ON=', s.Experiment.ON, ' Custom.ON=', s.Custom.ON, ' dialogos=', JSON.stringify(p.dialogs));
    say('     ' + p.fmt(p.since(m)));

    // S2 Detener con servidor caído (offline)
    await sleep(2500); // deja que el sondeo fije _customOn
    await p.send('Network.emulateNetworkConditions', { offline: true, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
    m = p.mark(); await p.ev(`document.getElementById('ExperimentStop').click()`); await sleep(1500);
    say('[S2] Detener OFFLINE → toasts=', JSON.stringify(await toasts()));
    say('     ' + p.fmt(p.since(m)));
    await p.send('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
    s = await sys(); say('     servidor sigue con Experiment.ON=', s.Experiment.ON);

    // S3 UIDevice ya NO es global entre pestañas (arreglado 2026-09-23; ver docs/pendientes.md).
    // Antes: B (sin tocar nada) heredaba el reactor que A hubiera elegido, y una acción de B
    // con "/0" caía sobre el reactor de A. Ahora cada pestaña manda su propio _selM explícito.
    await reset();
    const b = await newPage(URL); await sleep(2500);   // B recién cargada → _selM propio = 'M0' (default)
    await p.ev(`changeDevice('M1')`); await sleep(3000);          // A cambia a M1 (solo afecta a A)
    const bSelM = await b.ev(`_selM`);
    await b.ev(`fetch('/SetOutputTarget/Stir/'+_selM+'/0.77',${XRW}).then(r=>r.status)`); // B actúa con SU M
    const stB = (await sysOwn(b)).Stir.target;   // el reactor que B cree tener (su propio M)
    const stA = (await sysOwn(p)).Stir.target;   // el de A (M1), leído con el M de A
    say('[S3] A cambia a M1; B (recién abierta, sin tocar nada) queda en _selM=', bSelM,
        '; B fija Stir=0.77 con SU M → Stir visto por B=', stB, ' (debe ser 0.77) Stir visto por A(M1)=', stA,
        ' (debe seguir en su valor previo, NO 0.77 — B nunca debió tocar el M de A)');
    await b.closeTab();

    // S3b — 3 pestañas simultáneas, cada una en un reactor distinto, con un "confusor"
    // cambiando el flag global de por medio: cada una debe ver y mover SOLO lo suyo.
    // OJO: _selM vive en sessionStorage de CADA pestaña y sobrevive a reload (a propósito:
    // es el punto del fix) — reset() solo toca el flag del SERVIDOR, no alcanza para "volver
    // a M0" una pestaña que ya eligió otro reactor antes (como A, que quedó en M1 tras S3).
    // Por eso A elige su reactor explícitamente acá también, igual que las otras dos.
    await reset();
    await p.ev(`changeDevice('M0')`); await sleep(500);
    const c1 = await newPage(URL); await sleep(2000);
    const c2 = await newPage(URL); await sleep(2000);
    await c1.ev(`changeDevice('M1')`); await sleep(500);
    await c2.ev(`changeDevice('M2')`); await sleep(500);
    // Confusor: cambia el flag global varias veces antes de que las 3 actúen/lean.
    await post('/changeDevice/M1'); await post('/changeDevice/M2'); await post('/changeDevice/M0');
    await Promise.all([
      p.ev(`fetch('/SetOutputTarget/Stir/'+_selM+'/0.10',${XRW})`),
      c1.ev(`fetch('/SetOutputTarget/Stir/'+_selM+'/0.20',${XRW})`),
      c2.ev(`fetch('/SetOutputTarget/Stir/'+_selM+'/0.30',${XRW})`),
    ]);
    const [rA, r1, r2] = await Promise.all([sysOwn(p), sysOwn(c1), sysOwn(c2)]);
    const okA = rA.UIDevice === 'M0' && rA.Stir.target === 0.10;
    const ok1 = r1.UIDevice === 'M1' && r1.Stir.target === 0.20;
    const ok2 = r2.UIDevice === 'M2' && r2.Stir.target === 0.30;
    say('[S3b] 3 pestañas (M0/M1/M2) + confusor de por medio → A:', JSON.stringify({UIDevice:rA.UIDevice,Stir:rA.Stir.target}),
        okA?'OK':'MAL', ' B(M1):', JSON.stringify({UIDevice:r1.UIDevice,Stir:r1.Stir.target}), ok1?'OK':'MAL',
        ' C(M2):', JSON.stringify({UIDevice:r2.UIDevice,Stir:r2.Stir.target}), ok2?'OK':'MAL');
    await c1.closeTab(); await c2.closeTab();

    // S4 Reset y consola
    await reset(); m = p.mark(); await p.ev(`(()=>{const b=document.getElementById('ExperimentReset');b.dispatchEvent(new PointerEvent('pointerdown',{button:0}));setTimeout(()=>b.dispatchEvent(new PointerEvent('pointerup')),1500);})()`); await sleep(3500); // Reset = mantener presionado 1.2 s
    say('[S4] Reset → consola=', JSON.stringify(p.logs), 'toasts=', JSON.stringify(await toasts()));

    // S5 ráfaga de bombas (oninput sin debounce)
    await reset(); m = p.mark();
    await p.ev(`(()=>{const i=document.getElementById('Pump1Input'); for(let k=1;k<=10;k++){i.value=(k/10).toFixed(1); i.dispatchEvent(new Event('input',{bubbles:true}));}})()`);
    await sleep(1500);
    say('[S5] 10 eventos input en Pump1Input → POSTs:', p.since(m, /SetOutputTarget/).length);

    // S6 LED/UV/láser sin confirmar
    await reset(); m = p.mark();
    await p.ev(`(()=>{for(const id of ['UV-tog','LASER650-tog']){const c=document.getElementById(id); c.checked=true; c.dispatchEvent(new Event('change',{bubbles:true}));}})()`);
    await sleep(1200);
    say('[S6] UV y láser ON con un clic (diálogo aceptado) → dialogos=', JSON.stringify(p.dialogs));
    say('     ' + p.fmt(p.since(m)));
    await reset(); p.dialogAccept = false; m = p.mark();
    await p.ev(`(()=>{const c=document.getElementById('UV-tog'); c.checked=true; c.dispatchEvent(new Event('change',{bubbles:true}));})()`); await sleep(1000);
    say('[S6b] UV con diálogo CANCELADO → peticiones=', p.since(m, /SetOutputOn/).length, ' checkbox queda=', await p.ev(`document.getElementById('UV-tog').checked`));
    p.dialogAccept = true;

    // S7 termostato fuera de rango / vacío
    await reset();
    for (const v of ['999', '-5', '', 'abc']) {
      m = p.mark(); await p.ev(`document.getElementById('ThermostatInput').value='${v}'; setThermostat();`); await sleep(700);
      say(`[S7] Termostato "${v}" →`, p.fmt(p.since(m)) || '(sin petición)', ' toasts=', JSON.stringify(await toasts()));
    }

    // S8 calibrar OD con campos vacíos
    await reset(); m = p.mark();
    await p.ev(`document.getElementById('OD0Set').click()`); await sleep(1000);
    say('[S8] Calibrar OD vacío →', p.fmt(p.since(m)), ' toasts=', JSON.stringify(await toasts()), ' dialogos=', JSON.stringify(p.dialogs));
    m = p.mark(); await p.ev(`document.getElementById('ODInput').value=''; setOD();`); await sleep(800);
    say('     Set OD vacío →', p.fmt(p.since(m)));

    // S9 selects FP tras recargar (arreglado 2026-09-23: nexus.js sincroniza los selects
    // de config una vez por reactor con lo que el servidor tiene guardado; ver docs/pendientes.md)
    await reset();
    await p.ev(`$('#FPProtein1').val('GFP'); applyFPPreset(1); toggleFP('FP1');`); await sleep(1500);
    const before = await p.ev(`['FPProtein1','FPExcite1','FPBase1','FPEmit1A','FPEmit1B','FPGain1'].map(i=>i+'='+$('#'+i).val()).join(' ')`);
    const srv = (await sysOwn(p)).FP1;
    await p.goto(URL, 3000);
    const after = await p.ev(`['FPProtein1','FPExcite1','FPBase1','FPEmit1A','FPEmit1B','FPGain1'].map(i=>i+'='+$('#'+i).val()).join(' ')`);
    say('[S9] FP1 antes de recargar:', before); say('     servidor FP1:', JSON.stringify({ ON: srv.ON, LED: srv.LED, BaseBand: srv.BaseBand, Emit1Band: srv.Emit1Band, Emit2Band: srv.Emit2Band, Gain: srv.Gain }));
    say('     tras recargar  :', after, before === after ? 'OK (igual)' : 'MAL (debería ser igual a "antes")');

    await reset();
    await p.ev(`$('#FPProtein1').val('mCherry'); applyFPPreset(1);`);
    const pre = await p.ev(`'FPProtein1='+$('#FPProtein1').val()+' FPExcite1='+$('#FPExcite1').val()`);
    await p.ev(`changeDevice('M1')`); await sleep(3500);
    const post2 = await p.ev(`'FPProtein1='+$('#FPProtein1').val()+' FPExcite1='+$('#FPExcite1').val()`);
    say('[S9b] preset mCherry (excita LEDF) → cambiar a M1:', pre, ' → ', post2);

    // S10 pestaña Cámara sin servidor de cámara
    await reset(); m = p.mark();
    await p.ev(`switchNexusTab('camera')`); await sleep(12000);
    const camReqs = p.since(m); const failed = camReqs.filter(r => r.failed || r.status >= 400);
    say('[S10] Cámara sin servidor 12 s → peticiones=', camReqs.length, ' fallidas=', failed.length, ' consola=', JSON.stringify(p.logs.slice(0, 4)));
    say('     ' + p.fmt(camReqs.slice(0, 6)));

    await p.ev(`switchNexusTab('main')`); await sleep(500); m = p.mark(); await sleep(7000);
    say('[S10b] tras volver a Main, peticiones a cámara en 7 s =', p.since(m, /camera\./).length);

    // S11 Architect en iframe
    await reset(); await p.ev(`switchNexusTab('architect')`); await sleep(2500);
    const arch = await p.ev(`(()=>{const f=document.querySelector('iframe'); if(!f) return 'sin iframe'; archCmd('setVolume',5); return f.src+' '+(f.contentWindow&&f.contentDocument&&f.contentDocument.title)})()`);
    await sleep(500);
    const vol = await p.ev(`document.querySelector('iframe').contentWindow.eval('globalInitVol')`);
    say('[S11] Architect iframe:', arch, ' globalInitVol tras postMessage setVolume=', vol, ' consola=', JSON.stringify(p.logs.slice(0, 3)));

    // S12 mobile-blocked a 1920x1080 con escala 200%
    await p.send('Emulation.setDeviceMetricsOverride', { width: 960, height: 540, deviceScaleFactor: 2, mobile: false, screenWidth: 960, screenHeight: 540 });
    await p.goto(URL, 1500);
    say('[S12] 1920x1080 @200% (screen.width=960) → ruta=', await p.ev('location.pathname'), ' screen.width=', await p.ev('screen.width'), ' dpr=', await p.ev('devicePixelRatio'));
  } catch (e) { console.log('FALLO', e.stack); }
  close(); process.exit(0);
})();
