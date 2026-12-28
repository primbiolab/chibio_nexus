/* ── Nexus Main JS — extraído de index.html ────────────────────── */
/* Polling de datos del sistema con backoff exponencial y pausa en tab oculto */
function _esc(s){ return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }

/* Reactor seleccionado por ESTA pestaña (sessionStorage: aislado por pestaña, no se
   comparte con otras). Antes se confiaba en sysItems['UIDevice'], un flag global del
   servidor: cambiar de reactor en una pestaña movía a TODAS las conectadas. */
var _selM = (function(){ try{ return sessionStorage.getItem('chibio_selM') || 'M0'; }catch(e){ return 'M0'; } })();
function _setSelM(M){ _selM = M; try{ sessionStorage.setItem('chibio_selM', M); }catch(e){} }

var _pollInterval = 2000;
var _pollTimer    = null;
var _pollBusy     = false;
var _lastOkAt     = Date.now();   // última respuesta válida de /getSysdata/
var _pollFails    = 0;            // fallos seguidos del sondeo

function _pollTick() {
  clearTimeout(_pollTimer); _pollTimer = null;
  if (_pollBusy) return;                 // ya hay un GET en vuelo; su 'complete' reprograma
  if (document.hidden) { _pollTimer = setTimeout(_pollTick, 2000); return; }
  _pollBusy = true;
  $.ajax({
    type: 'GET', url: '/getSysdata/'+_selM, dataType: 'json', timeout: 5000,
    success: function(data) { _pollInterval = 2000; _lastOkAt = Date.now(); _pollFails = 0; _updateLinkPill(); updateData(data); _updateCloudPill(data.cloud); },
    error:   function() { _pollInterval = Math.min(_pollInterval * 2, 30000); _pollFails++; },
    complete:function() { _pollBusy = false; _pollTimer = setTimeout(_pollTick, _pollInterval); }
  });
}

document.addEventListener('visibilitychange', function() {
  if (!document.hidden) { clearTimeout(_pollTimer); _pollInterval = 2000; _pollTick(); }
});

_pollTick();

/* Sin enlace con el servidor, los valores en pantalla son de la última lectura válida:
   avisarlo en vez de dejar "Ejecutando" parpadeando como si todo estuviera en vivo. */
function _updateLinkPill(){
  var p=document.getElementById('link-pill');
  if(!p)return;
  var age=Math.round((Date.now()-_lastOkAt)/1000);
  var lost=_pollFails>0&&age>=5;
  p.classList.toggle('show',lost);
  $('#exp-pill').toggleClass('stale',lost);
  if(!lost)return;
  $('#link-pill-text').text('Sin enlace · '+(age<60?age+' s':Math.floor(age/60)+' min'));
  p.title='Última lectura válida: '+new Date(_lastOkAt).toTimeString().slice(0,8)+'. Los valores en pantalla pueden estar desactualizados. Clic para reintentar ahora.';
}
setInterval(_updateLinkPill,1000);
/* La Pi empuja su estado cada 5 s: sondear más rápido no traería nada nuevo. */
setInterval(function(){_co2ModPoll();},5000);
function retryPoll(){ _pollInterval=2000; _pollTick(); }

// ── Nexus Tab Navigation ──────────────────────────────────
var _nexusTab = 'main';

function _getArchFrame(){
  return document.querySelector('#nexus-architect iframe');
}

function archCmd(cmd, val){
  var f = _getArchFrame();
  if(f && f.contentWindow) f.contentWindow.postMessage({ type:'archCmd', cmd:cmd, val:val }, window.location.origin);
}

// Función para leer el archivo a importar y enviarlo al iframe
function handleArchImport(event) {
  var file = event.target.files[0];
  if(!file) return;
  var reader = new FileReader();
  reader.onload = function(e) {
    archCmd('importData', e.target.result);
  };
  reader.readAsText(file);
  event.target.value = ''; // Resetear input
}

function switchNexusTab(tab){
  _nexusTab = tab;
  ['main','architect','camera'].forEach(function(t){
    document.getElementById('ntab-'+t).classList.toggle('active', t===tab);
  });

  // #nexus-main is always in flow (display:block in CSS) — never hide it.
  // #nexus-architect and #nexus-camera are position:fixed overlays — animate in, instant out.
  ['architect','camera'].forEach(function(t){
    var panel = document.getElementById('nexus-'+t);
    if(t===tab){
      panel.style.zIndex = '201';
      panel.style.display = 'block';
      panel.style.transition = 'none';
      panel.style.opacity = '0';
      panel.style.transform = 'translateY(12px)';
      panel.offsetHeight;
      panel.style.transition = 'opacity 300ms cubic-bezier(0.23,1,0.32,1),transform 300ms cubic-bezier(0.23,1,0.32,1)';
      panel.style.opacity = '1';
      panel.style.transform = 'translateY(0)';
      setTimeout(function(){ panel.style.zIndex = ''; }, 300);
    } else {
      var _p = panel;
      if(tab === 'main'){
        // fade out overlay → reveals Main underneath
        _p.style.transition = 'opacity 260ms cubic-bezier(0.23,1,0.32,1)';
        _p.style.opacity = '0';
        setTimeout(function(){
          _p.style.display = 'none';
          _p.style.opacity = '';
          _p.style.transition = '';
        }, 260);
      } else {
        // overlay→overlay: hold until entering overlay covers (z-index:201)
        setTimeout(function(){
          _p.style.display = 'none';
          _p.style.opacity = '';
          _p.style.transform = '';
          _p.style.transition = '';
        }, 300);
      }
    }
  });
  
  // Mostrar barras según la pestaña
  document.getElementById('ctx-main').style.display      = (tab==='main')      ? 'flex' : 'none';
  document.getElementById('ctx-architect').style.display = (tab==='architect') ? 'flex' : 'none';
  document.getElementById('global-buttons').style.display = (tab==='main') ? 'flex' : 'none';

  if(tab==='architect'){
    var theme = document.documentElement.getAttribute('data-theme') || 'dark';
    setTimeout(function(){
      var f = _getArchFrame();
      if(f && f.contentWindow) f.contentWindow.postMessage({ type:'setTheme', theme:theme }, window.location.origin);
    }, 200);
    if(!localStorage.getItem('chibio_tour_done')){
      setTimeout(function(){
        var f = _getArchFrame();
        if(f && f.contentWindow) f.contentWindow.postMessage({ type:'archCmd', cmd:'tour' }, window.location.origin);
      }, 300);
    }
  }
  if(tab==='main' && _lastData){
    setTimeout(function(){ _updateChartGrid(); _drawAllCharts(_lastData); }, 100);
  }
  if(tab==='camera'){
    loadCameraSettings();
  } else {
    _stopCamPoll();
  }
}

// Escuchar respuestas del Architect
window.addEventListener('message', function(e){
  if(!e.data) return;
  if(e.origin !== window.location.origin) return;
  if(e.data.type === 'tourOverlay'){
    var topbar = document.getElementById('topbar');
    var hlEl = document.getElementById('nexus-tour-highlight');
    var dL = document.getElementById('nexus-topbar-dim-left');
    var dR = document.getElementById('nexus-topbar-dim-right');
    if(!e.data.active){
      if(topbar) topbar.classList.remove('tour-dim');
      if(hlEl) hlEl.classList.remove('vis');
      if(dL) dL.classList.remove('vis');
      if(dR) dR.classList.remove('vis');
    } else {
      if(topbar) topbar.classList.add('tour-dim');
    }
  }
  if(e.data.type === 'tourHighlight'){
    var hl = document.getElementById('nexus-tour-highlight');
    var topbar = document.getElementById('topbar');
    var dL = document.getElementById('nexus-topbar-dim-left');
    var dR = document.getElementById('nexus-topbar-dim-right');
    if(!hl) return;
    if(!e.data.sel){
      hl.classList.remove('vis');
      if(dL) dL.classList.remove('vis');
      if(dR) dR.classList.remove('vis');
      if(topbar) topbar.classList.add('tour-dim');
      return;
    }
    if(topbar) topbar.classList.remove('tour-dim');
    var el = document.querySelector(e.data.sel);
    if(el){
      var r = el.getBoundingClientRect(), PAD = 7;
      var tbH = topbar ? topbar.getBoundingClientRect().height : 50;
      hl.style.left   = (r.left   - PAD) + 'px';
      hl.style.top    = (r.top    - PAD) + 'px';
      hl.style.width  = (r.width  + PAD*2) + 'px';
      hl.style.height = (r.height + PAD*2) + 'px';
      hl.classList.add('vis');
      if(dL){
        dL.style.width  = Math.max(0, r.left - PAD) + 'px';
        dL.style.height = tbH + 'px';
        dL.classList.add('vis');
      }
      if(dR){
        dR.style.left   = (r.right + PAD) + 'px';
        dR.style.width  = Math.max(0, window.innerWidth - r.right - PAD) + 'px';
        dR.style.height = tbH + 'px';
        dR.classList.add('vis');
      }
    }
  }
  if(e.data.type === 'archState'){
    var sendBtn = document.getElementById('arch-send-btn');
    if(sendBtn) sendBtn.disabled = !e.data.canSend;
    
    var badge = document.getElementById('arch-safety-badge');
    var txt   = document.getElementById('arch-safety-text');
    if(badge && txt){
      if(e.data.safetyOk){
        badge.classList.add('on');
        txt.innerHTML = '<i class="fa-solid fa-unlock" style="font-size:9px;margin-right:2px"></i>Seguridad: Confirmada';
      } else {
        badge.classList.remove('on');
        txt.innerHTML = '<i class="fa-solid fa-lock" style="font-size:9px;margin-right:2px"></i>Seguridad';
      }
    }
  }
  if(e.data.type === 'setVolume'){
    var v=Math.min(20,Math.max(0,parseFloat(e.data.val)||0));
    window._lastSyncedVolume=v;
    $('#VolumeInput').val(v);
    ajax('/SetOutputTarget/Volume/'+_selM+'/'+v,null);
  }
});

// ── Control de Tema y Fullscreen ──
function toggleTheme() {
  var b = document.documentElement;
  var isLight = b.getAttribute('data-theme') === 'light';
  var newTheme = isLight ? 'dark' : 'light';
  b.setAttribute('data-theme', newTheme);
  localStorage.setItem('chibio-theme', newTheme);

  var icon = document.querySelector('#themeToggleBtn i');
  if(icon) icon.className = newTheme === 'light' ? 'fa-solid fa-sun' : 'fa-solid fa-moon';

  var logoEl = document.getElementById('topbar-logo');
  if(logoEl) logoEl.src = newTheme === 'light' ? '/static/logo_negro.png' : '/static/logo.png';

  // Propagar tema al iframe del Architect
  var archFrame = document.querySelector('#nexus-architect iframe');
  if(archFrame && archFrame.contentWindow){
    archFrame.contentWindow.postMessage({ type: 'setTheme', theme: newTheme }, window.location.origin);
  }

  if(_lastData) { _drawAllCharts(_lastData); }
}

function toggleFullscreen() {
  var doc = window.document;
  var docEl = doc.documentElement;

  var isFullscreen = doc.fullscreenElement || doc.webkitFullscreenElement || doc.mozFullScreenElement || doc.msFullscreenElement;

  if (!isFullscreen) {
    // Enter fullscreen
    var req = docEl.requestFullscreen || docEl.webkitRequestFullscreen || docEl.webkitRequestFullScreen || docEl.mozRequestFullScreen || docEl.msRequestFullscreen;
    if (req) {
      var result = req.call(docEl);
      // Handle Promise (modern browsers)
      if (result && result.catch) {
        result.catch(function(err) {
          console.warn('Fullscreen error:', err);
          spawnToast('warn', 'fa-solid fa-expand', 'Pantalla Completa', 'El navegador bloqueó el modo pantalla completa. Prueba con F11.', 4000);
        });
      }
    } else {
      spawnToast('warn', 'fa-solid fa-expand', 'No Disponible', 'Tu navegador no soporta la API de Pantalla Completa. Usa F11.', 4000);
    }
  } else {
    // Exit fullscreen
    var exit = doc.exitFullscreen || doc.webkitExitFullscreen || doc.webkitCancelFullScreen || doc.mozCancelFullScreen || doc.msExitFullscreen;
    if (exit) exit.call(doc);
  }

  // Update icon on fullscreen change
  _updateFullscreenIcon();
}

function _updateFullscreenIcon() {
  var ico = document.querySelector('#fullscreenBtn i');
  if (!ico) return;
  var isFS = document.fullscreenElement || document.webkitFullscreenElement || document.mozFullScreenElement || document.msFullscreenElement;
  ico.className = isFS ? 'fa-solid fa-compress' : 'fa-solid fa-expand';
}
document.addEventListener('fullscreenchange', _updateFullscreenIcon);
document.addEventListener('webkitfullscreenchange', _updateFullscreenIcon);
document.addEventListener('mozfullscreenchange', _updateFullscreenIcon);

// ── Modo solo gráficas (oculta col-l/col-r; solo pestaña Main) ──
function toggleChartsOnly(){
  var page = document.getElementById('page');
  if(!page) return;
  var on = page.classList.toggle('charts-only');
  var btn = document.getElementById('chartsOnlyBtn');
  if(btn){
    btn.classList.toggle('active', on);
    var ico = btn.querySelector('i');
    if(ico) ico.className = on ? 'fa-solid fa-compress' : 'fa-solid fa-expand';
  }
  // Google Charts no reflowean al cambiar el ancho del contenedor → redibujar
  if(_lastData){ _drawAllCharts(_lastData); }
}

document.addEventListener('keydown', function(e){
  if(e.ctrlKey || e.metaKey || e.altKey) return;
  var t = e.target;
  if(t && (t.tagName==='INPUT' || t.tagName==='TEXTAREA' || t.tagName==='SELECT' || t.isContentEditable)) return;
  if(_nexusTab !== 'main') return;
  var page = document.getElementById('page');
  if(!page) return;
  if(e.key==='g' || e.key==='G'){
    toggleChartsOnly();
  } else if(e.key==='Escape' && page.classList.contains('charts-only')){
    toggleChartsOnly();
  }
});

// Actualizar el ícono de tema al cargar
document.addEventListener('DOMContentLoaded', function() {
  var th = localStorage.getItem('chibio-theme') || 'dark';
  var icon = document.querySelector('#themeToggleBtn i');
  if(icon) icon.className = th === 'light' ? 'fa-solid fa-sun' : 'fa-solid fa-moon';
  var logoEl = document.getElementById('topbar-logo');
  if(logoEl) logoEl.src = th === 'light' ? '/static/logo_negro.png' : '/static/logo.png';
});

/* ── drawChart2 propio con temas ─── */
var _CHART_COLORS = ['#00d68f','#e05555','#a78bfa','#4a9eff','#f0a500','#22d3ee'];
var _CHART_COLORS_LIGHT = ['#059669','#dc2626','#7c3aed','#2563eb','#d97706','#0891b2'];

var _DARK_OPTS = {
  backgroundColor:{fill:'transparent'},
  chartArea:{backgroundColor:'transparent', left:44, top:28, right:12, bottom:38, width:'100%', height:'100%'},
  legend:{textStyle:{color:'#a0bcd4',fontSize:10,fontName:'Nunito'},position:'top'},
  hAxis:{ textStyle:{color:'#607d95',fontSize:9,fontName:'Nunito'}, gridlines:{color:'#1e2638',count:4}, minorGridlines:{color:'#151b27'}, baselineColor:'#2a3650' },
  vAxis:{ textStyle:{color:'#607d95',fontSize:9,fontName:'Nunito'}, gridlines:{color:'#1e2638',count:4}, minorGridlines:{color:'#151b27'}, baselineColor:'#2a3650' },
  lineWidth:2, pointSize:0, curveType:'function',
  tooltip:{textStyle:{color:'#e2ecf8',fontName:'Nunito'},showColorCode:true},
  colors:_CHART_COLORS, fontName:'Nunito', fontSize:10
};

var _LIGHT_OPTS = {
  backgroundColor:{fill:'transparent'},
  chartArea:{backgroundColor:'transparent', left:44, top:28, right:12, bottom:38, width:'100%', height:'100%'},
  legend:{textStyle:{color:'#334155',fontSize:10,fontName:'Nunito'},position:'top'},
  hAxis:{ textStyle:{color:'#1e3a5f',fontSize:9,fontName:'Nunito'}, gridlines:{color:'#cdd5e0',count:4}, minorGridlines:{color:'#e2e8f0'}, baselineColor:'#94a3b8' },
  vAxis:{ textStyle:{color:'#1e3a5f',fontSize:9,fontName:'Nunito'}, gridlines:{color:'#cdd5e0',count:4}, minorGridlines:{color:'#e2e8f0'}, baselineColor:'#94a3b8' },
  lineWidth:2, pointSize:0, curveType:'function',
  tooltip:{textStyle:{color:'#0f172a',fontName:'Nunito'},showColorCode:true},
  colors:_CHART_COLORS_LIGHT, fontName:'Nunito', fontSize:10
};


/* Estado de sensores de temperatura visibles */
var _tempSensors = {ir:true, target:true, int:true, ext:true};

/* Estado de gráficas visibles */
var _visibleCharts = {od:true, mu:true, temp:true, pumps:true, co2:false};

/* Datos globales del último updateData para redibujar */
var _lastData = null;

function _parseRecordStr(s){
  if(!s||s==='')return[];
  return s.split(',').map(function(v){return parseFloat(v.trim());}).filter(function(v){return !isNaN(v);});
}

/* loader.js crea google.visualization antes de terminar de cargar los paquetes: si el primer
   sondeo llega antes, updateData ya marcó GraphReplot y no redibujaría hasta el próximo punto
   (un ciclo entero, 60 s por defecto). Redibujar en cuanto terminen de cargar. */
if(typeof google!=='undefined'&&google.charts) google.charts.setOnLoadCallback(function(){ if(_lastData) _drawAllCharts(_lastData); });

function drawChart2(numSeries,chartNum,times,s1,s2,s3,s4,s5,s6,xLabel,yLabel,seriesNames){
  if(typeof google==='undefined'||!google.visualization||!google.visualization.DataTable||!google.visualization.LineChart)return;
  var containerId='chart_div'+chartNum;
  var el=document.getElementById(containerId);
  if(!el)return;

  var tArr=_parseRecordStr(times);
  if(tArr.length===0){return;}

  /* Para temperatura (chartNum===4) filtrar según _tempSensors */
  var seriesRaw=[s1,s2,s3,s4,s5,s6];
  var nameRaw=(seriesNames||'').split(',');
  var filteredSeries=[], filteredNames=[], filteredColors=[];

  if(chartNum===4){
    /* Orden: IR(T.Cultivo), Target(Objetivo), Int(T.Interior), Ext(T.Exterior) */
    var tempDefs=[
      {key:'ir',    data:s1, label:'T.Cultivo',  color:'#4a9eff'},
      {key:'target',data:s2, label:'Objetivo',    color:'#e05555'},
      {key:'int',   data:s3, label:'T.Interior',  color:'#f0a500'},
      {key:'ext',   data:s4, label:'T.Exterior',  color:'#22d3ee'},
    ];
    tempDefs.forEach(function(d){
      if(_tempSensors[d.key]){
        filteredSeries.push(d.data);
        filteredNames.push(d.label);
        filteredColors.push(d.color);
      }
    });
    if(filteredSeries.length===0)return;
  } else {
    filteredSeries=seriesRaw.slice(0,numSeries);
    filteredNames=nameRaw.slice(0,numSeries);
    if(chartNum===2){filteredColors=['#00d68f','#e05555'];}
    else if(chartNum===3){filteredColors=['#a78bfa'];}
    else if(chartNum===1){filteredColors=['#4a9eff','#00d68f','#a78bfa','#f0a500'];}
    else if(chartNum>=5){filteredColors=['#f0a500','#22d3ee'];}
    else{filteredColors=_CHART_COLORS;}
  }

  var data=new google.visualization.DataTable();
  data.addColumn('number',xLabel||'Time');
  filteredNames.forEach(function(n){data.addColumn('number',n);});

  /* Parsear cada serie UNA vez (antes: se re-parseaba por fila → O(filas²×series)) */
  var parsedSeries=filteredSeries.map(function(s){return _parseRecordStr(s+'');});
  for(var t=0;t<tArr.length;t++){
    var row=[tArr[t]/3600];   // time.record viene en segundos desde el inicio del experimento
    for(var si=0;si<parsedSeries.length;si++){
      var arr=parsedSeries[si];
      row.push(arr[t]!==undefined?arr[t]:null);
    }
    data.addRow(row);
  }

  var isLight = document.documentElement.getAttribute('data-theme') === 'light';
  var opts=JSON.parse(JSON.stringify(isLight ? _LIGHT_OPTS : _DARK_OPTS));
  opts.colors=filteredColors;
  opts.vAxis.title=yLabel||'';
  opts.vAxis.titleTextStyle={color:isLight?'#1e3a5f':'#607d95',fontSize:9,fontName:'Nunito'};
  opts.hAxis.title=xLabel||'';
  opts.hAxis.titleTextStyle=opts.vAxis.titleTextStyle;

  try{
    var chart=new google.visualization.LineChart(el);
    chart.draw(data,opts);
  }catch(e){console.warn('Chart draw error',chartNum,e);}
}

/* Actualizar grid según gráficas visibles */
function _updateChartGrid(){
  var map={od:'cbox-od',mu:'cbox-mu',temp:'cbox-temp',pumps:'cbox-pumps',co2:'cbox-co2'};
  var shown=Object.keys(_visibleCharts).filter(function(k){return _visibleCharts[k];});
  var n=shown.length;
  var grid=document.getElementById('charts4');
  if(!grid)return;

  /* Mostrar/ocultar */
  Object.keys(map).forEach(function(k){
    var el=document.getElementById(map[k]);
    if(el)el.style.display=_visibleCharts[k]?'flex':'none';
  });

  /* Reset grid-column en todos */
  Object.keys(map).forEach(function(k){
    var el=document.getElementById(map[k]);
    if(el)el.style.gridColumn='';
  });

  if(n===0){grid.style.gridTemplateColumns='1fr';grid.style.gridTemplateRows='1fr';return;}

  /* Columnas */
  var cols = n===1 ? '1fr' : '1fr 1fr';
  grid.style.gridTemplateColumns=cols;

  /* Filas: siempre 1fr para llenar el espacio */
  if(n===1){
    grid.style.gridTemplateRows='1fr';
    document.getElementById(map[shown[0]]).style.gridColumn='1 / -1';
  } else if(n===2){
    /* 2 cajas: una fila, cada una mitad */
    grid.style.gridTemplateRows='1fr';
  } else if(n===3){
    /* 2 filas: primeras dos en fila 1, tercera ocupa fila 2 completa */
    grid.style.gridTemplateRows='1fr 1fr';
    document.getElementById(map[shown[2]]).style.gridColumn='1 / -1';
  } else if(n===4){
    /* 4: 2×2 */
    grid.style.gridTemplateRows='1fr 1fr';
  } else {
    /* 5: 2×2 + la quinta a todo el ancho */
    grid.style.gridTemplateRows='1fr 1fr 1fr';
    document.getElementById(map[shown[4]]).style.gridColumn='1 / -1';
  }
}

/* ── CO₂ (Pi → BBB): sondeo de /co2/ solo mientras la gráfica está visible ── */
var _co2Data=null, _co2Timer=null;
function _co2Poll(){
  fetch('/co2/?n=720').then(function(r){return r.ok?r.json():null;}).then(function(d){
    if(!d)return;
    _co2Data=d; _drawCo2();
  }).catch(function(){});
}
function _co2SetPolling(on){
  if(on&&!_co2Timer){_co2Poll();_co2Timer=setInterval(_co2Poll,5000);}
  else if(!on&&_co2Timer){clearInterval(_co2Timer);_co2Timer=null;}
}
function _drawCo2(){
  var lbl=document.getElementById('co2-last');
  var d=_co2Data;
  if(lbl)lbl.textContent=(d&&d.last)?(d.last.ppm.toFixed(0)+' ppm'+(d.last.temp!==undefined?' · '+d.last.temp.toFixed(1)+' °C':'')+(d.last.hum!==undefined?' · '+d.last.hum.toFixed(0)+' %':'')):'sin datos';
  if(!_visibleCharts.co2||!d||!d.series.length)return;
  if(typeof google==='undefined'||!google.visualization||!google.visualization.DataTable||!google.visualization.LineChart)return;
  var el=document.getElementById('chart_div8');
  if(!el)return;
  var t1=d.series[d.series.length-1].ts;
  var data=new google.visualization.DataTable();
  data.addColumn('number','Minutos');
  data.addColumn('number','CO₂');
  d.series.forEach(function(p){data.addRow([(p.ts-t1)/60,p.ppm]);});
  var isLight=document.documentElement.getAttribute('data-theme')==='light';
  var opts=JSON.parse(JSON.stringify(isLight?_LIGHT_OPTS:_DARK_OPTS));
  opts.colors=['#22d3ee'];
  opts.legend={position:'none'};   // una sola serie: la leyenda solo roba alto
  var ys=d.series.map(function(p){return p.ppm;}),lo=Math.min.apply(null,ys),hi=Math.max.apply(null,ys),pad=Math.max((hi-lo)*0.1,10);
  opts.vAxis.viewWindow={min:Math.floor(lo-pad),max:Math.ceil(hi+pad)};   // sin forzar el 0: se ve la variación
  opts.vAxis.title='ppm';
  opts.vAxis.titleTextStyle={color:isLight?'#1e3a5f':'#607d95',fontSize:9,fontName:'Nunito'};
  opts.hAxis.title='Minutos (0 = última lectura)';
  opts.hAxis.titleTextStyle=opts.vAxis.titleTextStyle;
  try{new google.visualization.LineChart(el).draw(data,opts);}catch(e){console.warn('Chart draw error co2',e);}
}

function toggleChart(key){
  _visibleCharts[key]=!_visibleCharts[key];
  var btn=document.getElementById('cht-btn-'+key);
  if(btn){btn.classList.toggle('on',_visibleCharts[key]);}
  if(key==='co2')_co2SetPolling(_visibleCharts.co2);
  _updateChartGrid();
  /* Redibujar si hay datos */
  if(_lastData)_drawAllCharts(_lastData);
}

/* ══════════════════════════════════════════════════
   Módulo CO₂ — la secuencia corre en la Raspberry Pi.
   Nexus solo muestra el estado que la Pi empuja (GET /co2/modulo/) y le reenvía
   las órdenes (POST /co2/orden/). El porqué de cada fase: chibio_nexus_proyecto/docs/modulo_co2/programacion_y_uso.md.
══════════════════════════════════════════════════ */
var _co2Mod=null;
var _CO2_FASES={parada:'detenida',purga:'purgando',asentamiento:'asentando',
                registro:'midiendo',reposo:'en reposo'};

function _co2ModPoll(){
  fetch('/co2/modulo/').then(function(r){return r.ok?r.json():null;}).then(function(d){
    _co2Mod=(d&&d.estado&&d.edad_s!==null&&d.edad_s<30)?d.estado:null;
    _co2PintarModulo();
  }).catch(function(){ _co2Mod=null; _co2PintarModulo(); });
}

function _co2PintarModulo(){
  var s=_co2Mod, txt=function(id,v){var e=document.getElementById(id);if(e)e.textContent=v;};
  if(!s){
    txt('co2-fase','sin módulo'); txt('co2-ppm','—'); txt('co2-slope','—'); txt('co2-ctr','');
    _mb('Co2Switch',false); _mb('Co2Aire',false); _mb('Co2Recirc',false); _mb('Co2Valve',false);
    return;
  }
  txt('co2-fase',s.error?s.error:(_CO2_FASES[s.fase]||s.fase));
  txt('co2-ppm',s.ppm==null?'—':Math.round(s.ppm));
  var m=s.ultima;
  txt('co2-slope',m?m.pendiente_ppm_min.toFixed(1):'—');
  txt('co2-ctr',m?('CTR '+m.ctr_mmol_l_h.toFixed(2)+' mmol/L/h · R² '+m.r2.toFixed(3)):'');
  _mb('Co2Switch',!!s.corriendo);
  _mb('Co2Aire',!!(s.bombas&&s.bombas.aire));
  _mb('Co2Recirc',!!(s.bombas&&s.bombas.recirculacion));
  _mb('Co2Valve',s.valvula==='cerrada');
  var ic=document.querySelector('#Co2Valve i');
  if(ic)ic.className='fa-solid '+(s.valvula==='cerrada'?'fa-lock':'fa-lock-open');
}

/* POST con cuerpo JSON: ajax() no manda cuerpo, así que va con fetch y su cabecera CSRF. */
function _co2Orden(cuerpo){
  fetch('/co2/orden/',{method:'POST',
    headers:{'Content-Type':'application/json','X-Requested-With':'XMLHttpRequest'},
    body:JSON.stringify(cuerpo)})
    .then(function(r){return r.json().then(function(d){return {ok:r.ok,d:d};});})
    .then(function(x){
      if(!x.ok)throw new Error(x.d.error||'sin respuesta');
      _co2Mod=x.d; _co2PintarModulo();
    })
    .catch(function(e){
      spawnToast('err',null,'Módulo CO₂',String(e.message||e),4000);
    });
}

function toggleCo2(){
  if(_co2Mod&&_co2Mod.corriendo){ _co2Orden({accion:'detener'}); return; }
  var p=_numVal('#Co2PeriodInput','Periodo'); if(p===null)return;
  _co2Orden({accion:'arrancar',periodo_min:p});
}
function co2Bomba(nombre){
  var on=!(_co2Mod&&_co2Mod.bombas&&_co2Mod.bombas[nombre]);
  _co2Orden({accion:'manual',bomba:nombre,on:on});
}
function co2Valvula(){
  var cerrada=_co2Mod&&_co2Mod.valvula==='cerrada';
  _co2Orden({accion:'manual',valvula:cerrada?'abierta':'cerrada'});
}

function toggleTempSensor(key){
  _tempSensors[key]=!_tempSensors[key];
  var btn=document.getElementById('ts-btn-'+key);
  if(btn){btn.classList.toggle('on',_tempSensors[key]);}
  if(_lastData)_drawAllCharts(_lastData);
}

function _drawAllCharts(data){
  if(!data) return;
  _drawCo2();
  var t=data.time.record+'';
  if(_visibleCharts.od)
    drawChart2(2,2,t,data.OD.record+'',data.OD.targetrecord+'','','','','','Tiempo (h)','OD','OD,Objetivo');
  if(_visibleCharts.mu)
    drawChart2(1,3,t,data.GrowthRate.record+'','','','','','','Tiempo (h)','μ','μ');
  if(_visibleCharts.temp)
    drawChart2(4,4,t,data.ThermometerIR.record+'',data.Thermostat.record+'',data.ThermometerInternal.record+'',data.ThermometerExternal.record+'','','','Tiempo (h)','°C','IR,Target,Int,Ext');
  if(_visibleCharts.pumps)
    drawChart2(4,1,t,data.Pump1.record+'',data.Pump2.record+'',data.Pump3.record+'',data.Pump4.record+'','','','Tiempo (h)','Flujo','P1,P2,P3,P4');
  var e1b=$('#FPEmit1B').val(),e2b=$('#FPEmit2B').val(),e3b=$('#FPEmit3B').val();
  if(e1b==='OFF')drawChart2(1,5,t,data.FP1.Emit1Record+'','','','','','','Tiempo (h)','FP1','Em1');
  else drawChart2(2,5,t,data.FP1.Emit1Record+'',data.FP1.Emit2Record+'','','','','','Tiempo (h)','FP1','Em1,Em2');
  if(e2b==='OFF')drawChart2(1,6,t,data.FP2.Emit1Record+'','','','','','','Tiempo (h)','FP2','Em1');
  else drawChart2(2,6,t,data.FP2.Emit1Record+'',data.FP2.Emit2Record+'','','','','','Tiempo (h)','FP2','Em1,Em2');
  if(e3b==='OFF')drawChart2(1,7,t,data.FP3.Emit1Record+'','','','','','','Tiempo (h)','FP3','Em1');
  else drawChart2(2,7,t,data.FP3.Emit1Record+'',data.FP3.Emit2Record+'','','','','','Tiempo (h)','FP3','Em1,Em2');
}

/* ── TOAST MANAGER PREMIUM ────────────────────────────────── */
var _TOAST_ICONS = {
  ok:   'fa-solid fa-circle-check',
  err:  'fa-solid fa-circle-xmark',
  warn: 'fa-solid fa-triangle-exclamation',
  info: 'fa-solid fa-circle-info'
};

function spawnToast(type, icon, title, message, durationMs) {
  var dur = durationMs || 4000;
  var container = document.getElementById('toasts');
  var el = document.createElement('div');
  el.className = 'toast t-' + (type || 'ok');
  el.style.setProperty('--toast-dur', dur + 'ms');
  el.innerHTML =
    '<div class="toast-body">' +
      '<div class="toast-icon"><i class="' + (icon || _TOAST_ICONS[type] || _TOAST_ICONS.info) + '"></i></div>' +
      '<div class="toast-text">' +
        '<div class="toast-title">' + _esc(title || '') + '</div>' +
        (message ? '<div class="toast-msg">' + _esc(message) + '</div>' : '') +
      '</div>' +
      '<button class="toast-close" onclick="this.closest(\'.toast\').remove()"><i class="fa-solid fa-xmark"></i></button>' +
    '</div>' +
    '<div class="toast-progress"><div class="toast-progress-fill"></div></div>';
  container.appendChild(el);
  setTimeout(function(){
    el.classList.add('removing');
    setTimeout(function(){ if(el.parentNode) el.remove(); }, 320);
  }, dur);
  return el;
}

// Backward-compatible wrapper
function toast(m, t) {
  spawnToast(t || 'ok', null, m, null, 3200);
}

var _ajaxErrAt=0;
function ajax(u,cb){
  $.ajax({
    type:'POST', url:u, timeout:5000,
    headers:{'X-Requested-With':'XMLHttpRequest'},
    success:function(r){ if(cb)cb(r); _pollTick(); },
    error:function(){
      var t=Date.now();
      if(t-_ajaxErrAt>5000){ _ajaxErrAt=t; spawnToast('err',null,'Acción no aplicada','El servidor no respondió o rechazó la petición.',4000); }
    }
  });
}
/* Lee un número de un input; si no es válido avisa y devuelve null (evita URLs vacías → 404 mudo). */
function _numVal(sel,label){
  var v=parseFloat($(sel).val());
  if(!isFinite(v)){ spawnToast('warn',null,'Valor inválido',label+': escribe un número.',3000); return null; }
  return v;
}

/* ── CSV EXPORT ────────────────────────────────────────────── */
function exportToCSV() {
  if (!_lastData) {
    spawnToast('warn', null, 'Sin Datos', 'No hay datos disponibles para exportar.');
    return;
  }
  var d = _lastData;
  var tArr = _parseRecordStr(d.time.record + '');
  if (tArr.length === 0) {
    spawnToast('warn', null, 'Sin Datos', 'Las series de tiempo están vacías.');
    return;
  }
  var odArr = _parseRecordStr(d.OD.record + '');
  var odTgt = _parseRecordStr(d.OD.targetrecord + '');
  var muArr = _parseRecordStr(d.GrowthRate.record + '');
  var tIR   = _parseRecordStr(d.ThermometerIR.record + '');
  var tTgt  = _parseRecordStr(d.Thermostat.record + '');
  var tInt  = _parseRecordStr(d.ThermometerInternal.record + '');
  var tExt  = _parseRecordStr(d.ThermometerExternal.record + '');
  var p1    = _parseRecordStr(d.Pump1.record + '');
  var p2    = _parseRecordStr(d.Pump2.record + '');
  var p3    = _parseRecordStr(d.Pump3.record + '');
  var p4    = _parseRecordStr(d.Pump4.record + '');
  /* FP records — pueden ser arrays o vacíos */
  var fp1b  = d.FP1 ? _parseRecordStr((d.FP1.BaseRecord  || []) + '') : [];
  var fp1e1 = d.FP1 ? _parseRecordStr((d.FP1.Emit1Record || []) + '') : [];
  var fp2b  = d.FP2 ? _parseRecordStr((d.FP2.BaseRecord  || []) + '') : [];
  var fp2e1 = d.FP2 ? _parseRecordStr((d.FP2.Emit1Record || []) + '') : [];
  var fp3b  = d.FP3 ? _parseRecordStr((d.FP3.BaseRecord  || []) + '') : [];
  var fp3e1 = d.FP3 ? _parseRecordStr((d.FP3.Emit1Record || []) + '') : [];

  var rows = ['Tiempo(s),OD,OD_Target,GrowthRate_mu,Temp_IR,Temp_Target,Temp_Int,Temp_Ext,Pump1,Pump2,Pump3,Pump4,FP1_Base,FP1_Emit1,FP2_Base,FP2_Emit1,FP3_Base,FP3_Emit1'];
  for (var i = 0; i < tArr.length; i++) {
    rows.push([
      tArr[i]  != null ? tArr[i]  : '',
      odArr[i] != null ? odArr[i] : '',
      odTgt[i] != null ? odTgt[i] : '',
      muArr[i] != null ? muArr[i] : '',
      tIR[i]   != null ? tIR[i]   : '',
      tTgt[i]  != null ? tTgt[i]  : '',
      tInt[i]  != null ? tInt[i]  : '',
      tExt[i]  != null ? tExt[i]  : '',
      p1[i]    != null ? p1[i]    : '',
      p2[i]    != null ? p2[i]    : '',
      p3[i]    != null ? p3[i]    : '',
      p4[i]    != null ? p4[i]    : '',
      fp1b[i]  != null ? fp1b[i]  : '',
      fp1e1[i] != null ? fp1e1[i] : '',
      fp2b[i]  != null ? fp2b[i]  : '',
      fp2e1[i] != null ? fp2e1[i] : '',
      fp3b[i]  != null ? fp3b[i]  : '',
      fp3e1[i] != null ? fp3e1[i] : ''
    ].join(','));
  }
  var csv  = rows.join('\n');
  var blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
  var url  = URL.createObjectURL(blob);
  var a    = document.createElement('a');
  var dev  = d.UIDevice || 'ChiBio';
  var now  = new Date();
  var ts   = now.getFullYear() + '-' +
             String(now.getMonth()+1).padStart(2,'0') + '-' +
             String(now.getDate()).padStart(2,'0') + '_' +
             String(now.getHours()).padStart(2,'0') +
             String(now.getMinutes()).padStart(2,'0');
  a.href     = url;
  a.download = 'ChiBio_' + dev + '_' + ts + '.csv';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
  spawnToast('ok', 'fa-solid fa-file-csv', 'CSV Generado', 'Descargado: ' + a.download + ' — ' + (tArr.length) + ' puntos, 18 columnas.', 5000);
}

/* ── RIPPLE EFFECT ────────────────────────────────────────── */
document.addEventListener('DOMContentLoaded', function() {
  updateCustomFieldUI();
});

/* ── Tabs ───────────────────────────────────────── */
function switchPane(n){
  ['fp','term','proto'].forEach(function(t){
    var pane = document.getElementById('cpane-'+t);
    var tab  = document.getElementById('ctab-'+t);
    tab.classList.toggle('on', t===n);
    if(t===n){
      pane.classList.remove('pane-visible');
      pane.classList.add('on');
      pane.offsetHeight; // reflow — fuerza opacity:0 antes de la transición
      pane.classList.add('pane-visible');
    } else {
      pane.classList.remove('on','pane-visible');
    }
  });
}

/* ── Protocolo IA — llama al endpoint del BeagleBone ── */
async function analyzeProtocol(){
  var btn = document.getElementById('proto-analyze-btn');
  var res = document.getElementById('proto-result');
  btn.disabled = true;
  btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Analizando...';
  res.innerHTML = '<span style="color:var(--tx3);font-style:italic;">Consultando al reactor...</span>';

  var ctrl = new AbortController();
  var timer = setTimeout(function(){ ctrl.abort(); }, 35000);

  try {
    var resp = await fetch('/analyzeProtocol/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
      body: JSON.stringify({}),
      signal: ctrl.signal
    });
    var data = await resp.json().catch(function(){ return {}; });
    document.getElementById('proto-raw-code').textContent = data.code || '—';
    if(!resp.ok) throw new Error(data.error || ('Error ' + resp.status));
    if(data.error) throw new Error(data.error);

    var html = (data.analysis || 'Sin respuesta.').split('\n')
      .filter(function(l){ return l.trim(); })
      .map(function(p){ return '<p style="margin-bottom:8px;">' + _esc(p) + '</p>'; })
      .join('');
    res.innerHTML = html;
    if(data.cached) spawnToast('info', null, 'Análisis listo', 'Resultado del caché (protocolo sin cambios).', 3000);
    else spawnToast('ok', null, 'Análisis listo', 'Protocolo interpretado correctamente.', 3500);

  } catch(e) {
    var errMsg = document.createElement('span');
    errMsg.style.color = 'var(--rd)';
    var icon = document.createElement('i');
    icon.className = 'fa-solid fa-triangle-exclamation';
    errMsg.appendChild(icon);
    errMsg.appendChild(document.createTextNode(' Error: ' + e.message));
    res.innerHTML = '';
    res.appendChild(errMsg);
    spawnToast('err', null, 'Error', e.message, 5000);
  } finally {
    clearTimeout(timer);
    btn.disabled = false;
    btn.innerHTML = '<i class="fa-solid fa-robot"></i> Analizar protocolo activo';
  }
}

/* ── Calibración colapsable ─────────────────────── */
var _calOpen = false;
function toggleCal(){
  _calOpen = !_calOpen;
  var body = document.getElementById('cal-body');
  var btn  = document.getElementById('cal-toggle-btn');
  var lbl  = document.getElementById('cal-toggle-label');
  body.classList.toggle('collapsed', !_calOpen);
  body.classList.toggle('expanded',   _calOpen);
  btn.classList.toggle('expanded', _calOpen);
  lbl.textContent = _calOpen ? 'Ocultar' : 'Ver';
}

/* ── Acciones ───────────────────────────────────── */
function changeDevice(M){_setSelM(M);ajax('/changeDevice/'+M,null);}
function doScanDevices(){ajax('/scanDevices/all',null);spawnToast('info','fa-solid fa-satellite-dish','Escaneando','Buscando dispositivos en la red...', 3000);}
function startExperiment(){
  ajax('/Experiment/1/'+_selM,function(){
    spawnToast('ok','fa-solid fa-play','Experimento Iniciado','El experimento ha comenzado a ejecutarse.', 4000);
  });
  if(!window._customOn){ window._customOn=true; toggleCustom(); }   // optimista: un 2º clic antes del sondeo no debe volver a voltear SetCustom
}
function stopExperiment(){
  ajax('/Experiment/0/'+_selM,function(){
    spawnToast('warn','fa-solid fa-stop','Experimento Detenido','El experimento se ha detenido.', 4000);
  });
  if(window._customOn){ window._customOn=false; toggleCustom(); }
}
/* Reset reinicia la configuración del experimento y está al lado de Detener: se confirma
   manteniendo presionado 1.2 s (ratón o Enter/Espacio), no con un clic que se escapa. */
(function(){
  var b=document.getElementById('ExperimentReset'); if(!b)return;
  var HOLD=1200, t=null;
  function start(){ if(t)return; b.classList.add('holding'); t=setTimeout(function(){ t=null; b.classList.remove('holding'); resetExperiment(); },HOLD); }
  function cancel(){
    if(!t)return;
    clearTimeout(t); t=null; b.classList.remove('holding');
    spawnToast('info','fa-solid fa-hand-pointer','Mantén presionado','Mantén presionado Reset para reiniciar el experimento.',2500);
  }
  b.addEventListener('pointerdown',function(e){ if(e.button===0)start(); });
  ['pointerup','pointerleave','pointercancel'].forEach(function(ev){ b.addEventListener(ev,cancel); });
  b.addEventListener('keydown',function(e){ if((e.key==='Enter'||e.key===' ')&&!e.repeat){ e.preventDefault(); start(); } });
  b.addEventListener('keyup',function(e){ if(e.key==='Enter'||e.key===' ')cancel(); });
})();
function resetExperiment(){ajax('/ExperimentReset/'+_selM,null);spawnToast('warn','fa-solid fa-rotate-left','Reset','Todos los parámetros han sido reiniciados.', 3500);}
function setOD(){var v=_numVal('#ODInput','OD objetivo'); if(v!==null) ajax('/SetOutputTarget/OD/'+_selM+'/'+v,null);}
function measureOD(){ajax('/MeasureOD/'+_selM,null);}
function calibrateOD(){
  var raw=_numVal('#OD0Input','Raw medido'); if(raw===null) return;
  var act=_numVal('#OD0Actual','OD real'); if(act===null) return;
  // El OD se recalcula en el próximo ciclo; avisar ya para que no parezca que no pasó nada
  ajax('/CalibrateOD/OD0/'+_selM+'/'+raw+'/'+act,function(){
    spawnToast('ok','fa-solid fa-check','Calibración hecha','El valor de OD se actualizará en el próximo ciclo.',4000);
  });
}
function setVolume(){
  var v=Math.min(20,Math.max(0,parseFloat($('#VolumeInput').val())||0));
  $('#VolumeInput').val(v);
  ajax('/SetOutputTarget/Volume/'+_selM+'/'+v,null);
  archCmd('setVolume',v);
}
function toggleODRegulate(){
  var odOn = _lastData && _lastData.OD && _lastData.OD.ON === 1;
  ajax('/SetOutputOn/OD/2/'+_selM, null);
  if (!odOn) {
    _mb('Zigzag', false, 'on');
  }
}
function toggleZigzag(){
  var zzOn = _lastData && _lastData.Zigzag && _lastData.Zigzag.ON === 1;
  ajax('/SetOutputOn/Zigzag/2/'+_selM, null);
  if (!zzOn) {
    _mb('ODRegulate', false, 'on');
  }
}
function measureTemp(w){ajax('/MeasureTemp/'+w+'/'+_selM,null);}
function setThermostat(){var v=_numVal('#ThermostatInput','Termostato'); if(v!==null) ajax('/SetOutputTarget/Thermostat/'+_selM+'/'+v,null);}
function toggleThermostat(){ajax('/SetOutputOn/Thermostat/2/'+_selM,null);}
function setStir(){var v=_numVal('#StirInput','Agitación'); if(v!==null) ajax('/SetOutputTarget/Stir/'+_selM+'/'+v,null);}
function toggleStir(){ajax('/SetOutputOn/Stir/2/'+_selM,null);}
var CUSTOM_PROGRAM_CONFIG={
  C1:{label:'GFP objetivo',     min:0, max:1,    step:0.01, unit:''},
  C2:{label:'μ objetivo',  min:0, max:1,    step:0.01, unit:'h⁻¹'},
  C3:{label:'μ objetivo',  min:0, max:1,    step:0.01, unit:'h⁻¹'},
  C4:{label:'Punto tiempo inicial', min:0, max:9999, step:1, unit:'ciclos'},
  C5:{label:'Punto tiempo inicial', min:0, max:9999, step:1, unit:'ciclos'},
  C6:{label:'Punto tiempo inicial', min:0, max:9999, step:1, unit:'ciclos'},
  C7:{label:'μ objetivo',  min:0, max:1,    step:0.01, unit:'h⁻¹'},
  C8:{label:'Slot usuario (sin parámetro)', disabled:true}
};
function updateCustomFieldUI(){
  var prog=$('#CustomProgram1').val();
  var cfg=CUSTOM_PROGRAM_CONFIG[prog]||{};
  var inp=document.getElementById('CustomInput');
  var hint=document.getElementById('custom-field-hint');
  var lbl=document.getElementById('custom-hint-label');
  var range=document.getElementById('custom-hint-range');
  if(cfg.disabled){
    inp.disabled=true;
    inp.value='0';
    inp.classList.remove('bad');
    hint.classList.add('disabled');
    lbl.textContent=cfg.label;
    range.textContent='';
  } else {
    inp.disabled=false;
    inp.min=cfg.min;
    inp.max=cfg.max;
    inp.step=cfg.step;
    hint.classList.remove('disabled');
    lbl.textContent=cfg.label;
    range.textContent=cfg.min+'–'+cfg.max+(cfg.unit?' '+cfg.unit:'');
  }
  validateCustomInput();
}
function validateCustomInput(){
  var prog=$('#CustomProgram1').val();
  var cfg=CUSTOM_PROGRAM_CONFIG[prog]||{};
  var inp=document.getElementById('CustomInput');
  if(cfg.disabled){inp.classList.remove('bad');return;}
  var v=parseFloat(inp.value);
  var bad=isNaN(v)||v<cfg.min||v>cfg.max;
  inp.classList.toggle('bad',bad);
}
function toggleCustom(){
  var prog=$('#CustomProgram1').val();
  var cfg=CUSTOM_PROGRAM_CONFIG[prog]||{};
  var v=parseFloat($('#CustomInput').val());
  if(!cfg.disabled){
    if(isNaN(v)){alert('Valor inválido para '+prog);return;}
    v=Math.max(cfg.min,Math.min(cfg.max,v));
    $('#CustomInput').val(v);
  } else {
    v=0;
  }
  ajax('/SetCustom/'+prog+'/'+v+'/'+_selM,null);
}
function setLED(l){var v=_numVal('#'+l+'Input',l); if(v!==null) ajax('/SetOutputTarget/'+l+'/'+_selM+'/'+v,null);}
function adjLED(l,delta){
  var inp=$('#'+l+'Input');
  var v=Math.round((parseFloat(inp.val()||0)+delta)*10)/10;
  v=Math.max(0,Math.min(1,v));
  inp.val(v);
  ajax('/SetOutputTarget/'+l+'/'+_selM+'/'+v,null);
}
function switchLED(l,on){
  if(window._updatingLED)return;
  if(on&&(l==='UV'||l==='LASER650')&&!confirm('¿Encender '+(l==='UV'?'la luz UV':'el láser 650 nm')+'? Riesgo para la vista: no mires el reactor.')){
    var t=document.getElementById(l+'-tog'); if(t) t.checked=false;
    return;
  }
  ajax('/SetOutputOn/'+l+'/'+(on?1:0)+'/'+_selM,null);
}
var _pumpDir={Pump1:1,Pump2:1,Pump3:1,Pump4:1};
function switchPump(p){ajax('/SetOutputOn/'+p+'/2/'+_selM,null);}
function switchPumpToggle(p,on){ajax('/SetOutputOn/'+p+'/'+(on?1:0)+'/'+_selM,null);}
function dirPump(p){ajax('/Direction/'+p+'/'+_selM,null);}
var _pumpTimer={};
function setPump(p){
  clearTimeout(_pumpTimer[p]);   // el input dispara por cada tecla: una sola escritura I²C al dejar de teclear
  _pumpTimer[p]=setTimeout(function(){
    var raw=parseFloat($('#'+p+'Input').val());
    if(isNaN(raw))return;
    var v=Math.max(-1,Math.min(1,raw));
    ajax('/SetOutputTarget/'+p+'/'+_selM+'/'+v,null);
  },250);
}
function adjPump(p,delta){
  var inp=$('#'+p+'Input');
  var current=parseFloat(inp.val()||0);
  var sign=(_pumpDir[p]||1)<0?-1:1;
  if(current<0)sign=-1; else if(current>0)sign=1;
  var mag=Math.round((Math.abs(current)+delta)*10)/10;
  mag=Math.max(0,Math.min(1,mag));
  var v=sign*mag;
  inp.val(v.toFixed(1));
  ajax('/SetOutputTarget/'+p+'/'+_selM+'/'+v,null);
}
function measureSpectrum(){ajax('/GetSpectrum/'+$('#SpectrumGain').val()+'/'+_selM,null);}
function measureFP(){ajax('/MeasureFP/'+_selM,null);}
function toggleFP(fp){var n=fp.slice(2);ajax('/SetFPMeasurement/'+fp+'/'+$('#FPExcite'+n).val()+'/'+$('#FPBase'+n).val()+'/'+$('#FPEmit'+n+'A').val()+'/'+$('#FPEmit'+n+'B').val()+'/'+$('#FPGain'+n).val()+'/'+_selM,null);}

function toggleFPCollapse(n){
  var card=document.getElementById('fp-card-'+n);
  if(!card)return;
  var collapsed=card.classList.toggle('fp-collapsed');
  localStorage.setItem('fp-collapsed-'+n, collapsed?'1':'0');
  updateToggleAllFPLabel();
}

function _anyFPExpanded(){
  return ['1','2','3'].some(function(n){
    var card=document.getElementById('fp-card-'+n);
    return card && !card.classList.contains('fp-collapsed');
  });
}

/* Un clic colapsa las 3 si alguna está abierta; si ya estaban todas colapsadas, las expande. */
function toggleAllFPCollapse(){
  var anyExpanded=_anyFPExpanded();
  ['1','2','3'].forEach(function(n){
    var card=document.getElementById('fp-card-'+n);
    if(!card)return;
    if(anyExpanded){card.classList.add('fp-collapsed');}
    else{card.classList.remove('fp-collapsed');}
    localStorage.setItem('fp-collapsed-'+n, anyExpanded?'1':'0');
  });
  updateToggleAllFPLabel();
}

function updateToggleAllFPLabel(){
  ['1','2','3'].forEach(function(n){
    var card=document.getElementById('fp-card-'+n), cb=document.getElementById('fp-chevbtn-'+n);
    if(card&&cb)cb.setAttribute('aria-expanded',card.classList.contains('fp-collapsed')?'false':'true');
  });
  var btn=document.getElementById('ToggleAllFP');
  if(!btn)return;
  var open=_anyFPExpanded(), lbl=open?'Colapsar todas las tarjetas':'Expandir todas las tarjetas';
  btn.classList.toggle('all-collapsed',!open);   // el doble chevron rota como el de cada tarjeta
  btn.title=lbl; btn.setAttribute('aria-label',lbl); btn.setAttribute('aria-expanded',open?'true':'false');
}

/* Elementos clicables que no son <button> (casillas de temperatura, insignia de seguridad):
   Enter/Espacio los activan igual que un clic. */
document.addEventListener('keydown',function(e){
  var t=e.target;
  if(t&&t.getAttribute&&t.getAttribute('role')==='button'&&(e.key==='Enter'||e.key===' ')){ e.preventDefault(); t.click(); }
});

document.addEventListener('DOMContentLoaded',function(){
  ['1','2','3'].forEach(function(n){
    if(localStorage.getItem('fp-collapsed-'+n)==='1'){
      var card=document.getElementById('fp-card-'+n);
      if(card)card.classList.add('fp-collapsed');
    }
  });
  updateToggleAllFPLabel();
  // Marcar pane activo inicial como visible (sin animación)
  var activePane = document.querySelector('.cpane.on');
  if(activePane) activePane.classList.add('pane-visible');
});

/* Presets de proteína fluorescente — autocompletan Excitación/Base/Emisión.
   Valores aproximados a la opción de hardware más cercana en cada canal. */
var FP_PRESETS={
  GFP    : {excite:'LEDB',     base:'nm470', em1:'nm510', em2:'OFF'},
  YFP    : {excite:'LEDC',     base:'nm510', em1:'nm550', em2:'OFF'},
  RFP    : {excite:'LEDD',     base:'nm550', em1:'nm583', em2:'OFF'},
  mCherry: {excite:'LEDF',     base:'CLEAR', em1:'nm620', em2:'OFF'},
  Cy5    : {excite:'LASER650', base:'CLEAR', em1:'nm670', em2:'OFF'},
};
function applyFPPreset(n){
  var key=$('#FPProtein'+n).val();
  if(!key)return; // "Personalizado" — no tocar selects
  var p=FP_PRESETS[key];
  if(!p)return;
  $('#FPExcite'+n).val(p.excite);
  $('#FPBase'+n).val(p.base);
  $('#FPEmit'+n+'A').val(p.em1);
  $('#FPEmit'+n+'B').val(p.em2);
}
function fpManualEdit(n){$('#FPProtein'+n).val('');} // edición manual rompe preset
function clearTerm(){ajax('/ClearTerminal/'+_selM,null);}
function copyTerm(){
  var lines=[];
  $('#termI .term-group').each(function(){
    lines.push('['+$(this).find('.term-group-label').text()+']');
    $(this).find('.term-entry').each(function(){
      lines.push($(this).find('.term-time').text()+'  '+$(this).find('.term-msg').text());
    });
  });
  if(!lines.length){toast('Terminal vacía','warn');return;}
  _copyText('Chi.Bio Nexus — Terminal '+_selM+'\n'+lines.join('\n'),'Terminal copiada ✓');
}
/* http://192.168.7.2:5000 (LAN) no es contexto seguro: ahí navigator.clipboard no existe. */
function _copyText(text,okMsg){
  if(navigator.clipboard&&window.isSecureContext){
    navigator.clipboard.writeText(text).then(function(){toast(okMsg,'ok');},function(){toast('No se pudo copiar','err');});
    return;
  }
  var ta=document.createElement('textarea');
  ta.value=text; ta.setAttribute('readonly',''); ta.style.position='fixed'; ta.style.opacity='0';
  document.body.appendChild(ta); ta.select();
  var ok=false; try{ok=document.execCommand('copy');}catch(e){}
  document.body.removeChild(ta);
  toast(ok?okMsg:'No se pudo copiar',ok?'ok':'err');
}

/* ── Terminal — render agrupado por ciclo ───────── */
function renderTerminal(entries){
  var el=document.getElementById('termI');
  if(!el)return;
  // El sondeo llega cada 2 s: re-renderizar solo si cambió, o se pierde la selección de texto
  var key=JSON.stringify(entries||[]);
  if(el._termKey===key)return;
  el._termKey=key;
  if(!Array.isArray(entries)||entries.length===0){
    el.innerHTML='<span class="term-empty">Sin actividad registrada</span>';
    return;
  }
  var MSGS={
    'System Initialised':                   'Sistema inicializado',
    'Terminal Cleared':                     'Terminal reiniciada',
    'Experiment Started':                   'Experimento iniciado',
    'Experiment Stopped':                   'Experimento detenido',
    'Experiment Stopping at end of cycle':  'Detención al final del ciclo',
    'Protocolo Finalizado':                 'Protocolo finalizado',
    'Experiment Cycle Time is too short!!!':'Tiempo de ciclo demasiado corto'
  };
  function xlate(m){return MSGS[m]||m;}

  var oldest=entries.slice().reverse();
  var groups=[];
  var sistemaGroup=null;
  var curCycle=null;

  for(var i=0;i<oldest.length;i++){
    var e=oldest[i];
    var csM=e.msg.match(/^Cycle (\d+) Started$/);
    var ccM=e.msg.match(/^Cycle (\d+) Complete$/);
    if(csM){
      curCycle={type:'cycle',num:parseInt(csM[1]),events:[e],complete:false};
      groups.push(curCycle);
    } else if(ccM){
      if(curCycle){curCycle.events.push(e);curCycle.complete=true;}
      curCycle=null;
    } else {
      if(curCycle){
        curCycle.events.push(e);
      } else {
        if(!sistemaGroup){
          sistemaGroup={type:'sistema',events:[]};
          groups.unshift(sistemaGroup);
        }
        sistemaGroup.events.push(e);
      }
    }
  }

  var cycles=groups.filter(function(g){return g.type==='cycle';}).reverse();
  var sysG=null;
  for(var k=0;k<groups.length;k++){if(groups[k].type==='sistema'){sysG=groups[k];break;}}
  var ordered=sysG?cycles.concat([sysG]):cycles;

  var h='';
  for(var gi=0;gi<ordered.length;gi++){
    var g=ordered[gi];
    if(g.type==='cycle'){
      var act=!g.complete;
      var hcls=act?'term-hdr-active':'term-hdr-done';
      var badge=act
        ?'<span class="term-badge term-badge-active"><span class="term-dot"></span>En curso</span>'
        :'<span class="term-badge term-badge-done">✓ Completado</span>';
      h+='<div class="term-group"><div class="term-group-hdr '+hcls+'"><span class="term-group-label">Ciclo '+g.num+'</span>'+badge+'</div>';
      for(var ei=0;ei<g.events.length;ei++){
        var ev=g.events[ei];
        var isSE=/^Cycle \d+ (Started|Complete)$/.test(ev.msg);
        var mtext=isSE?(/Started/.test(ev.msg)?'Ciclo iniciado':'Ciclo completado'):xlate(ev.msg);
        var mcls=isSE?'term-msg term-msg-dim':'term-msg';
        h+='<div class="term-entry"><span class="term-time">'+ev.time+'</span><span class="'+mcls+'">'+mtext+'</span></div>';
      }
      h+='</div>';
    } else {
      h+='<div class="term-group"><div class="term-group-hdr term-hdr-sys"><span class="term-group-label">Sistema</span></div>';
      for(var ei2=0;ei2<g.events.length;ei2++){
        var ev2=g.events[ei2];
        h+='<div class="term-entry"><span class="term-time">'+ev2.time+'</span><span class="term-msg">'+xlate(ev2.msg)+'</span></div>';
      }
      h+='</div>';
    }
  }
  el.innerHTML=h;
}

/* ── Cloud pill — pulso azul durante descarga ───── */
/* Actualizado desde el campo `cloud` de /getSysdata/ (ver _pollTick), sin poller propio. */
var _cloudPrev = '';
function _updateCloudPill(d){
  if(_nexusTab !== 'main' || !d) return;
  var p=document.getElementById('cloud-pill');
  if(!p) return;
  var t=document.getElementById('cloud-pill-text');
  var ico=document.getElementById('cloud-ico');
  p.className='cpill';
  ico.className='fa-solid fa-cloud cloud-ico';
  if(d.status==='downloading'||d.has_pending){
    p.classList.add('downloading');
    ico.className='fa-solid fa-arrows-rotate cloud-ico'; /* icono giratorio */
    t.textContent='Descargando...';
  }else if(d.status==='ok'){
    p.classList.add('ok');
    t.textContent='Cloud #'+d.inject_count;
    if(_cloudPrev!=='ok')toast('Protocolo inyectado! #'+d.inject_count,'ok');
  }else if(d.status==='new'){
    p.classList.add('new');
    t.textContent='Nuevo protocolo!';
  }else if(d.status==='error'){
    p.classList.add('err');
    t.textContent='Error Cloud';
  }else{
    t.textContent='Cloud';
  }
  p.title=t.textContent;   // en barra compacta el rótulo se oculta
  _cloudPrev=d.status;
}

/* ── Helpers internos ───────────────────────────── */
function _mb(id,on,cls){var e=document.getElementById(id);if(!e)return;e.classList.remove('on','on-rd','on-am','on-pu');if(on)e.classList.add(cls||'on');}

/* ══════════════════════════════════════════════════
   updateData — puente con HTMLScripts.js
══════════════════════════════════════════════════ */
function updateData(data){
  if(!data || !data.Experiment || !data.OD) {
    spawnToast('warn', null, 'Datos incompletos', 'Respuesta inesperada del servidor. Reintentando...', 3000);
    return;
  }
  try { _updateDataInner(data); } catch(e) { console.warn('updateData error:', e); }
}
function _updateDataInner(data){
  var running=Boolean(data.Experiment.ON),measuring=Boolean(data.OD.Measuring);

  /* Topbar */
  var pill=document.getElementById('exp-pill');pill.classList.toggle('on',running);
  document.getElementById('exp-pill-text').textContent=running?'Ejecutando':'Detenido';
  document.getElementById('StartTime').textContent=running?data.Experiment.startTime:'—';
  document.getElementById('cyc').textContent='Ciclo '+(data.Experiment.cycles||'—');
  document.getElementById('TName').textContent=data.UIDevice||'—';
  /* BUG FIX: TName2 en card FSM también debe actualizarse */
  var tn2=document.getElementById('TName2');if(tn2)tn2.textContent=data.UIDevice||'—';

  /* Device pills */
  ['M0','M1','M2','M3','M4','M5','M6','M7'].forEach(function(m,i){
    var b=document.getElementById('Device'+i);
    var ok=data.presentDevices&&data.presentDevices[m]===1;
    b.disabled=!ok; b.classList.toggle('active',data.UIDevice===m);
  });

  /* Sync connected reactors to Architect selectors */
  var _connectedDevs = ['M0','M1','M2','M3','M4','M5','M6','M7'].filter(function(m,i){
    return data.presentDevices && data.presentDevices[m] === 1;
  });
  var _archSel = document.getElementById('arch-reactor');
  if(_archSel){
    var _archPrev = _archSel.value;
    _archSel.innerHTML = _connectedDevs.length
      ? _connectedDevs.map(function(m){ return '<option value="'+m+'">'+m+'</option>'; }).join('')
      : '<option value="">—</option>';
    _archSel.value = (_connectedDevs.indexOf(_archPrev) !== -1) ? _archPrev : (data.UIDevice || _connectedDevs[0] || '');
  }
  archCmd('setConnectedDevices', { devices: _connectedDevs, active: data.UIDevice });

  var _eS=document.getElementById('ExperimentStart');if(_eS)_eS.disabled=running;
  var _eR=document.getElementById('ExperimentReset');if(_eR)_eR.disabled=running;
  var _eP=document.getElementById('ExperimentStop');if(_eP)_eP.disabled=!running;
  ['GetSpectrum','ODMeasure','MeasureFP','FP1Switch','FP2Switch','FP3Switch'].forEach(function(id){var el=document.getElementById(id);if(el)el.disabled=measuring;});
  /* BUG FIX: botón FP móvil también debe deshabilitarse al medir */
  var fpMob=document.getElementById('MeasureFPMob');if(fpMob)fpMob.disabled=measuring;

  /* OD */
  document.getElementById('ODCurrent').textContent=data.OD.current.toFixed(3);
  document.getElementById('ODTarget').textContent=data.OD.target.toFixed(3);
  document.getElementById('OD0Current').textContent=data.OD0.target.toFixed(0);
  document.getElementById('ODRawVal').textContent=data.OD0.raw.toFixed(0);
  document.getElementById('VolumeCurrent').textContent=data.Volume.target.toFixed(1);
  if(window._lastSyncedVolume!==data.Volume.target){window._lastSyncedVolume=data.Volume.target;archCmd('setVolume',data.Volume.target);}
  _mb('ODRegulate',Boolean(data.OD.ON),'on');
  _mb('Zigzag',data.Zigzag.ON===1,'on');

  /* Temperatura */
  document.getElementById('TempCurrent').textContent=data.ThermometerExternal.current.toFixed(1)+'°';
  document.getElementById('TempCurrent2').textContent=data.ThermometerInternal.current.toFixed(1)+'°';
  document.getElementById('TempCurrent3').textContent=data.ThermometerIR.current.toFixed(1)+'°';
  document.getElementById('ThermostatTarget').textContent=data.Thermostat.target.toFixed(1)+'°';
  _mb('ThermostatSwitch',data.Thermostat.ON===1,'on-rd');

  /* Agitación */
  var stirOn=data.Stir.ON===1;
  document.getElementById('StirCurrent').textContent=data.Stir.target.toFixed(2);
  var orb=document.getElementById('stir-orb');orb.classList.toggle('spin',stirOn);
  if(stirOn){orb.style.setProperty('--spd',Math.max(0.4,3-data.Stir.target*2.5)+'s');}
  _mb('StirSwitch',stirOn,'on-am');

  /* Custom FSM */
  var fsmSt=data.Custom.Status;
  document.getElementById('CustomStatus').textContent=fsmSt.toFixed(1);
  document.getElementById('custom-prog-badge').textContent=data.Custom.Program||'C1';
  var fsmOn=data.Custom.ON===1;
  window._customOn=fsmOn;
  /* Glow más intenso cuando activo */
  document.getElementById('fsm-display').classList.toggle('active',fsmOn);
  /* Barra de estado (ejemplo: estado/10 como porcentaje) */
  var barPct=Math.min(100,Math.abs(fsmSt)*10);
  document.getElementById('fsm-bar-fill').style.width=barPct+'%';

  /* LEDs — inicializar flag de guard */
  window._updatingLED = window._updatingLED || false;
  ['LEDB','LEDC','LEDD','LEDF','LEDG','LEDH','LEDI','LEDV','LASER650','UV'].forEach(function(l){
    if(!data[l])return;
    var on=data[l].ON===1;
    var cur=document.getElementById(l+'Current');if(cur)cur.textContent=data[l].target.toFixed(2);
    var row=document.getElementById('led-row-'+l);if(row)row.classList.toggle('on',on);
    var tog=document.getElementById(l+'-tog');if(tog){window._updatingLED=true;tog.checked=on;window._updatingLED=false;}
    var inp=document.getElementById(l+'Input');
    if(inp&&document.activeElement!==inp){inp.value=data[l].target.toFixed(1);}
  });

  /* Visibilidad de filas LED según versión de hardware */
  var ledVer = data.Version ? data.Version.LED : 1;
  var versionKey = (data.UIDevice||'') + '_v' + ledVer;
  if (!window._ledVersionApplied || window._ledVersionApplied !== versionKey) {
    window._ledVersionApplied = versionKey;
    if (ledVer === 1) {
      /* V1: 6500K (LEDG) presente; no hay LEDH/LEDI/LEDV */
      var r;
      r=document.getElementById('led-row-LEDG');if(r)r.style.display='';
      r=document.getElementById('led-row-LEDH');if(r)r.style.display='none';
      r=document.getElementById('led-row-LEDI');if(r)r.style.display='none';
      r=document.getElementById('led-row-LEDV');if(r)r.style.display='none';
      var ledOpts = [{v:'LEDB',t:'457nm'},{v:'LEDC',t:'500nm'},{v:'LEDD',t:'523nm'},
                     {v:'LEDF',t:'623nm'},{v:'LEDG',t:'6500K'},{v:'LASER650',t:'Láser'}];
    } else {
      /* V2: LEDH(600nm) + LEDI(550nm) + LEDV(Blanco); no hay LEDG */
      var r;
      r=document.getElementById('led-row-LEDG');if(r)r.style.display='none';
      r=document.getElementById('led-row-LEDH');if(r)r.style.display='';
      r=document.getElementById('led-row-LEDI');if(r)r.style.display='';
      r=document.getElementById('led-row-LEDV');if(r)r.style.display='';
      var ledOpts = [{v:'LEDB',t:'457nm'},{v:'LEDC',t:'500nm'},{v:'LEDD',t:'523nm'},
                     {v:'LEDF',t:'623nm'},{v:'LEDH',t:'600nm'},{v:'LEDI',t:'550nm'},
                     {v:'LEDV',t:'Blanco'},{v:'LASER650',t:'Láser'}];
    }
    var optsHtml = ledOpts.map(function(o){return '<option value="'+o.v+'">'+o.t+'</option>';}).join('');
    ['FPExcite1','FPExcite2','FPExcite3'].forEach(function(id){
      var el=document.getElementById(id);if(!el)return;
      var prev=el.value; el.innerHTML=optsHtml;
      if(prev&&Array.prototype.some.call(el.options,function(o){return o.value===prev;}))el.value=prev;
    });
  }

  /* Bombas */
  var anyPumpOn=false;
  for(var i=1;i<=4;i++){
    var pk='Pump'+i;if(!data[pk])continue;
    var pon=data[pk].ON===1;
    if(pon)anyPumpOn=true;
    document.getElementById('pump-row-'+i).classList.toggle('on',pon);
    /* Toggle */
    var tog=document.getElementById(pk+'Toggle');
    if(tog&&tog!==document.activeElement){tog.checked=pon;}
    /* Dirección */
    var dir=(data[pk].direction!==undefined)?(data[pk].direction>=0?1:-1):1;
    _pumpDir[pk]=dir;
    var dirBtn=document.getElementById(pk+'Direction');
    if(dirBtn){
      dirBtn.classList.toggle('on',dir<0);
      dirBtn.setAttribute('aria-pressed',dir<0?'true':'false');
      dirBtn.querySelector('.pump-dir-lbl').textContent=dir<0?'Invertido':'Normal';
    }
    /* Input — valor con signo, no pisar mientras el usuario escribe */
    var pin=document.getElementById(pk+'Input');
    if(pin&&document.activeElement!==pin){
      var tgt=data[pk].target||0;
      pin.value=(dir*Math.abs(tgt)).toFixed(1);
    }
  }
  document.getElementById('pumps-card').classList.toggle('pump-on',anyPumpOn);

  var turbOn=Boolean(data.OD.ON);
  /* Espectrómetro */
  var sp=data.AS7341&&data.AS7341.spectrum;
  if(sp){['410','440','470','510','550','583','620','670'].forEach(function(w){document.getElementById(w+'nmSense').textContent=sp['nm'+w]||'—';});document.getElementById('ClearSense').textContent=sp.CLEAR||'—';}

  /* FP — sincroniza los selects de config (Excitación/Banda base/Emisión/Ganancia/
     Proteína) UNA sola vez por reactor con lo que el servidor ya tiene guardado, para
     que sobrevivan a un recargo de página. Solo una vez: si resincronizara en cada poll
     (2 s) pisaría una edición del usuario todavía no enviada con "On". LED/BaseBand/etc.
     empiezan en el entero 0 (placeholder) hasta el primer SetFPMeasurement real; con eso
     evitamos "sincronizar" selects hacia un valor que nunca se configuró. */
  window._fpConfigSynced = window._fpConfigSynced || {};
  ['FP1','FP2','FP3'].forEach(function(fp,fi){
    var n=fi+1;if(!data[fp])return;
    var syncKey=data.UIDevice+'_'+fp;
    if(typeof data[fp].LED==='string' && window._fpConfigSynced[syncKey]!==true){
      window._fpConfigSynced[syncKey]=true;
      $('#FPExcite'+n).val(data[fp].LED);
      $('#FPBase'+n).val(data[fp].BaseBand);
      $('#FPEmit'+n+'A').val(data[fp].Emit1Band);
      $('#FPEmit'+n+'B').val(data[fp].Emit2Band);
      if(typeof data[fp].Gain==='string') $('#FPGain'+n).val(data[fp].Gain);
      var matched='';
      for(var k in FP_PRESETS){
        var pr=FP_PRESETS[k];
        if(pr.excite===data[fp].LED && pr.base===data[fp].BaseBand && pr.em1===data[fp].Emit1Band && pr.em2===data[fp].Emit2Band){matched=k;break;}
      }
      $('#FPProtein'+n).val(matched);
    }
    document.getElementById('FPBase'+n+'Value').textContent=data[fp].Base.toFixed(0);
    document.getElementById('FPEmit'+n+'AValue').textContent=data[fp].Emit1.toFixed(3);
    document.getElementById('FPEmit'+n+'BValue').textContent=data[fp].Emit2.toFixed(3);
    var sw=document.getElementById(fp+'Switch');
    if(sw){
      var on=data[fp].ON===1;
      sw.style.borderColor=on?'var(--gr)':'';
      sw.style.color=on?'var(--gr)':'';
      sw.textContent=on?'Off':'On';
    }
    var e1=document.getElementById('fp'+n+'-em1');if(e1)e1.style.width=Math.min(100,data[fp].Emit1*100)+'%';
    var e2=document.getElementById('fp'+n+'-em2');if(e2)e2.style.width=Math.min(100,data[fp].Emit2*100)+'%';
  });

  /* Terminal */
  renderTerminal(data.Terminal.text);

  /* Charts */
  _lastData = data;
  if(document.getElementById('GraphReplot').value!=data.time.record.length||document.getElementById('FPRefresh').innerHTML!=data.UIDevice){
    document.getElementById('GraphReplot').value=data.time.record.length;
    document.getElementById('FPRefresh').innerHTML=data.UIDevice;
    _updateChartGrid();
    _drawAllCharts(data);
  }
  if(_nexusTab === 'camera') _updateCamReactorInfo();
}

// ── Camera Settings (WebRTC) ───────────────────────────────

var _camBase = (function(){
  var el = document.getElementById('nexus-camera');
  var base = el ? (el.getAttribute('data-cam-base') || '') : '';
  return base.replace(/\/$/, '') || 'http://localhost:8000';
})();

// Construir base WebSocket desde _camBase (http→ws, https→wss)
var _wsBase = _camBase
  .replace(/^https:\/\//, 'wss://')
  .replace(/^http:\/\//, 'ws://');

var _camWs          = null;   // WebSocket de señalización activo
var _camPc          = null;   // RTCPeerConnection activo
var _camReconnTimer = null;   // setTimeout de reconexión
var _camDebounce    = null;   // debounce de sliders
var _camPollTimer   = null;   // setInterval de polling /health

// ── Aplicar filtros CSS al elemento de video ──
function _applyCssFilter(){
  var feed = document.getElementById('cam-feed');
  if(!feed) return;
  var b = parseFloat(document.getElementById('cam-brightness').value) || 1.0;
  var c = parseFloat(document.getElementById('cam-contrast').value)   || 1.0;
  var s = parseFloat(document.getElementById('cam-saturation').value) || 1.0;
  feed.style.filter = 'brightness(' + b + ') contrast(' + c + ') saturate(' + s + ')';
}

// ── Slider handler: actualiza labels y aplica filtro CSS (sin POST) ──
function onCamSlider(){
  var b = document.getElementById('cam-brightness');
  var c = document.getElementById('cam-contrast');
  var s = document.getElementById('cam-saturation');
  if(b) document.getElementById('cam-brightness-val').textContent = parseFloat(b.value).toFixed(2);
  if(c) document.getElementById('cam-contrast-val').textContent   = parseFloat(c.value).toFixed(2);
  if(s) document.getElementById('cam-saturation-val').textContent = parseFloat(s.value).toFixed(2);
  clearTimeout(_camDebounce);
  _camDebounce = setTimeout(_applyCssFilter, 150);
}

// ── Polling de stats por WebSocket: FPS y peers (el estado online/offline lo fijan WS y WebRTC) ──
// No hay fetch HTTP cross-origin a la cámara: Access lo redirige al login sin CORS si no hay cookie.
function _startCamPoll(){
  _stopCamPoll();
  _camPollTimer = setInterval(_requestWsStats, 1500);
}

function _stopCamPoll(){
  clearInterval(_camPollTimer);
  _camPollTimer = null;
  _teardownWebRTC();
  clearTimeout(_camReconnTimer);
  _camReconnTimer = null;
}

function loadCameraSettings(){
  _startCamPoll();
  _setupWebRTC();
  _updateCamReactorInfo();
}

// ── _applyCamSettings: setea sliders y aplica CSS filter (usado en reset) ──
function _applyCamSettings(data){
  function set(id, valId, val, fixed){
    var el = document.getElementById(id);
    var vEl = document.getElementById(valId);
    if(el) el.value = val;
    if(vEl) vEl.textContent = fixed ? parseFloat(val).toFixed(2) : parseInt(val);
  }
  set('cam-brightness', 'cam-brightness-val', data.brightness, true);
  set('cam-contrast',   'cam-contrast-val',   data.contrast,   true);
  set('cam-saturation', 'cam-saturation-val', data.saturation, true);
  _applyCssFilter();
}

function _setCamStatus(status){
  var dot   = document.getElementById('cam-status-dot');
  var badge = document.getElementById('cam-offline-badge');
  if(dot)   dot.className = 'cam-dot ' + status;
  if(badge) badge.style.display = (status === 'offline') ? 'flex' : 'none';
  if(status === 'offline'){
    var fpsEl   = document.getElementById('cam-fps-val');
    var peersEl = document.getElementById('cam-peers-val');
    if(fpsEl)   fpsEl.textContent   = '--';
    if(peersEl) peersEl.textContent = '--';
  }
}

function _updateCamReactorInfo(){
  var reactorEl = document.getElementById('cam-reactor-val');
  var badgeEl   = document.getElementById('cam-exp-badge');
  if(!reactorEl || !badgeEl) return;
  if(!_lastData){ reactorEl.textContent = '--'; badgeEl.textContent = '--'; return; }
  reactorEl.textContent = _lastData.UIDevice || '--';
  var running = _lastData.Experiment && _lastData.Experiment.ON;
  badgeEl.textContent = running ? 'Corriendo' : 'Detenido';
  badgeEl.className   = 'cam-exp-badge ' + (running ? 'running' : 'stopped');
}

// ── Teardown completo de WebRTC ──
function _teardownWebRTC(){
  if(_camWs){
    _camWs.onclose = null;
    _camWs.onerror = null;
    try { _camWs.close(); } catch(e){}
    _camWs = null;
  }
  if(_camPc){
    _camPc.onconnectionstatechange = null;
    _camPc.onicecandidate = null;
    _camPc.ontrack = null;
    try { _camPc.close(); } catch(e){}
    _camPc = null;
  }
  var feed = document.getElementById('cam-feed');
  if(feed && feed.srcObject){
    feed.srcObject.getTracks().forEach(function(t){ t.stop(); });
    feed.srcObject = null;
  }
}

// ── Programar reconexión (3 segundos) ──
function _scheduleReconnect(){
  clearTimeout(_camReconnTimer);
  _camReconnTimer = setTimeout(function(){
    var camPanel = document.getElementById('nexus-camera');
    if(camPanel && camPanel.style.display === 'block'){
      _setupWebRTC();
    }
  }, 3000);
}

// ── Solicitar stats via WebSocket activo ──
function _requestWsStats(){
  if(_camWs && _camWs.readyState === WebSocket.OPEN){
    _camWs.send(JSON.stringify({ type: 'stats' }));
  }
}

// ── Núcleo de señalización WebRTC ──
function _setupWebRTC(){
  _teardownWebRTC();
  _setCamStatus('unknown');

  var ws;
  try {
    ws = new WebSocket(_wsBase + '/ws/signal');
  } catch(e){
    _setCamStatus('offline');
    _scheduleReconnect();
    return;
  }
  _camWs = ws;

  ws.onopen = function(){
    var config = {
      iceServers: [
        { urls: 'stun:stun.l.google.com:19302' },
        { urls: 'stun:stun1.l.google.com:19302' }
      ]
    };
    var pc = new RTCPeerConnection(config);
    _camPc = pc;

    pc.ontrack = function(evt){
      var feed = document.getElementById('cam-feed');
      if(feed && evt.streams && evt.streams[0]){
        feed.srcObject = evt.streams[0];
        _applyCssFilter();
      }
    };

    pc.onicecandidate = function(evt){
      if(evt.candidate && ws.readyState === WebSocket.OPEN){
        ws.send(JSON.stringify({
          type:      'ice',
          candidate: {
            candidate:     evt.candidate.candidate,
            sdpMid:        evt.candidate.sdpMid,
            sdpMLineIndex: evt.candidate.sdpMLineIndex
          }
        }));
      }
    };

    pc.onconnectionstatechange = function(){
      var state = pc.connectionState;
      if(state === 'connected'){
        _setCamStatus('online');
      } else if(state === 'failed' || state === 'disconnected'){
        _setCamStatus('offline');
        _scheduleReconnect();
      }
    };

    pc.addTransceiver('video', { direction: 'recvonly' });
    pc.createOffer().then(function(offer){
      return pc.setLocalDescription(offer).then(function(){
        ws.send(JSON.stringify({ type: 'offer', sdp: offer.sdp }));
      });
    }).catch(function(){
      _setCamStatus('offline');
      _scheduleReconnect();
    });
  };

  ws.onmessage = function(evt){
    var msg;
    try { msg = JSON.parse(evt.data); } catch(e){ return; }

    if(msg.type === 'answer' && _camPc){
      _camPc.setRemoteDescription(
        new RTCSessionDescription({ type: 'answer', sdp: msg.sdp })
      ).catch(function(){ _setCamStatus('offline'); });
    } else if(msg.type === 'stats'){
      var fpsEl   = document.getElementById('cam-fps-val');
      var peersEl = document.getElementById('cam-peers-val');
      if(fpsEl)   fpsEl.textContent   = (msg.fps   !== undefined) ? msg.fps.toFixed(1) + ' fps' : '--';
      if(peersEl) peersEl.textContent = (msg.peers !== undefined) ? msg.peers : '--';
    }
  };

  ws.onerror = function(){
    _setCamStatus('offline');
  };

  ws.onclose = function(){
    var camPanel = document.getElementById('nexus-camera');
    if(camPanel && camPanel.style.display === 'block'){
      _setCamStatus('offline');
      _scheduleReconnect();
    }
  };
}

// ── Captura de frame via Canvas ──
function captureCamFrame(btn){
  var feed = document.getElementById('cam-feed');
  if(!feed || !feed.srcObject){ return; }
  if(btn) btn.disabled = true;
  try {
    var canvas = document.createElement('canvas');
    canvas.width  = feed.videoWidth  || 1280;
    canvas.height = feed.videoHeight || 720;
    var ctx = canvas.getContext('2d');
    var b = parseFloat(document.getElementById('cam-brightness').value) || 1.0;
    var c = parseFloat(document.getElementById('cam-contrast').value)   || 1.0;
    var s = parseFloat(document.getElementById('cam-saturation').value) || 1.0;
    ctx.filter = 'brightness(' + b + ') contrast(' + c + ') saturate(' + s + ')';
    ctx.drawImage(feed, 0, 0, canvas.width, canvas.height);
    canvas.toBlob(function(blob){
      if(blob){
        var url = URL.createObjectURL(blob);
        var a   = document.createElement('a');
        var ts  = new Date().toISOString().slice(0,19).replace(/[T:]/g, '-');
        a.href     = url;
        a.download = 'chibio_' + ts + '.jpg';
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);
      }
      if(btn) btn.disabled = false;
    }, 'image/jpeg', 0.92);
  } catch(e){
    if(btn) btn.disabled = false;
  }
}

// ── Reset: vuelve sliders a valores neutros y aplica CSS filter ──
function resetCameraSettings(){
  _applyCamSettings({ brightness: 1.0, contrast: 1.0, saturation: 1.0 });
}

var MAIN_TOUR_STEPS = [
  { sel:'#topbar',
    title:'Bienvenido a Chi.Bio Nexus',
    desc:'Esta es tu barra de control principal. Desde aquí puedes iniciar y detener experimentos, elegir el reactor que deseas monitorear y consultar el estado del sistema en todo momento.',
    pos:'bottom-right' },
  { sel:'#nexus-tab-bar',
    title:'Las tres vistas del sistema',
    desc:'Main te muestra el monitoreo y control en tiempo real. Architect es el editor visual donde diseñas tus protocolos. Cámara te conecta al streaming en vivo del biorreactor.',
    pos:'bottom' },
  { sel:'#exp-pill',
    title:'Estado del experimento',
    desc:'Este botón te indica si hay un experimento en curso. Cuando parpadea en verde, el protocolo está activo. En rojo, el sistema está en espera. También muestra la hora de inicio y el ciclo actual.',
    pos:'bottom' },
  { sel:'.dev-row',
    title:'Selector de reactor',
    desc:'Aquí eliges cuál módulo Chi.Bio (M0–M7) quieres controlar. Solo aparecen disponibles los reactores que el sistema ha detectado correctamente en la red.',
    pos:'bottom' },
  { sel:'#main-scan-btn',
    title:'Buscar reactores',
    desc:'Si acabas de conectar un módulo nuevo o algún reactor no aparece en la fila, este botón inicia un escaneo para encontrarlo y añadirlo a la lista de dispositivos disponibles.',
    pos:'bottom' },
  { sel:'#cyc',
    title:'Contador de ciclos',
    desc:'Indica cuántos ciclos de medición se han completado desde el inicio del experimento. Cada ciclo representa una ronda completa de lecturas: densidad óptica, temperatura y fluorescencia.',
    pos:'bottom' },
  { sel:'#main-action-btns',
    title:'Control del experimento',
    desc:'Iniciar activa el protocolo FSM cargado. Detener lo pausa sin perder los datos registrados. Reset (mantenlo presionado un segundo) devuelve todos los parámetros al estado inicial — ideal para preparar un experimento nuevo desde cero.',
    pos:'bottom' },
  { sel:'#global-buttons',
    title:'Tema visual y tour',
    desc:'El botón de luna alterna entre el modo oscuro y el claro. Tu preferencia se guarda automáticamente entre sesiones. El botón amarillo relanza este tour cuando quieras.',
    pos:'bottom' },
  { sel:'#chartsOnlyBtn',
    title:'Modo solo gráficas',
    desc:'Oculta los paneles laterales, el programa Custom y la fluorescencia para dejar en pantalla únicamente las gráficas y esta barra superior — ideal para monitorear a distancia. Actívalo con este botón o la tecla G, y presiona Esc para volver.',
    pos:'bottom' },
  { sel:'#cloud-pill',
    title:'Estado del protocolo',
    desc:'Indica el estado del protocolo activo en el sistema. Azul girando significa que se está cargando un nuevo protocolo. Verde confirma que fue inyectado con éxito y el reactor ya lo está ejecutando.',
    pos:'bottom' },
  { sel:'.card.c-gr',
    title:'Densidad Óptica (OD)',
    desc:'El indicador principal del crecimiento celular. El valor grande en verde es el OD medido en tiempo real. Desde aquí también puedes fijar el objetivo y activar el turbidostato o el modo Zigzag.',
    pos:'right' },
  { sel:'.card.c-cy',
    title:'Calibración del sensor óptico',
    desc:'Antes de cada experimento te recomendamos calibrar el sensor con medio de cultivo limpio. Ingresa el valor Raw medido y el OD real obtenido con un espectrofotómetro de referencia.',
    pos:'right' },
  { sel:'.card.c-rd',
    title:'Temperatura',
    desc:'El sistema cuenta con tres sensores independientes: temperatura exterior del cultivo (EXT), interior del chip (INT) y temperatura IR del líquido. Puedes definir un objetivo y activar el termostato desde aquí.',
    pos:'right' },
  { sel:'.card.c-am',
    title:'Agitación magnética',
    desc:'Controla la velocidad del agitador magnético. El orbe animado te da una referencia visual de la intensidad actual. La agitación se suspende automáticamente durante las mediciones de OD para proteger la lectura.',
    pos:'right' },
  { sel:'#charts4',
    title:'Gráficas en tiempo real',
    desc:'Cuatro gráficas simultáneas que registran la evolución del experimento: densidad óptica, tasa de crecimiento μ, temperatura y actividad de las bombas. Puedes activar o desactivar cada una según lo que necesites ver.',
    pos:'left' },
  { sel:'#chart-toggles-bar',
    title:'Selección de gráficas',
    desc:'Usa estos botones para mostrar u ocultar cada gráfica individualmente. Si necesitas analizar una variable con más detalle, puedes dejar solo esa activa y el resto se ocultará para darte más espacio.',
    pos:'bottom' },
  { sel:'#cbox-temp .cbox-t',
    title:'Series de temperatura',
    desc:'Dentro de la gráfica de temperatura puedes elegir qué series mostrar: T. Cultivo (IR), Objetivo, T. Interior y T. Exterior. Cada serie tiene su propio color para facilitar la lectura.',
    pos:'bottom' },
  { sel:'.card.c-pu',
    title:'Programa Custom / FSM',
    desc:'Desde aquí ejecutas los protocolos diseñados en el Architect. El número grande muestra el estado actual de la máquina de estados. Selecciona el slot (C1–C8) y presiona Run para activarlo.',
    pos:'left' },
  { sel:'#cpane-fp',
    title:'Proteínas fluorescentes',
    desc:'Panel de configuración y lectura de los tres canales de fluorescencia (FP1, FP2, FP3). Cada canal tiene su propia longitud de onda de excitación, banda base y bandas de emisión configurables.',
    pos:'left' },
  { sel:'.col-r',
    title:'Panel de actuadores',
    desc:'Control manual de todos los actuadores del reactor: los 9 LEDs y el láser de medición, las 4 bombas peristálticas y el espectrómetro AS7341 de 8 canales para análisis de color.',
    pos:'left' },
  { sel:'.btn-csv',
    title:'Exportar datos',
    desc:'Descarga un archivo CSV con todos los registros del experimento: OD, temperatura, bombas y fluorescencia. No necesitas acceder al BeagleBone por SSH — el archivo incluye el nombre del reactor y la fecha.',
    pos:'bottom' },
];


var _mainTourStep = 0;
var _mainTourActive = false;

function startMainTour(){
  localStorage.setItem('chibio_main_tour_done','1');
  _mainTourStep = 0;
  _mainTourActive = true;
  var mto = document.getElementById('main-tour-overlay');
  mto.classList.add('active'); mto.offsetHeight; mto.classList.add('visible');
  _renderMainTourStep();
}

function _renderMainTourStep(){
  if(!_mainTourActive) return;
  var step = MAIN_TOUR_STEPS[_mainTourStep];
  if(!step){ endMainTour(); return; }

  document.getElementById('main-tour-title').textContent = step.title;
  document.getElementById('main-tour-desc').textContent  = step.desc;

  var isLast  = _mainTourStep === MAIN_TOUR_STEPS.length - 1;
  var isFirst = _mainTourStep === 0;
  document.getElementById('main-tour-btn-next').textContent = isLast ? '¡Listo! 🎉' : 'Siguiente →';
  document.getElementById('main-tour-btn-prev').style.visibility = isFirst ? 'hidden' : 'visible';
  document.getElementById('main-tour-count').textContent = (_mainTourStep+1) + ' / ' + MAIN_TOUR_STEPS.length;

  var el   = step.sel ? document.querySelector(step.sel) : null;
  var hl   = document.getElementById('main-tour-highlight');
  var box  = document.getElementById('main-tour-box');
  var rect = null;

  if(el){
    rect = el.getBoundingClientRect();
    if(rect.width > 0 && rect.height > 0){
      var PAD = 7;
      hl.style.display = 'block';
      hl.style.left    = (rect.left   - PAD) + 'px';
      hl.style.top     = (rect.top    - PAD) + 'px';
      hl.style.width   = (rect.width  + PAD*2) + 'px';
      hl.style.height  = (rect.height + PAD*2) + 'px';
    } else {
      hl.style.display = 'none'; rect = null;
    }
  } else {
    hl.style.display = 'none';
  }
  _posMainTourBox(box, rect, step.pos || 'right');
}

function _posMainTourBox(box, rect, pos){
  var BW=330, BH=230, M=16;
  var VW=window.innerWidth, VH=window.innerHeight;
  var l, t;
  if(!rect){ l=(VW-BW)/2; t=(VH-BH)/2; }
  else{
    switch(pos){
      case 'right':        l=rect.right+M;   t=rect.top;       break;
      case 'left':         l=rect.left-BW-M; t=rect.top;       break;
      case 'top':          l=rect.left;       t=rect.top-BH-M;  break;
      case 'bottom':       l=rect.left;       t=rect.bottom+M;  break;
      case 'bottom-right': l=rect.left;       t=rect.bottom+M;  break;
      default:             l=rect.right+M;   t=rect.top;
    }
  }
  l = Math.max(10, Math.min(l, VW-BW-10));
  t = Math.max(10, Math.min(t, VH-BH-10));
  box.style.left = l+'px';
  box.style.top  = t+'px';
}

function mainTourNext(){
  if(_mainTourStep >= MAIN_TOUR_STEPS.length-1){ endMainTour(); return; }
  _mainTourStep++; _renderMainTourStep();
}
function mainTourPrev(){
  if(_mainTourStep <= 0) return;
  _mainTourStep--; _renderMainTourStep();
}
function mainTourSkip(){ endMainTour(); }
function endMainTour(){
  _mainTourActive = false;
  document.getElementById('main-tour-overlay').classList.remove('active','visible');
  document.getElementById('main-tour-highlight').style.display = 'none';
}

// Auto-lanzar el tour la primera vez
if(!localStorage.getItem('chibio_main_tour_done')){ setTimeout(startMainTour, 1200); }

