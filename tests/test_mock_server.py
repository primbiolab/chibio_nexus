"""
Suite de pruebas contra mock_server (simulador local, corre nativo en Windows).

Cubre las defensas que se endurecieron en los hotfixes v1.0.0 y que el mock
comparte con app.py:

  - HF-03  CSRF: gate por header X-Requested-With en toda mutación.
  - HF-01  RCE: /injectProtocol/ pasa por el validador AST (allowlist) antes
           de tocar disco; los payloads de escape deben rechazarse.
  - Contrato básico de los endpoints GET y de control.

El mock es HOY el origen del túnel Cloudflare, así que estas pruebas validan
superficie realmente expuesta. No requiere BeagleBone.

Ejecutar:  python -m pytest tests/test_mock_server.py -v
"""
import os
import json
import pytest

import mock_server

# Header que exige el gate CSRF (block_csrf) para cualquier POST/PUT/PATCH/DELETE.
XRW = {'X-Requested-With': 'XMLHttpRequest'}

# Ruta del archivo que injectProtocol escribe en éxito — se limpia entre pruebas.
_PROTO_MOCK = os.path.join(mock_server.BASE_DIR, 'protocolo_mock.py')


@pytest.fixture
def client():
    mock_server.app.config['TESTING'] = True
    with mock_server.app.test_client() as c:
        yield c


@pytest.fixture(autouse=True)
def _clean_proto():
    """Borra protocolo_mock.py antes y después para que no queden artefactos."""
    for _ in (0, 1):
        if os.path.exists(_PROTO_MOCK):
            os.remove(_PROTO_MOCK)
        yield
        break


# ─────────────────────────────────────────────────────────────
# HF-03 — CSRF gate
# ─────────────────────────────────────────────────────────────

def test_post_sin_header_csrf_rechazado(client):
    r = client.post('/changeDevice/M1')          # sin X-Requested-With
    assert r.status_code == 403
    assert 'CSRF' in r.get_json()['error']


def test_inject_sin_header_csrf_rechazado(client):
    r = client.post('/injectProtocol/', json={'code': 'x'})   # sin header
    assert r.status_code == 403


def test_get_no_requiere_header_csrf(client):
    r = client.get('/getSysdata/')               # GET no pasa por el gate
    assert r.status_code == 200


@pytest.mark.parametrize('verb', ['put', 'patch', 'delete'])
def test_csrf_gate_cubre_verbos_mutantes(client, verb):
    # El gate corre en before_request (antes del routing) → 403 sin header,
    # sin importar si la ruta soporta el verbo.
    r = getattr(client, verb)('/injectProtocol/')
    assert r.status_code == 403
    assert 'CSRF' in r.get_json()['error']


# ─────────────────────────────────────────────────────────────
# Contrato básico — GET
# ─────────────────────────────────────────────────────────────

def test_index_ok(client):
    r = client.get('/')
    assert r.status_code == 200


def test_ruta_inexistente_404_propia(client):
    r = client.get('/no-existe/%3Cscript%3Ealert(1)%3C/script%3E')
    assert r.status_code == 404
    html = r.get_data(as_text=True)
    assert 'RUTA NO ENCONTRADA' in html and 'href="/"' in html
    assert '<script>alert(1)' not in html and '&lt;script&gt;alert(1)' in html


def test_getsysdata_json_estructura(client):
    r = client.get('/getSysdata/')
    assert r.status_code == 200
    data = r.get_json()
    # _build_sysdata devuelve los campos del device activo directamente
    assert 'DeviceID' in data and 'Custom' in data


def test_cloudstatus_llaves(client):
    r = client.get('/getCloudStatus/')
    assert r.status_code == 200
    data = r.get_json()
    for k in ('status', 'error_msg', 'inject_count'):
        assert k in data


# ─────────────────────────────────────────────────────────────
# HF-01 — /injectProtocol/ acepta FSM legítimo
# ─────────────────────────────────────────────────────────────
#
# El compilador (architect.js) emite la rama `elif` con 4 espacios de
# indentación y el cuerpo con 8. _fsm_dedent quita 4 espacios de cada línea,
# dejando `if (program...):` en col 0 y el cuerpo a 4 → código válido.
# Reproducimos esa forma exacta para que el AST se PARSEE y sea el validador
# (no un error de sintaxis) quien decida.

def fsm(*body_lines):
    lines = ['    elif (program == "C1"):']
    lines += ['        ' + bl for bl in body_lines]
    return '\n'.join(lines)

FSM_VALIDO = fsm("SetOutputOn(M, 'Heat', 1)", 'addTerminal(M, "prueba")')
FSM_VALIDO_SLEEP = fsm('time.sleep(1)', 'MeasureOD(M)')


@pytest.mark.parametrize('code', [FSM_VALIDO, FSM_VALIDO_SLEEP])
def test_inject_fsm_valido_aceptado(client, code):
    r = client.post('/injectProtocol/', json={'code': code}, headers=XRW)
    assert r.status_code == 200, r.get_json()
    assert r.get_json()['ok'] is True


def test_inject_codigo_vacio_400(client):
    r = client.post('/injectProtocol/', json={'code': '   '}, headers=XRW)
    assert r.status_code == 400


def test_inject_sintaxis_invalida_400(client):
    r = client.post('/injectProtocol/', json={'code': fsm('x x x')}, headers=XRW)
    assert r.status_code == 400
    assert 'Sintaxis' in r.get_json()['error']


# ─────────────────────────────────────────────────────────────
# HF-01 — RCE cerrado: los payloads de escape deben rechazarse con 400
# Cada payload PARSEA (indentación correcta) → lo debe cortar el validador AST,
# no un error de sintaxis. Por eso exigimos el mensaje 'Protocolo no permitido'.
# ─────────────────────────────────────────────────────────────

RCE_PAYLOADS = {
    'globals_escape':  fsm('SetOutputOn.__globals__["os"].system("id")'),
    'dunder_import':   fsm('__import__("os").system("id")'),
    'eval':            fsm('eval("1+1")'),
    'exec':            fsm('exec("x=1")'),
    'open_file':       fsm('open("/etc/passwd")'),
    'import_stmt':     fsm('import os'),
    'attr_call_os':    fsm('os.system("id")'),
    'getattr':         fsm('getattr(SetOutputOn, "x")'),
    'class_escape':    fsm('SetOutputOn.__class__'),
    'lambda':          fsm('f = lambda: 1'),
    'list_comp':       fsm('x = [i for i in range(3)]'),
    'walrus':          fsm('(y := 5)'),
    'fstring_dunder':  fsm('addTerminal(M, f"{SetOutputOn.__globals__}")'),
    'subscript_dunder':fsm('SetOutputOn.__dict__["x"]'),
    'while_loop':      fsm('while True:\n            pass'),
    'limite_max':      fsm("sysData[M]['Heat']['max'] = 999.0"),
    'limite_min':      fsm("sysData[M]['Pump1']['min'] = -999.0"),
}


@pytest.mark.parametrize('name,code', list(RCE_PAYLOADS.items()), ids=list(RCE_PAYLOADS.keys()))
def test_inject_rce_rechazado(client, name, code):
    r = client.post('/injectProtocol/', json={'code': code}, headers=XRW)
    assert r.status_code == 400, f'{name} NO fue rechazado: {r.get_json()}'
    # Debe cortarlo el validador AST (no un error de sintaxis accidental)
    assert 'Protocolo no permitido' in r.get_json()['error'], \
        f'{name} rechazado por razón equivocada: {r.get_json()}'
    # y no debe haber escrito el protocolo a disco
    assert not os.path.exists(_PROTO_MOCK), f'{name} escribió protocolo_mock.py pese al 400'


# ─────────────────────────────────────────────────────────────
# Endpoints de control — camino feliz + validación de dispositivo
# ─────────────────────────────────────────────────────────────

def test_changedevice_valido_204(client):
    r = client.post('/changeDevice/M1', headers=XRW)
    assert r.status_code == 204


def test_changedevice_invalido_400(client):
    r = client.post('/changeDevice/ZZ', headers=XRW)
    assert r.status_code == 400


def test_setoutputon_204(client):
    r = client.post('/SetOutputOn/Heat/1/0', headers=XRW)
    assert r.status_code == 204


def test_setcustom_204(client):
    r = client.post('/SetCustom/C1/0', headers=XRW)
    assert r.status_code == 204


def test_experiment_toggle_204(client):
    assert client.post('/Experiment/1/0', headers=XRW).status_code == 204
    assert client.post('/Experiment/0/0', headers=XRW).status_code == 204


# ─────────────────────────────────────────────────────────────
# UIDevice por pestaña: SetOutputTarget/SetOutputOn antes ignoraban el M de la
# URL y siempre mutaban _ui_device (el flag global) — bug propio del mock,
# independiente del de app.py, pero necesario cerrar para que una demo de
# varias pestañas contra el mock tenga sentido. Ver docs/pendientes.md.
# ─────────────────────────────────────────────────────────────

def test_setoutputtarget_respeta_m_explicito_no_el_global(client):
    client.post('/changeDevice/M0', headers=XRW)
    stir_m0_antes = client.get('/getSysdata/M0').get_json()['Stir']['target']
    assert client.post('/SetOutputTarget/Stir/M1/0.42', headers=XRW).status_code == 204
    assert client.get('/getSysdata/M1').get_json()['Stir']['target'] == 0.42       # M1: el valor que mandé
    assert client.get('/getSysdata/M0').get_json()['Stir']['target'] == stir_m0_antes  # M0: intacto


def test_setoutputon_respeta_m_explicito_no_el_global(client):
    client.post('/changeDevice/M0', headers=XRW)
    heat_m0_antes = client.get('/getSysdata/M0').get_json()['Heat']['ON']
    heat_m1_antes = client.get('/getSysdata/M1').get_json()['Heat']['ON']
    assert client.post('/SetOutputOn/Heat/1/M1', headers=XRW).status_code == 204
    assert client.get('/getSysdata/M1').get_json()['Heat']['ON'] != heat_m1_antes  # M1: volteado
    assert client.get('/getSysdata/M0').get_json()['Heat']['ON'] == heat_m0_antes  # M0: intacto


def test_getsysdata_con_m_explicito_ignora_el_flag_global(client):
    client.post('/changeDevice/M2', headers=XRW)
    assert client.get('/getSysdata/M0').get_json()['UIDevice'] == 'M0'
    assert client.get('/getSysdata/').get_json()['UIDevice'] == 'M2'  # compat: sin M, resuelve contra el global


# ─────────────────────────────────────────────────────────────
# SetFPMeasurement era un stub puro (solo print, sin M en la URL ni persistencia):
# los selects de FP en nexus.js no podían sobrevivir a un recargo porque el servidor
# nunca guardaba nada. Ver docs/pendientes.md (selects FP tras recargar).
# ─────────────────────────────────────────────────────────────

def test_setfpmeasurement_persiste_y_respeta_m_explicito(client):
    client.post('/changeDevice/M0', headers=XRW)
    r = client.post('/SetFPMeasurement/FP1/LEDB/nm470/nm510/OFF/x10/M1', headers=XRW)
    assert r.status_code == 204
    fp1_m1 = client.get('/getSysdata/M1').get_json()['FP1']
    fp1_m0 = client.get('/getSysdata/M0').get_json()['FP1']
    assert fp1_m1['ON'] == 1
    assert fp1_m1['LED'] == 'LEDB'
    assert fp1_m1['BaseBand'] == 'nm470'
    assert fp1_m1['Emit1Band'] == 'nm510'
    assert fp1_m1['Emit2Band'] == 'OFF'
    assert fp1_m1['Gain'] == 'x10'
    assert fp1_m0['LED'] == 0   # M0 intacto (placeholder sin configurar)


def test_setfpmeasurement_flip_toggle_conserva_config_al_apagar(client):
    client.post('/SetFPMeasurement/FP2/LEDD/nm550/nm583/OFF/x2/M1', headers=XRW)  # enciende
    r = client.post('/SetFPMeasurement/FP2/LEDD/nm550/nm583/OFF/x2/M1', headers=XRW)  # apaga
    assert r.status_code == 204
    fp2 = client.get('/getSysdata/M1').get_json()['FP2']
    assert fp2['ON'] == 0
    assert fp2['LED'] == 'LEDD'   # apagar NO borra la config guardada (igual que app.py)


# ─────────────────────────────────────────────────────────────
# CO2 (Pi → /co2/modulo/ → gráfica en /co2/)
# ─────────────────────────────────────────────────────────────

@pytest.fixture
def co2_limpio(tmp_path, monkeypatch):
    monkeypatch.setattr(mock_server, 'CO2_DIR', str(tmp_path))
    mock_server._co2_buf.clear()
    yield tmp_path
    mock_server._co2_buf.clear()


def test_co2_get_vacio(client, co2_limpio):
    assert client.get('/co2/').get_json() == {'last': None, 'series': []}


def test_co2_n_limita_la_serie(client, co2_limpio):
    for i in range(5):
        mock_server._co2_guardar({'ts': i, 'ppm': 400 + i})
    d = client.get('/co2/?n=2').get_json()
    assert [p['ppm'] for p in d['series']] == [403, 404]


# ─────────────────────────────────────────────────────────────
# Módulo de CO2: estado empujado por la Pi y órdenes reenviadas
# ─────────────────────────────────────────────────────────────

ESTADO_PI = {
    'fase': 'registro', 'corriendo': True, 'ciclos': 3, 'modo': 'secuencia',
    'ppm': 1820, 'od': 0.42, 'valvula': 'cerrada',
    'bombas': {'aire': False, 'recirculacion': True}, 'periodo_min': 30.0, 'error': '',
    'ultima': {'pendiente_ppm_min': 151.2, 'ctr_mmol_l_h': 3.7, 'r2': 0.998,
               'n_puntos': 88, 'od_inicial': 0.41, 'od_final': 0.42, 'motivo': 'precision'},
}


@pytest.fixture
def modulo_limpio(co2_limpio):
    mock_server._co2_modulo.update(ts=0, estado=None)
    yield
    mock_server._co2_modulo.update(ts=0, estado=None)


def test_co2_modulo_post_sin_header_csrf_rechazado(client, modulo_limpio):
    assert client.post('/co2/modulo/', json=ESTADO_PI).status_code == 403


def test_co2_modulo_post_cachea_el_estado(client, modulo_limpio):
    assert client.post('/co2/modulo/', json=ESTADO_PI, headers=XRW).status_code == 200
    d = client.get('/co2/modulo/').get_json()
    assert d['estado']['fase'] == 'registro'
    assert d['estado']['ultima']['pendiente_ppm_min'] == 151.2
    assert d['edad_s'] is not None and d['edad_s'] < 5


def test_co2_modulo_post_tambien_alimenta_la_grafica(client, modulo_limpio):
    """Un solo envío de la Pi cada 5 s: lleva estado y lectura, para no duplicar tráfico."""
    client.post('/co2/modulo/', json=ESTADO_PI, headers=XRW)
    assert client.get('/co2/').get_json()['last']['ppm'] == 1820


def test_co2_modulo_post_descarta_campos_desconocidos(client, modulo_limpio):
    client.post('/co2/modulo/', json=dict(ESTADO_PI, intruso='<script>'), headers=XRW)
    assert 'intruso' not in client.get('/co2/modulo/').get_json()['estado']


@pytest.mark.parametrize('ppm', [-1, 99999, 'x', True, None])
def test_co2_modulo_post_con_ppm_malo_no_contamina_la_grafica(client, modulo_limpio, ppm):
    r = client.post('/co2/modulo/', json=dict(ESTADO_PI, ppm=ppm), headers=XRW)
    assert r.status_code == 200          # el estado se guarda igual: la fase sigue sirviendo
    assert client.get('/co2/').get_json()['series'] == []


@pytest.mark.parametrize('body', ['texto', [1, 2], 3])
def test_co2_modulo_post_no_dict_400(client, modulo_limpio, body):
    assert client.post('/co2/modulo/', json=body, headers=XRW).status_code == 400


def test_co2_orden_sin_header_csrf_rechazado(client):
    assert client.post('/co2/orden/', json={'accion': 'detener'}).status_code == 403


def test_co2_orden_arrancar_y_detener(client):
    d = client.post('/co2/orden/', json={'accion': 'arrancar'}, headers=XRW).get_json()
    assert d['corriendo'] is True
    d = client.post('/co2/orden/', json={'accion': 'detener'}, headers=XRW).get_json()
    assert d['corriendo'] is False
    assert d['valvula'] == 'abierta' and not any(d['bombas'].values())


def test_co2_orden_manual_la_bomba_de_aire_abre_la_valvula(client):
    """Enclavamiento: soplar contra la válvula cerrada presurizaría el vial."""
    client.post('/co2/orden/', json={'accion': 'manual', 'valvula': 'cerrada'}, headers=XRW)
    d = client.post('/co2/orden/', json={'accion': 'manual', 'bomba': 'aire', 'on': True},
                    headers=XRW).get_json()
    assert d['bombas']['aire'] is True and d['valvula'] == 'abierta'
    client.post('/co2/orden/', json={'accion': 'detener'}, headers=XRW)


@pytest.mark.parametrize('body', [
    {}, {'accion': 'formatear'}, {'accion': 'arrancar', 'periodo_min': 0},
    {'accion': 'arrancar', 'periodo_min': 100000}, [1, 2],
])
def test_co2_orden_invalida_400(client, body):
    assert client.post('/co2/orden/', json=body, headers=XRW).status_code == 400


def test_co2_modulo_post_responde_si_hay_alguien_mirando(client, modulo_limpio):
    r = client.post('/co2/modulo/', json=ESTADO_PI, headers=XRW)
    assert r.get_json()['viva'] is True


@pytest.mark.parametrize('item,force,campo,valor', [
    ('CO2Aire', 1, ('bombas', 'aire'), True),
    ('CO2Recirc', 1, ('bombas', 'recirculacion'), True),
    ('CO2Valve', 1, ('valvula',), 'cerrada'),
])
def test_set_output_on_item_co2_mueve_la_simulacion(client, modulo_limpio, item, force, campo, valor):
    mock_server._co2_sim.update(valvula='abierta', bombas={'aire': False, 'recirculacion': False})
    if item == 'CO2Valve':
        mock_server._co2_sim['bombas']['aire'] = False
    assert client.post('/SetOutputOn/%s/%d/M0' % (item, force), headers=XRW).status_code == 204
    est = mock_server._co2_sim
    for k in campo[:-1]:
        est = est[k]
    assert est[campo[-1]] == valor
    client.post('/co2/orden/', json={'accion': 'detener'}, headers=XRW)


def test_set_output_target_co2_fija_periodo(client, modulo_limpio):
    assert client.post('/SetOutputTarget/CO2/M0/45', headers=XRW).status_code == 204
    client.post('/SetOutputOn/CO2/1/M0', headers=XRW)
    assert mock_server._co2_sim['periodo_min'] == 45.0 and mock_server._co2_sim['corriendo'] is True
    client.post('/co2/orden/', json={'accion': 'detener'}, headers=XRW)
