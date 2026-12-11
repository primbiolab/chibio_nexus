######### Chi.Bio Operating System V1.0 #########

#Import required python packages
import os
import sys
import ast
import random
import time
import math
import functools
from flask import Flask, render_template, jsonify, request, has_request_context
from threading import Thread, Lock
import threading
import numpy as np
from datetime import datetime, date
import html
import json
import Adafruit_GPIO.I2C as I2C
import Adafruit_BBIO.GPIO as GPIO
import copy
import csv
import smbus2 as smbus
from collections import OrderedDict, deque
from prompts import GENERATE_PROTOCOL_SYSTEM

try:
    import resource as _resource          # Windows/dev no tiene el módulo
except ImportError:
    _resource = None


# ── Tope de memoria del proceso (DoS de memoria vía variables en /injectProtocol/) ──
# El validador AST no puede acotar `a = a*N`, `a += a`, `sysData[...]*N` ni
# f"{1:999999999}": la rampa del Architect necesita Mult sobre nombres, y sysData
# expone secuencias reales por subscript. Sin tope, esas asignaciones agotan la RAM
# de la BeagleBone y el OOM killer mata gunicorn: se pierde el control de los 8
# reactores. Con RLIMIT_DATA esas asignaciones levantan MemoryError en su lugar, que
# _nexus_exec ya captura. RLIMIT_DATA y no RLIMIT_AS: AS cuenta los stacks de hilos,
# y este proceso crea hilos sin parar (runWatchdog se re-lanza cada 0.15 s); con AS
# el fallo típico sería "can't start new thread" en el watchdog, no un MemoryError
# contenido. CHIBIO_MEM_LIMIT_MB=0 desactiva el tope.
def _vm_data_mb():
    """MB de 'data' del proceso según /proc; None fuera de Linux."""
    try:
        with open('/proc/self/status') as f:
            for linea in f:
                if linea.startswith('VmData:'):
                    return int(linea.split()[1]) / 1024.0
    except (OSError, ValueError, IndexError):
        return None
    return None

def _aplicar_limite_memoria(mod, mb, base_mb):
    """Fija el soft RLIMIT_DATA. Devuelve (bytes_aplicados_o_None, motivo)."""
    if mod is None or mb <= 0:
        return (None, 'desactivado')
    if base_mb and mb < base_mb * 2:
        return (None, 'tope %d MB < 2x uso actual (%.0f MB): NO aplicado' % (mb, base_mb))
    soft, hard = mod.getrlimit(mod.RLIMIT_DATA)
    nuevo = int(mb * 1024 * 1024)
    if hard != mod.RLIM_INFINITY and nuevo > hard:
        nuevo = hard
    mod.setrlimit(mod.RLIMIT_DATA, (nuevo, hard))
    return (nuevo, 'ok')

MEM_LIMIT_MB = int(os.environ.get('CHIBIO_MEM_LIMIT_MB', '256'))
_MEM_BASE_MB = _vm_data_mb()
_MEM_LIMIT, _MEM_MOTIVO = _aplicar_limite_memoria(_resource, MEM_LIMIT_MB, _MEM_BASE_MB)
print(str(datetime.now()) + ' [MEM] RLIMIT_DATA=' + str(MEM_LIMIT_MB) + ' MB (' + _MEM_MOTIVO +
      ') | VmData al arrancar=' + str(_MEM_BASE_MB) + ' MB')


# ── Estado interno del protocolo inyectado vía Nexus ───────────────
_cloud = {
    'status'       : 'idle',   # idle | ok | new | error
    'error_msg'    : '',
    'inject_count' : 0,
}
_cloud_lock = Lock()


application = Flask(__name__)
application.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0

@application.after_request
def add_security_headers(response):
    # HF-15: 'unsafe-inline' en script-src se mantiene porque las plantillas usan
    # ~130 manejadores inline (onclick/oninput/…) que los nonces CSP NO cubren;
    # quitarlo exige recablear todos con addEventListener (baja prioridad, diferido).
    # Endurecemos con directivas de bajo riesgo que sí acotan superficie:
    #   object-src 'none' (sin plugins), base-uri 'self' (sin <base> injection),
    #   frame-ancestors 'self' (anti-clickjacking; el iframe del Architect es same-origin),
    #   form-action 'self'.
    response.headers['Content-Security-Policy'] = (
        "default-src 'self'; "
        "script-src 'self' https://ajax.googleapis.com https://www.gstatic.com "
        "https://cdnjs.cloudflare.com 'unsafe-inline'; "
        "style-src 'self' https://fonts.googleapis.com https://www.gstatic.com "
        "https://cdnjs.cloudflare.com 'unsafe-inline'; "
        "font-src 'self' https://fonts.gstatic.com https://cdnjs.cloudflare.com; "
        "img-src 'self' data:; "
        "connect-src 'self' https://camera.primbiolab.org wss://camera.primbiolab.org; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-ancestors 'self'; "
        "form-action 'self';"
    )
    return response

@application.before_request
def block_mobile():
    ua = request.headers.get('User-Agent', '')
    mobile_keywords = ['Mobile', 'Android', 'iPhone', 'webOS', 'BlackBerry']
    if any(kw in ua for kw in mobile_keywords):
        return render_template('mobile_blocked.html'), 403

@application.before_request
def block_csrf():
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
        if request.headers.get('X-Requested-With') != 'XMLHttpRequest':
            return jsonify({'error': 'CSRF: missing X-Requested-With header'}), 403

@application.before_request
def validate_path_params():
    args = request.view_args or {}
    if 'M' in args:
        v = str(args['M'])
        if v != '0' and v not in _VALID_M:
            return jsonify({'error': 'M inválido'}), 400
    if 'which' in args:
        # 'which' está sobrecargado: /scanDevices usa 'all'; /MeasureTemp/<which>
        # usa nombres de termómetro (Internal/External/IR). Permitir ambos.
        v = str(args['which'])
        if v != 'all' and v not in _VALID_M and v not in {'Internal', 'External', 'IR'}:
            return jsonify({'error': 'which inválido'}), 400
    if 'Program' in args:
        if str(args['Program']) not in _VALID_PROGRAMS:
            return jsonify({'error': 'Program inválido'}), 400
    for key in ('Status', 'value', 'value2'):
        if key in args:
            try:
                v = float(args[key])
            except ValueError:
                return jsonify({'error': key + ' inválido'}), 400
            if not math.isfinite(v):  # 'nan' pasa los clamps (nan<min es False) y 'inf' es basura
                return jsonify({'error': key + ' inválido'}), 400

lock=Lock()

# ── Cache de análisis Gemini {hash_code: analysis_text} ──────────
_gemini_cache = OrderedDict()
# ── Cache de generación Gemini {hash_prompt: ast_json} ───────────
_gemini_ast_cache = OrderedDict()
_GEMINI_CACHE_MAX = 128   # tope de entradas por caché (evita OOM en la BBB)
# ── Rate-limit simple: {ip: [timestamp, ...]} ────────────────────
_gemini_rate  = {}
_gemini_rate_lock = Lock()
_RATE_WINDOW  = 60   # segundos
_RATE_LIMIT   = 10   # llamadas por ventana

def _cache_put(cache, key, value):
    # inserción con tope: descarta la entrada más vieja pasado el límite
    cache[key] = value
    while len(cache) > _GEMINI_CACHE_MAX:
        cache.popitem(last=False)

def _client_ip():
    # Detrás de Cloudflare, request.remote_addr es siempre 127.0.0.1.
    # Usar el IP real del cliente para keyear el rate-limit por-usuario.
    cf = request.headers.get('CF-Connecting-IP')
    if cf:
        return cf.strip()
    xff = request.headers.get('X-Forwarded-For')
    if xff:
        return xff.split(',')[0].strip()
    return request.remote_addr or 'unknown'

def _gemini_rate_ok(ip):
    import time as _time
    now = _time.time()
    with _gemini_rate_lock:
        # purga IPs cuyas marcas expiraron (evita crecer claves sin límite)
        for k in [k for k, ts in _gemini_rate.items()
                  if all(now - t >= _RATE_WINDOW for t in ts)]:
            del _gemini_rate[k]
        hits = [t for t in _gemini_rate.get(ip, []) if now - t < _RATE_WINDOW]
        if len(hits) >= _RATE_LIMIT:
            _gemini_rate[ip] = hits
            return False
        hits.append(now)
        _gemini_rate[ip] = hits
        return True
        
#Initialise data structures.

#Sysdata is a structure created for each device and contains the setup / measured data related to that device during an experiment. All of this information is passed into the user interface during an experiment.
sysData = {'M0' : {
   'UIDevice' : 'M0',
   'present' : 0,
   'presentDevices' : { 'M0' : 0,'M1' : 0,'M2' : 0,'M3' : 0,'M4' : 0,'M5' : 0,'M6' : 0,'M7' : 0},
   'Version' : {'value' : 'Turbidostat V3.0','LED' : 1},
   'DeviceID' : '',
   'time' : {'record' : []},
   'LEDB' : {'WL' : '457', 'default': 0.1, 'target' : 0.0, 'max': 1.0, 'min' : 0.0,'ON' : 0},
   'LEDC' : {'WL' : '500', 'default': 0.1, 'target' : 0.0, 'max': 1.0, 'min' : 0.0,'ON' : 0},
   'LEDD' : {'WL' : '523', 'default': 0.1, 'target' : 0.0, 'max': 1.0, 'min' : 0.0,'ON' : 0},
   'LEDF' : {'WL' : '623', 'default': 0.1, 'target' : 0.0, 'max': 1.0, 'min' : 0.0,'ON' : 0},
   'LEDG' : {'WL' : '6500K', 'default': 0.1, 'target' : 0.0, 'max': 1.0, 'min' : 0.0,'ON' : 0},
   'LEDH' : {'WL' : '600', 'default': 0.1, 'target' : 0.0, 'max': 1.0, 'min' : 0.0,'ON' : 0}, #80nm FWHM
   'LEDI' : {'WL' : '550', 'default': 0.1, 'target' : 0.0, 'max': 1.0, 'min' : 0.0,'ON' : 0}, #105nm FWHM
   'LEDV' : {'WL' : 'White', 'default': 0.1, 'target' : 0.0, 'max': 1.0, 'min' : 0.0,'ON' : 0,'ScaleFactor' : 0.4}, #Virtual LED which mixes LEDB and LEDI. ScaleFactor is something to balance between the LED intensites being combined if you want to tune the spectra. Could tune this if you want to get a specific white spectrum blue balance.
   'LASER650' : {'name' : 'LASER650', 'default': 0.5, 'target' : 0.0, 'max': 1.0, 'min' : 0.0,'ON' : 0},
   'UV' : {'WL' : 'UV', 'default': 0.5, 'target' : 0.0, 'max': 1.0, 'min' : 0.0,'ON' : 0},
   'Heat' : {'default': 0.0, 'target' : 0.0, 'max': 1.0, 'min' : 0.0,'ON' : 0,'record' : []},
   'Thermostat' : {'default': 37.0, 'target' : 0.0, 'max': 50.0, 'min' : 0.0,'ON' : 0,'record' : [],'cycleTime' : 30.0, 'Integral' : 0.0,'last' : -1},
   'Experiment' : {'indicator' : 'USR0', 'startTime' : 'Waiting', 'startTimeRaw' : 0, 'ON' : 0,'cycles' : 0, 'cycleTime' : 60.0,'threadCount' : 0},
   'Terminal' : {'text' : []},
   'AS7341' : {
        'spectrum' : {'nm410' : 0, 'nm440' : 0, 'nm470' : 0, 'nm510' : 0, 'nm550' : 0, 'nm583' : 0, 'nm620' : 0, 'nm670' : 0,'CLEAR' : 0, 'NIR' : 0,'DARK' : 0,'ExtGPIO' : 0, 'ExtINT' : 0, 'FLICKER' : 0},
        'channels' : {'nm410' : 0, 'nm440' : 0, 'nm470' : 0, 'nm510' : 0, 'nm550' : 0, 'nm583' : 0, 'nm620' : 0, 'nm670' : 0,'CLEAR' : 0, 'NIR' : 0,'DARK' : 0,'ExtGPIO' : 0, 'ExtINT' : 0, 'FLICKER' : 0},
        'current' : {'ADC0': 0,'ADC1': 0,'ADC2': 0,'ADC3': 0,'ADC4': 0,'ADC5' : 0}},
   'ThermometerInternal' : {'current' : 0.0,'record' : []},
   'ThermometerExternal' : {'current' : 0.0,'record' : []},
   'ThermometerIR' : {'current' : 0.0,'record' : []},
   'OD' :  {'current' : 0.0,'target' : 0.5,'default' : 0.5,'max': 10, 'min' : 0,'record' : [],'targetrecord' : [],'Measuring' : 0, 'ON' : 0,'Integral' : 0.0,'Integral2' : 0.0,'device' : 'LASER650'},
   # LASERa/LASERb: calibración Cary 60 OD600, 2026-10-13 (calibracion/calibracion_od.py). Original Chi.Bio: 0.226 / 1.833
   # LASERa debe ser > 0: CalibrateOD divide por a y toma la raíz positiva.
   'OD0' : {'target' : 0.0,'raw' : 0.0,'max' : 100000.0,'min': 0.0,'LASERb' : 0.8580 ,'LASERa' : 0.0031, 'LEDFa' : 0.673, 'LEDAa' : 7.0  },
   'Chemostat' : {'ON' : 0, 'p1' : 0.0, 'p2' : 0.1},
   'Zigzag': {'ON' : 0, 'Zig' : 0.04,'target' : 0.0,'SwitchPoint' : 0},
   'GrowthRate': {'current' : 0.0,'record' : [],'default' : 2.0},
   'Volume' : {'target' : 20.0,'max' : 20.0, 'min' : 0.1,'ON' : 0},
   'Pump1' :  {'target' : 0.0,'default' : 0.0,'max': 1.0, 'min' : -1.0, 'direction' : 1.0, 'ON' : 0,'record' : [], 'thread' : 0},
   'Pump2' :  {'target' : 0.0,'default' : 0.0,'max': 1.0, 'min' : -1.0, 'direction' : 1.0, 'ON' : 0,'record' : [], 'thread' : 0},
   'Pump3' :  {'target' : 0.0,'default' : 0.0,'max': 1.0, 'min' : -1.0, 'direction' : 1.0, 'ON' : 0,'record' : [], 'thread' : 0},
   'Pump4' :  {'target' : 0.0,'default' : 0.0,'max': 1.0, 'min' : -1.0, 'direction' : 1.0, 'ON' : 0,'record' : [], 'thread' : 0},
   'Stir' :  {'target' : 0.0,'default' : 0.5,'max': 1.0, 'min' : 0.0, 'ON' : 0},
   'Light' :  {'target' : 0.0,'default' : 0.5,'max': 1.0, 'min' : 0.0, 'ON' : 0, 'Excite' : 'LEDD', 'record' : []},
   'Custom' :  {'Status' : 0.0,'default' : 0.0,'Program': 'C1', 'ON' : 0,'param1' : 0, 'param2' : 0, 'param3' : 0.0, 'record' : []},
   'FP1' : {'ON' : 0 ,'LED' : 0,'BaseBand' : 0, 'Emit1Band' : 0,'Emit2Band' : 0,'Base' : 0, 'Emit1' : 0,'Emit2' : 0,'BaseRecord' : 0, 'Emit1Record' : 0,'Emit2Record' : 0 ,'Gain' : 0},
   'FP2' : {'ON' : 0 ,'LED' : 0,'BaseBand' : 0, 'Emit1Band' : 0,'Emit2Band' : 0,'Base' : 0, 'Emit1' : 0,'Emit2' : 0,'BaseRecord' : 0, 'Emit1Record' : 0,'Emit2Record' : 0 ,'Gain' : 0},
   'FP3' : {'ON' : 0 ,'LED' : 0,'BaseBand' : 0, 'Emit1Band' : 0,'Emit2Band' : 0,'Base' : 0, 'Emit1' : 0,'Emit2' : 0,'BaseRecord' : 0, 'Emit1Record' : 0,'Emit2Record' : 0 ,'Gain' : 0},
   'biofilm' : {'LEDB' : {'nm410' : 0, 'nm440' : 0, 'nm470' : 0, 'nm510' : 0, 'nm550' : 0, 'nm583' : 0, 'nm620' : 0, 'nm670' : 0,'CLEAR' : 0,'NIR' : 0},
                'LEDC' : {'nm410' : 0, 'nm440' : 0, 'nm470' : 0, 'nm510' : 0, 'nm550' : 0, 'nm583' : 0, 'nm620' : 0, 'nm670' : 0,'CLEAR' : 0,'NIR' : 0},
                'LEDD' : {'nm410' : 0, 'nm440' : 0, 'nm470' : 0, 'nm510' : 0, 'nm550' : 0, 'nm583' : 0, 'nm620' : 0, 'nm670' : 0,'CLEAR' : 0,'NIR' : 0},
                'LEDF' : {'nm410' : 0, 'nm440' : 0, 'nm470' : 0, 'nm510' : 0, 'nm550' : 0, 'nm583' : 0, 'nm620' : 0, 'nm670' : 0,'CLEAR' : 0,'NIR' : 0},
                'LEDG' : {'nm410' : 0, 'nm440' : 0, 'nm470' : 0, 'nm510' : 0, 'nm550' : 0, 'nm583' : 0, 'nm620' : 0, 'nm670' : 0,'CLEAR' : 0,'NIR' : 0},
                'LASER650' : {'nm410' : 0, 'nm440' : 0, 'nm470' : 0, 'nm510' : 0, 'nm550' : 0, 'nm583' : 0, 'nm620' : 0, 'nm670' : 0,'CLEAR' : 0,'NIR' : 0}}
   }}



#SysDevices is unique to each device and is responsible for storing information required for the digital communications, and various automation funtions. These values are stored outside sysData since they are not passable into the HTML interface using the jsonify package.        
sysDevices = {'M0' : {
    'AS7341' : {'device' : 0},
    'ThermometerInternal' : {'device' : 0},
    'ThermometerExternal' : {'device' : 0},
    'ThermometerIR' : {'device' : 0,'address' :0},
    'DAC' : {'device' : 0},
    'Pumps' : {'device' : 0,'startup' : 0, 'frequency' : 0},
    'PWM' : {'device' : 0,'startup' : 0, 'frequency' : 0},
    'Pump1' : {'thread' : 0,'threadCount' : 0},
    'Pump2' : {'thread' : 0,'threadCount' : 0},
    'Pump3' : {'thread' : 0,'threadCount' : 0},
    'Pump4' : {'thread' : 0,'threadCount' : 0},
    'Experiment' : {'thread' : 0},
    'Thermostat' : {'thread' : 0,'threadCount' : 0},
    
}}


for M in ['M1','M2','M3','M4','M5','M6','M7']:
        sysData[M]=copy.deepcopy(sysData['M0'])
        sysDevices[M]=copy.deepcopy(sysDevices['M0'])
        

#sysItems stores information about digital addresses which is used as a reference for all devices.        
sysItems = {
    'Multiplexer' : {'device' : 0 , 'M0' : '00000001','M1' : '00000010','M2' : '00000100','M3' : '00001000','M4' : '00010000','M5' : '00100000','M6' : '01000000','M7' : '10000000'},
    'UIDevice' : 'M0',
    'Watchdog' : {'pin' : 'P8_11','thread' : 0,'ON' : 1},
    'FailCount' : 0,
    'All' : {'ONL' : 0xFA, 'ONH' : 0xFB, 'OFFL' : 0xFC, 'OFFH' : 0xFD},
    'Stir' : {'ONL' : 0x06, 'ONH' : 0x07, 'OFFL' : 0x08, 'OFFH' : 0x09},
    'Heat' : {'ONL' : 0x3E, 'ONH' : 0x3F, 'OFFL' : 0x40, 'OFFH' : 0x41},
    'UV' : {'ONL' : 0x42, 'ONH' : 0x43, 'OFFL' : 0x44, 'OFFH' : 0x45},
    'LEDB' : {'ONL' : 0x16, 'ONH' : 0x17, 'OFFL' : 0x18, 'OFFH' : 0x19},#Both LEDs common 
    'LEDC' : {'ONL' : 0x0A, 'ONH' : 0x0B, 'OFFL' : 0x0C, 'OFFH' : 0x0D},#Both LEDs common
    'LEDD' : {'ONL' : 0x1A, 'ONH' : 0x1B, 'OFFL' : 0x1C, 'OFFH' : 0x1D},#Both LEDs Common
    'LEDF' : {'ONL' : 0x1E, 'ONH' : 0x1F, 'OFFL' : 0x20, 'OFFH' : 0x21},#Both LEDs Common
    'LEDG' : {'ONL' : 0x12, 'ONH' : 0x13, 'OFFL' : 0x14, 'OFFH' : 0x15},#Only Led1
    'LEDH' : {'ONL' : 0x26, 'ONH' : 0x27, 'OFFL' : 0x28, 'OFFH' : 0x29},#Only Led2
    'LEDI' : {'ONL' : 0x2E, 'ONH' : 0x2F, 'OFFL' : 0x30, 'OFFH' : 0x31},#Only Led2
    'LEDJ' : {'ONL' : 0x36, 'ONH' : 0x37, 'OFFL' : 0x38, 'OFFH' : 0x39},#Only Led2 - same colour as LEDI so current not used.
    'Pump1' : {
        'In1' : {'ONL' : 0x06, 'ONH' : 0x07, 'OFFL' : 0x08, 'OFFH' : 0x09},
        'In2' : {'ONL' : 0x0A, 'ONH' : 0x0B, 'OFFL' : 0x0C, 'OFFH' : 0x0D},
    },
    'Pump2' : {
        'In1' : {'ONL' : 0x0E, 'ONH' : 0x0F, 'OFFL' : 0x10, 'OFFH' : 0x11},
        'In2' : {'ONL' : 0x12, 'ONH' : 0x13, 'OFFL' : 0x14, 'OFFH' : 0x15},
    },
    'Pump3' : {
        'In1' : {'ONL' : 0x16, 'ONH' : 0x17, 'OFFL' : 0x18, 'OFFH' : 0x19},
        'In2' : {'ONL' : 0x1A, 'ONH' : 0x1B, 'OFFL' : 0x1C, 'OFFH' : 0x1D},
    },
    'Pump4' : {
        'In1' : {'ONL' : 0x1E, 'ONH' : 0x1F, 'OFFL' : 0x20, 'OFFH' : 0x21},
        'In2' : {'ONL' : 0x22, 'ONH' : 0x23, 'OFFL' : 0x24, 'OFFH' : 0x25},
    },
    'AS7341' : {
        '0x00' : {'A' : 'nm470', 'B' : 'U'},
        '0x01' : {'A' : 'U', 'B' : 'nm410'},
        '0x02' : {'A' : 'U', 'B' : 'U'},
        '0x03' : {'A' : 'nm670', 'B' : 'U'},
        '0x04' : {'A' : 'U', 'B' : 'nm583'},
        '0x05' : {'A' : 'nm510', 'B' : 'nm440'},
        '0x06' : {'A' : 'nm550', 'B' : 'U'},
        '0x07' : {'A' : 'U', 'B' : 'nm620'},
        '0x08' : {'A' : 'CLEAR', 'B' : 'U'},
        '0x09' : {'A' : 'nm550', 'B' : 'U'},
        '0x0A' : {'A' : 'U', 'B' : 'nm620'},
        '0x0B' : {'A' : 'U', 'B' : 'U'},
        '0x0C' : {'A' : 'nm440', 'B' : 'U'},
        '0x0D' : {'A' : 'U', 'B' : 'nm510'},
        '0x0E' : {'A' : 'nm583', 'B' : 'nm670'},
        '0x0F' : {'A' : 'nm470', 'B' : 'U'},
        '0x10' : {'A' : 'ExtGPIO', 'B' : 'nm410'},
        '0x11' : {'A' : 'CLEAR', 'B' : 'ExtINT'},
        '0x12' : {'A' : 'DARK', 'B' : 'U'},
        '0x13' : {'A' : 'FLICKER', 'B' : 'NIR'},
    }
}

def _resolveM(M):
    M = str(M)
    return sysItems['UIDevice'] if M == "0" else M

def _needs_present(fn):
    # I2CCom hace os._exit(4) si el reactor no está presente (fallo seguro ante bug de software).
    # Los endpoints que tocan I2C deben responder 409 en vez de tumbar el proceso de los 8 reactores.
    # El 409 solo existe dentro de una petición HTTP: en hilos (Thermostat, runExperiment, CustomProgram)
    # jsonify lanzaría RuntimeError y el hilo moriría en silencio con el calefactor en su último PWM;
    # ahí se deja actuar a I2CCom, cuyo os._exit es el fallo seguro.
    @functools.wraps(fn)
    def wrapper(M, *a, **k):
        if has_request_context() and sysData[_resolveM(M)]['present'] == 0:
            return jsonify({'error': 'Reactor ausente'}), 409
        return fn(M, *a, **k)
    return wrapper

_VALID_M = frozenset({'M0','M1','M2','M3','M4','M5','M6','M7'})
_VALID_PROGRAMS = frozenset({'C1','C2','C3','C4','C5','C6','C7','C8'})
# Q7: salidas cuyo actuado es un set-PWM directo (target*ON), sin lógica especial.
_SIMPLE_PWM = frozenset({'Heat','UV','LEDC','LEDD','LEDF','LEDG','LEDH'})


# This section of code is responsible for the watchdog circuit. The circuit is implemented in hardware on the control computer, and requires the watchdog pin be toggled low->high each second, otherwise it will power down all connected devices. This section is therefore critical to operation of the device.
def runWatchdog():  
    #Watchdog timing function which continually runs in a thread.
    global sysItems;
    if (sysItems['Watchdog']['ON']==1):
        #sysItems['Watchdog']['thread']
        toggleWatchdog();
        time.sleep(0.15)
        sysItems['Watchdog']['thread']=Thread(target = runWatchdog, args=())
        sysItems['Watchdog']['thread'].setDaemon(True)
        sysItems['Watchdog']['thread'].start();

def toggleWatchdog():
    #Toggle the watchdog
    global sysItems;
    GPIO.output(sysItems['Watchdog']['pin'], GPIO.HIGH)
    time.sleep(0.05)
    GPIO.output(sysItems['Watchdog']['pin'], GPIO.LOW)

def _fsm_dedent(code):
    """
    Transforma el código FSM generado por Chi.Bio Architect para ejecución directa.

    El compilador produce bloques con esta estructura:
        elif (program == "C8"):
            if sysData[M]['Custom']['Status'] == 0.0:
                ...

    Para ejecutarlos directamente necesitamos:
        1. Cambiar el primer 'elif' a 'if'
        2. Eliminar la indentación base de 4 espacios
    """
    lines = code.split('\n')
    fixed = []
    first_elif_done = False
    for line in lines:
        if not first_elif_done and line.strip().startswith('elif (program'):
            line = line.replace('elif (program', 'if (program', 1)
            first_elif_done = True
        if line.startswith('    '):
            line = line[4:]
        fixed.append(line)
    return '\n'.join(fixed)


# ── Validador AST del FSM inyectado ─────────────────────────────────
# El código generado por compileFSM (architect.js) solo usa un subconjunto
# fijo de Python. Cualquier nodo fuera de esta allowlist se rechaza antes
# de exec() — en particular, ningún atributo con nombre "_..." puede
# aparecer (bloquea el escape __globals__/__class__/__builtins__).
_ALLOWED_AST_NODES = (
    ast.Module, ast.If, ast.Compare, ast.BoolOp,
    ast.Assign, ast.AugAssign,
    ast.Call, ast.Attribute, ast.Subscript,
    ast.Constant, ast.BinOp, ast.UnaryOp,
    ast.JoinedStr, ast.FormattedValue,
    ast.Pass, ast.Expr, ast.Tuple, ast.List, ast.Dict, ast.Name, ast.Load, ast.Store,
    ast.Index, ast.Slice,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow, ast.USub, ast.UAdd,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.And, ast.Or, ast.Not,
    ast.keyword,
)
# Python 3.7 (BeagleBone) no genera ast.Constant: emite Num/Str/NameConstant (3.8+ los unifica y 3.14 los elimina).
_LEGACY_CONST = (ast.Num, ast.Str, ast.NameConstant) if sys.version_info < (3, 8) else ()
_ALLOWED_AST_NODES += _LEGACY_CONST
_ALLOWED_CALLS = {
    'SetOutputOn', 'SetOutputTarget', 'MeasureOD', 'MeasureTemp', 'MeasureFP',
    'addTerminal', 'RegulateOD',
    'range', 'len', 'int', 'float', 'str', 'bool', 'min', 'max', 'round', 'abs',
}
_ALLOWED_ATTR_CALLS = {'sleep', 'get'}
_DENIED_NAMES = {
    'eval', 'exec', 'compile', 'open', '__import__', 'getattr', 'setattr',
    'delattr', 'vars', 'globals', 'locals', 'input', 'breakpoint',
    'memoryview', 'object', 'type', 'help', 'classmethod', 'staticmethod',
    'super', 'property',
}

# Nombres que el protocolo NO puede reasignar: si pudiera hacer `str = '{0.__globals__}'.format`
# obtendría un alias de una función permitida apuntando a otra cosa y saltaría la allowlist de llamadas.
_PROTECTED_NAMES = _ALLOWED_CALLS | _DENIED_NAMES | {'sysData', 'M', 'program', 'time', 'math', 'datetime'}
_SEQUENCE_NODES = (ast.List, ast.Tuple, ast.JoinedStr)
# El codegen (architect.js compileFSM) nunca escribe ['max']/['min']: solo ['target'],
# ['Status'] y demás campos de Custom/Chemostat/Zigzag. Bloquear estas dos claves cierra
# `sysData[M]['Heat']['max'] = 999` sin tocar el Subscript Store que el codegen sí necesita.
_LIMIT_KEYS = {'max', 'min'}

def _str_literal(node):
    # Valor de un literal de texto, o None si el nodo no lo es: ast.Constant (3.8+) o ast.Str (3.7).
    if isinstance(node, ast.Constant):
        value = node.value
    elif _LEGACY_CONST and isinstance(node, ast.Str):
        value = node.s
    else:
        return None
    return value if isinstance(value, str) else None

def _subscript_key(node):
    # Texto del índice de un Subscript, o None si no es un literal de texto. En 3.9+
    # node.slice es la expresión directa; en 3.7/3.8 viene envuelta en ast.Index.
    sl = node.slice
    if isinstance(sl, ast.Index):
        sl = sl.value
    return _str_literal(sl)

def _validate_protocol_ast(tree):
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_AST_NODES):
            raise ValueError('Construcción no permitida: ' + type(node).__name__)
        if isinstance(node, ast.Attribute) and node.attr.startswith('_'):
            raise ValueError('Acceso a atributo no permitido: ' + node.attr)
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            raise ValueError('Asignación a atributo no permitida: ' + node.attr)  # p. ej. math.log10 = abs
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id in _PROTECTED_NAMES:
            raise ValueError('Reasignación no permitida: ' + node.id)
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store) and _subscript_key(node) in _LIMIT_KEYS:
            raise ValueError('Reasignación de límite no permitida: ' + _subscript_key(node))
        if isinstance(node, ast.Pow):  # el codegen no emite '**'; 9**9**9 cuelga/agota RAM dentro de exec
            raise ValueError('Potencia no permitida')
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
            for side in (node.left, node.right):  # [0]*10**9 / 'x'*n
                if isinstance(side, _SEQUENCE_NODES) or _str_literal(side) is not None:
                    raise ValueError('Repetición de secuencias no permitida')
        if '__' in (_str_literal(node) or ''):
            raise ValueError('Cadena no permitida')
        if isinstance(node, ast.Name) and node.id in _DENIED_NAMES:
            raise ValueError('Nombre no permitido: ' + node.id)
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                if func.id not in _ALLOWED_CALLS:
                    raise ValueError('Llamada no permitida: ' + func.id)
            elif isinstance(func, ast.Attribute):
                if func.attr not in _ALLOWED_ATTR_CALLS:
                    raise ValueError('Llamada no permitida: .' + func.attr)
            else:
                raise ValueError('Forma de llamada no permitida')


# ── Sleep acotado para el protocolo inyectado (HF-06) ────────────────
# El validador AST permite `time.sleep(...)` (lo usa el codegen del Architect
# para bloques de espera), pero `time.sleep(1e9)` congelaría el hilo del
# experimento de forma permanente. Inyectamos este shim en lugar del módulo
# `time` real: solo expone `sleep`, y lo acota a _MAX_PROTOCOL_SLEEP.
_MAX_PROTOCOL_SLEEP = 3600.0  # segundos (1 h) — cota superior por llamada

class _SafeTime:
    @staticmethod
    def sleep(seconds):
        try:
            s = float(seconds)
        except (TypeError, ValueError):
            # No silenciar: una espera inválida colapsa el timing del protocolo.
            print(str(datetime.now()) + ' [NEXUS] sleep() con duración inválida (ignorada): ' + repr(seconds))
            return
        time.sleep(max(0.0, min(s, _MAX_PROTOCOL_SLEEP)))


def _nexus_exec(M, code, program):
    executable = _fsm_dedent(code)
    try:
        _validate_protocol_ast(ast.parse(executable))
    except (SyntaxError, ValueError) as e:
        err = '[NEXUS] Protocolo rechazado: ' + str(e)
        addTerminal(M, err)
        print(str(datetime.now()) + ' ' + err)
        with _cloud_lock:
            _cloud['status']    = 'error'
            _cloud['error_msg'] = str(e)
        return

    _safe_builtins = {
        'range': range, 'len': len, 'int': int, 'float': float,
        'str': str, 'bool': bool, 'list': list, 'dict': dict,
        'tuple': tuple, 'min': min, 'max': max, 'round': round,
        'sum': sum, 'enumerate': enumerate, 'print': print, 'isinstance': isinstance,
    }
    try:
        exec(executable, {
            '__builtins__'   : _safe_builtins,
            'sysData'        : sysData,
            'M'              : M,
            'program'        : program,
            'time'           : _SafeTime,
            'math'           : math,
            'abs'            : abs,
            'datetime'       : datetime,
            'SetOutputOn'    : SetOutputOn,
            'SetOutputTarget': SetOutputTarget,
            'MeasureOD'      : MeasureOD,
            'MeasureTemp'    : MeasureTemp,
            'MeasureFP'      : MeasureFP,
            'addTerminal'    : addTerminal,
            'RegulateOD'     : RegulateOD,
        })
    except Exception as e:
        err = '[NEXUS] ERROR FSM ciclo ' + str(sysData[M]['Experiment']['cycles']) + ': ' + str(e)
        addTerminal(M, err)
        print(str(datetime.now()) + ' ' + err)
        with _cloud_lock:
            _cloud['status']    = 'error'
            _cloud['error_msg'] = str(e)



GPIO.setup(sysItems['Watchdog']['pin'], GPIO.OUT)
print(str(datetime.now()) + ' Starting watchdog')
sysItems['Watchdog']['thread']=Thread(target = runWatchdog, args=())
sysItems['Watchdog']['thread'].setDaemon(True)
sysItems['Watchdog']['thread'].start(); 
GPIO.setup('P8_15', GPIO.OUT) #This output connects to the RESET pin on the I2C Multiplexer.
GPIO.output('P8_15', GPIO.HIGH)
GPIO.setup('P8_17', GPIO.OUT) #This output connects to D input of the D-Latch 
GPIO.output('P8_17', GPIO.HIGH)


def initialise(M):
    #Function that initialises all parameters / clears stored values for a given device.
    #If you want to record/add values to sysData, recommend adding an initialisation line in here.
    global sysData;
    global sysItems;
    global sysDevices

    for LED in ['LEDB','LEDC','LEDD','LEDF','LEDG','LEDH','LEDI','LEDV']:
        sysData[M][LED]['target']=sysData[M][LED]['default']
        sysData[M][LED]['ON']=0
    
    sysData[M]['UV']['target']=sysData[M]['UV']['default']
    sysData[M]['UV']['ON']=0
    
    sysData[M]['LASER650']['target']=sysData[M]['LASER650']['default']
    sysData[M]['LASER650']['ON']=0
    
    # Q5: los 3 FP solo difieren en LED / Emit1Band / Emit2Band — tabla + loop.
    FP_INIT = {
        'FP1': {'LED': 'LEDB', 'Emit1Band': 'nm510', 'Emit2Band': 'nm550'},
        'FP2': {'LED': 'LEDD', 'Emit1Band': 'nm583', 'Emit2Band': 'nm620'},
        'FP3': {'LED': 'LEDF', 'Emit1Band': 'nm620', 'Emit2Band': 'nm670'},
    }
    for FP, cfg in FP_INIT.items():
        sysData[M][FP]['ON']=0
        sysData[M][FP]['LED']=cfg['LED']
        sysData[M][FP]['Base']=0
        sysData[M][FP]['Emit1']=0
        sysData[M][FP]['Emit2']=0
        sysData[M][FP]['BaseBand']="CLEAR"
        sysData[M][FP]['Emit1Band']=cfg['Emit1Band']
        sysData[M][FP]['Emit2Band']=cfg['Emit2Band']
        sysData[M][FP]['Gain']="x10"
        sysData[M][FP]['BaseRecord']=[]
        sysData[M][FP]['Emit1Record']=[]
        sysData[M][FP]['Emit2Record']=[]

    for PUMP in ['Pump1','Pump2','Pump3','Pump4']:
        sysData[M][PUMP]['default']=0.0;
        sysData[M][PUMP]['target']=sysData[M][PUMP]['default']
        sysData[M][PUMP]['ON']=0
        sysData[M][PUMP]['direction']=1.0
        sysDevices[M][PUMP]['threadCount']=0
    
    
    sysData[M]['Heat']['default']=0;
    sysData[M]['Heat']['target']=sysData[M]['Heat']['default']
    sysData[M]['Heat']['ON']=0

    sysData[M]['Thermostat']['default']=37.0;
    sysData[M]['Thermostat']['target']=sysData[M]['Thermostat']['default']
    sysData[M]['Thermostat']['ON']=0
    sysData[M]['Thermostat']['Integral']=0
    sysData[M]['Thermostat']['last']=-1

    sysData[M]['Stir']['target']=sysData[M]['Stir']['default']
    sysData[M]['Stir']['ON']=0
    
    sysData[M]['Light']['target']=sysData[M]['Light']['default']
    sysData[M]['Light']['ON']=0
    sysData[M]['Light']['Excite']='LEDD'
    
    sysData[M]['Custom']['Status']=sysData[M]['Custom']['default']
    sysData[M]['Custom']['ON']=0
    sysData[M]['Custom']['Program']='C1'
    
    sysData[M]['Custom']['param1']=0.0
    sysData[M]['Custom']['param2']=0.0
    sysData[M]['Custom']['param3']=0.0
    
    sysData[M]['OD']['current']=0.0
    sysData[M]['OD']['target']=sysData[M]['OD']['default'];
    sysData[M]['OD0']['target']=65000.0
    sysData[M]['OD0']['raw']=65000.0
    sysData[M]['OD']['device']='LASER650'

    
    
    sysData[M]['Volume']['target']=20.0
    
    clearTerminal(M)
    addTerminal(M,'System Initialised')
  
    sysData[M]['Experiment']['ON']=0
    sysData[M]['Experiment']['cycles']=0
    sysData[M]['Experiment']['threadCount']=0
    sysData[M]['Experiment']['startTime']=' Waiting '
    sysData[M]['Experiment']['startTimeRaw']=0
    sysData[M]['OD']['ON']=0
    sysData[M]['OD']['Measuring']=0
    sysData[M]['OD']['Integral']=0.0
    sysData[M]['OD']['Integral2']=0.0
    sysData[M]['Zigzag']['ON']=0
    sysData[M]['Zigzag']['target']=0.0
    sysData[M]['Zigzag']['SwitchPoint']=0
    sysData[M]['GrowthRate']['current']=sysData[M]['GrowthRate']['default']

    sysDevices[M]['Thermostat']['threadCount']=0

    channels=['nm410','nm440','nm470','nm510','nm550','nm583','nm620', 'nm670','CLEAR','NIR','DARK','ExtGPIO', 'ExtINT' , 'FLICKER']
    for channel in channels:
        sysData[M]['AS7341']['channels'][channel]=0
        sysData[M]['AS7341']['spectrum'][channel]=0
    DACS=['ADC0', 'ADC1', 'ADC2', 'ADC3', 'ADC4', 'ADC5']
    for DAC in DACS:
        sysData[M]['AS7341']['current'][DAC]=0

    sysData[M]['ThermometerInternal']['current']=0.0
    sysData[M]['ThermometerExternal']['current']=0.0
    sysData[M]['ThermometerIR']['current']=0.0
 
    sysData[M]['time']['record']=[]
    sysData[M]['OD']['record']=[]
    sysData[M]['OD']['targetrecord']=[]
    sysData[M]['Pump1']['record']=[]
    sysData[M]['Pump2']['record']=[]
    sysData[M]['Pump3']['record']=[]
    sysData[M]['Pump4']['record']=[]
    sysData[M]['Heat']['record']=[]
    sysData[M]['Light']['record']=[]
    sysData[M]['ThermometerInternal']['record']=[]
    sysData[M]['ThermometerExternal']['record']=[]
    sysData[M]['ThermometerIR']['record']=[]
    sysData[M]['Thermostat']['record']=[]
	
    sysData[M]['GrowthRate']['record']=[]

    _i2c_map = [
        ('ThermometerInternal', lambda: I2C.get_i2c_device(0x18, 2)),
        ('ThermometerExternal', lambda: I2C.get_i2c_device(0x1b, 2)),
        ('DAC',                 lambda: I2C.get_i2c_device(0x48, 2)),
        ('AS7341',              lambda: I2C.get_i2c_device(0x39, 2)),
        ('Pumps',               lambda: I2C.get_i2c_device(0x61, 2)),
        ('PWM',                 lambda: I2C.get_i2c_device(0x60, 2)),
    ]
    for _dev_name, _factory in _i2c_map:
        try:
            sysDevices[M][_dev_name]['device'] = _factory()
        except Exception as _e:
            print(str(datetime.now()) + ' [ERROR] I2C init fail ' + M + '/' + _dev_name + ': ' + str(_e))
            sysData[M]['present'] = 0
    sysDevices[M]['Pumps']['startup']=0
    sysDevices[M]['Pumps']['frequency']=0x1e #200Hz PWM frequency
    sysDevices[M]['PWM']['startup']=0
    sysDevices[M]['PWM']['frequency']=0x03# 0x14 = 300hz, 0x03 is 1526 Hz PWM frequency for fan/LEDs, maximum possible. Potentially dial this down if you are getting audible ringing in the device!
    #There is a tradeoff between large frequencies which can make capacitors in the 6V power regulation oscillate audibly, and small frequencies which result in the number of LED "ON" cycles varying during measurements.
    try:
        sysDevices[M]['ThermometerIR']['device'] = smbus.SMBus(bus=2)
    except Exception as _e:
        print(str(datetime.now()) + ' [ERROR] SMBus init fail ' + M + '/ThermometerIR: ' + str(_e))
        sysData[M]['present'] = 0
    sysDevices[M]['ThermometerIR']['address']=0x5a 
    
    
    # This section of commented code is used for testing I2C communication integrity.
    # sysData[M]['present']=1
    # getData=I2CCom(M,'ThermometerInternal',1,16,0x05,0,0)
    # i=0
    # while (1==1):
    #     i=i+1
    #     if (i%1000==1):
    #         print(str(i))
    #     sysDevices[M]['ThermometerInternal']['device'].readU8(int(0x05))
    # getData=I2CCom(M,which,1,16,0x05,0,0)
    


   


    scanDevices(M)
    if(sysData[M]['present']==1):
        turnEverythingOff(M)

        V1_Present=0
        V2_Present=0
        # Now we will detect LED version FIrst checking for version 2
        out=GetLight(M,['nm583'],10,10) #Measure with maximum gain (10) and for short period.
        Baseline=out[0]
        SetOutputOn(M,'LEDH',1) #Turn on LEDH at default level - should only be present in version 2
        out=GetLight(M,['nm583'],10,10)
        NewLevel=out[0]
        SetOutputOn(M,'LEDH',0) #Turn off LEDH at default level - should only be present in version 2
        if (NewLevel>Baseline*3+20):
            V2_Present = 1
        
        
        #print(str(datetime.now()) + ' Baseline: ' + str(Baseline) + ' New Level: ' + str(NewLevel))

         # Now we will detect for Version 1
        out=GetLight(M,['nm583'],10,10) #Measure with maximum gain (10) and for short period.
        Baseline=out[0]
        SetOutputOn(M,'LEDG',1) #Turn on LEDG at default level - should only be present in version 1
        out=GetLight(M,['nm583'],10,10)
        NewLevel=out[0]
        SetOutputOn(M,'LEDG',0) #Turn off LEDG at default level - should only be present in version 1
        #print(str(datetime.now()) + ' Baseline: ' + str(Baseline) + ' New Level: ' + str(NewLevel))


        if (NewLevel>Baseline*3+20):
            V1_Present = 1
        
        print(str(datetime.now()) + " LED detect raw on " + str(M) + ": V1_Present=" + str(V1_Present) + " V2_Present=" + str(V2_Present))
        if (V1_Present==1 and V2_Present==0):
            sysData[M]['Version']['LED']=1
        elif (V1_Present==0 and V2_Present==1):
            sysData[M]['Version']['LED']=2
        else:
            sysData[M]['Version']['LED']=1
            print(str(datetime.now()) + " ERROR on " + str(M) + ', unknown LED version. Defaulting to version 1.')

        




        print(str(datetime.now()) + " Initialised " + str(M) +', LED Version: ' + str(sysData[M]['Version']['LED']) + ', Device ID: ' + sysData[M]['DeviceID'])

    
    

def initialiseAll():
    # Initialisation function which runs at when software is started for the first time.
    sysItems['Multiplexer']['device']=I2C.get_i2c_device(0x74,2) 
    sysItems['FailCount']=0
    time.sleep(2.0) #This wait is to allow the watchdog circuit to boot.
    print(str(datetime.now()) + ' Initialising devices')

    for M in ['M0','M1','M2','M3','M4','M5','M6','M7']:
        initialise(M)
    
    scanDevices("all")


def _reactorResponde(M):
    # Sondeo sin tocar sysData[M]['present']: scanDevices lo pone a 1 antes de probar y, en esa
    # ventana, otro hilo podría hablarle a un reactor inexistente y tumbar el proceso (os._exit en I2CCom).
    with lock:
        try:
            sysItems['Multiplexer']['device'].write8(0x00, int(sysItems['Multiplexer'][M], 2))
            sysDevices[M]['ThermometerInternal']['device'].readU16(0x05, 0)
            return True
        except Exception:
            return False
        finally:
            try:
                sysItems['Multiplexer']['device'].write8(0x00, 0x00)
            except Exception:
                pass


def _buscarReactores():
    # Si un reactor no respondía al arrancar (placa o reactor aún sin energía) o se desconectó,
    # quedaba ausente hasta reiniciar gunicorn y los actuadores respondían 204 sin hacer nada.
    while True:
        time.sleep(30)
        for M in ['M0','M1','M2','M3','M4','M5','M6','M7']:
            if sysData[M]['present'] == 0 and _reactorResponde(M):
                print(str(datetime.now()) + ' [NEXUS] ' + M + ' detectado en caliente, inicializando')
                try:
                    initialise(M)
                except Exception as e:
                    print(str(datetime.now()) + ' [NEXUS] Error inicializando ' + M + ': ' + str(e))


def turnEverythingOff(M):
    # Function which turns off all actuation/hardware.
    for LED in ['LEDB','LEDC','LEDD','LEDF','LEDG','LEDH','LEDI','LEDV']:
        sysData[M][LED]['ON']=0
        
    sysData[M]['LASER650']['ON']=0
    sysData[M]['Pump1']['ON']=0
    sysData[M]['Pump2']['ON']=0
    sysData[M]['Pump3']['ON']=0
    sysData[M]['Pump4']['ON']=0
    sysData[M]['Stir']['ON']=0
    sysData[M]['Heat']['ON']=0
    sysData[M]['UV']['ON']=0
    
    I2CCom(M,'DAC',0,8,int('00000000',2),int('00000000',2),0)#Sets all DAC Channels to zero!!! 
    setPWM(M,'PWM',sysItems['All'],0,0)
    setPWM(M,'Pumps',sysItems['All'],0,0)
    
    SetOutputOn(M,'Stir',0)
    SetOutputOn(M,'Thermostat',0)
    SetOutputOn(M,'Heat',0)
    SetOutputOn(M,'UV',0)
    SetOutputOn(M,'Pump1',0)
    SetOutputOn(M,'Pump2',0)
    SetOutputOn(M,'Pump3',0)
    SetOutputOn(M,'Pump4',0)
    


 

@application.route('/mobile-blocked')
def mobile_blocked():
    return render_template('mobile_blocked.html'), 403

@application.errorhandler(404)
def not_found(e):
    return render_template('404.html'), 404

@application.route('/')
def index():
    #Function responsible for sending appropriate device's data to user interface. 
    global sysData
    global sysItems
    
    outputdata=sysData[sysItems['UIDevice']]
    for M in ['M0','M1','M2','M3','M4','M5','M6','M7']:
            if sysData[M]['present']==1:
                outputdata['presentDevices'][M]=1
            else:
                outputdata['presentDevices'][M]=0
    return render_template('index.html',**outputdata)
    
@application.route('/architect')
def architect():
    return render_template('architect.html')

@application.route('/getSysdata/', defaults={'M': '0'})
@application.route('/getSysdata/<M>')
def getSysdata(M):
    #Similar to function above, packages data to be sent to UI.
    global sysData
    global sysItems
    global _cloud
    M = _resolveM(M)
    outputdata=sysData[M]
    for Mx in ['M0','M1','M2','M3','M4','M5','M6','M7']:
            if sysData[Mx]['present']==1:
                outputdata['presentDevices'][Mx]=1
            else:
                outputdata['presentDevices'][Mx]=0
    outputdata['cloud'] = {
        'status'       : _cloud['status'],
        'error_msg'    : _cloud['error_msg'],
        'inject_count' : _cloud['inject_count'],
    }
    # HF-08: sysData lo mutan hilos de fondo (runExperiment append, downsample).
    # Serializar el dict vivo puede lanzar RuntimeError ("changed size during
    # iteration") o dar un snapshot inconsistente. Tomamos una copia inmutable y
    # reintentamos si una mutación concurrente rompe la copia; luego el jsonify
    # opera sobre el snapshot ya estático. (Costo: un deepcopy por poll; los
    # arrays 'record' están acotados por el downsample periódico.)
    snapshot = None
    for _ in range(4):
        try:
            snapshot = copy.deepcopy(outputdata)
            break
        except RuntimeError:
            time.sleep(0.02)
    if snapshot is None:
        snapshot = copy.deepcopy(outputdata)  # último intento; si falla, propaga a 500
    # Reactor de ESTA respuesta (no el flag global): cada pestaña pide su propio M.
    snapshot['UIDevice'] = M
    return jsonify(snapshot)

@application.route('/getCloudStatus/')
def getCloudStatus():
    return jsonify({
        'status'       : _cloud['status'],
        'error_msg'    : _cloud['error_msg'],
        'inject_count' : _cloud['inject_count'],
    })


# ── CO2 (módulo en la Raspberry Pi → /co2/) ───────────────────────
# La Pi es dueña del hardware y de la secuencia de medición; aquí solo se guardan sus
# lecturas, se cachea su estado y se le reenvían las órdenes de la interfaz. Detalle del
# porqué de cada fase y de los tiempos: docs/co2-modulo.md.
_co2_buf  = deque(maxlen=1440)   # ~2 h a una lectura cada 5 s
_co2_lock = Lock()
CO2_DIR   = os.path.dirname(os.path.abspath(__file__))
_CO2_LIMITS = {'ppm': (0, 40000), 'temp': (-40, 85), 'hum': (0, 100)}

CO2_PI_URL = 'http://192.168.7.1:8765'   # la Pi por el enlace USB; nunca por Wi-Fi
CO2_PI_TIMEOUT = 3.0
_co2_modulo = {'ts': 0, 'estado': None}
# Hombre muerto de las bombas manuales: la Pi las apaga si nadie "mira" en 10 s. Nexus no
# consulta a la Pi, así que la BBB le avisa en cada empuje si hay alguien mirando: un
# navegador que sondeó /co2/modulo/ hace poco, o un protocolo corriendo.
_CO2_VIVA_S = 15.0
_co2_vista = {'hasta': 0.0}
_co2_cfg = {'periodo_min': 30.0}     # periodo que usa el bloque de Architect al iniciar la secuencia
# Lo que se acepta del empuje de la Pi. Es nuestra propia red, pero el estado acaba en el
# navegador: se copia campo a campo en vez de reenviar el JSON tal cual.
_CO2_MOD_CAMPOS = ('fase', 'corriendo', 'ciclos', 'modo', 'ppm', 'od', 'valvula',
                   'bombas', 'periodo_min', 'error', 'ultima')


def _co2_viva():
    if time.time() < _co2_vista['hasta']:
        return True
    return any(sysData[m]['Custom']['ON'] == 1 for m in ('M0','M1','M2','M3','M4','M5','M6','M7'))


def _co2_pi_orden(d):
    """Entrega una orden a la Pi y devuelve su respuesta. Lanza si no responde."""
    import urllib.request as _req
    peticion = _req.Request(CO2_PI_URL + '/orden/', data=json.dumps(d).encode('utf-8'), headers={
        'Content-Type': 'application/json',
        'X-Requested-With': 'XMLHttpRequest',
    })
    with _req.urlopen(peticion, timeout=CO2_PI_TIMEOUT) as resp:
        return json.loads(resp.read().decode('utf-8'))


# Ítems de SetOutputOn/SetOutputTarget con los que el bloque «Módulo CO₂» de Architect manda
# órdenes a la Pi. No son parte de sysData: se atienden antes de tocarlo.
_CO2_ITEMS = ('CO2', 'CO2Aire', 'CO2Recirc', 'CO2Valve')

def _co2_item_on(M, item, force):
    if force not in (0, 1):
        return ('', 400)
    if item == 'CO2':
        orden = {'accion': 'detener'} if force == 0 else \
                {'accion': 'arrancar', 'periodo_min': _co2_cfg['periodo_min']}
    elif item == 'CO2Valve':
        orden = {'accion': 'manual', 'valvula': 'cerrada' if force else 'abierta'}
    else:
        orden = {'accion': 'manual', 'bomba': 'aire' if item == 'CO2Aire' else 'recirculacion',
                 'on': bool(force)}
    try:
        _co2_pi_orden(orden)
    except Exception as e:
        print(str(datetime.now()) + ' [NEXUS] CO2 ' + item + ': ' + str(e))
        addTerminal(M, 'CO2: el módulo no respondió a ' + item)
        return ('', 503)
    return ('', 204)


def _co2_guardar(row):
    """Añade una lectura al buffer de la gráfica y al CSV del día."""
    with _co2_lock:
        _co2_buf.append(row)
        path = os.path.join(CO2_DIR, 'co2_' + time.strftime('%Y-%m-%d') + '.csv')
        nuevo = not os.path.exists(path)
        with open(path, 'a', newline='') as f:
            w = csv.writer(f)
            if nuevo:
                w.writerow(['ts', 'ppm', 'temp', 'hum'])
            w.writerow([row['ts'], row['ppm'], row.get('temp', ''), row.get('hum', '')])

@application.route('/co2/', methods=['POST'])
def co2_post():
    try:
        d = request.get_json(silent=True)
        if not isinstance(d, dict):
            return jsonify({'error': 'JSON inválido'}), 400
        row = {}
        for k, (lo, hi) in _CO2_LIMITS.items():
            if k in d:
                v = d[k]
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                    return jsonify({'error': 'valor inválido: ' + k}), 400
                row[k] = v
        if 'ppm' not in row:
            return jsonify({'error': 'falta ppm'}), 400
        row['ts'] = int(time.time())
        _co2_guardar(row)
        return jsonify({'ok': True})
    except Exception:
        return jsonify({'error': 'no se pudo guardar'}), 500

@application.route('/co2/', methods=['GET'])
def co2_get():
    try:
        n = min(max(request.args.get('n', 720, type=int), 1), 1440)
        with _co2_lock:
            serie = list(_co2_buf)[-n:]
        return jsonify({'last': serie[-1] if serie else None, 'series': serie})
    except Exception:
        return jsonify({'error': 'no se pudo leer'}), 500


@application.route('/co2/modulo/', methods=['POST'])
def co2_modulo_post():
    """La Pi empuja aquí su estado cada 5 s. Empuje y no sondeo: con 1 worker y 4 hilos,
    un GET de Nexus a la Pi podría dejar colgado el único worker si la Pi no responde."""
    try:
        d = request.get_json(silent=True)
        if not isinstance(d, dict):
            return jsonify({'error': 'JSON inválido'}), 400
        estado = dict((k, d[k]) for k in _CO2_MOD_CAMPOS if k in d)
        ppm = d.get('ppm')
        if isinstance(ppm, (int, float)) and not isinstance(ppm, bool) \
                and _CO2_LIMITS['ppm'][0] <= ppm <= _CO2_LIMITS['ppm'][1]:
            _co2_guardar({'ts': int(time.time()), 'ppm': ppm})
        with _co2_lock:
            _co2_modulo['ts'] = int(time.time())
            _co2_modulo['estado'] = estado
        return jsonify({'ok': True, 'viva': _co2_viva()})
    except Exception:
        return jsonify({'error': 'no se pudo guardar el estado del módulo'}), 500


@application.route('/co2/modulo/', methods=['GET'])
def co2_modulo_get():
    try:
        with _co2_lock:
            ts, estado = _co2_modulo['ts'], _co2_modulo['estado']
            _co2_vista['hasta'] = time.time() + _CO2_VIVA_S
        return jsonify({'estado': estado,
                        'edad_s': int(time.time()) - ts if ts else None})
    except Exception:
        return jsonify({'error': 'no se pudo leer el estado del módulo'}), 500


@application.route('/co2/orden/', methods=['POST'])
def co2_orden():
    """Reenvía una orden de la interfaz a la Pi. Único camino: el navegador no la alcanza."""
    try:
        d = request.get_json(silent=True)
        if not isinstance(d, dict):
            return jsonify({'error': 'JSON inválido'}), 400
        if len(json.dumps(d).encode('utf-8')) > 4096:
            return jsonify({'error': 'orden demasiado grande'}), 400
        with _co2_lock:
            _co2_vista['hasta'] = time.time() + _CO2_VIVA_S
        return jsonify(_co2_pi_orden(d))
    except Exception as e:
        print(str(datetime.now()) + ' [NEXUS] CO2 orden: ' + str(e))
        return jsonify({'error': 'el módulo de CO2 no responde'}), 503


@application.route('/changeDevice/<M>',methods=['POST'])
def changeDevice(M):
    #Function responsible for changin which device is selected in the UI.
    global sysData
    global sysItems
    M=str(M)
    if sysData[M]['present']==1:
        for Mb in ['M0','M1','M2','M3','M4','M5','M6','M7']:
            sysData[Mb]['UIDevice']=M
        
        sysItems['UIDevice']=M

    return ('', 204)

@application.route('/scanDevices/<which>',methods=['POST'])
def scanDevices(which):
    #Scans to decide which devices are plugged in/on. Does this by trying to communicate with their internal thermometers (if this communication failes, software assumes device is not present)
    global sysData
    which=str(which)
    
    if which=="all":
        for M in ['M0','M1','M2','M3','M4','M5','M6','M7']:
            sysData[M]['present']=1
            I2CCom(M,'ThermometerInternal',1,16,0x05,0,0) #We arbitrarily poll the thermometer to see if anything is plugged in! 
            sysData[M]['DeviceID']=GetID(M)
    else: 
        
        sysData[which]['present']=1
        I2CCom(which,'ThermometerInternal',1,16,0x05,0,0)
        sysData[which]['DeviceID']=GetID(which)

    return ('', 204)


def GetID(M):
    #Gets the CHi.Bio reactor's ID, which is basically just the unique ID of the infrared thermometer.
    global sysData
    M=str(M)
    ID=''
    if sysData[M]['present']==1:
        pt1=str(I2CCom(M,'ThermometerIR',1,0,0x3C,0,1))
        pt2=str(I2CCom(M,'ThermometerIR',1,0,0x3D,0,1))
        pt3=str(I2CCom(M,'ThermometerIR',1,0,0x3E,0,1))
        pt4=str(I2CCom(M,'ThermometerIR',1,0,0x3F,0,1))
        ID = pt1+pt2+pt3+pt4
        
    return ID
    

def addTerminal(M,strIn):
    global sysData
    now=datetime.now()
    entry={'time':now.strftime("%H:%M:%S"),'msg':html.escape(str(strIn))}
    sysData[M]['Terminal']['text'].insert(0,entry)
    if len(sysData[M]['Terminal']['text'])>200:
        sysData[M]['Terminal']['text']=sysData[M]['Terminal']['text'][:200]
    
@application.route("/ClearTerminal/<M>",methods=['POST'])
def clearTerminal(M):
    #Deletes everything from the terminal.
    global sysData
    M=_resolveM(M)
        
    sysData[M]['Terminal']['text']=[]
    addTerminal(M,'Terminal Cleared')
    return ('', 204)   
    


@application.route("/SetFPMeasurement/<item>/<Excite>/<Base>/<Emit1>/<Emit2>/<Gain>", defaults={'M': '0'}, methods=['POST'])
@application.route("/SetFPMeasurement/<item>/<Excite>/<Base>/<Emit1>/<Emit2>/<Gain>/<M>",methods=['POST'])
def SetFPMeasurement(item,Excite,Base,Emit1,Emit2,Gain,M):
    #Sets up the fluorescent protein measurement in terms of gain, and which LED / measurement bands to use.
    FP=str(item)
    Excite=str(Excite)
    Base=str(Base)
    Emit1=str(Emit1)
    Emit2=str(Emit2)
    Gain=str(Gain)
    M=_resolveM(M)
    
    if sysData[M][FP]['ON']==1:
        sysData[M][FP]['ON']=0
        return ('', 204)
    else: 
        sysData[M][FP]['ON']=1
        sysData[M][FP]['LED']=Excite
        sysData[M][FP]['BaseBand']=Base
        sysData[M][FP]['Emit1Band']=Emit1
        sysData[M][FP]['Emit2Band']=Emit2
        sysData[M][FP]['Gain']=Gain
        return ('', 204)  
     

        
    
    

_ALLOWED_OUTPUT_ITEMS = {
    'OD','Thermostat','Stir','Heat','UV','Volume',
    'LEDB','LEDC','LEDD','LEDF','LEDG','LEDH','LEDI','LEDV','LASER650',
    'Pump1','Pump2','Pump3','Pump4','GrowthRate',
}

@application.route("/SetOutputTarget/<item>/<M>/<value>",methods=['POST'])
def SetOutputTarget(M,item, value):
    #General function used to set the output level of a particular item, ensuring it is within an acceptable range.
    global sysData
    item = str(item)
    if item == 'CO2':    # periodo de la secuencia de CO2, en minutos (se usa al iniciarla)
        try:
            _co2_cfg['periodo_min'] = min(720.0, max(1.0, float(value)))
        except ValueError:
            return ('', 400)
        return ('', 204)
    if item not in _ALLOWED_OUTPUT_ITEMS:
        return jsonify({'error': 'Item no permitido'}), 400
    value = float(value)
    M=_resolveM(M)
    print(str(datetime.now()) + " Set item: " + str(item) + " to value " + str(value) + " on " + str(M))
    if (value<sysData[M][item]['min']):
        value=sysData[M][item]['min']
    if (value>sysData[M][item]['max']):
        value=sysData[M][item]['max']
        
    sysData[M][item]['target']=value
    
    if(sysData[M][item]['ON']==1 and not(item=='OD' or item=='Thermostat')): #Checking to see if our item is already running, in which case
        SetOutputOn(M,item,0) #we turn it off and on again to restart at new rate.
        SetOutputOn(M,item,1)
    return ('', 204)    
    


    
_ALLOWED_ON_ITEMS = _ALLOWED_OUTPUT_ITEMS | {'OD','Zigzag','Thermostat','Custom','Light'} | set(_CO2_ITEMS)

@application.route("/SetOutputOn/<item>/<force>/<M>",methods=['POST'])
def SetOutputOn(M,item,force):
    #General function used to switch an output on or off.
    global sysData
    item = str(item)
    if item not in _ALLOWED_ON_ITEMS:
        return jsonify({'error': 'Item no permitido'}), 400
    
    try:
        force = int(force)
    except ValueError:
        return jsonify({'error': 'force inválido'}), 400
    M=_resolveM(M)
    if item in _CO2_ITEMS:
        return _co2_item_on(M, item, force)
    #The first statements are to force it on or off it the command is called in force mode (force implies it sets it to a given state, regardless of what it is currently in)
    if (force==1):
        sysData[M][item]['ON']=1
        SetOutput(M,item)
        return ('', 204)    
    
    elif(force==0):
        sysData[M][item]['ON']=0;
        SetOutput(M,item)
        return ('', 204)    
    
    #Elsewise this is doing a flip operation (i.e. changes to opposite state to that which it is currently in)
    if (sysData[M][item]['ON']==0):
        sysData[M][item]['ON']=1
        SetOutput(M,item)
        return ('', 204)    
    
    else:
        sysData[M][item]['ON']=0;
        SetOutput(M,item)
        return ('', 204)    


def _stirRamp(M,item):
    #Arranque del agitador con pulsos escalonados (~3s de sleeps) para que el
    #motor no se cale al iniciar a baja potencia. Corre en un hilo (ver SetOutput)
    #para no bloquear el worker HTTP durante el ramp (HF-06).
    if (sysData[M][item]['target']*float(sysData[M][item]['ON'])>0):
        setPWM(M,'PWM',sysItems[item],1.0*float(sysData[M][item]['ON']),0) # This line is to just get stirring started briefly.
        time.sleep(1.5)

        if (sysData[M][item]['target']>0.4 and sysData[M][item]['ON']==1):
            setPWM(M,'PWM',sysItems[item],0.5*float(sysData[M][item]['ON']),0) # This line is to just get stirring started briefly.
            time.sleep(0.75)

        if (sysData[M][item]['target']>0.8 and sysData[M][item]['ON']==1):
            setPWM(M,'PWM',sysItems[item],0.7*float(sysData[M][item]['ON']),0) # This line is to just get stirring started briefly.
            time.sleep(0.75)

    setPWM(M,'PWM',sysItems[item],sysData[M][item]['target']*float(sysData[M][item]['ON']),0)


def SetOutput(M,item):
    #Here we actually do the digital communications required to set a given output. This function is called by SetOutputOn above as required.
    global sysData
    global sysItems
    global sysDevices
    M=str(M)
    if sysData[M]['present'] == 0:
        return
    #We go through each different item and set it going as appropriate.
    if(item=='Stir'):
        #Stirring is initiated at a high speed for a couple of seconds to prevent the stir motor from stalling.
        #El ramp hace ~3s de sleeps → se despacha en un hilo daemon para no colgar el worker (HF-06).
        _t=Thread(target=_stirRamp, args=(M,item))
        _t.setDaemon(True)
        _t.start()


    elif item in _SIMPLE_PWM:
        # Q7: Heat/UV/LEDC/D/F/G/H comparten el mismo set-PWM directo (target*ON).
        setPWM(M,'PWM',sysItems[item],sysData[M][item]['target']*float(sysData[M][item]['ON']),0)
    elif (item=='Thermostat'):
        sysDevices[M][item]['thread']=Thread(target = Thermostat, args=(M,item))
        sysDevices[M][item]['thread'].setDaemon(True)
        sysDevices[M][item]['thread'].start();
        
    elif (item=='Pump1' or item=='Pump2' or item=='Pump3' or item=='Pump4'):
        # En modo experimento un target=0 implica bomba apagada (RegulateOD fija targets explícitos).
        # En modo manual NO apagamos: PumpModulation corre a full (pwm_fraction=1.0) cuando target=0,
        # de modo que el botón On siempre actúa aunque no se haya fijado una tasa.
        if (sysData[M]['Experiment']['ON']==1 and sysData[M][item]['target']==0):
            sysData[M][item]['ON']=0
        sysDevices[M][item]['thread']=Thread(target = PumpModulation, args=(M,item))
        
        sysDevices[M][item]['thread'].setDaemon(True)
        sysDevices[M][item]['thread'].start();

    elif (item=='OD'):
        SetOutputOn(M,'Pump1',0)
        SetOutputOn(M,'Pump2',0) #We turn pumps off when we switch OD state
        if (sysData[M]['OD']['ON']==1):
            sysData[M]['Zigzag']['ON']=0
    elif (item=='Zigzag'):
        sysData[M]['Zigzag']['target']=5.0
        sysData[M]['Zigzag']['SwitchPoint']=sysData[M]['Experiment']['cycles']
        if (sysData[M]['Zigzag']['ON']==1):
            sysData[M]['OD']['ON']=0
    
    elif (item=='LEDB' or item == 'LEDI'): #We must handle these differently in case they are simultaneously being used to mix with LEDV
        if (sysData[M]['LEDV']['target']*float(sysData[M]['LEDV']['ON'])>0): #If LEDV is on, we need to make up the difference in these other LEDs.
            # First determine what is the intensity for this LED required to maintain current LEDV level. Note we have alreayd checked that LEDV is on.
            if (item=='LEDB'):
                LEDV_Intensity = sysData[M]['LEDV']['target']*sysData[M]['LEDV']['ScaleFactor'] 
            elif (item == 'LEDI'):
                LEDV_Intensity = sysData[M]['LEDV']['target']
            
            NewIntensity = sysData[M][item]['target']*float(sysData[M][item]['ON']) + LEDV_Intensity #Add on whatever extra intensity is required to maintain LEDV level.
            if (NewIntensity>1.0):
                NewIntensity=1.0
                
            setPWM(M,'PWM',sysItems[item],NewIntensity,0)

        else:
            setPWM(M,'PWM',sysItems[item],sysData[M][item]['target']*float(sysData[M][item]['ON']),0)
    elif (item=='LEDV'): #This is the virtual white LED which is made by combinng LEDB and LEDI
        LEDB_Intensity = sysData[M]['LEDV']['target']*float(sysData[M]['LEDV']['ON'])*sysData[M]['LEDV']['ScaleFactor'] #This is the intensity of the blue we want mixed into our white light
        LEDB_Intensity = LEDB_Intensity + sysData[M]['LEDB']['target']*float(sysData[M]['LEDB']['ON']) #This adds the intensity of the blue we already have on

        LEDI_Intensity = sysData[M]['LEDV']['target']*float(sysData[M]['LEDV']['ON']) #This is the intensity of the Lime, similar to above.
        LEDI_Intensity = LEDI_Intensity + sysData[M]['LEDI']['target']*float(sysData[M]['LEDI']['ON']) 

        if (LEDB_Intensity>1.0): #If we are exceeding the maximum intensity, we are going to force a saturation.
            LEDB_Intensity=1.0
        if (LEDI_Intensity>1.0):
            LEDI_Intensity=1.0

        setPWM(M,'PWM',sysItems['LEDB'],LEDB_Intensity,0)
        setPWM(M,'PWM',sysItems['LEDI'],LEDI_Intensity,0)
        
    elif(item == 'LASER650'): #This is if we are setting the Laser
        
        value=sysData[M][item]['target']*float(sysData[M][item]['ON']) 
        if (value==0):
            value=0
        else:
            value=(value+0.00)/1.00
            sf=0.303 #This factor is scaling down the maximum voltage being fed to the laser, preventing its photodiode current (and hence optical power) being too large.
            value=value*sf
        binaryValue=bin(int(value*4095.9)) #Bit of a dodgy method for ensuring we get an integer in [0,4095]
        toWrite=str(binaryValue[2:].zfill(16))
        toWrite1=int(toWrite[0:8],2)
        toWrite2=int(toWrite[8:16],2)
        I2CCom(M,'DAC',0,8,toWrite1,toWrite2,0)
       
        
        
    
    
        
  
_pump_locks = {}

def _pump_lock(M,item):
    return _pump_locks.setdefault((M,item), Lock())

def _pump_write(M,item,currentThread,f1,f2):
    #Escribe In1/In2 de la bomba SOLO si este hilo sigue siendo el vigente, y de forma serializada por bomba.
    #Un hilo viejo (sustituido por SetOutputTarget/Direction, que hacen OFF+ON) devuelve False sin tocar el hardware:
    #antes podía escribir un PWM viejo o apagar la bomba que el hilo nuevo acababa de encender.
    with _pump_lock(M,item):
        if currentThread != sysDevices[M][item]['threadCount']:
            return False
        #Primero el canal que baja: al invertir el sentido In1 e In2 no quedan activos a la vez.
        for ch,f in sorted(((sysItems[item]['In1'],f1),(sysItems[item]['In2'],f2)), key=lambda p: p[1]):
            setPWM(M,'Pumps',ch,f,0)
        return True

def PumpModulation(M,item):
    #Responsible for turning pumps on/off. In manual mode (no experiment running) pumps run
    #continuously at full power until turned off. In experiment mode, a duty cycle is used to
    #achieve fractional flow rates over each ~1 minute experiment cycle.
    global sysData
    global sysItems
    global sysDevices

    with _pump_lock(M,item): #El incremento debe ser atómico: dos hilos no pueden recibir el mismo índice.
        sysDevices[M][item]['threadCount']=sysDevices[M][item]['threadCount']+1 #Index of the particular thread running.
        currentThread=sysDevices[M][item]['threadCount']

    # Always start by turning off to ensure a clean state. Si otro hilo ya nos sustituyó, salimos sin tocar nada.
    if not _pump_write(M,item,currentThread,0.0,0.0):
        return

    if (sysData[M][item]['ON']==0):
        return

    # ── MODO MANUAL: sin experimento corriendo, la bomba corre continua ──
    if sysData[M]['Experiment']['ON'] == 0:
        # Compensación de zona muerta: mapeo lineal [0,1] → [PUMP_DZ, 1.0].
        # target=0 → bomba apagada. target>0 recibe mínimo PUMP_DZ de PWM para vencer inercia.
        PUMP_DZ = 0.6
        raw_fraction = max(0.0, min(1.0, abs(sysData[M][item]['target'])))
        if raw_fraction <= 0.0:
            pwm_fraction = 0.0
        else:
            pwm_fraction = PUMP_DZ + raw_fraction * (1.0 - PUMP_DZ)

        if sysData[M][item]['target'] >= 0:
            _pump_write(M,item,currentThread,pwm_fraction,0.0)
        else:
            _pump_write(M,item,currentThread,0.0,pwm_fraction)
        # Esperar hasta que el usuario la apague, cambie target (SetOutputTarget reinicia el thread) o inicie experimento
        while (sysData[M][item]['ON']==1 and
               sysDevices[M][item]['threadCount']==currentThread and
               sysData[M]['Experiment']['ON']==0):
            time.sleep(0.1)
        # Apagar al salir del modo manual (no-op si otro hilo ya tomó el control de la bomba)
        _pump_write(M,item,currentThread,0.0,0.0)
        # Si el experimento acaba de iniciarse, retomar con duty cycle en nuevo thread
        if (sysData[M][item]['ON']==1 and sysDevices[M][item]['threadCount']==currentThread):
            sysDevices[M][item]['thread']=Thread(target = PumpModulation, args=(M,item))
            sysDevices[M][item]['thread'].setDaemon(True)
            sysDevices[M][item]['thread'].start()
        return

    # ── MODO EXPERIMENTO: duty cycle atado al ciclo del experimento ──
    Time1=datetime.now()
    cycletime=sysData[M]['Experiment']['cycleTime']*1.05 #Marginally longer than experiment cycle time.

    Ontime=cycletime*abs(sysData[M][item]['target'])

    if (Ontime > 0 and sysData[M][item]['target']>0): #Forward direction
        _pump_write(M,item,currentThread,1.0*float(sysData[M][item]['ON']),0.0)
    elif (Ontime > 0 and sysData[M][item]['target']<0): #Reverse direction
        _pump_write(M,item,currentThread,0.0,1.0*float(sysData[M][item]['ON']))

    if Ontime > 0:
        time.sleep(Ontime)

    if(abs(sysData[M][item]['target'])!=1): #Turn off at end of Ontime (dos veces: las bombas no tienen read-back)
        _pump_write(M,item,currentThread,0.0,0.0)
        _pump_write(M,item,currentThread,0.0,0.0)
    
    Time2=datetime.now()
    elapsedTime=Time2-Time1
    elapsedTimeSeconds=round(elapsedTime.total_seconds(),2)
    Offtime=cycletime-elapsedTimeSeconds
    if (Offtime>0.0):
        time.sleep(Offtime)   
    
    if (sysData[M][item]['ON']==1 and sysDevices[M][item]['threadCount']==currentThread): #Restart cycle thread
        sysDevices[M][item]['thread']=Thread(target = PumpModulation, args=(M,item))
        sysDevices[M][item]['thread'].setDaemon(True)
        sysDevices[M][item]['thread'].start()
    
        





def Thermostat(M,item):
    #Function that implements thermostat temperature control using MPC algorithm.
    global sysData
    global sysItems
    global sysDevices
    try:
        ON=sysData[M][item]['ON']
        sysDevices[M][item]['threadCount']=(sysDevices[M][item]['threadCount']+1)%100
        currentThread=sysDevices[M][item]['threadCount']

        if (ON==0):
            SetOutputOn(M,'Heat',0)
            return

        MeasureTemp(M,'IR') #Measures temperature - note that this may be happening DURING stirring.

        CurrentTemp=sysData[M]['ThermometerIR']['current']
        TargetTemp=sysData[M]['Thermostat']['target']
        LastTemp=sysData[M]['Thermostat']['last']

        #MPC Controller Component
        MediaTemp=sysData[M]['ThermometerExternal']['current']
        MPC=0
        if (MediaTemp>0.0):
            Tdiff=CurrentTemp-MediaTemp
            Pumping=sysData[M]['Pump1']['target']*float(sysData[M]['Pump1']['ON'])*float(sysData[M]['OD']['ON'])
            Gain=2.5
            MPC=Gain*Tdiff*Pumping


        #PI Controller Component
        e=TargetTemp-CurrentTemp
        dt=sysData[M]['Thermostat']['cycleTime']
        I=sysData[M]['Thermostat']['Integral']
        if (abs(e)<2.0):
            I=I+0.0005*dt*e
            P=0.25*e
        else:
            P=0.5*e;

        if (abs(TargetTemp-LastTemp)>2.0): #This resets integrator if we make a big jump in set point.
            I=0.0
        elif(I<0.0):
            I=0.0
        elif (I>1.0):
            I=1.0

        sysData[M]['Thermostat']['Integral']=I

        U=P+I+MPC

        if(U>1.0):
            U=1.0
            sysData[M]['Heat']['target']=U
            sysData[M]['Heat']['ON']=1
        elif(U<0):  
            U=0
            sysData[M]['Heat']['target']=U
            sysData[M]['Heat']['ON']=0
        else:
            sysData[M]['Heat']['target']=U
            sysData[M]['Heat']['ON']=1

        sysData[M]['Thermostat']['last']=sysData[M]['Thermostat']['target']

        SetOutput(M,'Heat')

        time.sleep(dt)  


        if (sysData[M][item]['ON']==1 and sysDevices[M][item]['threadCount']==currentThread):
            sysDevices[M][item]['thread']=Thread(target = Thermostat, args=(M,item))
            sysDevices[M][item]['thread'].setDaemon(True)
            sysDevices[M][item]['thread'].start();
        else:
            sysData[M]['Heat']['ON']=0
            sysData[M]['Heat']['target']=0
            SetOutput(M,'Heat')
    except Exception as e:
        err = '[NEXUS] ERROR Thermostat, apagando calefactor: ' + str(e)
        addTerminal(M, err)
        print(str(datetime.now()) + ' ' + err)
        sysData[M]['Thermostat']['ON'] = 0
        sysData[M]['Heat']['ON'] = 0
        sysData[M]['Heat']['target'] = 0
        SetOutput(M, 'Heat')


_ALLOWED_PUMPS = {'Pump1','Pump2','Pump3','Pump4'}

@application.route("/Direction/<item>/<M>",methods=['POST'])
def direction(M,item):
    global sysData
    item = str(item)
    if item not in _ALLOWED_PUMPS:
        return jsonify({'error': 'Item no permitido'}), 400
    M=_resolveM(M)
    sysData[M][item]['direction']=-1.0*sysData[M][item]['direction']
    if sysData[M][item]['target']!=0.0:
        sysData[M][item]['target']=-1.0*sysData[M][item]['target']
    if sysData[M][item]['ON']==1:
        SetOutputOn(M,item,0)
        SetOutputOn(M,item,1)
    return ('', 204)
    

    
def AS7341Read(M,Gain,ISteps,reset):
    #Responsible for reading data from the spectrometer.
    global sysItems
    global sysData
    reset=int(reset)
    ISteps=int(ISteps)
    if ISteps>255:
        ISteps=255 #255 steps is approx 0.71 seconds.
    elif (ISteps<0):
        ISteps=0
    if Gain>10:
        Gain=10 #512x
    elif (Gain<0):
        Gain=0 #0.5x

    I2CCom(M,'AS7341',0,8,int(0xA9),int(0x04),0) #This sets us into BANK mode 0, for accesing registers 0x80+. The 4 means we have WTIMEx16
    if (reset==1):
        I2CCom(M,'AS7341',0,8,int(0x80),int(0x00),0) #Turns power down
        time.sleep(0.01)
        I2CCom(M,'AS7341',0,8,int(0x80),int(0x01),0) #Turns power on with spectral measurement disabled
    else:
        I2CCom(M,'AS7341',0,8,int(0x80),int(0x01),0)  #Turns power on with spectral measurement disabled

    I2CCom(M,'AS7341',0,8,int(0xAF),int(0x10),0) #Tells it we are going to now write SMUX configuration to RAM
    
    
    #I2CCom(M,'AS7341',0,100,int(0x00),int(0x00),0) #Forces AS7341SMUX to run since length is 100.
    AS7341SMUX(M,'AS7341',0,0)
    
    I2CCom(M,'AS7341',0,8,int(0x80),int(0x11),0)  #Runs SMUX command (i.e. cofigures SMUX with data from ram)
    time.sleep(0.001)
    I2CCom(M,'AS7341',0,8,int(0x81),ISteps,0)  #Sets number of integration steps of length 2.78ms Max ISteps is 255
    I2CCom(M,'AS7341',0,8,int(0x83),0xFF,0)  #Sets maxinum wait time of 0.7mS (multiplex by 16 due to WLONG)
    I2CCom(M,'AS7341',0,8,int(0xAA),Gain,0)  #Sets gain on ADCs. Maximum value of Gain is 10 and can take values from 0 to 10.
    #I2CCom(M,'AS7341',0,8,int(0xA9),int(0x14),0) #This sets us into BANK mode 1, for accessing 0x60 to 0x74. The 4 means we have WTIMEx16
    #I2CCom(M,'AS7341',0,8,int(0x70),int(0x00),0)  #Sets integration mode SPM (normal mode)
    #Above is default of 0x70!
    I2CCom(M,'AS7341',0,8,int(0x80),int(0x0B),0)  #Starts spectral measurement, with WEN (wait between measurements feature) enabled.
    time.sleep((ISteps+1)*0.0028 + 0.2) #Wait whilst integration is done and results are processed. 
    
    ASTATUS=int(I2CCom(M,'AS7341',1,8,0x94,0x00,0)) #Get measurement status, including saturation details.
    C0_L=int(I2CCom(M,'AS7341',1,8,0x95,0x00,0))
    C0_H=int(I2CCom(M,'AS7341',1,8,0x96,0x00,0))
    C1_L=int(I2CCom(M,'AS7341',1,8,0x97,0x00,0))
    C1_H=int(I2CCom(M,'AS7341',1,8,0x98,0x00,0))
    C2_L=int(I2CCom(M,'AS7341',1,8,0x99,0x00,0))
    C2_H=int(I2CCom(M,'AS7341',1,8,0x9A,0x00,0))
    C3_L=int(I2CCom(M,'AS7341',1,8,0x9B,0x00,0))
    C3_H=int(I2CCom(M,'AS7341',1,8,0x9C,0x00,0))
    C4_L=int(I2CCom(M,'AS7341',1,8,0x9D,0x00,0))
    C4_H=int(I2CCom(M,'AS7341',1,8,0x9E,0x00,0))
    C5_L=int(I2CCom(M,'AS7341',1,8,0x9F,0x00,0))
    C5_H=int(I2CCom(M,'AS7341',1,8,0xA0,0x00,0))

    I2CCom(M,'AS7341',0,8,int(0x80),int(0x01),0)  #Stops spectral measurement, leaves power on.

    #Status2=int(I2CCom(M,'AS7341',1,8,0xA3,0x00,0)) #Reads system status at end of spectral measursement. 
    #print(str(ASTATUS))
    #print(str(Status2))

    sysData[M]['AS7341']['current']['ADC0']=int(bin(C0_H)[2:].zfill(8)+bin(C0_L)[2:].zfill(8),2)
    sysData[M]['AS7341']['current']['ADC1']=int(bin(C1_H)[2:].zfill(8)+bin(C1_L)[2:].zfill(8),2)
    sysData[M]['AS7341']['current']['ADC2']=int(bin(C2_H)[2:].zfill(8)+bin(C2_L)[2:].zfill(8),2)
    sysData[M]['AS7341']['current']['ADC3']=int(bin(C3_H)[2:].zfill(8)+bin(C3_L)[2:].zfill(8),2)
    sysData[M]['AS7341']['current']['ADC4']=int(bin(C4_H)[2:].zfill(8)+bin(C4_L)[2:].zfill(8),2)
    sysData[M]['AS7341']['current']['ADC5']=int(bin(C5_H)[2:].zfill(8)+bin(C5_L)[2:].zfill(8),2)
    
    
    if (sysData[M]['AS7341']['current']['ADC0']==65535 or sysData[M]['AS7341']['current']['ADC1']==65535 or sysData[M]['AS7341']['current']['ADC2']==65535 or sysData[M]['AS7341']['current']['ADC3']==65535 or sysData[M]['AS7341']['current']['ADC4']==65535 or sysData[M]['AS7341']['current']['ADC5']==65535 ):
        print(str(datetime.now()) + ' Spectrometer measurement was saturated on device ' + str(M)) #Not sure if this saturation check above actually works correctly...
    return 0
        

def AS7341SMUX(M,device,data1,data2):
    #Sets up the ADC multiplexer on the spectrometer, this is responsible for connecting photodiodes to amplifier/adc circuits within the device. 
    #The spectrometer has only got 6 ADCs but >6 photodiodes channels, hence you need to select a subset of photodiodes to measure with each shot. The relative gain does change slightly (1-2%) between ADCs.
    global sysItems
    global sysData
    global sysDevices
    M=str(M)
    Addresses=['0x00','0x01','0x02','0x03','0x04','0x05','0x06','0x07','0x08','0x0A','0x0B','0x0C','0x0D','0x0E','0x0F','0x10','0x11','0x12']
    for a in Addresses:
        A=sysItems['AS7341'][a]['A']
        B=sysItems['AS7341'][a]['B']
        if (A!='U'):
            As=sysData[M]['AS7341']['channels'][A]
        else:
            As=0
        if (B!='U'):
            Bs=sysData[M]['AS7341']['channels'][B]
        else:
            Bs=0
        Ab=str(bin(As))[2:].zfill(4)
        Bb=str(bin(Bs))[2:].zfill(4)
        C=Ab+Bb
        #time.sleep(0.001) #Added this to remove errors where beaglebone crashed!
        I2CCom(M,'AS7341',0,8,int(a,16),int(C,2),0) #Tells it we are going to now write SMUX configuration to RAM
        #sysDevices[M][device]['device'].write8(int(a,16),int(C,2))


@application.route("/GetSpectrum/<Gain>/<M>",methods=['POST'])
@_needs_present
def GetSpectrum(M,Gain):
    #Measures entire spectrum, i.e. every different photodiode, which requires 2 measurement shots.
    try:
        Gain = int(Gain[1:]) if (Gain and Gain[0] == 'x') else int(Gain)
    except (ValueError, IndexError):
        return jsonify({'error': 'Gain format invalid, expected xN (e.g. x4)'}), 400
    global sysData
    global sysItems
    M=_resolveM(M)
    out=GetLight(M,['nm410','nm440','nm470','nm510','nm550','nm583'],Gain,255)
    out2=GetLight(M,['nm620', 'nm670','CLEAR','NIR','DARK'],Gain,255)
    sysData[M]['AS7341']['spectrum']['nm410']=out[0]
    sysData[M]['AS7341']['spectrum']['nm440']=out[1]
    sysData[M]['AS7341']['spectrum']['nm470']=out[2]
    sysData[M]['AS7341']['spectrum']['nm510']=out[3]
    sysData[M]['AS7341']['spectrum']['nm550']=out[4]
    sysData[M]['AS7341']['spectrum']['nm583']=out[5]
    sysData[M]['AS7341']['spectrum']['nm620']=out2[0]
    sysData[M]['AS7341']['spectrum']['nm670']=out2[1]
    sysData[M]['AS7341']['spectrum']['CLEAR']=out2[2]
    sysData[M]['AS7341']['spectrum']['NIR']=out2[3]
    
        
    return ('', 204)   
    


        
    
def GetLight(M,wavelengths,Gain,ISteps):
    #Runs spectrometer measurement and puts data into appropriate structure.
    global sysData
    M=str(M)
    channels=['nm410','nm440','nm470','nm510','nm550','nm583','nm620', 'nm670','CLEAR','NIR','DARK','ExtGPIO', 'ExtINT' , 'FLICKER']
    for channel in channels:
        sysData[M]['AS7341']['channels'][channel]=0 #First we set all measurement ADC indexes to zero.
    index=1;
    for wavelength in wavelengths:
        if wavelength != "OFF":
            sysData[M]['AS7341']['channels'][wavelength]=index #Now assign ADCs to each of the channel where needed. 
        index=index+1

    success=0
    while success<2:
        try:
            AS7341Read(M,Gain,ISteps,success) 
            success=2
        except Exception:
            print(str(datetime.now()) + 'AS7341 measurement failed on ' + str(M))
            success=success+1
            if success==2:
                print(str(datetime.now()) + 'AS7341 measurement failed twice on ' + str(M) + ', setting unity values')
                sysData[M]['AS7341']['current']['ADC0']=1
                DACS=['ADC1', 'ADC2', 'ADC3', 'ADC4', 'ADC5']
                for DAC in DACS:
                    sysData[M]['AS7341']['current'][DAC]=0

    output=[0.0,0.0,0.0,0.0,0.0,0.0]
    index=0
    DACS=['ADC0', 'ADC1', 'ADC2', 'ADC3', 'ADC4', 'ADC5']
    for wavelength in wavelengths:
        if wavelength != "OFF":
            output[index]=sysData[M]['AS7341']['current'][DACS[index]]
        index=index+1

    return output


def GetTransmission(M,item,wavelengths,Gain,ISteps):
    #Gets light transmission through sample by turning on light, measuring, turning off light.
    global sysData
    M=str(M)
    SetOutputOn(M,item,1)
    output=GetLight(M,wavelengths,Gain,ISteps)
    SetOutputOn(M,item,0)
    return output




@application.route("/SetCustom/<Program>/<Status>", defaults={'M': '0'}, methods=['POST'])
@application.route("/SetCustom/<Program>/<Status>/<M>",methods=['POST'])
def SetCustom(Program,Status,M):
    #Turns a custom program on/off.

    global sysData
    M=_resolveM(M)
    item="Custom"
    if sysData[M][item]['ON']==1:
        sysData[M][item]['ON']=0
    else:
        sysData[M][item]['Program']=str(Program)
        sysData[M][item]['Status']=float(Status)
        sysData[M][item]['ON']=1
        sysData[M][item]['param1']=0.0 #Thus parameters get reset each time you restart your program.
        sysData[M][item]['param2']=0.0
        sysData[M][item]['param3']=0.0
    return('',204)
		
        
def CustomProgram(M):
    global sysData
    M = str(M)
    program = sysData[M]['Custom']['Program']

    # ── 1. PROTOCOLO NEXUS (protocolo.py en disco) ──────────────────
    # Si existe protocolo.py, lo ejecutamos con prioridad sobre los programas locales
    proto_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'protocolo.py')
    if os.path.exists(proto_path):
        try:
            with open(proto_path, 'r', encoding='utf-8') as f:
                code = f.read().strip()
            if code:
                _nexus_exec(M, code, program)
                return
        except Exception as e:
            err = '[NEXUS] Error leyendo protocolo.py: ' + str(e)
            addTerminal(M, err)
            print(str(datetime.now()) + ' ' + err)

    # ── 2. PROGRAMAS LOCALES (FALLBACK) ─────────────────────────────
    # Si no hay nada en la nube, el reactor funciona de forma tradicional
    
    fname = 'InputParameters_' + str(M) + '.csv'
    Params = [0, 0, 0, 0]
    try:
        with open(fname, 'r') as f:
            reader = csv.reader(f)
            listin = list(reader)
        Params = listin[0]
    except Exception as e:
        print(str(datetime.now()) + ' Failed to read ' + fname + ': ' + str(e))

    addTerminal(M, 'Running Program = ' + str(program) + ' on device ' + str(M))

    if (program == "C1"):
        # Lógica original de Optogenética
        integral = 0.0
        green = 0.0
        red = 0.0
        GFPNow = sysData[M].get('FP1', {}).get('Emit1', 0.0)
        GFPTarget = sysData[M]['Custom']['Status']
        error = GFPTarget - GFPNow
        if error > 0.0075:
            green = 1.0
            red = 0.0
            sysData[M]['Custom']['param3'] = 0.0 
        elif error < -0.0075:
            green = 0.0
            red = 1.0
            sysData[M]['Custom']['param3'] = 0.0
        else:
            red = 1.0
            balance = float(Params[0])
            KI = float(Params[1])
            KP = float(Params[2])
            integral = sysData[M]['Custom']['param3'] + error * KI
            green = balance + KP * error + integral
            sysData[M]['Custom']['param3'] = integral
        
        GreenThread = Thread(target=CustomLEDCycle, args=(M, 'LEDD', green))
        GreenThread.setDaemon(True)
        GreenThread.start()
        RedThread = Thread(target=CustomLEDCycle, args=(M, 'LEDF', red))
        RedThread.setDaemon(True)
        RedThread.start()
        sysData[M]['Custom']['param1'] = green
        sysData[M]['Custom']['param2'] = red

    elif (program == "C2"):
        # Lógica original UV Control
        GrowthRate = sysData[M]['GrowthRate']['current']
        GrowthTarget = sysData[M]['Custom']['Status']
        error = GrowthTarget - GrowthRate
        KP = float(Params[0])
        KI = float(Params[1])
        integral = sysData[M]['Custom']['param2'] + error * KI
        if integral > 0: integral = 0.0
        sysData[M]['Custom']['param2'] = integral
        UV = -1.0 * (KP * error + integral)
        sysData[M]['Custom']['param1'] = UV
        SetOutputTarget(M, 'UV', UV)
        SetOutputOn(M, 'UV', 1)

    elif (program == "C3"):
        # Lógica original UV Control Mk2
        integral = sysData[M]['Custom']['param2']
        integral2 = sysData[M]['Custom']['param3']
        GrowthRate = sysData[M]['GrowthRate']['current']
        GrowthTarget = sysData[M]['Custom']['Status']
        error = GrowthTarget - GrowthRate
        KP = float(Params[0])
        KI = float(Params[1])
        KI2 = float(Params[2])
        integral = sysData[M]['Custom']['param2'] + error * KI
        if integral > 0: integral = 0.0
        if abs(error) < 0.3:
            integral2 = sysData[M]['Custom']['param3'] + error * KI2
        if integral2 > 0: integral2 = 0.0
        sysData[M]['Custom']['param2'] = integral
        sysData[M]['Custom']['param3'] = integral2
        UV = -1.0 * (KP * error + integral + integral2)
        m = 50.0
        UV = (1.0 / m) * (math.exp(m * UV) - 1.0)
        sysData[M]['Custom']['param1'] = UV
        SetOutputTarget(M, 'UV', UV)
        SetOutputOn(M, 'UV', 1)

    elif (program == "C4"):
        rategain = float(Params[0])
        timept = sysData[M]['Custom']['Status']
        UV = 0.001 * math.exp(timept * rategain)
        sysData[M]['Custom']['param1'] = UV
        SetOutputTarget(M, 'UV', UV)
        SetOutputOn(M, 'UV', 1)
        sysData[M]['Custom']['Status'] = timept + 1

    elif (program == "C5" or program == "C6"):
        # Programas de dosificación UV (Dosing)
        timept = int(sysData[M]['Custom']['Status'])
        sysData[M]['Custom']['Status'] = timept + 1
        Pump2Ontime = sysData[M]['Experiment']['cycleTime'] * 1.05 * abs(sysData[M]['Pump2']['target']) * sysData[M]['Pump2']['ON'] + 0.5
        time.sleep(Pump2Ontime)
        timelength = 300
        if (timept % timelength == 2):
            iters = (timept // timelength)
            if program == "C6" and iters > 3: iters = 3
            Dose0 = float(Params[0])
            Dose = Dose0 * (2.0 ** float(iters))
            if (Dose < 30.0):
                SetOutputTarget(M, 'UV', Dose / 30.0)
                Dose = 30.0
            else:
                SetOutputTarget(M, 'UV', 1.0)
            SetOutputOn(M, 'UV', 1)
            time.sleep(Dose)
            SetOutputOn(M, 'UV', 0)

    elif (program == "C7"):
        # Controlador PI de tasa de crecimiento via Bomba1 (dilución con medio fresco)
        GrowthRate = sysData[M]['GrowthRate']['current']
        GrowthTarget = sysData[M]['Custom']['Status']
        error = GrowthTarget - GrowthRate
        KP = 1.0
        KI = 0.05
        integral = sysData[M]['Custom']['param2'] + error * KI
        if integral < 0:
            integral = 0.0
        sysData[M]['Custom']['param2'] = integral
        Pump1 = KP * error + integral
        if Pump1 < 0.0:
            Pump1 = 0.0
        if Pump1 > 1.0:
            Pump1 = 1.0
        sysData[M]['Custom']['param1'] = Pump1
        SetOutputTarget(M, 'Pump1', Pump1)
        SetOutputOn(M, 'Pump1', 1)

    elif (program == "C8"):
        # Lógica de respaldo para C8 (User Slot)
        current_status = sysData[M]['Custom']['Status']
        if current_status == 0.0:
            addTerminal(M, 'MODO LOCAL C8 ACTIVO')
            sysData[M]['Custom']['Status'] = 1.0
    
    return

def CustomLEDCycle(M,LED,Value):
    #This function cycles LEDs for a fraction of 30 seconds during an experiment.
    global sysData
    M=str(M)
    if (Value>1.0):
        Value=1.0
        
    if (Value>0.0):
        SetOutputOn(M,LED,1)
        time.sleep(Value*30.0)#Sleep whatever fraction of 30 seconds we are interested in
        SetOutputOn(M,LED,0)
        
    return

        

@application.route("/SetLightActuation/<Excite>",methods=['POST'])
def SetLightActuation(Excite):
    #Basic function used to set which LED is used for optogenetics.
    global sysData
    M=sysItems['UIDevice']
    item="Light"
    if sysData[M][item]['ON']==1:
        sysData[M][item]['ON']=0
        SetOutputOn(M,sysData[M][item]['Excite'],0) #In case the current LED is on we need to make sure it turns off
        return ('', 204)
    else:
        sysData[M][item]['Excite']=str(Excite)
        sysData[M][item]['ON']=1
        return('',204)
        
        
        
def LightActuation(M,toggle):
    #Another optogenetic function, turning LEDs on/off during experiment as appropriate.
    global sysData
    M=str(M)
    toggle=int(toggle)
    LEDChoice=sysData[M]['Light']['Excite']
    if (toggle==1 and sysData[M]['Light']['ON']==1):
        SetOutputOn(M,LEDChoice,1)
    else:
        SetOutputOn(M,LEDChoice,0)
    return 0


@application.route("/CharacteriseDevice/<M>/<Program>",methods=['POST'])     
@_needs_present
def CharacteriseDevice(M,Program):
    # THis umbrella function is used to run the actual characteriseation function in a thread to prevent GUnicorn worker timeout.
    Program=str(Program)
    if (Program=='C1'):
        cthread=Thread(target = CharacteriseDevice2, args=(M,))
        cthread.setDaemon(True)
        cthread.start()
    
    return('',204)
        
        
        
def CharacteriseDevice2(M):
    global sysData
    global sysItems
    print('In1')
    M=_resolveM(M)
        
    result= { 'LEDB' : {'nm410' : [],'nm440' : [],'nm470' : [],'nm510' : [],'nm550' : [],'nm583' : [],'nm620' : [],'nm670' : [],'CLEAR' : []},
        'LEDC' : {'nm410' : [],'nm440' : [],'nm470' : [],'nm510' : [],'nm550' : [],'nm583' : [],'nm620' : [],'nm670' : [],'CLEAR' : []},
        'LEDD' : {'nm410' : [],'nm440' : [],'nm470' : [],'nm510' : [],'nm550' : [],'nm583' : [],'nm620' : [],'nm670' : [],'CLEAR' : []},
        'LEDF' : {'nm410' : [],'nm440' : [],'nm470' : [],'nm510' : [],'nm550' : [],'nm583' : [],'nm620' : [],'nm670' : [],'CLEAR' : []},
        'LEDG' : {'nm410' : [],'nm440' : [],'nm470' : [],'nm510' : [],'nm550' : [],'nm583' : [],'nm620' : [],'nm670' : [],'CLEAR' : []},
        'LASER650' : {'nm410' : [],'nm440' : [],'nm470' : [],'nm510' : [],'nm550' : [],'nm583' : [],'nm620' : [],'nm670' : [],'CLEAR' : []},
        }
        
        
    print('Got in!')   
    bands=['nm410' ,'nm440','nm470','nm510','nm550','nm583','nm620','nm670','CLEAR']    
    powerlevels=[0,0.01,0.02,0.03,0.04,0.05,0.06,0.07,0.08,0.09,0.1,0.2,0.3,0.4,0.5,0.6,0.7,0.8,0.9,1.0]
    items= ['LEDB','LEDC','LEDD','LEDF','LEDG','LASER650']
    gains=['x4','x4','x4','x4','x4','x1']
    gi=-1
    for item in items:
        gi=gi+1
        for power in powerlevels:
            SetOutputTarget(M,item,power)
            SetOutputOn(M,item,1)
            GetSpectrum(M,gains[gi])
            SetOutputOn(M,item,0)
            print(item + ' ' + str(power))
            for band in bands:
                result[item][band].append(int(sysData[M]['AS7341']['spectrum'][band]))
            addTerminal(M,'Measured Item = ' + str(item) + ' at power ' + str(power))
            time.sleep(0.05)
                
    
    filename = 'characterisation_data_' + M + '.txt'
    with open(filename,'w') as f:
        json.dump(result, f)
    return

  
        
        

def I2CCom(M,device,rw,hl,data1,data2,SMBUSFLAG):
    #Function used to manage I2C bus communications for ALL devices.
    M=str(M) #Turbidostat to write to
    device=str(device) #Name of device to be written to
    rw=int(rw) #1 if read, 0 if write
    hl=int(hl) #8 or 16
    SMBUSFLAG=int(SMBUSFLAG) # If this flag is set to 1 it means we are communuicating with an SMBUs device.
    data1=int(data1) #First data/register 
    if hl<20:
        data2=int(data2) #First data/register 
    global sysItems
    global sysData
    
    global sysDevices
    if(sysData[M]['present']==0): #Something stupid has happened in software if this is the case!
        print(str(datetime.now()) + ' Trying to communicate with absent device - bug in software!. Disabling hardware and software!')
        sysItems['Watchdog']['ON']=0 #Basically this will crash all the electronics and the software. 
        out=0
        tries=-1
        os._exit(4)
    
    #cID=str(M)+str(device)+'d'+str(data1)+'d'+str(data2)  # This is an ID string for the communication that we are trying to send - not used at present
    #Any time a thread gets to this point it will wait until the lock is free. Then, only one thread at a time will advance. 
    lock.acquire()

    
    #We now connect the multiplexer to the appropriate device to allow digital communications.
    tries=0
    while(tries!=-1):
        try:
            sysItems['Multiplexer']['device'].write8(int(0x00),int(sysItems['Multiplexer'][M],2)) #We have established connection to correct device. 
            check=(sysItems['Multiplexer']['device'].readRaw8()) #We check that the Multiplexer is indeed connected to the correct channel.
            if(check==int(sysItems['Multiplexer'][M],2)):
                tries=-1
            else:
                tries=tries+1
                time.sleep(0.02)
                print(str(datetime.now()) + ' Multiplexer didnt switch ' + str(tries) + " times on " + str(M))
        except Exception: #If there is an error in the above.
            tries=tries+1
            time.sleep(0.02)
            print(str(datetime.now()) + ' Failed Multiplexer Comms ' + str(tries) + " times")
            if (tries>2):
                try:
                    sysItems['Multiplexer']['device'].write8(int(0x00),int(0x00)) #Disconnect multiplexer.
                    print(str(datetime.now()) + 'Disconnected multiplexer on ' + str(M) + ', trying to connect again.')
                except Exception:
                    print(str(datetime.now()) + 'Failed to recover multiplexer on device ' + str(M))
            if (tries==5 or tries==10 or tries==15):
                toggleWatchdog()  #Flip the watchdog pin to ensure it is working.
                GPIO.output('P8_15', GPIO.LOW) #Flip the Multiplexer RESET pin. Note this reset function works on Control Board V1.2 and later.
                time.sleep(0.1)
                GPIO.output('P8_15', GPIO.HIGH)
                time.sleep(0.1)
                print(str(datetime.now()) + 'Did multiplexer hard-reset on ' + str(M))
                
        if tries>20: #If it has failed a number of times then likely something is seriously wrong, so we crash the software.
            sysItems['Watchdog']['ON']=0 #Basically this will crash all the electronics and the software. 
            out=0
            print(str(datetime.now()) + 'Failed to communicate to Multiplexer 20 times. Disabling hardware and software!')
            tries=-1
            os._exit(4)
    
    

    
    time.sleep(0.0005)
    out=0;
    tries=0
    
    while(tries!=-1): #We now do appropriate read/write on the bus.
        try:
            if SMBUSFLAG==0:
                if rw==1:
                    if hl==8:
                        out=int(sysDevices[M][device]['device'].readU8(data1))
                    elif(hl==16):
                        out=int(sysDevices[M][device]['device'].readU16(data1,data2))
                else:
                    if hl==8:
                        sysDevices[M][device]['device'].write8(data1,data2)
                        out=1
                    elif(hl==16):
                        sysDevices[M][device]['device'].write16(data1,data2)
                        out=1
                    
            elif SMBUSFLAG==1:
                out=sysDevices[M][device]['device'].read_word_data(sysDevices[M][device]['address'],data1)
            tries=-1
        except Exception: #If the above fails then we can try again (a limited number of times)
            tries=tries+1
            
            if (device!="ThermometerInternal"):
                print(str(datetime.now()) + ' Failed ' + str(device) + ' comms ' + str(tries) + " times on device " + str(M) )
                time.sleep(0.02)
            if (device=='AS7341'):
                print(str(datetime.now()) + ' Failed  AS7341 in I2CCom while trying to send ' + str(data1)  + " and " + str(data2))
                out=-1
                tries=-1

        if (tries>2 and device=="ThermometerInternal"): #We don't allow the internal thermometer to fail, since this is what we are using to see if devices are plugged in at all.
            out=0
            sysData[M]['present']=0
            tries=-1
        if tries>10: #In this case something else has gone wrong, so we panic.
            sysItems['Watchdog']['ON']=0 #Basically this will crash all the electronics and the software. 
            out=0
            sysData[M]['present']=0
            print(str(datetime.now()) + 'Failed to communicate to a device 10 times. Disabling hardware and software!')
            tries=-1
            os._exit(4)
                
    time.sleep(0.0005)
    

    
    try:
        sysItems['Multiplexer']['device'].write8(int(0x00),int(0x00)) #Disconnect multiplexer with each iteration. 
    except:
        print(str(datetime.now()) + 'Failed to disconnect multiplexer on device ' + str(M))


    
    lock.release() #Bus lock is released so next command can occur.
    
    return(out)
    
    
    

@application.route("/CalibrateOD/<item>/<M>/<value>/<value2>",methods=['POST'])
def CalibrateOD(M,item,value,value2):
    #Used to calculate calibration value for OD measurements.
    global sysData
    item = str(item)
    ODRaw = float(value)
    ODActual = float(value2)
    M=_resolveM(M)
        
    device=sysData[M]['OD']['device']
    if (device=='LASER650'):
        a=sysData[M]['OD0']['LASERa']#Retrieve the calibration factors for OD.
        b=sysData[M]['OD0']['LASERb'] 
        if (ODActual<0):
            ODActual=0
            print(str(datetime.now()) + "You put a negative OD into calibration! Setting it to 0")
        
        raw=((ODActual/a +  (b/(2*a))**2)**0.5) - (b/(2*a)) #THis is performing the inverse function of the quadratic OD calibration.
        OD0=(10.0**raw)*ODRaw
        if (OD0<sysData[M][item]['min']):
            OD0=sysData[M][item]['min']
            print(str(datetime.now()) + 'OD calibration value seems too low?!')

        if (OD0>sysData[M][item]['max']):
            OD0=sysData[M][item]['max']
            print(str(datetime.now()) + 'OD calibration value seems too high?!')

    
        sysData[M][item]['target']=OD0
        print(str(datetime.now()) + "Calibrated OD")
    elif (device=='LEDF'):
        if (ODActual<0):
            ODActual=0
            print("You put a negative OD into calibration! Setting it to 0")
        OD0=ODRaw/ODActual  #Q3: 'a'(LEDFa) y CF se calculaban pero nunca se leían — eliminados.
        print(OD0)
    
        if (OD0<sysData[M][item]['min']):
            OD0=sysData[M][item]['min']
            print('OD calibration value seems too low?!')
        if (OD0>sysData[M][item]['max']):
            OD0=sysData[M][item]['max']
            print('OD calibration value seems too high?!')
    
        sysData[M][item]['target']=OD0
        print("Calibrated OD")
    elif (device=='LEDA'):
        if (ODActual<0):
            ODActual=0
            print("You put a negative OD into calibration! Setting it to 0")
        OD0=ODRaw/ODActual  #Q3: 'a'(LEDAa) y CF se calculaban pero nunca se leían — eliminados.
        print(OD0)
    
        if (OD0<sysData[M][item]['min']):
            OD0=sysData[M][item]['min']
            print('OD calibration value seems too low?!')
        if (OD0>sysData[M][item]['max']):
            OD0=sysData[M][item]['max']
            print('OD calibration value seems too high?!')
    
        sysData[M][item]['target']=OD0
        print("Calibrated OD")
        
    return ('', 204)    
    
    
        
@application.route("/MeasureOD/<M>",methods=['POST'])
@_needs_present
def MeasureOD(M):
    #Measures laser transmission and calculates calibrated OD from this.
    global sysData
    global sysItems
    M=_resolveM(M)
    device=sysData[M]['OD']['device']
    if (device=='LASER650'):
        out=GetTransmission(M,'LASER650',['CLEAR'],1,255)
        sysData[M]['OD0']['raw']=float(out[0])
    
        a=sysData[M]['OD0']['LASERa']#Retrieve the calibration factors for OD.
        b=sysData[M]['OD0']['LASERb'] 
        if abs(sysData[M]['OD0']['raw']) > 0.001: # avoid devision by 0
            raw=math.log10(sysData[M]['OD0']['target']/sysData[M]['OD0']['raw'])
            sysData[M]['OD']['current']=raw*b + raw*raw*a
        else:
            sysData[M]['OD']['current']=0
            print(str(datetime.now()) + ' OD Measurement close to 0 on ' + str(device))
    elif (device=='LEDF'):
        out=GetTransmission(M,'LEDF',['CLEAR'],7,255)

        sysData[M]['OD0']['raw']=out[0]
        try:
            #Q3: 'a'(LEDFa) y CF se calculaban pero nunca se leían — eliminados.
            raw=out[0]/sysData[M]['OD0']['target']
            sysData[M]['OD']['current']=raw
        except Exception as e:
            sysData[M]['OD']['current']=0
            err='[NEXUS] Fallo de medición OD en ' + str(device) + ': ' + str(e)
            addTerminal(M, err)
            print(str(datetime.now()) + ' ' + err)

    elif (device=='LEDA'):
        out=GetTransmission(M,'LEDA',['CLEAR'],7,255)

        sysData[M]['OD0']['raw']=out[0]
        try:
            #Q3: 'a'(LEDAa) y CF se calculaban pero nunca se leían — eliminados.
            raw=out[0]/sysData[M]['OD0']['target']
            sysData[M]['OD']['current']=raw
        except Exception as e:
            sysData[M]['OD']['current']=0
            err='[NEXUS] Fallo de medición OD en ' + str(device) + ': ' + str(e)
            addTerminal(M, err)
            print(str(datetime.now()) + ' ' + err)
    
    return ('', 204)  
    

@application.route("/MeasureFP/<M>",methods=['POST'])    
@_needs_present
def MeasureFP(M):
    #Responsible for measuring each of the active Fluorescent proteins.
    global sysData
    M=_resolveM(M)
    for FP in ['FP1','FP2','FP3']:
        if sysData[M][FP]['ON']==1:
            Gain=int(sysData[M][FP]['Gain'][1:])
            out=GetTransmission(M,sysData[M][FP]['LED'],[sysData[M][FP]['BaseBand'],sysData[M][FP]['Emit1Band'],sysData[M][FP]['Emit2Band']],Gain,255)
            sysData[M][FP]['Base']=float(out[0])
            if (sysData[M][FP]['Base']>0):
                sysData[M][FP]['Emit1']=float(out[1])/sysData[M][FP]['Base']
                sysData[M][FP]['Emit2']=float(out[2])/sysData[M][FP]['Base']
            else:#This might happen if you try to measure in CLEAR whilst also having CLEAR as baseband! 
                sysData[M][FP]['Emit1']=float(out[1]) 
                sysData[M][FP]['Emit2']=float(out[2])

    return ('', 204)      
    

    
    
@application.route("/MeasureTemp/<which>/<M>",methods=['POST'])
@_needs_present
def MeasureTemp(M,which):
    #Used to measure temperature from each thermometer.
    global sysData
    global sysItems

    M=_resolveM(M)
    which='Thermometer' + str(which)
    if (which=='ThermometerInternal' or which=='ThermometerExternal'):
        getData=I2CCom(M,which,1,16,0x05,0,0)
        getDataBinary=bin(getData)
        tempData=getDataBinary[6:]
        temperature=float(int(tempData,2))/16.0
    elif(which=='ThermometerIR'):
        getData=I2CCom(M,which,1,0,0x07,0,1)
        temperature = (getData*0.02) - 273.15

    if sysData[M]['present']==0:
        temperature=0.0
    if temperature>100.0:#It seems sometimes the IR thermometer returns a value of 1000 due to an error. This prevents that.
        temperature=sysData[M][which]['current']
    sysData[M][which]['current']=temperature
    return ('', 204) 
    


    
def setPWM(M,device,channels,fraction,ConsecutiveFails):
    #Sets up the PWM chip (either the one in the reactor or on the pump board)
    global sysItems
    global sysDevices
    if sysData[M]['present'] == 0:
        return
    if sysDevices[M][device]['startup']==0: #The following boots up the respective PWM device to the correct frequency. Potentially there is a bug here; if the device loses power after this code is run for the first time it may revert to default PWM frequency.
        I2CCom(M,device,0,8,0x00,0x10,0) #Turns off device. Also disables all-call functionality at bit 0 so it won't respond to address 0x70
        I2CCom(M,device,0,8,0x04,0xe6,0) #Sets SubADDR3 of the PWM chips to be 0x73 instead of 0x74 to avoid any potential collision with the multiplexer @ 0x74
        I2CCom(M,device,0,8,0xfe,sysDevices[M][device]['frequency'],0) #Sets frequency of PWM oscillator. 
        sysDevices[M][device]['startup']=1
    
    I2CCom(M,device,0,8,0x00,0x00,0) #Turns device on 
    
        
    
    timeOn=int(fraction*4095.99)
    I2CCom(M,device,0,8,channels['ONL'],0x00,0)
    I2CCom(M,device,0,8,channels['ONH'],0x00,0)
    
    OffVals=bin(timeOn)[2:].zfill(12)
    HighVals='0000' + OffVals[0:4]
    LowVals=OffVals[4:12]
    
    I2CCom(M,device,0,8,channels['OFFL'],int(LowVals,2),0)
    I2CCom(M,device,0,8,channels['OFFH'],int(HighVals,2),0)
    
    if (device=='Pumps'):
        I2CCom(M,device,0,8,channels['ONL'],0x00,0)
        I2CCom(M,device,0,8,channels['ONH'],0x00,0)
        I2CCom(M,device,0,8,channels['OFFL'],int(LowVals,2),0)
        I2CCom(M,device,0,8,channels['OFFH'],int(HighVals,2),0)
    else:
        CheckLow=I2CCom(M,device,1,8,channels['OFFL'],-1,0)
        CheckHigh=I2CCom(M,device,1,8,channels['OFFH'],-1,0)
        CheckLowON=I2CCom(M,device,1,8,channels['ONL'],-1,0)
        CheckHighON=I2CCom(M,device,1,8,channels['ONH'],-1,0)
    
        if(CheckLow!=(int(LowVals,2)) or CheckHigh!=(int(HighVals,2)) or CheckHighON!=int(0x00) or CheckLowON!=int(0x00)): #We check to make sure it has been set to appropriate values.
            ConsecutiveFails=ConsecutiveFails+1
            print(str(datetime.now()) + ' Failed transmission test on ' + str(device) + ' ' + str(ConsecutiveFails) + ' times consecutively on device '  + str(M) )
            if ConsecutiveFails>10:
                sysItems['Watchdog']['ON']=0 #Basically this will crash all the electronics and the software. 
                print(str(datetime.now()) + 'Failed to communicate to PWM 10 times. Disabling hardware and software!')
                os._exit(4)
            else:
                time.sleep(0.1)
                sysItems['FailCount']=sysItems['FailCount']+1
                setPWM(M,device,channels,fraction,ConsecutiveFails)
    



def csvData(M):
    #Used to format current data and write a new row to CSV file output. Note if you want to record any additional parameters/measurements then they need to be added to this function.
    global sysData
    M=str(M)

    fieldnames = ['exp_time','od_measured','od_setpoint','od_zero_setpoint','thermostat_setpoint','heating_rate',
                  'internal_air_temp','external_air_temp','media_temp','opt_gen_act_int','pump_1_rate','pump_2_rate',
                  'pump_3_rate','pump_4_rate','media_vol','stirring_rate','LED_395nm_setpoint','LED_457nm_setpoint',
                  'LED_500nm_setpoint','LED_523nm_setpoint','LED_595nm_setpoint','LED_623nm_setpoint',
                  'LED_6500K_setpoint','LED_600nm_setpoint','LED_550nm_setpoint','LED_White_setpoint','laser_setpoint',
                  'LED_UV_int','FP1_base','FP1_emit1','FP1_emit2','FP2_base','FP2_emit1','FP2_emit2','FP3_base',
                  'FP3_emit1','FP3_emit2','custom_prog_param1','custom_prog_param2','custom_prog_param3',
                  'custom_prog_status','zigzag_target','growth_rate']

    if not sysData[M]['time']['record']:
        return
    row=[sysData[M]['time']['record'][-1],
        sysData[M]['OD']['record'][-1],
        sysData[M]['OD']['targetrecord'][-1],
        sysData[M]['OD0']['target'],
        sysData[M]['Thermostat']['record'][-1],
        sysData[M]['Heat']['target']*float(sysData[M]['Heat']['ON']),
        sysData[M]['ThermometerInternal']['record'][-1],
        sysData[M]['ThermometerExternal']['record'][-1],
        sysData[M]['ThermometerIR']['record'][-1],
        sysData[M]['Light']['record'][-1],
        sysData[M]['Pump1']['record'][-1],
        sysData[M]['Pump2']['record'][-1],
        sysData[M]['Pump3']['record'][-1],
        sysData[M]['Pump4']['record'][-1],
        sysData[M]['Volume']['target'],
        sysData[M]['Stir']['target']*sysData[M]['Stir']['ON'],]
    for LED in ['LEDB','LEDC','LEDD','LEDF','LEDG','LEDH','LEDI','LEDV','LASER650']:
        row=row+[sysData[M][LED]['target']]
    row=row+[sysData[M]['UV']['target']*sysData[M]['UV']['ON']]
    for FP in ['FP1','FP2','FP3']:
        if sysData[M][FP]['ON']==1:
            row=row+[sysData[M][FP]['Base']]
            row=row+[sysData[M][FP]['Emit1']]
            row=row+[sysData[M][FP]['Emit2']]
        else:
            row=row+([0.0, 0.0, 0.0])
    
    row=row+[sysData[M]['Custom']['param1']*float(sysData[M]['Custom']['ON'])]
    row=row+[sysData[M]['Custom']['param2']*float(sysData[M]['Custom']['ON'])]
    row=row+[sysData[M]['Custom']['param3']*float(sysData[M]['Custom']['ON'])]
    row=row+[sysData[M]['Custom']['Status']*float(sysData[M]['Custom']['ON'])]
    row=row+[sysData[M]['Zigzag']['target']*float(sysData[M]['Zigzag']['ON'])]
    row=row+[sysData[M]['GrowthRate']['current']*sysData[M]['Zigzag']['ON']]
    
   
	#Following can be uncommented if you are recording ALL spectra for e.g. biofilm experiments
    #bands=['nm410' ,'nm440','nm470','nm510','nm550','nm583','nm620','nm670','CLEAR','NIR']    
    #items= ['LEDA','LEDB','LEDC','LEDD','LEDE','LEDF','LEDG','LASER650']
    #for item in items:
    #   for band in bands:
    #       row=row+[sysData[M]['biofilm'][item][band]]



    filename = sysData[M]['Experiment']['startTime'] + '_' + M + '_data' + '.csv'
    filename=filename.replace(":","_")

    lock.acquire() #We are avoiding writing to a file at the same time as we do digital communications, since it might potentially cause the computer to lag and consequently data transfer to fail.
    try: # Si el disco falla el lock global de I2C debe liberarse igualmente (si no, todo I2CCom queda bloqueado).
        if os.path.isfile(filename) is False: #Only if we are starting a fresh file
            if (len(row) == len(fieldnames)):  #AND the fieldnames match up with what is being written.
                with open(filename, 'a') as csvFile:
                    writer = csv.writer(csvFile)
                    writer.writerow(fieldnames)
            else:
                print('CSV_WRITER: mismatch between column num and header num')

        with open(filename, 'a') as csvFile: # Here we append the new data to our CSV file.
            writer = csv.writer(csvFile)
            writer.writerow(row)
    finally:
        lock.release()
    

def downsample(M):
    #In order to prevent the UI getting too laggy, we downsample the stored data every few hours. Note that this doesnt downsample that which has already been written to CSV, so no data is ever lost.
    global sysData
    M=str(M)
    
    
    
    
    #We now generate a new time vector which is downsampled at half the rate of the previous one
    time=np.asarray(sysData[M]['time']['record'])
    newlength=int(round(len(time)/2,2)-1)
    tnew=np.linspace(time[0],time[-11],newlength)
    tnew=np.concatenate([tnew,time[-10:]])
    
    #In the following we make a new array, index, which has the indices at which we want to resample our existing data vectors.
    i=0
    index=np.zeros((len(tnew),),dtype=int)
    for timeval in tnew:
        idx = np.searchsorted(time, timeval, side="left")
        if idx > 0 and (idx == len(time) or np.abs(timeval - time[idx-1]) < np.abs(timeval - time[idx])):
            index[i]=idx-1
        else:
            index[i]=idx
        i=i+1
    
 
    sysData[M]['time']['record']=downsampleFunc(sysData[M]['time']['record'],index)
    sysData[M]['OD']['record']=downsampleFunc(sysData[M]['OD']['record'],index)
    sysData[M]['OD']['targetrecord']=downsampleFunc(sysData[M]['OD']['targetrecord'],index)
    sysData[M]['Thermostat']['record']=downsampleFunc(sysData[M]['Thermostat']['record'],index)
    sysData[M]['Light']['record']=downsampleFunc(sysData[M]['Light']['record'],index)
    sysData[M]['ThermometerInternal']['record']=downsampleFunc(sysData[M]['ThermometerInternal']['record'],index)
    sysData[M]['ThermometerExternal']['record']=downsampleFunc(sysData[M]['ThermometerExternal']['record'],index)
    sysData[M]['ThermometerIR']['record']=downsampleFunc(sysData[M]['ThermometerIR']['record'],index)
    sysData[M]['Pump1']['record']=downsampleFunc(sysData[M]['Pump1']['record'],index)
    sysData[M]['Pump2']['record']=downsampleFunc(sysData[M]['Pump2']['record'],index)
    sysData[M]['Pump3']['record']=downsampleFunc(sysData[M]['Pump3']['record'],index)
    sysData[M]['Pump4']['record']=downsampleFunc(sysData[M]['Pump4']['record'],index)
    sysData[M]['GrowthRate']['record']=downsampleFunc(sysData[M]['GrowthRate']['record'],index)
    
        
    for FP in ['FP1','FP2','FP3']:
        sysData[M][FP]['BaseRecord']=downsampleFunc(sysData[M][FP]['BaseRecord'],index)
        sysData[M][FP]['Emit1Record']=downsampleFunc(sysData[M][FP]['Emit1Record'],index)
        sysData[M][FP]['Emit2Record']=downsampleFunc(sysData[M][FP]['Emit2Record'],index)
        
def downsampleFunc(datain,index):
    #This function Is used to downsample the arrays, taking the points selected by the index vector.
    datain=list(datain)
    newdata=[]
    newdata=np.zeros((len(index),),dtype=float)

    i=0
    for loc in list(index):
        newdata[i]=datain[int(loc)]
        
        i=i+1
    return list(newdata)
    
        



def RegulateOD(M):
    #Function responsible for turbidostat functionality (OD control)
    global sysData
    global sysItems
    M=str(M)
    
    if (sysData[M]['Zigzag']['ON']==1):
        TargetOD=sysData[M]['OD']['target']
        Zigzag(M) #Function that calculates new target pump rates, and sets pumps to desired rates. 

    
    Pump1Current=abs(sysData[M]['Pump1']['target'])
    Pump2Current=abs(sysData[M]['Pump2']['target'])
    Pump1Direction=sysData[M]['Pump1']['direction']
    Pump2Direction=sysData[M]['Pump2']['direction']
    
    
    
    ODNow=sysData[M]['OD']['current']
    ODTarget=sysData[M]['OD']['target']
    if (ODTarget<=0): #There could be an error on the log operationif ODTarget is 0!
        ODTarget=0.000001
        
    errorTerm=ODTarget-ODNow
    Volume=sysData[M]['Volume']['target']
    if (Volume<=0): #Evita ZeroDivisionError; Volume<=0 es anómalo (min=0.1).
        #Clampar al min configurado, no a ~0 (1e-6 daría ganancia 4*60/1e-6 ≈ 2.4e8).
        Volume=sysData[M]['Volume']['min']
        addTerminal(M, '[NEXUS] Volume<=0 inesperado; usando el mínimo (' + str(Volume) + ')')

    PercentPerMin=4*60/Volume #Gain parameter to convert from pump rate to rate of OD reduction.

    if sysData[M]['Experiment']['cycles']<3:
        Pump1=0 #In first few cycles we do precisely no pumping.
    elif len(sysData[M]['time']['record']) < 2:
        Pump1=0 #In first few cycles we do precisely no pumping.
        addTerminal(M, "Warning: Tried to calculate time elapsed with fewer than two " +\
    				"timepoints recorded. If you see this message a lot, there may be " +\
    				"a more serious problem.")
    else:
        ODPast=sysData[M]['OD']['record'][-1]
        timeElapsed=((sysData[M]['time']['record'][-1])-(sysData[M]['time']['record'][-2]))/60.0 #Amount of time betwix measurements in minutes
        if (ODNow>0):
            try:
                NewGrowth = math.log((ODTarget)/(ODNow))/timeElapsed
            except:
                NewGrowth=0.0
        else:
            NewGrowth=0.0
            
        Pump1=-1.0*NewGrowth/PercentPerMin
        
        #Next Section is Integral Control
        ODerror=ODNow-ODTarget
        # Integrator 1 - resoponsible for short-term integration to overcome troubles if an input pump makes a poor seal.
        PUMP_MAX = 0.02  # Tope de Pump1; anti-windup: no acumular si ya estábamos saturados
        ODIntegral=sysData[M]['OD']['Integral']
        if ODerror<0.01:
            ODIntegral=0
        elif (abs(ODNow-ODPast)<0.05 and ODerror>0.025 and Pump1Current<PUMP_MAX): #anti-windup + sin saltos bruscos
            ODIntegral=min(ODIntegral+0.1*ODerror, PUMP_MAX)
        sysData[M]['OD']['Integral']=ODIntegral
        # Integrator 2
        ODIntegral2=sysData[M]['OD']['Integral2']
        if (abs(ODerror)>0.1 and abs(ODNow-ODPast)<0.05):
            ODIntegral2=0
        elif (abs(ODNow-ODPast)<0.1):
            if Pump1Current<PUMP_MAX:  # Anti-windup
                ODIntegral2=min(ODIntegral2+0.01*ODerror, PUMP_MAX)
            Pump1=Pump1*0.7 #This is essentially enforcing a smaller Proportional gain when we are near to OD setpoint.
        sysData[M]['OD']['Integral2']=ODIntegral2
        
        Pump1=Pump1+ODIntegral+ODIntegral2
        
        if (ODNow-ODPast)>0.04: #This is to counteract noisy jumps in OD measurements from causing mayhem in the regulation algorithm.
            Pump1=0.0

    #Make sure values are in appropriate range. We want to limit the maximum size of pump1 to prevent it from overflowing.
    if(Pump1>0.02):
        Pump1=0.02
    elif(Pump1<0):
        Pump1=0.0

    if(sysData[M]['Chemostat']['ON']==1):
        Pump1=float(sysData[M]['Chemostat']['p1'])

    #Set new Pump targets
    sysData[M]['Pump1']['target']=Pump1*Pump1Direction
    sysData[M]['Pump2']['target']=(Pump1*4+0.07)*Pump2Direction

    if(sysData[M]['Experiment']['cycles']%5==1): #Every so often we do a big output pump to make sure tubes are clear.
        sysData[M]['Pump2']['target']=0.25*sysData[M]['Pump2']['direction']
    
    
    
    
    if (sysData[M]['Experiment']['cycles']>15):
        #This section is to check if we have added any liquid recently, if not, then we dont run pump 2 since it won't be needed.
        pastpumping=abs(sysData[M]['Pump1']['target'])
        for pv in range(-10,-1):
            pastpumping=pastpumping+abs(sysData[M]['Pump1']['record'][pv])
        
        if pastpumping==0.0:
            sysData[M]['Pump2']['target']=0.0
            sysData[M]['Pump1']['target']=0.0 #This should be equal to 0 anyway.
        
        

    SetOutputOn(M,'Pump1',1)
    SetOutputOn(M,'Pump2',1)

        
    if (sysData[M]['Zigzag']['ON']==1): #If the zigzag growth estimation is running then we change OD setpoint appropriately.
        try:
            sysData[M]['OD']['target']=TargetOD
        except:
            print('Somehow you managed to activate Zigzag at a sub-optimal time')
            #Do nothing
 
    return
    
def Zigzag(M):
    #This function dithers OD in a "zigzag" pattern, and estimates growthrate. This function is only called when ZigZag mode is active.
    global sysData
    global sysItems
    M=str(M)
    centre=sysData[M]['OD']['target']
    current=sysData[M]['OD']['current']
    zig=sysData[M]['Zigzag']['Zig']
    iteration=sysData[M]['Experiment']['cycles']
	
    try:
        last=sysData[M]['OD']['record'][-1]
    except: #This will happen if you activate Zigzag in first control iteration!
        last=current
    
    if (current<centre-zig and last<centre):
        if(sysData[M]['Zigzag']['target']!=5.0):
            sysData[M]['Zigzag']['SwitchPoint']=iteration
        sysData[M]['Zigzag']['target']=5.0 #an excessively high OD value.
    elif (current>centre+zig and last>centre+zig):
        sysData[M]['Zigzag']['target']=centre-zig*1.5
        sysData[M]['Zigzag']['SwitchPoint']=iteration

    sysData[M]['OD']['target']=sysData[M]['Zigzag']['target']
	
    #Subsequent section is for growth estimation.
	
    TimeSinceSwitch=iteration-sysData[M]['Zigzag']['SwitchPoint']
    if (iteration>6 and TimeSinceSwitch>5 and current > 0 and last > 0 and sysData[M]['Zigzag']['target']==5.0): #The reason we wait a few minutes after starting growth is that new media may still be introduced, it takes a while for the growth to get going.
        dGrowthRate=(math.log(current)-math.log(last))*60.0 #Converting to units of 1/hour
        sysData[M]['GrowthRate']['current']=sysData[M]['GrowthRate']['current']*0.95 + dGrowthRate*0.05 #We are essentially implementing an online growth rate estimator with learning rate 0.05

    return



@application.route("/ExperimentReset", defaults={'M': '0'}, methods=['POST'])
@application.route("/ExperimentReset/<M>",methods=['POST'])
def ExperimentReset(M):
    #Resets parameters/values of a given experiment.
    initialise(_resolveM(M))
    return ('', 204)

@application.route("/Experiment/<value>/<M>",methods=['POST'])
def ExperimentStartStop(M,value):
    #Stops or starts an experiment.
    global sysData
    global sysDevices
    global sysItems
    M=_resolveM(M)

    value=int(value)
    if sysData[M]['present']==0:
        # Reactor ausente (p. ej. ThermometerInternal falló en caliente): no se toca I2C (I2CCom haría os._exit).
        # Parar solo baja las banderas para que runExperiment no se reprograme; arrancar se rechaza.
        if value:
            return jsonify({'error': 'Reactor ausente'}), 409
        sysData[M]['Experiment']['ON']=0
        sysData[M]['OD']['ON']=0
        return ('', 204)
    #Turning it on involves keeping current pump directions,
    if (value and (sysData[M]['Experiment']['ON']==0)):
        
        sysData[M]['Experiment']['ON']=1
        addTerminal(M,'Experiment Started')
        
        if (sysData[M]['Experiment']['cycles']==0):
            now=datetime.now()
            timeString=now.strftime("%Y-%m-%d %H:%M:%S")
            sysData[M]['Experiment']['startTime']=timeString
            sysData[M]['Experiment']['startTimeRaw']=now
        
        sysData[M]['Pump1']['direction']=1.0 #Sets pumps to go forward.
        sysData[M]['Pump2']['direction']=1.0

        turnEverythingOff(M)
        
        SetOutputOn(M,'Thermostat',1)
        sysDevices[M]['Experiment']=Thread(target = runExperiment, args=(M,'placeholder'))
        sysDevices[M]['Experiment'].setDaemon(True)
        sysDevices[M]['Experiment'].start();
        
    elif not value:   # un 2º start con el experimento ya ON no debe pararlo (doble clic)
        sysData[M]['Experiment']['ON']=0
        sysData[M]['OD']['ON']=0
        addTerminal(M,'Experiment Stopping at end of cycle')
        SetOutputOn(M,'Pump1',0)
        SetOutputOn(M,'Pump2',0)
        SetOutputOn(M,'Stir',0)
        SetOutputOn(M,'Thermostat',0)
        
    return ('', 204)
    
    
    
def runExperiment(M,placeholder):
    #Primary function for running an automated experiment.
    M=str(M)
   
    global sysData
    global sysItems
    global sysDevices
    try:

        sysData[M]['Experiment']['threadCount']=(sysData[M]['Experiment']['threadCount']+1)%100
        currentThread=sysData[M]['Experiment']['threadCount']

        # Get time running in seconds
        now=datetime.now()
        elapsedTime=now-sysData[M]['Experiment']['startTimeRaw']
        elapsedTimeSeconds=round(elapsedTime.total_seconds(),2)
        sysData[M]['Experiment']['cycles']=sysData[M]['Experiment']['cycles']+1
        addTerminal(M,'Cycle ' + str(sysData[M]['Experiment']['cycles']) + ' Started')
        CycleTime=sysData[M]['Experiment']['cycleTime']

        SetOutputOn(M,'Stir',0) #Turning stirring off
        time.sleep(5.0) #Wait for liquid to settle.
        if (sysData[M]['Experiment']['ON']==0):
            turnEverythingOff(M)
            sysData[M]['Experiment']['cycles']=sysData[M]['Experiment']['cycles']-1 # Cycle didn't finish, don't count it.
            addTerminal(M,'Experiment Stopped')
            return

        sysData[M]['OD']['Measuring']=1 #Begin measuring - this flag is just to indicate that a measurement is currently being taken.

        #We now meausre OD 4 times and take the average to reduce noise when in auto mode!
        ODV=0.0
        for i in [0, 1, 2, 3]:
            MeasureOD(M)
            ODV=ODV+sysData[M]['OD']['current']
            time.sleep(0.25)
        sysData[M]['OD']['current']=ODV/4.0

        MeasureTemp(M,'Internal') #Measuring all temperatures
        MeasureTemp(M,'External')
        MeasureTemp(M,'IR')
        MeasureFP(M) #And now fluorescent protein concentrations. 

        if (sysData[M]['Experiment']['ON']==0): #We do another check post-measurement to see whether we need to end the experiment.
            turnEverythingOff(M)
            sysData[M]['Experiment']['cycles']=sysData[M]['Experiment']['cycles']-1 # Cycle didn't finish, don't count it.
            addTerminal(M,'Experiment Stopped')
            return
        sysData[M]['OD']['Measuring']=0
        if (sysData[M]['OD']['ON']==1):
            try:
                RegulateOD(M) #Function that calculates new target pump rates, and sets pumps to desired rates.
            except Exception as e:
                # Fallo en RegulateOD: apagar y DETENER el experimento. Sin el
                # return el ciclo seguía (LightActuation, re-encender Stir) y el
                # siguiente ciclo re-disparaba el fallo → churn off/on indefinido.
                err = '[NEXUS] ERROR RegulateOD, deteniendo experimento: ' + str(e)
                addTerminal(M, err)
                print(str(datetime.now()) + ' ' + err)
                turnEverythingOff(M)
                sysData[M]['Experiment']['ON'] = 0
                return

        LightActuation(M,1)

        if (sysData[M]['Custom']['ON']==1): #Check if we have enabled custom programs
            CustomThread=Thread(target = CustomProgram, args=(M,)) #We run this in a thread in case we are doing something slow, we dont want to hang up the main l00p. The comma after M is to cast the args as a tuple to prevent it iterating over the thread M
            CustomThread.setDaemon(True)
            CustomThread.start();


        Pump2Ontime=sysData[M]['Experiment']['cycleTime']*1.05*abs(sysData[M]['Pump2']['target'])*sysData[M]['Pump2']['ON']+0.5 #The amount of time Pump2 is going to be on for following RegulateOD above.
        time.sleep(Pump2Ontime) #Pause here is to prevent output pumping happening at the same time as stirring.

        SetOutputOn(M,'Stir',1) #Start stirring again.

        if(sysData[M]['Experiment']['cycles']%10==9): #Dont want terminal getting unruly, so clear it each 10 rotations.
            clearTerminal(M)

        #######Below stores all the results for plotting later
        sysData[M]['time']['record'].append(elapsedTimeSeconds)
        sysData[M]['OD']['record'].append(sysData[M]['OD']['current'])
        sysData[M]['OD']['targetrecord'].append( sysData[M]['OD']['target']*sysData[M]['OD']['ON'])
        sysData[M]['Thermostat']['record'].append(sysData[M]['Thermostat']['target']*float(sysData[M]['Thermostat']['ON']))
        sysData[M]['Light']['record'].append(float(sysData[M]['Light']['ON']))
        sysData[M]['ThermometerInternal']['record'].append(sysData[M]['ThermometerInternal']['current'])
        sysData[M]['ThermometerExternal']['record'].append(sysData[M]['ThermometerExternal']['current'])
        sysData[M]['ThermometerIR']['record'].append(sysData[M]['ThermometerIR']['current'])
        sysData[M]['Pump1']['record'].append(sysData[M]['Pump1']['target']*float(sysData[M]['Pump1']['ON']))
        sysData[M]['Pump2']['record'].append(sysData[M]['Pump2']['target']*float(sysData[M]['Pump2']['ON']))
        sysData[M]['Pump3']['record'].append(sysData[M]['Pump3']['target']*float(sysData[M]['Pump3']['ON']))
        sysData[M]['Pump4']['record'].append(sysData[M]['Pump4']['target']*float(sysData[M]['Pump4']['ON']))
        sysData[M]['GrowthRate']['record'].append(sysData[M]['GrowthRate']['current']*float(sysData[M]['Zigzag']['ON']))
        for FP in ['FP1','FP2','FP3']:
            if sysData[M][FP]['ON']==1:
                sysData[M][FP]['BaseRecord'].append(sysData[M][FP]['Base'])
                sysData[M][FP]['Emit1Record'].append(sysData[M][FP]['Emit1'])
                if (sysData[M][FP]['Emit2Band']!= "OFF"):
                    sysData[M][FP]['Emit2Record'].append(sysData[M][FP]['Emit2'])
                else:
                    sysData[M][FP]['Emit2Record'].append(0.0)
            else:
                sysData[M][FP]['BaseRecord'].append(0.0)
                sysData[M][FP]['Emit1Record'].append(0.0)
                sysData[M][FP]['Emit2Record'].append(0.0)

        #We  downsample our records such that the size of the data vectors being plot in the web interface does not get unruly. 
        if (len(sysData[M]['time']['record'])>200):
            downsample(M)

        #### Writing Results to data files
        csvData(M) #This command writes system data to a CSV file for future keeping.
        #And intermittently write the setup parameters to a data file. 
        if(sysData[M]['Experiment']['cycles']%10==1): #We only write whole configuration file each 10 cycles since it is not really that important. 
            TempStartTime=sysData[M]['Experiment']['startTimeRaw']
            sysData[M]['Experiment']['startTimeRaw']=0 #We had to set this to zero during the write operation since the system does not like writing data in such a format.

            filename = sysData[M]['Experiment']['startTime'] + '_' + M + '.txt'
            filename=filename.replace(":","_")
            with open(filename,'w') as f:
                json.dump(sysData[M], f)
            sysData[M]['Experiment']['startTimeRaw']=TempStartTime
        ##### Written

        if (sysData[M]['Experiment']['ON']==0):
            turnEverythingOff(M)
            addTerminal(M,'Experiment Stopped')
            return

        nowend=datetime.now()
        elapsedTime2=nowend-now
        elapsedTimeSeconds2=round(elapsedTime2.total_seconds(),2)
        sleeptime=CycleTime-elapsedTimeSeconds2
        if (sleeptime<0):
            sleeptime=0
            addTerminal(M,'Experiment Cycle Time is too short!!!')    

        time.sleep(sleeptime)
        LightActuation(M,0) #Turn light actuation off if it is running.
        addTerminal(M,'Cycle ' + str(sysData[M]['Experiment']['cycles']) + ' Complete')

        #Now we run this function again if the automated experiment is still going.
        if (sysData[M]['Experiment']['ON'] and sysData[M]['Experiment']['threadCount']==currentThread):
            sysDevices[M]['Experiment']=Thread(target = runExperiment, args=(M,'placeholder'))
            sysDevices[M]['Experiment'].setDaemon(True)
            sysDevices[M]['Experiment'].start();

        else: 
            turnEverythingOff(M)
            addTerminal(M,'Experiment Stopped')
    except Exception as e:
        err = '[NEXUS] ERROR runExperiment ciclo ' + str(sysData[M]['Experiment']['cycles']) + ', deteniendo experimento: ' + str(e)
        addTerminal(M, err)
        print(str(datetime.now()) + ' ' + err)
        turnEverythingOff(M)
        sysData[M]['Experiment']['ON'] = 0

# ══════════════════════════════════════════════════════════════
#  CHI.BIO NEXUS — Endpoints de IA y envío directo de protocolo
# ══════════════════════════════════════════════════════════════

import config as _config
# getattr: un config.py sin la clave deja la IA sin servicio, pero no impide arrancar el servidor
ANTHROPIC_API_KEY = getattr(_config, 'ANTHROPIC_API_KEY', '')
IA_URL = 'https://api.anthropic.com/v1/messages'
IA_MODEL = 'claude-haiku-5-5'

def _ia_request(prompt, system_prompt=None):
    """Llama a Claude y devuelve el texto de respuesta o lanza excepción."""
    import urllib.request as _req

    payload = {
        'model': IA_MODEL,
        'max_tokens': 4000,
        'output_config': {'effort': 'low'},
        'messages': [{'role': 'user', 'content': prompt}],
    }
    if system_prompt:
        payload['system'] = system_prompt

    req = _req.Request(IA_URL, data=json.dumps(payload).encode('utf-8'), headers={
        'Content-Type': 'application/json',
        'x-api-key': ANTHROPIC_API_KEY,
        'anthropic-version': '2023-06-01',
    }, method='POST')
    with _req.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    if data['stop_reason'] != 'end_turn':
        raise RuntimeError('Respuesta incompleta de la IA: ' + str(data['stop_reason']))
    return ''.join(b['text'] for b in data['content'] if b['type'] == 'text')


@application.route('/analyzeProtocol/', methods=['POST'])
def analyzeProtocol():
    """
    Lee protocolo.py del disco, llama a la IA y devuelve
    el código fuente + descripción en lenguaje natural.
    Incluye caché por hash del código y rate-limit por IP.
    """
    import hashlib as _hashlib
    import os as _os
    code = None   # si la IA falla, el código igual se devuelve para que se vea qué protocolo hay
    try:
        client_ip = _client_ip()
        if not _gemini_rate_ok(client_ip):
            return jsonify({'error': 'Demasiadas peticiones. Espera un minuto.'}), 429

        proto_path = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'protocolo.py')
        if not _os.path.exists(proto_path):
            return jsonify({'error': 'No se encontró protocolo.py en el servidor.'}), 404

        with open(proto_path, 'r', encoding='utf-8') as f:
            code = f.read().strip()

        if not code:
            return jsonify({'error': 'protocolo.py está vacío.'}), 400

        code_hash = _hashlib.sha256(code.encode()).hexdigest()
        if code_hash in _gemini_cache:
            return jsonify({'analysis': _gemini_cache[code_hash], 'code': code, 'cached': True})

        prompt = (
            'Eres un asistente técnico especializado en biorreactores Chi.Bio.\n'
            'Se te proporciona el código Python de un protocolo FSM que controla un experimento.\n'
            'Tu única tarea es describir en lenguaje natural, de forma extremadamente directa y concisa, '
            'qué acciones físicas ejecuta este código.\n'
            'REGLAS ESTRICTAS:\n'
            '1. TIEMPO: 1 ciclo = 1 minuto. Traduce "cycles" a "minutos" siempre.\n'
            '2. POTENCIA: Traduce decimales a porcentajes (0.5 = 50%).\n'
            '3. PROHIBIDO: NO uses "con un objetivo de" para luces o bombas. Di "se enciende al X% de potencia".\n'
            '4. NO hagas suposiciones sobre el objetivo biológico.\n'
            '5. NO menciones variables de código como Status, param1 o elif.\n'
            '6. Longitud: para protocolos simples (menos de 5 estados) máximo 2 párrafos. '
            'Para protocolos complejos (5 o más estados) hasta 4 párrafos cubriendo TODOS los pasos.\n\n'
            'PROTOCOLO:\n```python\n' + code + '\n```'
        )

        text = _ia_request(prompt)
        _cache_put(_gemini_cache, code_hash, text)
        return jsonify({'analysis': text, 'code': code})

    except Exception as e:
        print(str(datetime.now()) + ' [NEXUS] Error en analyzeProtocol: ' + str(e))
        return jsonify({'error': 'No se pudo analizar el protocolo', 'code': code}), 500


@application.route('/generateProtocol/', methods=['POST'])
def generateProtocol():
    """
    Recibe un prompt en lenguaje natural y devuelve el AST JSON
    del protocolo generado por la IA para el Architect.
    Body JSON: { "prompt": "..." }
    """
    try:
        client_ip = _client_ip()
        if not _gemini_rate_ok(client_ip):
            return jsonify({'error': 'Demasiadas peticiones. Espera un minuto.'}), 429

        prompt_text = (request.get_json(silent=True) or {}).get('prompt', '').strip()
        if not prompt_text:
            return jsonify({'error': 'No se recibió prompt'}), 400

        import hashlib as _hashlib
        prompt_hash = _hashlib.sha256(prompt_text.encode()).hexdigest()
        if prompt_hash in _gemini_ast_cache:
            return jsonify({'ast': _gemini_ast_cache[prompt_hash], 'cached': True})

        system_prompt = GENERATE_PROTOCOL_SYSTEM  # Q8: prompt canónico compartido (prompts.py)

        text = _ia_request(prompt_text, system_prompt)
        text_clean = text.strip()
        if text_clean.startswith('```'):
            text_clean = text_clean.split('\n', 1)[-1].rsplit('```', 1)[0].strip()
        parsed = json.loads(text_clean)
        ast_json = json.dumps(parsed, ensure_ascii=False)
        _cache_put(_gemini_ast_cache, prompt_hash, ast_json)
        return jsonify({'ast': ast_json})

    except Exception as e:
        print(str(datetime.now()) + ' [NEXUS] Error en generateProtocol: ' + str(e))
        return jsonify({'error': 'No se pudo generar el protocolo'}), 500


@application.route('/injectProtocol/', methods=['POST'])
def injectProtocol():
    """
    Recibe el código Python compilado desde el Architect y lo
    guarda en disco como protocolo.py. CustomProgram() lo detecta
    y ejecuta automáticamente en el próximo ciclo.
    Body JSON: { "code": "..." }
    """
    try:
        data = request.get_json()
        code = (data or {}).get('code', '').strip()

        if not code:
            return jsonify({'error': 'No se recibió código'}), 400

        # El compilador FSM genera un snippet que empieza con `elif` indentado.
        # _nexus_exec transforma eso antes de ejecutar; replicamos la misma
        # transformación aquí para validar el código real.
        _executable = _fsm_dedent(code)
        try:
            _tree = ast.parse(_executable)
        except SyntaxError as syn:
            return jsonify({'error': 'Sintaxis inválida: ' + str(syn)}), 400
        try:
            _validate_protocol_ast(_tree)
        except ValueError as v:
            return jsonify({'error': 'Protocolo no permitido: ' + str(v)}), 400

        proto_dir  = os.path.dirname(os.path.abspath(__file__))
        proto_path = os.path.join(proto_dir, 'protocolo.py')
        tmp_path   = proto_path + '.tmp'

        with open(tmp_path, 'w', encoding='utf-8') as f:
            f.write(code)
        os.replace(tmp_path, proto_path)

        with _cloud_lock:
            _cloud['status']        = 'ok'
            _cloud['inject_count'] += 1

        print(str(datetime.now()) + ' [NEXUS] Protocolo guardado en ' + proto_path)
        return jsonify({'ok': True, 'path': proto_path})

    except Exception as e:
        print(str(datetime.now()) + ' [NEXUS] Error en injectProtocol: ' + str(e))
        return jsonify({'error': 'No se pudo guardar el protocolo'}), 500


initialiseAll()
Thread(target=_buscarReactores, daemon=True).start()

if __name__ == '__main__':
    application.run(debug=False, threaded=True, host='192.168.7.2', port=5000)

print(str(datetime.now()) + ' Start Up Complete')
