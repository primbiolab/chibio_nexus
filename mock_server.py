"""
mock_server.py — Servidor de desarrollo Chi.Bio Nexus
=====================================================
Simula 3 reactores (M0, M1, M2) con datos fluctuantes realistas.
No requiere BeagleBone, hardware, ni dependencias de Adafruit.

Uso:
    pip install flask
    python mock_server.py

Abre en el navegador: http://localhost:5000
"""

import os
import ast
import copy
import csv
import math
import random
import json
import time
from collections import deque
from datetime import datetime
from threading import Lock
from flask import Flask, render_template, jsonify, request
from prompts import GENERATE_PROTOCOL_SYSTEM

# ── IA (opcional — requiere config.py con ANTHROPIC_API_KEY) ─────
try:
    import config as _config
    ANTHROPIC_API_KEY = getattr(_config, 'ANTHROPIC_API_KEY', '')
except ImportError:
    ANTHROPIC_API_KEY = ''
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

# ── Configuración ────────────────────────────────────────────────
# Cuando corre empacado por PyInstaller (--onefile), los datos extra
# (templates/, static/) se extraen en sys._MEIPASS, no junto al .exe.
import sys
BASE_DIR     = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
TEMPLATE_DIR = os.path.join(BASE_DIR, 'templates')
STATIC_DIR   = os.path.join(BASE_DIR, 'static')

app = Flask(__name__, template_folder=TEMPLATE_DIR, static_folder=STATIC_DIR)
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0

# ── Estado del servidor mock ─────────────────────────────────────
_start_time = time.time()
_ui_device  = 'M0'

def _resolveM(M):
    # Espejo de app.py: '0' = "lo que la pestaña tenga seleccionado" (compat, sin M explícito).
    return _ui_device if M == '0' else M

_cloud = {
    'status'       : 'idle',
    'error_msg'    : '',
    'inject_count' : 0,
}

# Parámetros independientes por reactor para que cada uno tenga
# su propia "personalidad" biológica en la simulación
_REACTOR_CFG = {
    'M0': {'od_base': 0.45, 'od_amp': 0.12, 'od_freq': 0.08,  'temp_base': 37.0, 'stir': 0.65, 'running': True,  'fsm': 2.0, 'pump1': 0.12},
    'M1': {'od_base': 0.31, 'od_amp': 0.08, 'od_freq': 0.11,  'temp_base': 34.5, 'stir': 0.50, 'running': True,  'fsm': 5.0, 'pump1': 0.08},
    'M2': {'od_base': 0.58, 'od_amp': 0.15, 'od_freq': 0.065, 'temp_base': 36.0, 'stir': 0.72, 'running': False, 'fsm': 0.0, 'pump1': 0.00},
}

# Overrides mutables por reactor — escritos por Set* endpoints, mergeados en _build_sysdata
_REACTOR_MUT = {dev: {} for dev in ('M0', 'M1', 'M2')}


def _merge_mut(base: dict, device_id: str) -> dict:
    for key, overrides in _REACTOR_MUT.get(device_id, {}).items():
        if key in base and isinstance(base[key], dict):
            base[key].update(overrides)
    return base

# ── Protocolo de experimento simulado ─────────────────────────────
# Mantener 37°C y OD 0.3 por 4h, luego OD 0.5 por otras 4h (ciclo se repite).
# TIME_SCALE comprime el tiempo simulado para verlo avanzar en minutos reales
# en vez de horas (60x → ciclo completo de 8h dura 8 min reales).
PROTOCOL_TEMP           = 37.0
PROTOCOL_OD_PHASE1      = 0.3
PROTOCOL_OD_PHASE2      = 0.5
PROTOCOL_PHASE_DURATION = 4 * 3600   # segundos simulados (4h)
PROTOCOL_CYCLE          = 2 * PROTOCOL_PHASE_DURATION
TIME_SCALE              = 60.0

def _protocol_od_target(t_real: float) -> float:
    """OD objetivo del protocolo según tiempo real transcurrido (comprimido)."""
    if t_real <= 0:
        return PROTOCOL_OD_PHASE1
    t_sim = t_real * TIME_SCALE
    t_in_cycle = t_sim % PROTOCOL_CYCLE
    return PROTOCOL_OD_PHASE1 if t_in_cycle < PROTOCOL_PHASE_DURATION else PROTOCOL_OD_PHASE2

# ── Generador de sysData simulado ────────────────────────────────
def _make_record(length: int, base: float, amp: float, freq: float, noise: float = 0.02) -> str:
    """Genera una serie temporal como string separado por comas."""
    vals = []
    for i in range(length):
        v = base + amp * math.sin(freq * i) + random.gauss(0, noise)
        vals.append(round(max(0.0, v), 4))
    return ','.join(str(v) for v in vals)

def _make_od_record(length: int, t_now: float, amp: float, freq: float, noise: float = 0.02, spacing: float = 60.0) -> str:
    """Serie de OD que sigue el target del protocolo (escalón en la fase de 4h)."""
    vals = []
    for i in range(length):
        sample_t = t_now - (length - 1 - i) * spacing
        target = _protocol_od_target(sample_t)
        v = target + amp * math.sin(freq * i) + random.gauss(0, noise)
        vals.append(round(max(0.0, v), 4))
    return ','.join(str(v) for v in vals)

def _make_od_target_record(length: int, t_now: float, spacing: float = 60.0) -> str:
    """Serie del target de OD — refleja el escalón 0.3 → 0.5 a las 4h."""
    vals = []
    for i in range(length):
        sample_t = t_now - (length - 1 - i) * spacing
        vals.append(str(_protocol_od_target(sample_t)))
    return ','.join(vals)

def _build_sysdata(device_id: str) -> dict:
    t    = time.time() - _start_time
    cfg  = _REACTOR_CFG.get(device_id, _REACTOR_CFG['M0'])
    n    = int(t / 5) + 40          # puntos en los records (crece con el tiempo)
    n    = min(n, 120)

    od_target_now = _protocol_od_target(t)
    od_now   = od_target_now + cfg['od_amp'] * math.sin(cfg['od_freq'] * t) + random.gauss(0, 0.005)
    od_now   = max(0.0, od_now)
    temp_now = PROTOCOL_TEMP + random.gauss(0, 0.08)
    running  = cfg['running']

    # Records de series temporales
    od_rec   = _make_od_record(n, t, cfg['od_amp'], cfg['od_freq'])
    od_tgt_rec = _make_od_target_record(n, t)
    mu_rec   = _make_record(n, 0.35,           0.10,           cfg['od_freq'] * 1.3, 0.015)
    t_ir_rec = _make_record(n, PROTOCOL_TEMP,  0.0,           0.0,  0.08)
    t_tgt_rec= ','.join([str(PROTOCOL_TEMP)] * n)
    t_int_rec= _make_record(n, PROTOCOL_TEMP - 0.5, 0.2,   0.025)
    t_ext_rec= _make_record(n, PROTOCOL_TEMP - 1.2, 0.3,   0.02)
    p1_rec   = _make_record(n, cfg['pump1'], 0.03, 0.05, 0.005) if running else ','.join(['0.0'] * n)
    time_rec = ','.join(str(round(i * 60, 1)) for i in range(n))

    present_devices = {f'M{i}': (1 if f'M{i}' in ['M0', 'M1', 'M2'] else 0) for i in range(8)}

    result = {
        'UIDevice'       : device_id,
        'present'        : 1,
        'presentDevices' : present_devices,
        'Version'        : {'value': 'Turbidostat V3.0', 'LED': 2},
        'DeviceID'       : f'MOCK-{device_id}-ABCD',

        'time': {'record': time_rec},

        'Experiment': {
            'indicator'   : 'USR0',
            'startTime'   : datetime.now().strftime('%H:%M:%S') if running else 'Waiting',
            'startTimeRaw': _start_time if running else 0,
            'ON'          : 1 if running else 0,
            'cycles'      : int(t / 60) if running else 0,
            'cycleTime'   : 60.0,
            'threadCount' : 0,
        },

        'OD': {
            'current'      : round(od_now, 4),
            'target'       : od_target_now,
            'default'      : 0.5,
            'max'          : 10,
            'min'          : 0,
            'record'       : od_rec,
            'targetrecord' : od_tgt_rec,
            'Measuring'    : 0,
            'ON'           : 1 if running else 0,
            'Integral'     : 0.0,
            'Integral2'    : 0.0,
            'device'       : 'LASER650',
        },

        'OD0': {
            'target' : 1240.0,
            'raw'    : 1238.0 + random.gauss(0, 2),
            'max'    : 100000.0,
            'min'    : 0.0,
        },

        'GrowthRate': {
            'current': round(0.35 + 0.05 * math.sin(0.04 * t), 4),
            'record' : mu_rec,
            'default': 2.0,
        },

        'Thermostat': {
            'default'   : PROTOCOL_TEMP,
            'target'    : PROTOCOL_TEMP,
            'max'       : 50.0,
            'min'       : 0.0,
            'ON'        : 1 if running else 0,
            'record'    : t_tgt_rec,
            'cycleTime' : 30.0,
            'Integral'  : 0.0,
            'last'      : -1,
        },

        'ThermometerExternal': {'current': round(temp_now - 1.2, 3), 'record': t_ext_rec},
        'ThermometerInternal': {'current': round(temp_now - 0.5, 3), 'record': t_int_rec},
        'ThermometerIR'      : {'current': round(temp_now, 3),       'record': t_ir_rec},

        'Volume': {'target': 20.0, 'max': 20.0, 'min': 0.0, 'ON': 0},

        'Stir': {
            'target' : cfg['stir'] if running else 0.0,
            'default': cfg['stir'],
            'max'    : 1.0,
            'min'    : 0.0,
            'ON'     : 1 if running else 0,
        },

        'Pump1': {'target': round(cfg['pump1'], 4), 'default': 0.0, 'max': 1.0, 'min': -1.0, 'direction': 1.0, 'ON': 1 if (running and cfg['pump1'] > 0) else 0, 'record': p1_rec, 'thread': 0},
        'Pump2': {'target': 0.0, 'default': 0.0, 'max': 1.0, 'min': -1.0, 'direction': 1.0, 'ON': 0, 'record': ','.join(['0.0'] * n), 'thread': 0},
        'Pump3': {'target': 0.0, 'default': 0.0, 'max': 1.0, 'min': -1.0, 'direction': 1.0, 'ON': 0, 'record': ','.join(['0.0'] * n), 'thread': 0},
        'Pump4': {'target': 0.0, 'default': 0.0, 'max': 1.0, 'min': -1.0, 'direction': 1.0, 'ON': 0, 'record': ','.join(['0.0'] * n), 'thread': 0},

        'Custom': {
            'Status' : cfg['fsm'],
            'default': 0.0,
            'Program': 'C8',
            'ON'     : 1 if running else 0,
            'param1' : 0, 'param2': 0, 'param3': 0.0,
            'record' : [],
        },

        'Heat'    : {'default': 0.0, 'target': 0.0, 'max': 1.0, 'min': 0.0, 'ON': 0, 'record': []},
        'Chemostat': {'ON': 0, 'p1': 0.0, 'p2': 0.1},
        'Zigzag'  : {'ON': 0, 'Zig': 0.04, 'target': 0.0, 'SwitchPoint': 0},

        # LEDs (todos apagados por defecto en mock)
        'LEDB'    : {'WL': '457',  'default': 0.1, 'target': 0.0, 'max': 1.0, 'min': 0.0, 'ON': 0},
        'LEDC'    : {'WL': '500',  'default': 0.1, 'target': 0.0, 'max': 1.0, 'min': 0.0, 'ON': 0},
        'LEDD'    : {'WL': '523',  'default': 0.1, 'target': 0.0, 'max': 1.0, 'min': 0.0, 'ON': 0},
        'LEDF'    : {'WL': '623',  'default': 0.1, 'target': 0.0, 'max': 1.0, 'min': 0.0, 'ON': 0},
        'LEDG'    : {'WL': '6500K','default': 0.1, 'target': 0.0, 'max': 1.0, 'min': 0.0, 'ON': 0},
        'LEDH'    : {'WL': '600',  'default': 0.1, 'target': 0.0, 'max': 1.0, 'min': 0.0, 'ON': 0},
        'LEDI'    : {'WL': '550',  'default': 0.1, 'target': 0.0, 'max': 1.0, 'min': 0.0, 'ON': 0},
        'LEDV'    : {'WL': 'White','default': 0.1, 'target': 0.0, 'max': 1.0, 'min': 0.0, 'ON': 0, 'ScaleFactor': 0.4},
        'LASER650': {'name': 'LASER650', 'default': 0.5, 'target': 0.0, 'max': 1.0, 'min': 0.0, 'ON': 0},
        'UV'      : {'WL': 'UV',   'default': 0.5, 'target': 0.0, 'max': 1.0, 'min': 0.0, 'ON': 0},

        'Terminal': {'text': [
            {'time': '12:04', 'msg': 'Cycle 3 Started'},
            {'time': '12:03', 'msg': 'Cycle 2 Complete'},
            {'time': '12:01', 'msg': '[MOCK] ' + device_id + ' activo'},
            {'time': '12:01', 'msg': 'Cycle 2 Started'},
            {'time': '12:00', 'msg': 'Cycle 1 Complete'},
            {'time': '11:59', 'msg': 'Cycle 1 Started'},
            {'time': '11:58', 'msg': 'Experiment Started'},
            {'time': '11:57', 'msg': 'System Initialised'},
        ]},

        'FP1': {'ON': 0, 'LED': 0, 'BaseBand': 0, 'Emit1Band': 0, 'Emit2Band': 0,
                'Base': random.uniform(0, 0.1), 'Emit1': random.uniform(0, 0.05), 'Emit2': 0.0,
                'BaseRecord': [], 'Emit1Record': [], 'Emit2Record': [], 'Gain': 0},
        'FP2': {'ON': 0, 'LED': 0, 'BaseBand': 0, 'Emit1Band': 0, 'Emit2Band': 0,
                'Base': 0.0, 'Emit1': 0.0, 'Emit2': 0.0,
                'BaseRecord': [], 'Emit1Record': [], 'Emit2Record': [], 'Gain': 0},
        'FP3': {'ON': 0, 'LED': 0, 'BaseBand': 0, 'Emit1Band': 0, 'Emit2Band': 0,
                'Base': 0.0, 'Emit1': 0.0, 'Emit2': 0.0,
                'BaseRecord': [], 'Emit1Record': [], 'Emit2Record': [], 'Gain': 0},

        'AS7341': {
            'spectrum': {
                'nm410': round(random.uniform(800, 1200)),
                'nm440': round(random.uniform(900, 1400)),
                'nm470': round(random.uniform(1100, 1600)),
                'nm510': round(random.uniform(1000, 1500)),
                'nm550': round(random.uniform(1200, 1800)),
                'nm583': round(random.uniform(950,  1400)),
                'nm620': round(random.uniform(700,  1100)),
                'nm670': round(random.uniform(600,  1000)),
                'CLEAR': round(random.uniform(5000, 8000)),
                'NIR'  : round(random.uniform(2000, 4000)),
                'DARK' : round(random.uniform(50, 200)),
                'ExtGPIO': 0, 'ExtINT': 0, 'FLICKER': 0,
            },
            'channels': {k: 0 for k in ['nm410','nm440','nm470','nm510','nm550','nm583','nm620','nm670','CLEAR','NIR','DARK','ExtGPIO','ExtINT','FLICKER']},
            'current': {f'ADC{i}': 0 for i in range(6)},
        },
    }
    return _merge_mut(result, device_id)


# ── Validador AST del FSM inyectado (espejo de app.py, ver HF-01) ───
def _fsm_dedent(code):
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


# ── Rutas Flask ──────────────────────────────────────────────────

@app.before_request
def block_csrf():
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
        if request.headers.get('X-Requested-With') != 'XMLHttpRequest':
            return jsonify({'error': 'CSRF: missing X-Requested-With header'}), 403

@app.route('/mobile-blocked')
def mobile_blocked():
    return render_template('mobile_blocked.html'), 403

@app.errorhandler(404)
def not_found(e):
    return render_template('404.html'), 404

@app.route('/')
def index():
    data = _build_sysdata(_ui_device)
    return render_template('index.html', **data)

@app.route('/architect')
def architect():
    return render_template('architect.html')

@app.route('/getSysdata/', defaults={'M': '0'})
@app.route('/getSysdata/<M>')
def getSysdata(M):
    return jsonify(_build_sysdata(_resolveM(M)))

@app.route('/getCloudStatus/')
def getCloudStatus():
    return jsonify({
        'status'       : _cloud['status'],
        'error_msg'    : _cloud['error_msg'],
        'inject_count' : _cloud['inject_count'],
    })

# ── CO2 (módulo en la Pi → /co2/) — paridad con app.py ────────────
_co2_buf  = deque(maxlen=1440)
_co2_lock = Lock()
CO2_DIR   = os.path.dirname(os.path.abspath(__file__))
_CO2_LIMITS = {'ppm': (0, 40000), 'temp': (-40, 85), 'hum': (0, 100)}

_co2_modulo = {'ts': 0, 'estado': None}
_co2_cfg = {'periodo_min': 30.0}
_CO2_ITEMS = ('CO2', 'CO2Aire', 'CO2Recirc', 'CO2Valve')   # ítems del bloque de Architect
_CO2_MOD_CAMPOS = ('fase', 'corriendo', 'ciclos', 'modo', 'ppm', 'od', 'valvula',
                   'bombas', 'periodo_min', 'error', 'ultima')
# Aquí no hay Raspberry Pi: el mock simula el módulo para poder desarrollar la interfaz.
_co2_sim = {'fase': 'parada', 'corriendo': False, 'ciclos': 0, 'modo': 'secuencia',
            'ppm': 450, 'od': 0.4, 'valvula': 'abierta',
            'bombas': {'aire': False, 'recirculacion': False},
            'periodo_min': 30.0, 'error': '', 'ultima': None}


def _co2_guardar(row):
    with _co2_lock:
        _co2_buf.append(row)
        path = os.path.join(CO2_DIR, 'co2_' + time.strftime('%Y-%m-%d') + '.csv')
        nuevo = not os.path.exists(path)
        with open(path, 'a', newline='') as f:
            w = csv.writer(f)
            if nuevo:
                w.writerow(['ts', 'ppm', 'temp', 'hum'])
            w.writerow([row['ts'], row['ppm'], row.get('temp', ''), row.get('hum', '')])

@app.route('/co2/', methods=['POST'])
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

@app.route('/co2/', methods=['GET'])
def co2_get():
    try:
        n = min(max(request.args.get('n', 720, type=int), 1), 1440)
        with _co2_lock:
            serie = list(_co2_buf)[-n:]
        return jsonify({'last': serie[-1] if serie else None, 'series': serie})
    except Exception:
        return jsonify({'error': 'no se pudo leer'}), 500

@app.route('/co2/modulo/', methods=['POST'])
def co2_modulo_post():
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
        return jsonify({'ok': True, 'viva': True})
    except Exception:
        return jsonify({'error': 'no se pudo guardar el estado del módulo'}), 500

@app.route('/co2/modulo/', methods=['GET'])
def co2_modulo_get():
    try:
        with _co2_lock:
            ts, estado = _co2_modulo['ts'], _co2_modulo['estado']
        if estado is None:          # sin Pi real, el mock muestra su propia simulación
            estado, ts = _co2_sim, int(time.time())
        return jsonify({'estado': estado,
                        'edad_s': int(time.time()) - ts if ts else None})
    except Exception:
        return jsonify({'error': 'no se pudo leer el estado del módulo'}), 500

@app.route('/co2/orden/', methods=['POST'])
def co2_orden():
    """En app.py esto reenvía a la Pi; aquí se aplica a la simulación."""
    try:
        d = request.get_json(silent=True)
        if not isinstance(d, dict):
            return jsonify({'error': 'JSON inválido'}), 400
        return jsonify(_co2_aplicar(d))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception:
        return jsonify({'error': 'el módulo de CO2 no responde'}), 503

def _co2_aplicar(d):
    """Aplica una orden a la simulación y devuelve su estado. ValueError si la orden no vale."""
    accion = d.get('accion')
    if accion == 'arrancar':
        if 'periodo_min' in d:
            p = float(d['periodo_min'])
            if not 1.0 <= p <= 720.0:
                raise ValueError('periodo fuera de rango')
            _co2_sim['periodo_min'] = p
        _co2_sim.update(corriendo=True, fase='purga', modo='secuencia',
                        valvula='abierta', bombas={'aire': True, 'recirculacion': True})
    elif accion == 'detener':
        _co2_sim.update(corriendo=False, fase='parada', modo='secuencia',
                        valvula='abierta', bombas={'aire': False, 'recirculacion': False})
    elif accion == 'manual':
        _co2_sim.update(corriendo=False, fase='parada', modo='manual')
        if d.get('valvula') in ('abierta', 'cerrada'):
            _co2_sim['valvula'] = d['valvula']
        if d.get('bomba') in _co2_sim['bombas']:
            _co2_sim['bombas'][d['bomba']] = bool(d.get('on'))
        if _co2_sim['bombas']['aire']:
            _co2_sim['valvula'] = 'abierta'
    else:
        raise ValueError('accion desconocida')
    return _co2_sim

def _co2_item_on(item, force):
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
    _co2_aplicar(orden)
    return ('', 204)

@app.route('/changeDevice/<M>', methods=['POST'])
def changeDevice(M):
    global _ui_device
    if M not in ['M0', 'M1', 'M2']:
        return jsonify({'error': 'Dispositivo no presente'}), 400
    _ui_device = M
    print(f'[MOCK] Dispositivo cambiado a {M}')
    return ('', 204)

@app.route('/scanDevices/<which>', methods=['POST'])
def scanDevices(which):
    print(f'[MOCK] Escaneo solicitado: {which}')
    return ('', 204)

@app.route('/Experiment/<int:on>/<M>', methods=['POST'])
def experiment(on, M):
    global _REACTOR_CFG, _REACTOR_MUT
    M = _resolveM(M)
    _REACTOR_CFG[M]['running'] = bool(on)
    # Limpiar overrides de ON para que los actuadores reflejen el nuevo estado del experimento
    for key in list(_REACTOR_MUT.get(M, {}).keys()):
        _REACTOR_MUT[M][key].pop('ON', None)
    print(f'[MOCK] Experimento {"INICIADO" if on else "DETENIDO"} en {M}')
    return ('', 204)

@app.route('/ExperimentReset', defaults={'M': '0'}, methods=['POST'])
@app.route('/ExperimentReset/<M>', methods=['POST'])
def experimentReset(M):
    global _start_time, _REACTOR_CFG, _REACTOR_MUT
    M = _resolveM(M)
    _start_time = time.time()
    _REACTOR_CFG[M]['running'] = False
    _REACTOR_CFG[M]['fsm']     = 0.0
    _REACTOR_MUT[M] = {}
    print(f'[MOCK] Experimento RESET en {M}')
    return ('', 204)

# Endpoints especializados — simulan cambio de estado visible en sysData
@app.route('/Direction/<pump>/<M>', methods=['POST'])
def direction(pump, M):
    global _REACTOR_CFG, _ui_device
    dev = M if M in _REACTOR_CFG else _ui_device
    if pump == 'Pump1' and dev in _REACTOR_CFG:
        _REACTOR_CFG[dev]['pump1'] *= -1
    print(f'[MOCK] Dirección {pump} invertida en {dev}')
    return ('', 204)

@app.route('/SetFPMeasurement/<fp>/<exc>/<base>/<em1>/<em2>/<gain>', defaults={'M': '0'}, methods=['POST'])
@app.route('/SetFPMeasurement/<fp>/<exc>/<base>/<em1>/<em2>/<gain>/<M>', methods=['POST'])
def setFPMeasurement(fp, exc, base, em1, em2, gain, M):
    # Espejo de app.py: flip-toggle. Off→On guarda LED/BaseBand/Emit1Band/Emit2Band/Gain
    # (necesario para que los selects de FP sobrevivan a un recargo — ver nexus.js).
    M = _resolveM(M)
    mut = _REACTOR_MUT.setdefault(M, {}).setdefault(fp, {})
    if mut.get('ON'):
        mut['ON'] = 0
    else:
        mut['ON'] = 1
        mut['LED'] = exc
        mut['BaseBand'] = base
        mut['Emit1Band'] = em1
        mut['Emit2Band'] = em2
        mut['Gain'] = gain
    print(f'[MOCK] FP config: {fp} -> ON={mut["ON"]} exc={exc} base={base} em1={em1} em2={em2} gain={gain} en {M}')
    return ('', 204)

@app.route('/CalibrateOD/<param>/<M>/<raw>/<actual>', methods=['POST'])
def calibrateOD(param, M, raw, actual):
    print(f'[MOCK] CalibrateOD {param} raw={raw} actual={actual} en {M}')
    return ('', 204)

@app.route('/GetSpectrum/<gain>/<M>', methods=['POST'])
def getSpectrum(gain, M):
    print(f'[MOCK] GetSpectrum gain={gain} en {M}')
    return ('', 204)

@app.route('/MeasureFP/<M>', methods=['POST'])
def measureFP(M):
    print(f'[MOCK] MeasureFP en {M}')
    return ('', 204)

# Endpoints de control — mutan _REACTOR_MUT y responden 204
@app.route('/SetOutputTarget/<param>/<M>/<val>', methods=['POST'])
def setOutputTarget(param, M, val):
    global _REACTOR_MUT, _REACTOR_CFG
    M = _resolveM(M)
    try:
        fval = float(val)
    except ValueError:
        return ('', 204)
    if param == 'CO2':
        _co2_cfg['periodo_min'] = min(720.0, max(1.0, fval))
        return ('', 204)
    mut = _REACTOR_MUT.setdefault(M, {}).setdefault(param, {})
    mut['target'] = fval
    # Propagar a cfg para que la simulación siga el nuevo target
    if param == 'OD':
        _REACTOR_CFG[M]['od_base'] = fval
    elif param == 'Thermostat':
        _REACTOR_CFG[M]['temp_base'] = fval
    elif param == 'Stir':
        _REACTOR_CFG[M]['stir'] = fval
    elif param == 'Pump1':
        _REACTOR_CFG[M]['pump1'] = fval
    print(f'[MOCK] SetOutputTarget {param}={fval} en {M}')
    return ('', 204)

@app.route('/SetOutputOn/<param>/<force>/<M>', methods=['POST'])
def setOutputOn(param, force, M):
    M = _resolveM(M)
    if param in _CO2_ITEMS:
        try:
            return _co2_item_on(param, int(force))
        except ValueError:
            return ('', 400)
    mut = _REACTOR_MUT.setdefault(M, {}).setdefault(param, {})
    if 'ON' not in mut:
        base_on = _build_sysdata(M).get(param, {}).get('ON', 0)
        mut['ON'] = 0 if base_on else 1
    else:
        mut['ON'] = 0 if mut['ON'] else 1
    print(f'[MOCK] SetOutputOn {param} -> ON={mut["ON"]} en {M}')
    return ('', 204)

@app.route('/SetCustom/<prog>/<state>', defaults={'M': '0'}, methods=['POST'])
@app.route('/SetCustom/<prog>/<state>/<M>', methods=['POST'])
def setCustom(prog, state, M):
    M = _resolveM(M)
    mut = _REACTOR_MUT.setdefault(M, {}).setdefault('Custom', {})
    cfg_running = _REACTOR_CFG[M]['running']
    currently_on = mut.get('ON', 1 if cfg_running else 0)
    if currently_on:
        mut['ON'] = 0
    else:
        mut['ON'] = 1
        mut['Program'] = prog
        try:
            mut['Status'] = float(state)
        except ValueError:
            mut['Status'] = 0.0
    print(f'[MOCK] SetCustom {prog} state={state} -> ON={mut["ON"]} en {M}')
    return ('', 204)

# Endpoints sin efecto en estado — solo log
_GENERIC_ENDPOINTS = [
    '/MeasureOD/<M>',
    '/MeasureTemp/<sensor>/<M>',
    '/SetOutputTarget/Volume/<M>/<val>',
    '/ClearTerminal/<M>',
]

def _generic_handler(**kwargs):
    print(f'[MOCK] {request.path}')
    return ('', 204)

for _path in _GENERIC_ENDPOINTS:
    app.add_url_rule(_path, endpoint=_path, view_func=_generic_handler, methods=['POST'])

# Endpoints de Nexus IA
@app.route('/analyzeProtocol/', methods=['POST'])
def analyzeProtocol():
    mock_code = (
        "# protocolo.py — MOCK\n"
        "def protocol(M, data):\n"
        "    data['Thermostat']['target'] = 37.0\n"
        "    if data['Experiment']['cycles'] < 240:\n"
        "        data['OD']['target'] = 0.3\n"
        "    else:\n"
        "        data['OD']['target'] = 0.5\n"
    )
    mock_analysis = (
        "El protocolo mantiene la temperatura en 37°C durante todo el experimento. "
        "Durante las primeras 4 horas (240 ciclos de 1 minuto) mantiene el OD objetivo "
        "en 0.3; transcurrido ese tiempo, cambia el OD objetivo a 0.5 y lo mantiene "
        "por otras 4 horas."
    )
    return jsonify({'analysis': mock_analysis, 'code': mock_code})

@app.route('/generateProtocol/', methods=['POST'])
def generateProtocol():
    if not ANTHROPIC_API_KEY:
        return jsonify({'error': 'config.py con ANTHROPIC_API_KEY no encontrado. Agrega tu clave de la API de Claude.'}), 500
    try:
        prompt_text = request.get_json().get('prompt', '').strip()
        if not prompt_text:
            return jsonify({'error': 'No se recibió prompt'}), 400
        system_prompt = GENERATE_PROTOCOL_SYSTEM  # Q8: prompt canónico compartido (prompts.py)
        import json as _json
        text = _ia_request(prompt_text, system_prompt)
        text_clean = text.strip()
        if text_clean.startswith('```'):
            text_clean = text_clean.split('\n', 1)[-1].rsplit('```', 1)[0].strip()
        parsed = _json.loads(text_clean)
        return jsonify({'ast': _json.dumps(parsed, ensure_ascii=False)})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/injectProtocol/', methods=['POST'])
def injectProtocol():
    global _cloud
    data = request.get_json()
    code = (data or {}).get('code', '').strip()
    if not code:
        return jsonify({'error': 'No se recibió código'}), 400

    executable = _fsm_dedent(code)
    try:
        tree = ast.parse(executable)
    except SyntaxError as syn:
        return jsonify({'error': 'Sintaxis inválida: ' + str(syn)}), 400
    try:
        _validate_protocol_ast(tree)
    except ValueError as v:
        return jsonify({'error': 'Protocolo no permitido: ' + str(v)}), 400

    _cloud['status']        = 'ok'
    _cloud['inject_count'] += 1
    print(f'[MOCK] Protocolo inyectado (#{_cloud["inject_count"]}) — {len(code)} chars')

    # Guardar en disco para pruebas locales (opcional)
    proto_path = os.path.join(BASE_DIR, 'protocolo_mock.py')
    with open(proto_path, 'w') as f:
        f.write(code)

    return jsonify({'ok': True, 'path': proto_path})


# ── Entry point ──────────────────────────────────────────────────
if __name__ == '__main__':
    print('\n' + '='*55)
    print('  Chi.Bio Nexus — Servidor Mock de Desarrollo')
    print('='*55)
    print(f'  Reactores activos : M0, M1, M2')
    print(f'  Templates         : {TEMPLATE_DIR}')
    print(f'  Static            : {STATIC_DIR}')
    print(f'  URL               : http://localhost:5000')
    print('='*55 + '\n')
    app.run(debug=False, host='127.0.0.1', port=5000)
