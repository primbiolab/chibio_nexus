"""Máquina de estados de la medición de CO2: purga, asentamiento, registro y reposo.

Este módulo es lógica pura: no toca GPIO, ni el puerto serie, ni la red, y nunca duerme.
El llamador le pasa el tiempo y la última lectura, y recibe cómo deben quedar los actuadores
y, cuando una ventana termina, la medición ya ajustada. Por eso es lo único que se puede
probar sin hardware (ver tests/test_secuencia_co2.py).

Los tiempos y el porqué de cada uno están en chibio_nexus_proyecto/docs/modulo_co2/programacion_y_uso.md.
"""
import math
from dataclasses import dataclass, field

PARADA = 'parada'
PURGA = 'purga'
ASENTAMIENTO = 'asentamiento'
REGISTRO = 'registro'
REPOSO = 'reposo'

ABIERTA = 'abierta'
CERRADA = 'cerrada'


@dataclass(frozen=True)
class Actuadores:
    """Cómo debe quedar el hardware en este instante."""
    valvula: str
    aire: bool
    recirculacion: bool


# Estado seguro: válvula abierta (el vial no se presuriza) y todo apagado.
SEGURO = Actuadores(ABIERTA, False, False)


@dataclass
class Config:
    periodo_s: float = 1800.0        # una medición cada 30 min
    # La purga termina cuando la lectura deja de bajar, no al cruzar un valor fijo: el aire
    # del laboratorio puede estar a 1400 ppm y un umbral absoluto nunca se cumpliría.
    purga_meseta_ppm: float = 40.0
    purga_meseta_s: float = 20.0
    purga_max_s: float = 240.0
    asentamiento_s: float = 150.0    # T90 del sensor (<120 s) + mezcla del lazo
    registro_max_s: float = 450.0
    ppm_techo: float = 4500.0        # el sensor es de 400-5000 ppm
    error_rel_objetivo: float = 0.02
    min_puntos: int = 20
    v_gas_mmol: float = 8.15         # 280 mL a 37 °C y 75 kPa (Bogotá)
    v_liquido_l: float = 0.020


@dataclass
class Medicion:
    inicio_s: float
    fin_s: float
    n_puntos: int
    pendiente_ppm_min: float
    error_ppm_min: float
    r2: float
    ppm_inicial: float
    ppm_final: float
    ctr_mmol_l_h: float
    motivo: str
    od_inicial: float = None
    od_final: float = None


def ajustar(puntos):
    """Mínimos cuadrados sobre [(t_segundos, ppm)]. Devuelve (pendiente ppm/min, error, r²).

    El error es el error estándar de la pendiente: con él la ventana sabe cuándo ya midió
    suficiente y puede cerrarse antes de agotar el tiempo máximo.
    """
    n = len(puntos)
    if n < 3:
        return 0.0, float('inf'), 0.0
    tm = sum(t for t, _ in puntos) / n
    ym = sum(y for _, y in puntos) / n
    sxx = sum((t - tm) ** 2 for t, _ in puntos)
    sxy = sum((t - tm) * (y - ym) for t, y in puntos)
    syy = sum((y - ym) ** 2 for _, y in puntos)
    if sxx == 0:
        return 0.0, float('inf'), 0.0
    b = sxy / sxx
    sse = max(syy - b * sxy, 0.0)
    err = math.sqrt(sse / (n - 2) / sxx) if n > 2 else float('inf')
    r2 = (sxy * sxy) / (sxx * syy) if syy > 0 else 0.0
    return b * 60.0, err * 60.0, r2


class Secuencia:
    """Avanza de fase según el tiempo y las lecturas. Un objeto por módulo de CO2."""

    def __init__(self, cfg=None):
        self.cfg = cfg or Config()
        self.estado = PARADA
        self.t_fase = 0.0
        self.t_ciclo = 0.0
        self.puntos = []
        self.purga_muestras = []
        self.od_inicial = None
        self.od_ultimo = None
        self.ciclos = 0
        self.ultima = None

    # ── control ──
    def arrancar(self, ahora):
        self.estado = PURGA
        self.t_fase = self.t_ciclo = ahora
        self.puntos = []
        self.purga_muestras = []

    def detener(self):
        self.estado = PARADA
        self.puntos = []
        self.purga_muestras = []

    @property
    def corriendo(self):
        return self.estado != PARADA

    # ── avance ──
    def actuadores(self):
        if self.estado == PURGA:
            return Actuadores(ABIERTA, True, True)
        if self.estado in (ASENTAMIENTO, REGISTRO):
            return Actuadores(CERRADA, False, True)
        return SEGURO

    def paso(self, ahora, ppm=None, od=None):
        """Avanza la máquina. Devuelve (Actuadores, Medicion o None)."""
        if od is not None:
            self.od_ultimo = od
        if self.estado == PARADA:
            return SEGURO, None

        t = ahora - self.t_fase
        medicion = None

        if self.estado == PURGA:
            if ppm is not None:
                self.purga_muestras.append((t, float(ppm)))
            if self._purga_terminada(t):
                self._pasar_a(ASENTAMIENTO, ahora)

        elif self.estado == ASENTAMIENTO:
            if t >= self.cfg.asentamiento_s:
                self._pasar_a(REGISTRO, ahora)
                self.puntos = []
                self.od_inicial = od if od is not None else self.od_ultimo

        elif self.estado == REGISTRO:
            if ppm is not None:
                self.puntos.append((t, float(ppm)))
            motivo = self._motivo_de_corte(t, ppm)
            if motivo:
                medicion = self._cerrar_ventana(ahora, motivo)
                self._pasar_a(REPOSO, ahora)

        elif self.estado == REPOSO:
            if ahora - self.t_ciclo >= self.cfg.periodo_s:
                self.t_ciclo = ahora
                self._pasar_a(PURGA, ahora)

        return self.actuadores(), medicion

    # ── interno ──
    def _pasar_a(self, estado, ahora):
        self.estado = estado
        self.t_fase = ahora

    def _purga_terminada(self, t):
        """Acaba cuando la lectura se aplana: el lazo ya tiene el aire que entra por la bomba.

        Mirar la meseta y no un valor absoluto hace que funcione con cualquier caudal y con
        cualquier CO2 ambiente, que en un laboratorio cerrado pasa de 1400 ppm.
        """
        if t >= self.cfg.purga_max_s:
            return True
        ventana = [(ts, p) for ts, p in self.purga_muestras if ts >= t - self.cfg.purga_meseta_s]
        if len(ventana) < 4 or t - ventana[0][0] < self.cfg.purga_meseta_s * 0.8:
            return False
        valores = [p for _, p in ventana]
        return max(valores) - min(valores) <= self.cfg.purga_meseta_ppm

    def _motivo_de_corte(self, t, ppm):
        if ppm is not None and ppm >= self.cfg.ppm_techo:
            return 'techo'
        if t >= self.cfg.registro_max_s:
            return 'tiempo'
        if len(self.puntos) >= self.cfg.min_puntos:
            b, err, _ = ajustar(self.puntos)
            if b != 0 and err / abs(b) <= self.cfg.error_rel_objetivo:
                return 'precision'
        return None

    def _cerrar_ventana(self, ahora, motivo):
        b, err, r2 = ajustar(self.puntos)
        cfg = self.cfg
        ctr = b * 1e-6 * cfg.v_gas_mmol * 60.0 / cfg.v_liquido_l
        self.ciclos += 1
        self.ultima = Medicion(
            inicio_s=self.t_fase,
            fin_s=ahora,
            n_puntos=len(self.puntos),
            pendiente_ppm_min=b,
            error_ppm_min=err,
            r2=r2,
            ppm_inicial=self.puntos[0][1] if self.puntos else 0.0,
            ppm_final=self.puntos[-1][1] if self.puntos else 0.0,
            ctr_mmol_l_h=ctr,
            motivo=motivo,
            od_inicial=self.od_inicial,
            od_final=self.od_ultimo,
        )
        return self.ultima
