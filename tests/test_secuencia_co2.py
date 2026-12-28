"""Pruebas de la máquina de estados de medición de CO2 (co2_pi/secuencia.py).

`secuencia.py` es lógica pura a propósito: no importa lgpio ni serial, así que corre en
Windows sin la Raspberry Pi. Lo que se prueba aquí es lo que no se puede comprobar mirando
el hardware: que cada fase dure lo que debe, que la ventana se corte por el motivo correcto
y que la pendiente ajustada sea la real.

Ejecutar:  python -m pytest tests/test_secuencia_co2.py -v
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'co2_pi'))

import secuencia as sq  # noqa: E402


def cfg(**kw):
    c = sq.Config()
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def correr(seq, ppm_de_t, segundos, paso=1.0, od_de_t=None, t0=1000.0):
    """Avanza la secuencia `segundos` y devuelve (mediciones, fases vistas, últimos actuadores)."""
    mediciones, fases, act = [], [], sq.SEGURO
    t = t0
    while t < t0 + segundos:
        od = od_de_t(t - t0) if od_de_t else None
        act, med = seq.paso(t, ppm_de_t(t - t0), od)
        fases.append(seq.estado)
        if med:
            mediciones.append(med)
        t += paso
    return mediciones, fases, act


# ── ajuste ──

def test_ajustar_recupera_la_pendiente():
    puntos = [(t, 400 + 2.0 * t) for t in range(0, 300, 5)]   # 2 ppm/s = 120 ppm/min
    b, err, r2 = sq.ajustar(puntos)
    assert b == pytest.approx(120.0)
    assert r2 == pytest.approx(1.0)
    assert err < 1e-6


def test_ajustar_con_menos_de_tres_puntos_no_opina():
    b, err, r2 = sq.ajustar([(0, 400), (1, 402)])
    assert b == 0.0 and err == float('inf') and r2 == 0.0


def test_ajustar_una_linea_plana_da_pendiente_cero():
    b, _, _ = sq.ajustar([(t, 450.0) for t in range(0, 100, 5)])
    assert b == pytest.approx(0.0)


# ── control ──

def test_arranca_parada_y_en_estado_seguro():
    seq = sq.Secuencia()
    assert not seq.corriendo
    act, med = seq.paso(1000.0, 1500)
    assert act == sq.SEGURO and med is None


def test_detener_vuelve_al_estado_seguro():
    seq = sq.Secuencia()
    seq.arrancar(1000.0)
    seq.detener()
    act, _ = seq.paso(1200.0, 2000)
    assert act == sq.SEGURO and not seq.corriendo


# ── purga ──

def test_la_purga_termina_cuando_la_lectura_se_aplana():
    """Y no al cruzar un valor fijo: el aire del laboratorio estaba a 1410 ppm el
    2026-12-10, así que un umbral absoluto de 600 ppm no se habría cumplido nunca."""
    seq = sq.Secuencia(cfg(purga_meseta_ppm=40, purga_meseta_s=20, purga_max_s=240))
    seq.arrancar(1000.0)
    # Baja de 3000 al ambiente del cuarto (1410) y se queda ahí.
    _, fases, _ = correr(seq, lambda t: max(3000 - 100 * t, 1410), 80)
    assert sq.ASENTAMIENTO in fases
    assert fases.index(sq.ASENTAMIENTO) < 60, 'debe acabar mucho antes del máximo'


def test_la_purga_no_termina_mientras_la_lectura_sigue_bajando():
    seq = sq.Secuencia(cfg(purga_meseta_ppm=40, purga_meseta_s=20, purga_max_s=240))
    seq.arrancar(1000.0)
    _, fases, _ = correr(seq, lambda t: 3000 - 5 * t, 100)
    assert set(fases) == {sq.PURGA}


def test_la_purga_se_rinde_al_llegar_al_maximo():
    seq = sq.Secuencia(cfg(purga_meseta_ppm=40, purga_meseta_s=20, purga_max_s=30))
    seq.arrancar(1000.0)
    _, fases, _ = correr(seq, lambda t: 3000 - 5 * t, 40)
    assert sq.ASENTAMIENTO in fases, 'sin corte por tiempo la purga se quedaría colgada'


def test_durante_la_purga_la_valvula_esta_abierta_y_sopla_el_aire():
    seq = sq.Secuencia()
    seq.arrancar(1000.0)
    seq.paso(1001.0, 3000)
    act = seq.actuadores()
    assert act.valvula == sq.ABIERTA and act.aire and act.recirculacion


# ── asentamiento ──

def test_el_asentamiento_cierra_la_valvula_y_apaga_el_aire():
    seq = sq.Secuencia(cfg(purga_max_s=5, asentamiento_s=100))
    seq.arrancar(1000.0)
    correr(seq, lambda t: 3000, 20)
    act = seq.actuadores()
    assert seq.estado == sq.ASENTAMIENTO
    assert act.valvula == sq.CERRADA and not act.aire and act.recirculacion


def test_los_puntos_del_asentamiento_se_descartan():
    """El sensor tarda ~2 min en responder: si esos datos entraran, la pendiente saldría mal."""
    seq = sq.Secuencia(cfg(purga_max_s=5, asentamiento_s=20,
                           registro_max_s=60, min_puntos=10_000))
    seq.arrancar(1000.0)
    correr(seq, lambda t: 400 + 50 * t, 27)   # rampa absurda durante el asentamiento
    assert seq.estado == sq.REGISTRO
    # Sin el borrado al entrar en REGISTRO aquí habría ~25 puntos del asentamiento.
    assert len(seq.puntos) <= 2, 'la ventana debe empezar vacía'


# ── registro ──

def test_un_ciclo_completo_mide_la_pendiente_real():
    seq = sq.Secuencia(cfg(purga_max_s=10, asentamiento_s=20,
                           registro_max_s=300, min_puntos=10_000))
    seq.arrancar(1000.0)
    # 150 ppm/min = 2,5 ppm/s, lo que da E. coli a OD 0,4
    med, _, _ = correr(seq, lambda t: 450 + 2.5 * max(t - 30, 0), 400)
    assert len(med) == 1
    m = med[0]
    assert m.pendiente_ppm_min == pytest.approx(150.0, rel=0.02)
    assert m.motivo == 'tiempo'
    assert m.r2 > 0.99


def test_la_ventana_se_corta_en_el_techo_del_sensor():
    seq = sq.Secuencia(cfg(purga_max_s=5, asentamiento_s=10, registro_max_s=600,
                           ppm_techo=4500, min_puntos=10_000))
    seq.arrancar(1000.0)
    med, _, _ = correr(seq, lambda t: 400 + 20 * t, 400)
    assert med and med[0].motivo == 'techo'
    assert med[0].ppm_final >= 4500


def test_la_ventana_se_corta_antes_cuando_ya_hay_precision():
    seq = sq.Secuencia(cfg(purga_max_s=5, asentamiento_s=10, registro_max_s=600,
                           min_puntos=20, error_rel_objetivo=0.02))
    seq.arrancar(1000.0)
    med, _, _ = correr(seq, lambda t: 450 + 2.5 * max(t - 15, 0), 300)
    assert med and med[0].motivo == 'precision'
    assert med[0].fin_s - med[0].inicio_s < 600


def test_una_senal_plana_no_corta_por_precision():
    """Lazo vacío o sin cultivo: pendiente ~0. Debe agotar el tiempo, no inventar precisión."""
    seq = sq.Secuencia(cfg(purga_max_s=5, asentamiento_s=10, registro_max_s=60, min_puntos=10))
    seq.arrancar(1000.0)
    med, _, _ = correr(seq, lambda t: 450, 200)
    assert med and med[0].motivo == 'tiempo'
    assert med[0].pendiente_ppm_min == pytest.approx(0.0, abs=1e-6)


def test_las_lecturas_perdidas_no_rompen_la_ventana():
    """El sensor falla ~8 % de las veces con UART por software: esos None se descartan."""
    seq = sq.Secuencia(cfg(purga_max_s=5, asentamiento_s=10, registro_max_s=200,
                           min_puntos=10_000))
    seq.arrancar(1000.0)
    ppm = lambda t: None if int(t) % 7 == 0 else 450 + 2.5 * max(t - 15, 0)  # noqa: E731
    med, _, _ = correr(seq, ppm, 300)
    assert med and med[0].pendiente_ppm_min == pytest.approx(150.0, rel=0.03)
    assert med[0].n_puntos > 100


def test_cada_llamada_es_una_muestra():
    """Contrato con servidor.py: `paso` cuenta un punto por llamada con lectura.

    El bucle gira cada 0,5 s y el sensor solo entrega cada 5 s. Si el llamador repitiera el
    mismo valor en cada vuelta, la ventana tendría 10 veces más puntos de los reales y el
    error del ajuste saldría 10 veces menor: cortaría por 'precision' sin haber medido.
    """
    seq = sq.Secuencia(cfg(purga_max_s=2, asentamiento_s=2,
                           registro_max_s=30, min_puntos=10_000))
    seq.arrancar(1000.0)
    med, _, _ = correr(seq, lambda t: 450 + 2.5 * t, 60)
    assert med[0].n_puntos == 30, 'una muestra por llamada, ni más ni menos'


# ── reposo y periodo ──

def test_el_reposo_abre_la_valvula_y_apaga_todo():
    seq = sq.Secuencia(cfg(purga_max_s=5, asentamiento_s=5, registro_max_s=10, min_puntos=10_000))
    seq.arrancar(1000.0)
    correr(seq, lambda t: 450, 40)
    assert seq.estado == sq.REPOSO
    assert seq.actuadores() == sq.SEGURO


def test_el_periodo_se_cuenta_desde_el_inicio_del_ciclo():
    seq = sq.Secuencia(cfg(periodo_s=120, purga_max_s=5, asentamiento_s=5,
                           registro_max_s=10, min_puntos=10_000))
    seq.arrancar(1000.0)
    med, _, _ = correr(seq, lambda t: 450, 300)
    assert len(med) == 3, 'ciclos que empiezan en 0, 120 y 240 s'
    # El periodo se cuenta desde que arranca el ciclo, no desde que termina la ventana:
    # así el ritmo no se descuelga aunque una medición dure más que otra. La tolerancia es
    # el paso del bucle: un cambio de fase se ve en la vuelta siguiente.
    assert med[1].inicio_s - med[0].inicio_s == pytest.approx(120.0, abs=1.5)
    assert med[2].inicio_s - med[1].inicio_s == pytest.approx(120.0, abs=1.5)


# ── conversión y OD ──

def test_el_ctr_sale_de_la_pendiente_y_los_volumenes():
    seq = sq.Secuencia(cfg(purga_max_s=5, asentamiento_s=10, registro_max_s=120,
                           min_puntos=10_000, v_gas_mmol=8.15, v_liquido_l=0.020))
    seq.arrancar(1000.0)
    med, _, _ = correr(seq, lambda t: 450 + 2.6 * max(t - 15, 0), 200)
    m = med[0]
    esperado = m.pendiente_ppm_min * 1e-6 * 8.15 * 60 / 0.020
    assert m.ctr_mmol_l_h == pytest.approx(esperado)
    assert m.ctr_mmol_l_h == pytest.approx(3.8, rel=0.1)   # E. coli a OD 0,4


def test_registra_el_od_al_principio_y_al_final_de_la_ventana():
    seq = sq.Secuencia(cfg(purga_max_s=5, asentamiento_s=10, registro_max_s=60,
                           min_puntos=10_000))
    seq.arrancar(1000.0)
    med, _, _ = correr(seq, lambda t: 450 + t, 120, od_de_t=lambda t: 0.4 + 0.001 * t)
    m = med[0]
    assert m.od_inicial == pytest.approx(0.415, abs=0.01)
    assert m.od_final > m.od_inicial
