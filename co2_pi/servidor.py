"""Servicio del módulo de CO2 en la Raspberry Pi.

Un solo hilo (el principal) toca el hardware y hace avanzar la secuencia; el servidor HTTP
corre aparte y solo lee o deja órdenes. Escucha en 192.168.7.1 para que la BeagleBone pueda
alcanzarlo por el enlace USB; nunca en 0.0.0.0, que lo expondría a la red Wi-Fi.

Arranque: systemd (co2_pi/chibio-co2.service). Panel de banco:
    ssh -L 8765:192.168.7.1:8765 pi@chibionexus.local   →  http://127.0.0.1:8765
"""
import csv
import json
import signal
import sys
import time
import urllib.error
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, RLock, Thread

import secuencia as sq
from hardware import ErrorBomba, Hardware
from sensor import Sensor

ESCUCHA = ('192.168.7.1', 8765)
NEXUS = 'http://192.168.7.2:5000'
XRW = {'X-Requested-With': 'XMLHttpRequest', 'Content-Type': 'application/json'}
DATOS = Path(__file__).resolve().parent / 'datos'

LECTURA_S = 5.0        # ritmo de muestreo del sensor (secuencia y CSV)
VIVO_S = 1.0           # ritmo mientras la página /vivo/ está abierta
VIVO_VIGENCIA_S = 10.0  # sin consultas en este tiempo, vuelve a LECTURA_S
EMPUJE_S = 5.0         # ritmo del envío a Nexus
OD_S = 30.0            # ritmo de lectura del OD del reactor
SIN_PAGINA_S = 10.0    # en modo manual, apagar bombas si el panel se cerró
RED_TIMEOUT = 3.0
ESPERA_APLICAR_S = 2.5   # cabe la rampa de la válvula (2 s) bajo el timeout de 3 s de Nexus
PAUSA_S = 0.1          # pausa máxima del bucle del hardware; una orden la interrumpe

PAGINA = """<!doctype html><html lang="es"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Modulo CO2</title>
<style>
body{font:16px system-ui;max-width:560px;margin:24px auto;padding:0 16px}
h2{font-size:15px;text-transform:uppercase;letter-spacing:.08em;color:#666;margin:22px 0 8px}
button{font:inherit;padding:10px 14px;margin:4px 4px 4px 0;cursor:pointer;border-radius:6px;
border:1px solid #bbb;background:#fff}
.on{background:#1a7f37;color:#fff;border-color:#1a7f37}
.big{font:600 30px system-ui;margin:4px 0}
table{border-collapse:collapse;width:100%;font-size:14px}
td{padding:3px 0;border-bottom:1px solid #eee}td:last-child{text-align:right;font-variant-numeric:tabular-nums}
.err{color:#b42318}
</style>
<div class="big" id="ppm">--</div>
<div id="fase">sin conexion</div>
<h2>Secuencia</h2>
<div><button data-a="arrancar">Iniciar</button><button data-a="detener">Detener</button></div>
<table id="med"></table>
<h2>Manual</h2>
<div><button data-b="aire"></button><button data-b="recirculacion"></button></div>
<div><button data-v="abierta">Abrir valvula</button><button data-v="cerrada">Cerrar valvula</button></div>
<p class="err" id="e"></p>
<script>
const $=i=>document.getElementById(i);
const N={aire:'Aireacion',recirculacion:'Recirculacion'};
let S={};
async function post(d){
  const x=await fetch('/orden/',{method:'POST',headers:{'X-Requested-With':'XMLHttpRequest'},
    body:JSON.stringify(d)});
  const j=await x.json(); if(!x.ok) throw j.error; return j;
}
function orden(d){post(d).then(pintar).catch(e=>$('e').textContent='Error: '+e);}
document.querySelectorAll('[data-a]').forEach(x=>x.onclick=()=>orden({accion:x.dataset.a}));
document.querySelectorAll('[data-v]').forEach(x=>x.onclick=()=>orden({accion:'manual',valvula:x.dataset.v}));
document.querySelectorAll('[data-b]').forEach(x=>x.onclick=()=>
  orden({accion:'manual',bomba:x.dataset.b,on:!(S.bombas||{})[x.dataset.b]}));
function pintar(s){
  S=s;$('e').textContent='';
  $('ppm').textContent=(s.ppm==null?'--':s.ppm+' ppm');
  $('fase').textContent=s.corriendo?('Fase: '+s.fase+'  ·  ciclo '+s.ciclos):'Secuencia detenida';
  document.querySelectorAll('[data-b]').forEach(x=>{
    const on=(s.bombas||{})[x.dataset.b];
    x.textContent=N[x.dataset.b]+': '+(on?'ENCENDIDA':'apagada');
    x.classList.toggle('on',!!on);});
  document.querySelectorAll('[data-v]').forEach(x=>x.classList.toggle('on',s.valvula===x.dataset.v));
  document.querySelector('[data-a="arrancar"]').classList.toggle('on',s.corriendo);
  const m=s.ultima,f=n=>n==null?'--':(+n).toFixed(2);
  $('med').innerHTML=!m?'':[['Pendiente',f(m.pendiente_ppm_min)+' ppm/min'],
    ['CTR',f(m.ctr_mmol_l_h)+' mmol/L/h'],['R2',f(m.r2)],['Puntos',m.n_puntos],
    ['OD',f(m.od_inicial)+' \\u2192 '+f(m.od_final)],['Corte',m.motivo]]
    .map(r=>'<tr><td>'+r[0]+'</td><td>'+r[1]+'</td></tr>').join('');
}
function tic(){fetch('/estado/').then(r=>r.json()).then(pintar)
  .catch(()=>$('e').textContent='Sin conexion con la Pi');}
tic();setInterval(tic,2000);
</script></html>"""

PAGINA_VIVO = """<!doctype html><html lang="es"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>CO2 en vivo</title>
<style>
body{margin:0;background:#0f1419;color:#e6edf3;font:16px system-ui}
main{max-width:920px;margin:0 auto;padding:16px}
.big{font:700 76px system-ui;line-height:1;font-variant-numeric:tabular-nums}
.big small{font-size:24px;color:#8b949e;font-weight:400}
.fila{display:flex;gap:28px;flex-wrap:wrap;margin:8px 0 14px;color:#8b949e}
.fila b{color:#e6edf3;font-variant-numeric:tabular-nums}
canvas{width:100%;height:auto;background:#161b22;border-radius:8px}
#e{color:#f0883e;min-height:1.3em}
.ctl{display:flex;gap:10px;flex-wrap:wrap;margin:6px 0 14px}
.ctl button{font:600 15px system-ui;padding:11px 16px;border-radius:8px;border:1px solid #30363d;
background:#21262d;color:#e6edf3;cursor:pointer;min-width:132px}
.ctl button.on{background:#1a7f37;border-color:#2ea043}
.ctl button.cerr{background:#9a6700;border-color:#bf8700}
.ctl button.rojo{background:#6e1f1f;border-color:#a33}
.ctl button:disabled{opacity:.5;cursor:wait}
</style>
<main>
<div class="big"><span id="v">--</span><small> ppm</small></div>
<div class="fila"><span>Cambio (30 s) <b id="d">--</b> ppm/min</span><span>Mín <b id="mn">--</b></span>
<span>Máx <b id="mx">--</b></span><span>Fase <b id="f">--</b></span><span>Lecturas <b id="n">0</b></span></div>
<div class="ctl">
<button id="bA" data-b="aire">Aire</button><button id="bR" data-b="recirculacion">Recirculación</button>
<button id="bV">Válvula</button><button id="bS" class="cerr">Sellar</button><button id="bT" class="rojo">Apagar todo</button>
</div>
<div id="e"></div>
<canvas id="c" width="920" height="380"></canvas>
</main>
<script>
const $=i=>document.getElementById(i);
const VENTANA=300;
let S=[];
function dibujar(){
  const c=$('c'),g=c.getContext('2d'),W=c.width,H=c.height,m={l:60,r:14,t:14,b:28};
  g.clearRect(0,0,W,H); g.font='13px system-ui';
  if(S.length<2){g.fillStyle='#8b949e';g.fillText('esperando lecturas del sensor...',m.l+10,H/2);return;}
  const t1=S[S.length-1][0],t0=t1-VENTANA,P=S.filter(p=>p[0]>=t0);
  let lo=Math.min(...P.map(p=>p[1])),hi=Math.max(...P.map(p=>p[1]));
  const pad=Math.max(25,(hi-lo)*0.12);lo=Math.max(0,lo-pad);hi=hi+pad;
  const X=t=>m.l+(t-t0)/VENTANA*(W-m.l-m.r),Y=v=>H-m.b-(v-lo)/(hi-lo)*(H-m.t-m.b);
  g.strokeStyle='#30363d';g.fillStyle='#8b949e';g.lineWidth=1;
  for(let i=0;i<=4;i++){const v=lo+(hi-lo)*i/4,y=Y(v);g.beginPath();g.moveTo(m.l,y);g.lineTo(W-m.r,y);g.stroke();g.fillText(Math.round(v),6,y+4);}
  for(let k=0;k<=5;k++){const t=t1-k*60;g.fillText(k?('-'+k+' min'):'ahora',X(t)-(k?18:22),H-8);}
  g.strokeStyle='#39d0d8';g.lineWidth=2;g.beginPath();
  P.forEach((p,i)=>{i?g.lineTo(X(p[0]),Y(p[1])):g.moveTo(X(p[0]),Y(p[1]));});g.stroke();
  const u=P[P.length-1];g.fillStyle='#39d0d8';g.beginPath();g.arc(X(u[0]),Y(u[1]),4,0,7);g.fill();
}
let E={bombas:{},valvula:'abierta'};
function estadoBotones(){
  const b=E.bombas||{};
  $('bA').textContent='Aire: '+(b.aire?'ENCENDIDA':'apagada');$('bA').classList.toggle('on',!!b.aire);
  $('bR').textContent='Recirculación: '+(b.recirculacion?'ENCENDIDA':'apagada');$('bR').classList.toggle('on',!!b.recirculacion);
  $('bV').textContent='Válvula: '+E.valvula;$('bV').classList.toggle('on',E.valvula==='abierta');
}
async function orden(o){
  const r=await fetch('/orden/',{method:'POST',headers:{'X-Requested-With':'XMLHttpRequest'},body:JSON.stringify(o)});
  const j=await r.json();if(!r.ok)throw new Error(j.error||'error');
  E={bombas:j.bombas,valvula:j.valvula};estadoBotones();return j;
}
function accion(f){
  document.querySelectorAll('.ctl button').forEach(x=>x.disabled=true);
  f().then(()=>{$('e').textContent='';}).catch(e=>{$('e').textContent='Error: '+e.message;})
   .finally(()=>document.querySelectorAll('.ctl button').forEach(x=>x.disabled=false));
}
document.querySelectorAll('[data-b]').forEach(x=>x.onclick=()=>accion(()=>
  orden({accion:'manual',bomba:x.dataset.b,on:!(E.bombas||{})[x.dataset.b]})));
$('bV').onclick=()=>accion(()=>{
  if(E.valvula==='abierta'&&(E.bombas||{}).aire)
    return orden({accion:'manual',bomba:'aire',on:false}).then(()=>orden({accion:'manual',valvula:'cerrada'}));
  return orden({accion:'manual',valvula:E.valvula==='abierta'?'cerrada':'abierta'});});
$('bS').onclick=()=>accion(()=>orden({accion:'manual',bomba:'aire',on:false}).then(()=>orden({accion:'manual',valvula:'cerrada'})));
$('bT').onclick=()=>accion(()=>orden({accion:'detener'}));
function pintar(d){
  if(d.bombas){E={bombas:d.bombas,valvula:d.valvula};estadoBotones();}
  S=d.serie;$('f').textContent=d.fase;$('n').textContent=S.length;
  const u=S.length?S[S.length-1]:null;
  $('v').textContent=(d.ppm==null)?'--':d.ppm;
  let e='';
  if(d.ppm==null)e='El sensor no entrega lectura (calentando o sin conexión).';
  else if(u&&d.ahora-u[0]>10)e='Sin lecturas nuevas hace '+Math.round(d.ahora-u[0])+' s.';
  $('e').textContent=e;
  const rec=S.filter(p=>p[0]>=d.ahora-30);
  if(rec.length>=2){const a=rec[0],b=rec[rec.length-1];$('d').textContent=b[0]>a[0]?((b[1]-a[1])/(b[0]-a[0])*60).toFixed(0):'--';}
  else $('d').textContent='--';
  const w=S.filter(p=>p[0]>=d.ahora-VENTANA).map(p=>p[1]);
  $('mn').textContent=w.length?Math.min(...w):'--';$('mx').textContent=w.length?Math.max(...w):'--';
  dibujar();
}
function tic(){fetch('/vivo/datos/').then(r=>r.json()).then(pintar)
  .catch(()=>{$('e').textContent='Sin conexion con la Pi';}).finally(()=>setTimeout(tic,1000));}
tic();
</script></html>"""


class Servicio:
    def __init__(self):
        self.lock = RLock()
        self.seq = sq.Secuencia()
        self.hw = Hardware()
        self.sensor = None
        self.ppm = None          # última lectura, para mostrar
        self.ppm_nueva = None    # lectura aún no entregada a la secuencia
        self.od = None
        self.modo = 'secuencia'
        self.manual = sq.SEGURO
        self.ultima_pagina = 0.0
        self.error = ''
        self.vivo = True
        self.vivo_hasta = 0.0       # la página /vivo/ está abierta hasta este instante
        self.serie = deque(maxlen=1800)   # (epoch, ppm) de las últimas lecturas, para /vivo/
        self.ult_alimentacion = 0.0
        self.despertar = Event()   # una orden nueva despierta al bucle sin esperar su pausa
        self.vueltas = 0           # vueltas del bucle ya aplicadas al hardware

    # ── estado que ven el panel y Nexus ──
    def instantanea(self):
        with self.lock:
            e = self.hw.estado()
            m = self.seq.ultima
            return {
                'fase': self.seq.estado,
                'corriendo': self.seq.corriendo,
                'ciclos': self.seq.ciclos,
                'modo': self.modo,
                'ppm': self.ppm,
                'od': self.od,
                'valvula': e['valvula'],
                'bombas': e['bombas'],
                'periodo_min': self.seq.cfg.periodo_s / 60.0,
                'error': self.error,
                'ultima': None if m is None else {
                    'pendiente_ppm_min': round(m.pendiente_ppm_min, 3),
                    'error_ppm_min': round(m.error_ppm_min, 3),
                    'ctr_mmol_l_h': round(m.ctr_mmol_l_h, 4),
                    'r2': round(m.r2, 4),
                    'n_puntos': m.n_puntos,
                    'od_inicial': m.od_inicial,
                    'od_final': m.od_final,
                    'motivo': m.motivo,
                },
            }

    def vivo_datos(self, n=330):
        e = self.hw.estado()      # fuera del lock: la rampa de la válvula tarda ~2 s
        with self.lock:
            self.vivo_hasta = time.monotonic() + VIVO_VIGENCIA_S
            self.ultima_pagina = time.monotonic()   # la página abierta cuenta como "alguien mirando"
            return {'ppm': self.ppm, 'fase': self.seq.estado, 'ahora': round(time.time(), 1),
                    'bombas': e['bombas'], 'valvula': e['valvula'], 'serie': list(self.serie)[-n:]}

    def orden(self, d):
        """Deja la orden anotada; quien toca el hardware es el bucle, no el hilo HTTP."""
        accion = d.get('accion')
        with self.lock:
            if accion == 'arrancar':
                if 'periodo_min' in d:
                    p = float(d['periodo_min'])
                    if not 1.0 <= p <= 720.0:
                        raise ValueError('periodo fuera de rango')
                    self.seq.cfg.periodo_s = p * 60.0
                self.modo = 'secuencia'
                self.seq.arrancar(time.monotonic())
            elif accion == 'detener':
                self.seq.detener()
                self.modo = 'secuencia'
                self.manual = sq.SEGURO
            elif accion == 'manual':
                self.seq.detener()
                self.modo = 'manual'
                self.manual = self._manual_pedido(d)
                self.ultima_pagina = time.monotonic()
            else:
                raise ValueError('accion desconocida')
            v = self.vueltas
        self.despertar.set()
        # Responder con el estado ya aplicado: si no, la interfaz pinta el estado ANTERIOR.
        # Hacen falta dos vueltas: la que estaba en curso pudo leer la orden vieja.
        limite = time.monotonic() + ESPERA_APLICAR_S
        while self.vueltas < v + 2 and time.monotonic() < limite:
            time.sleep(0.005)
        return self.instantanea()

    def _manual_pedido(self, d):
        act = self.manual
        valvula = d.get('valvula', act.valvula) or sq.ABIERTA
        aire = act.aire
        recirc = act.recirculacion
        if d.get('bomba') == 'aire':
            aire = bool(d.get('on'))
        elif d.get('bomba') == 'recirculacion':
            recirc = bool(d.get('on'))
        if aire:
            valvula = sq.ABIERTA      # la bomba de aire exige salida abierta
        return sq.Actuadores(valvula, aire, recirc)

    # ── bucle ──
    # Dos hilos. Este solo avanza la secuencia y toca el hardware, así que una orden se aplica
    # en milisegundos. Todo lo que puede quedarse esperando (UART del sensor, GET del OD, POST
    # a Nexus: hasta 1-3 s cada uno) va en `entrada_salida`; si compartiera hilo, un clic de la
    # interfaz esperaría a que terminara la lectura en curso.
    def bucle(self):
        while self.vivo:
            ahora = time.monotonic()
            # La secuencia recibe cada lectura UNA vez. El bucle gira mucho más rápido que el
            # sensor (5 s): repetir el mismo valor inflaría la ventana con puntos falsos y el
            # error del ajuste saldría mucho menor de lo real.
            with self.lock:
                lectura, self.ppm_nueva = self.ppm_nueva, None
                if self.modo == 'secuencia':
                    act, med = self.seq.paso(ahora, lectura, self.od)
                else:
                    act, med = self.manual, None
                    if ahora - self.ultima_pagina > SIN_PAGINA_S and (act.aire or act.recirculacion):
                        act = self.manual = sq.Actuadores(act.valvula, False, False)
            try:
                self.hw.aplicar(act)
                self.error = ''
            except ErrorBomba as e:
                self.error = str(e)
            except Exception as e:
                self.error = 'fallo de hardware'
                print('[CO2] hardware:', e, flush=True)
            self.vueltas += 1

            if med is not None:
                self._guardar_medicion(med)
            self.despertar.wait(PAUSA_S)
            self.despertar.clear()

    def entrada_salida(self):
        prox_lectura = prox_empuje = prox_od = 0.0
        while self.vivo:
            ahora = time.monotonic()
            if ahora >= prox_lectura:
                prox_lectura = ahora + (VIVO_S if ahora < self.vivo_hasta else LECTURA_S)
                self._leer()
            if ahora >= prox_od and self.seq.corriendo:
                prox_od = ahora + OD_S
                od = self._leer_od()
                with self.lock:
                    self.od = od
            if ahora >= prox_empuje:
                prox_empuje = ahora + EMPUJE_S
                self._empujar()
            time.sleep(0.5)

    def _leer(self):
        if self.sensor is None:
            return
        if not self.sensor.precalentado:
            self.ppm = None
            return
        ppm = self.sensor.leer()
        ahora = time.monotonic()
        with self.lock:
            self.ppm = ppm
            if ppm is not None:
                self.serie.append((round(time.time(), 1), ppm))
            # Con /vivo/ abierta se lee cada segundo, pero la secuencia y el CSV siguen
            # recibiendo una lectura cada LECTURA_S: su ajuste y sus tiempos suponen ese ritmo.
            alimenta = ahora - self.ult_alimentacion >= LECTURA_S - 0.5
            if alimenta:
                self.ult_alimentacion = ahora
                self.ppm_nueva = ppm
        if alimenta and ppm is not None:
            self._csv('co2', ['fecha_hora', 'co2_ppm'],
                      [time.strftime('%Y-%m-%d %H:%M:%S'), ppm])

    def _leer_od(self):
        """Lee el OD del reactor. Es un GET: no muta nada del experimento."""
        try:
            with urllib.request.urlopen(NEXUS + '/getSysdata/0', timeout=RED_TIMEOUT) as r:
                return json.loads(r.read().decode('utf-8'))['OD']['current']
        except Exception:
            return self.od

    def _empujar(self):
        cuerpo = json.dumps(self.instantanea()).encode('utf-8')
        req = urllib.request.Request(NEXUS + '/co2/modulo/', data=cuerpo, headers=XRW)
        try:
            resp = json.loads(urllib.request.urlopen(req, timeout=RED_TIMEOUT).read())
            # Nexus no consulta a la Pi: si no, el hombre muerto del modo manual apagaría las
            # bombas a los 10 s aunque haya un navegador abierto o un protocolo corriendo.
            if resp.get('viva'):
                self.ultima_pagina = time.monotonic()
        except Exception:
            pass   # Nexus caído no debe detener la medición

    def _guardar_medicion(self, m):
        self._csv('mediciones',
                  ['fecha_hora', 'od_inicial', 'od_final', 'pendiente_ppm_min', 'error_ppm_min',
                   'r2', 'n_puntos', 'ppm_inicial', 'ppm_final', 'ctr_mmol_l_h', 'motivo'],
                  [time.strftime('%Y-%m-%d %H:%M:%S'), m.od_inicial, m.od_final,
                   round(m.pendiente_ppm_min, 3), round(m.error_ppm_min, 3), round(m.r2, 4),
                   m.n_puntos, m.ppm_inicial, m.ppm_final, round(m.ctr_mmol_l_h, 4), m.motivo])
        print('[CO2] medicion %s: %.1f ppm/min  CTR %.3f  R2 %.3f  OD %s'
              % (m.motivo, m.pendiente_ppm_min, m.ctr_mmol_l_h, m.r2, m.od_final), flush=True)

    def _csv(self, nombre, cabecera, fila):
        DATOS.mkdir(exist_ok=True)
        ruta = DATOS / ('%s_%s.csv' % (nombre, time.strftime('%Y-%m-%d')))
        nuevo = not ruta.exists()
        with ruta.open('a', newline='') as f:
            w = csv.writer(f)
            if nuevo:
                w.writerow(cabecera)
            w.writerow(fila)


SRV = Servicio()


class Manejador(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def responder(self, cuerpo, codigo=200, tipo='application/json'):
        datos = (cuerpo if isinstance(cuerpo, str) else json.dumps(cuerpo)).encode('utf-8')
        self.send_response(codigo)
        self.send_header('Content-Type', tipo + '; charset=utf-8')
        self.send_header('Content-Length', str(len(datos)))
        self.end_headers()
        self.wfile.write(datos)

    def do_GET(self):
        if self.path == '/':
            self.responder(PAGINA, tipo='text/html')
        elif self.path in ('/vivo', '/vivo/'):
            self.responder(PAGINA_VIVO, tipo='text/html')
        elif self.path.startswith('/vivo/datos/'):
            self.responder(SRV.vivo_datos())
        elif self.path == '/estado/':
            SRV.ultima_pagina = time.monotonic()
            self.responder(SRV.instantanea())
        else:
            self.responder({'error': 'no existe'}, 404)

    def do_POST(self):
        if self.headers.get('X-Requested-With') != 'XMLHttpRequest':
            return self.responder({'error': 'prohibido'}, 403)
        if self.path != '/orden/':
            return self.responder({'error': 'no existe'}, 404)
        try:
            largo = int(self.headers.get('Content-Length') or 0)
            if largo > 4096:
                return self.responder({'error': 'cuerpo demasiado grande'}, 400)
            datos = json.loads(self.rfile.read(largo))
            if not isinstance(datos, dict):
                raise ValueError('json invalido')
        except Exception:
            return self.responder({'error': 'peticion invalida'}, 400)
        try:
            self.responder(SRV.orden(datos))
        except ValueError as e:
            self.responder({'error': str(e)}, 400)
        except Exception as e:
            print('[CO2] error en orden:', e, flush=True)
            self.responder({'error': 'no se pudo aplicar la orden'}, 500)

    def log_message(self, *_):
        pass


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    SRV.hw.abrir()
    try:
        SRV.sensor = Sensor()
        SRV.sensor.apagar_abc()
    except Exception as e:
        print('[CO2] sin sensor:', e, flush=True)
    servidor = ThreadingHTTPServer(ESCUCHA, Manejador)
    servidor.daemon_threads = True
    Thread(target=servidor.serve_forever, daemon=True).start()
    Thread(target=SRV.entrada_salida, daemon=True).start()
    print('[CO2] escuchando en %s:%d' % ESCUCHA, flush=True)
    try:
        SRV.bucle()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        SRV.vivo = False
        SRV.hw.cerrar()
        if SRV.sensor:
            SRV.sensor.cerrar()
        print('[CO2] detenido, hardware en estado seguro', flush=True)


if __name__ == '__main__':
    main()
