"""Única capa que toca el GPIO del módulo de CO2. Nadie más llama a `pinctrl` ni a sysfs.

Bombas por nivel digital a través del DRV8833 (GPIO12 aire, GPIO13 recirculación) y válvula
por el PWM del kernel (GPIO24). Los enclavamientos viven aquí, no en la secuencia:

- la válvula no se cierra con la bomba de aire encendida (presurizaría el vial);
- encender la bomba de aire abre la válvula primero;
- las dos bombas nunca ARRANCAN a la vez (0,5 s de separación): se suman las corrientes de
  arranque (regla O7 de la auditoría del módulo).
"""
import subprocess
import time
from pathlib import Path
from threading import RLock

from secuencia import ABIERTA, CERRADA, SEGURO

BOMBAS = {'aire': 12, 'recirculacion': 13}
SERVO_GPIO = 24
VALVULA_US = {ABIERTA: 1890, CERRADA: 890}   # calibrado por el usuario el 2026-12-07
PERIODO_NS = 20_000_000
PASO_US = 10                 # rampa del servo: sin ella da tirones
PASO_S = 0.02
ARRANQUE_ESCALONADO_S = 0.5
# El servo se mantiene con corriente todo el tiempo que corre el servicio. Soltarlo cuando
# está quieto (lo que hacía `vigilar()`, borrado el 2026-12-10) parecía ahorrar zumbido y
# calor, pero una válvula de pinza SIN par de retención se va a donde la manda la elasticidad
# de la manguera, que en este montaje es CERRADA. Eso rompía tres cosas:
#   - la purga creía la válvula abierta, no la movía, y la bomba de aire empujaba contra una
#     salida cerrada: justo lo que el enclavamiento existe para evitar;
#   - en los 10 min de ventana la válvula se iba abriendo y la medición perdía gas;
#   - al reenergizar saltaba a la posición vieja antes de la rampa (el salto que se vio).


class ErrorBomba(Exception):
    pass


class Hardware:
    def __init__(self):
        self._lock = RLock()
        self._pwm = None
        self._us = VALVULA_US[ABIERTA]
        self._valvula = None
        self._bombas = {n: False for n in BOMBAS}

    # ── ciclo de vida ──
    def abrir(self):
        """Reserva el PWM y deja el hardware en estado seguro."""
        with self._lock:
            for nombre in BOMBAS:
                self._bomba(nombre, False)
            subprocess.run(['dtoverlay', 'pwm-gpio', 'gpio=%d' % SERVO_GPIO], check=True)
            time.sleep(1.0)
            # Cada `dtoverlay -r` deja un pwmchip huérfano: vale el que conserva `export`.
            chips = [c for c in Path('/sys/class/pwm').glob('pwmchip*')
                     if 'pwm_gpio' in str(c.resolve()) and (c / 'export').exists()]
            if not chips:
                raise RuntimeError('no aparecio el pwmchip de pwm-gpio para el servo')
            chip = chips[0]
            (chip / 'export').write_text('0')
            time.sleep(0.5)
            self._pwm = chip / 'pwm0'
            self._escribir('period', PERIODO_NS)
            self.aplicar(SEGURO)

    def cerrar(self):
        """Estado seguro y liberación. Se llama desde `finally`, pase lo que pase."""
        with self._lock:
            for nombre in BOMBAS:
                try:
                    self._bomba(nombre, False)
                except Exception:
                    pass
            try:
                self._mover(VALVULA_US[ABIERTA])
            except Exception:
                pass
            if self._pwm:
                try:
                    self._escribir('enable', 0)
                    (self._pwm.parent / 'unexport').write_text('0')
                except Exception:
                    pass
                self._pwm = None
            subprocess.run(['dtoverlay', '-r', 'pwm-gpio'], check=False)

    # ── orden única ──
    def aplicar(self, act):
        """Lleva el hardware al estado pedido respetando los enclavamientos."""
        with self._lock:
            # 1. Apagar lo que estorba antes de cerrar la válvula.
            if act.valvula == CERRADA and self._bombas['aire']:
                self._bomba('aire', False)
            if not act.aire and self._bombas['aire']:
                self._bomba('aire', False)
            if not act.recirculacion and self._bombas['recirculacion']:
                self._bomba('recirculacion', False)

            # 2. Mover la válvula. Abrir siempre es seguro; cerrar ya tiene el aire apagado.
            if act.valvula != self._valvula:
                self._mover(VALVULA_US[act.valvula])
                self._valvula = act.valvula

            # 3. Encender, nunca las dos a la vez.
            arrancada = False
            if act.aire and not self._bombas['aire']:
                self._bomba('aire', True)
                arrancada = True
            if act.recirculacion and not self._bombas['recirculacion']:
                if arrancada:
                    time.sleep(ARRANQUE_ESCALONADO_S)
                self._bomba('recirculacion', True)

    def estado(self):
        with self._lock:
            return {'valvula': self._valvula, 'bombas': dict(self._bombas)}

    # ── interno ──
    def _escribir(self, nombre, valor):
        (self._pwm / nombre).write_text(str(valor))

    def _bomba(self, nombre, on):
        pin = str(BOMBAS[nombre])
        subprocess.run(['pinctrl', 'set', pin, 'op', 'dh' if on else 'dl'], check=True)
        if on:
            # El DRV8833 no tiene read-back: comprobamos al menos que el pin subió.
            salida = subprocess.check_output(['pinctrl', 'get', pin], text=True)
            if '| hi' not in salida:
                subprocess.run(['pinctrl', 'set', pin, 'op', 'dl'], check=False)
                raise ErrorBomba('la señal de %s no subió: revisar cable y fuente de 12 V' % nombre)
        self._bombas[nombre] = on

    def _mover(self, destino):
        if not self._pwm:
            return
        # `_us` es la posición real porque el servo nunca se suelta: escribirla antes de
        # habilitar no mueve nada y evita el salto a la posición vieja.
        self._escribir('duty_cycle', self._us * 1000)
        self._escribir('enable', 1)
        while self._us != destino:
            self._us += max(-PASO_US, min(PASO_US, destino - self._us))
            self._escribir('duty_cycle', self._us * 1000)
            time.sleep(PASO_S)
