"""Relación entre OD y CO2 a partir de las mediciones del módulo.

Lee los CSV que escribe servidor.py (`datos/mediciones_*.csv`, una fila por ventana) y saca:

  qCO2  — actividad por unidad de biomasa, de la recta CTR vs OD. Si la recta pasa por el
          origen, el modelo CTR = qCO2·X se sostiene; una ruptura señala un cambio de
          metabolismo (en E. coli, el paso a acetato o la entrada en estacionario).
  µ_CO2 — tasa de crecimiento de la pendiente de ln(CTR) frente al tiempo. No necesita el
          OD: si qCO2 es constante, CTR es proporcional a la biomasa. Es la medida que
          menos ruido trae, porque el OD hay que derivarlo.
  µ_OD  — lo mismo desde el OD, para comparar.

Se ejecuta en el PC, no en la Pi:  py -3.14 co2_pi/analisis.py [carpeta_de_datos]
"""
import glob
import locale
import os
import sys

import matplotlib
import numpy as np
import pandas as pd

matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402

try:
    locale.setlocale(locale.LC_NUMERIC, 'es_ES.UTF-8')
    plt.rcParams['axes.formatter.use_locale'] = True
except locale.Error:
    pass
plt.rcParams.update({'font.size': 10, 'axes.grid': True, 'grid.alpha': 0.3,
                     'axes.spines.top': False, 'axes.spines.right': False,
                     'legend.frameon': False, 'lines.linewidth': 1.3})

AZUL, NAR, VERDE, GRIS = '#1f5fa8', '#d9620c', '#2e8540', '#666666'
GDW_POR_OD = 0.59      # g de peso seco por litro y por unidad de OD (F12 del mapa de fuentes)
R2_MIN = 0.95          # ventanas con peor ajuste no entran en el análisis


def cargar(carpeta):
    rutas = sorted(glob.glob(os.path.join(carpeta, 'mediciones_*.csv')))
    if not rutas:
        sys.exit('No hay mediciones_*.csv en ' + carpeta)
    d = pd.concat([pd.read_csv(r) for r in rutas], ignore_index=True)
    d['fecha_hora'] = pd.to_datetime(d['fecha_hora'])
    d = d.sort_values('fecha_hora').reset_index(drop=True)
    d['h'] = (d['fecha_hora'] - d['fecha_hora'].iloc[0]).dt.total_seconds() / 3600
    d['od'] = d[['od_inicial', 'od_final']].mean(axis=1)
    d['x_gl'] = d['od'] * GDW_POR_OD
    d['qco2'] = d['ctr_mmol_l_h'] / d['x_gl'].replace(0, np.nan)
    return d


def recta(x, y):
    """Ajuste y = a·x + b. Devuelve (a, b, r2)."""
    if len(x) < 3:
        return np.nan, np.nan, np.nan
    a, b = np.polyfit(x, y, 1)
    r = np.corrcoef(x, y)[0, 1]
    return a, b, r * r


def exponencial(h, v):
    """Pendiente de ln(v) frente al tiempo en horas: la tasa de crecimiento."""
    ok = v > 0
    if ok.sum() < 3:
        return np.nan, np.nan
    mu, _, r2 = recta(h[ok], np.log(v[ok]))
    return mu, r2


def figura_tiempo(d, salida):
    fig, ax = plt.subplots(figsize=(7, 4))
    ax.plot(d['h'], d['od'], 'o-', color=AZUL, label='OD')
    ax.set_xlabel('Tiempo (h)')
    ax.set_ylabel('OD', color=AZUL)
    ax2 = ax.twinx()
    ax2.plot(d['h'], d['ctr_mmol_l_h'], 's-', color=NAR, label='CTR')
    ax2.set_ylabel('CTR (mmol L⁻¹ h⁻¹)', color=NAR)
    ax2.grid(False)
    ax.set_title('Crecimiento y producción de CO₂')
    fig.savefig(os.path.join(salida, 'co2_tiempo.png'), dpi=300, bbox_inches='tight')
    plt.close(fig)


def figura_relacion(d, a, b, r2, salida):
    fig, (ax, ax2) = plt.subplots(1, 2, figsize=(10, 4))
    ax.plot(d['od'], d['ctr_mmol_l_h'], 'o', color=AZUL)
    if np.isfinite(a):
        xs = np.linspace(0, d['od'].max() * 1.05, 50)
        ax.plot(xs, a * xs + b, '-', color=GRIS,
                label='CTR = %.2f·OD %+.2f  (R²=%.3f)' % (a, b, r2))
        ax.legend()
    ax.set_xlabel('OD')
    ax.set_ylabel('CTR (mmol L⁻¹ h⁻¹)')
    ax.set_title('Relación CTR–OD')

    ax2.plot(d['od'], d['qco2'], 'o-', color=VERDE)
    ax2.set_xlabel('OD')
    ax2.set_ylabel('qCO₂ (mmol gDW⁻¹ h⁻¹)')
    ax2.set_title('Actividad por biomasa\n(una caída señala cambio de metabolismo)')
    fig.tight_layout()
    fig.savefig(os.path.join(salida, 'co2_relacion.png'), dpi=300, bbox_inches='tight')
    plt.close(fig)


def main():
    carpeta = sys.argv[1] if len(sys.argv) > 1 else \
        os.path.join(os.path.dirname(os.path.abspath(__file__)), 'datos')
    d = cargar(carpeta)
    usables = d[(d['r2'] >= R2_MIN) & (d['ctr_mmol_l_h'] > 0) & d['od'].notna()]
    # Los mensajes van en ASCII: la consola de Windows es cp1252 y no imprime ≥ ni ⁻¹.
    print('%d mediciones leidas, %d usables (R2 >= %.2f y OD conocido)'
          % (len(d), len(usables), R2_MIN))
    if usables.empty:
        sys.exit('Sin mediciones usables: revisar el ajuste y la lectura de OD.')
    if len(usables) < len(d):
        print('  (%d descartadas por R2 bajo, CTR nulo o sin OD)' % (len(d) - len(usables)))

    a, b, r2 = recta(usables['od'].values, usables['ctr_mmol_l_h'].values)
    mu_co2, r2_co2 = exponencial(usables['h'].values, usables['ctr_mmol_l_h'].values)
    mu_od, r2_od = exponencial(usables['h'].values, usables['od'].values)

    print('\nqCO2 medio      %.2f mmol/gDW/h' % usables['qco2'].mean())
    print('CTR = %.3f*OD %+.3f   R2 = %.3f' % (a, b, r2))
    print('  La ordenada deberia ser ~0: si no, hay una fuga o una fuente de CO2 ajena.')
    print('mu desde el CO2  %.3f 1/h  (R2 = %.3f)' % (mu_co2, r2_co2))
    print('mu desde el OD   %.3f 1/h  (R2 = %.3f)' % (mu_od, r2_od))
    print('\nRecordatorio: a pH 7 un ~20 % del CO2 se queda disuelto (a pH 7,5, ~40 %).')
    print('El CTR del gas es un limite inferior; anotar el pH inicial y final.')

    salida = os.path.abspath(carpeta)   # junto a los datos, no dentro del repo
    figura_tiempo(usables, salida)
    figura_relacion(usables, a, b, r2, salida)
    print('\nFiguras en %s: co2_tiempo.png y co2_relacion.png' % salida)


if __name__ == '__main__':
    main()
