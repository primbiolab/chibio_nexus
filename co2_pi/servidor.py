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

LECTURA_S = 5.0        # ritmo de muestreo del sensor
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
                prox_lectura = ahora + LECTURA_S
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
        with self.lock:
            self.ppm = self.ppm_nueva = ppm
        if ppm is not None:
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
