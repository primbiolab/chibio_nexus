# co2_pi — servicio del módulo de CO2 (Raspberry Pi 4)

Secuencia automática de medición de CO2 para el Chi.Bio. El porqué de cada decisión, los
tiempos, las reglas y la prueba de aceptación están en **`chibio_nexus_proyecto/docs/modulo_co2/programacion_y_uso.md`**; aquí solo
está cómo instalarlo y operarlo.

## Requisitos en la Pi

```bash
sudo apt install -y python3-serial            # pyserial
# pinctrl y dtoverlay vienen con Raspberry Pi OS
```

## 1. UART de hardware (una sola vez, exige reiniciar)

Sin esto `/dev/serial0` apunta al mini-UART, cuyo reloj sigue al del núcleo y pierde bytes.

```bash
sudo sed -i 's/^console=serial0,115200 //' /boot/firmware/cmdline.txt   # libera el puerto
printf '\nenable_uart=1\ndtoverlay=disable-bt\n' | sudo tee -a /boot/firmware/config.txt
sudo systemctl disable hciuart
sudo reboot
```

Tras reiniciar: `ls -l /dev/serial0` debe apuntar a `ttyAMA0`.

## 2. Instalar el servicio

```bash
scp -r co2_pi pi@chibionexus.local:/home/pi/
ssh pi@chibionexus.local
sudo cp /home/pi/co2_pi/chibio-co2.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now chibio-co2
systemctl status chibio-co2
```

Actualizar después de un cambio:

```bash
scp co2_pi/*.py pi@chibionexus.local:/home/pi/co2_pi/
ssh pi@chibionexus.local sudo systemctl restart chibio-co2
```

## 3. Operación

Normalmente se maneja desde la tarjeta «Módulo CO₂» de Nexus. Para el banco:

```bash
ssh -L 8765:192.168.7.1:8765 pi@chibionexus.local
# y abrir http://127.0.0.1:8765
```

El servicio escucha en `192.168.7.1:8765` (enlace USB con la BeagleBone), nunca en `0.0.0.0`.

## 4. Datos

| Archivo | Contenido |
|---|---|
| `datos/co2_AAAA-MM-DD.csv` | una fila por lectura, cada 5 s |
| `datos/mediciones_AAAA-MM-DD.csv` | una fila por ventana: OD, pendiente, error, R², CTR |

Traerlos y analizarlos desde el PC:

```bash
scp -r pi@chibionexus.local:/home/pi/co2_pi/datos ./datos_experimento
py -3.14 co2_pi/analisis.py ./datos_experimento
```

## 5. Pruebas

```bash
py -3.14 -m pytest tests/test_secuencia_co2.py -v
```

Cubren la máquina de estados y el ajuste; el resto se verifica en el hardware real.

## 6. Si algo falla

| Síntoma | Dónde mirar |
|---|---|
| «sin módulo» en Nexus | `systemctl status chibio-co2`; que la Pi escuche en 192.168.7.1 |
| Lecturas perdidas | `ls -l /dev/serial0` debe ser `ttyAMA0`, no `ttyS0` |
| «la señal de … no subió» | cable de la bomba y fuente de 12 V |
| Pendiente ≈ 0 con cultivo | válvula que no sella o fuga: prueba de `chibio_nexus_proyecto/docs/modulo_co2/programacion_y_uso.md` §6 |
