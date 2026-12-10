"""Lectura del sensor de CO2 MH-Z19C por el UART de hardware de la Raspberry Pi.

Requiere `enable_uart=1` y `dtoverlay=disable-bt` en /boot/firmware/config.txt: sin eso
/dev/serial0 apunta al mini-UART, cuyo reloj depende del reloj del núcleo y pierde bytes.

Protocolo (manual MH-Z19C v1.2): 9600 8N1, tramas de 9 bytes, checksum = (-(suma de los
bytes 1..7)) + 1.
"""
import time

import serial

PUERTO = '/dev/serial0'
BAUDIOS = 9600
PRECALENTAMIENTO_S = 60      # el manual pide 1 min; antes devuelve 500 ppm fijos
RANGO = (350, 10000)         # ppm fuera de esto es una trama mal decodificada


def _trama(orden, byte3=0x00):
    cuerpo = bytes([0x01, orden, byte3, 0x00, 0x00, 0x00, 0x00])
    return bytes([0xFF]) + cuerpo + bytes([(-sum(cuerpo) & 0xFF)])


PEDIR_CO2 = _trama(0x86)
ABC_OFF = _trama(0x79, 0x00)


class Sensor:
    """Envoltura del MH-Z19C. `leer()` devuelve ppm o None si la trama no es válida."""

    def __init__(self, puerto=PUERTO, baudios=BAUDIOS):
        self.ser = serial.Serial(puerto, baudios, timeout=1.0)
        self.encendido = time.monotonic()

    def apagar_abc(self):
        """Desactiva la autocalibración. El sensor pone su cero en 400 ppm cada 24 h, y en un
        lazo cerrado que nunca baja a 400 ppm eso corre la escala. No devuelve respuesta."""
        self.ser.reset_input_buffer()
        self.ser.write(ABC_OFF)
        self.ser.flush()

    @property
    def precalentado(self):
        return time.monotonic() - self.encendido >= PRECALENTAMIENTO_S

    def leer(self):
        try:
            self.ser.reset_input_buffer()
            self.ser.write(PEDIR_CO2)
            self.ser.flush()
            r = self.ser.read(9)
        except serial.SerialException:
            return None
        if len(r) != 9 or r[0] != 0xFF or r[1] != 0x86:
            return None
        if (-sum(r[1:8]) & 0xFF) != r[8]:
            return None
        ppm = r[2] * 256 + r[3]
        return ppm if RANGO[0] <= ppm <= RANGO[1] else None

    def cerrar(self):
        try:
            self.ser.close()
        except Exception:
            pass
