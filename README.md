
<p align="center">
  <img src="assets/demo.svg" alt="Chi.Bio Nexus dashboard" width="860"/>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.7+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python"/>
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20BeagleBone-555555?style=flat-square" alt="Platform"/>
  <img src="https://img.shields.io/badge/AI-Claude%20Haiku-D97757?style=flat-square&logo=anthropic&logoColor=white" alt="Claude AI"/>
  <img src="https://img.shields.io/badge/license-GPL--3.0-22C55E?style=flat-square" alt="License"/>
</p>

---

Chi.Bio Nexus es la capa de software para los biorreactores [Chi.Bio](https://chi.bio/): control remoto desde el navegador, visualización en tiempo real de OD y tasa de crecimiento, editor visual de protocolos con asistencia de IA (Claude), y streaming de cámara vía WebRTC. Corre en una **BeagleBone Black** conectada al hardware Chi.Bio y se expone al exterior vía **Cloudflare Tunnel**. Una **Raspberry Pi 4** le da red, cámara, túnel y el módulo de CO2. El panel de escritorio Windows (`ChiBioNexus-Real.exe`) corresponde al montaje anterior, en el que un PC hacía de pasarela.

---

## Características

| | |
|---|---|
| **Control en tiempo real** | Bombas, agitación, temperatura, LEDs, UV |
| **Monitoreo** | OD, tasa de crecimiento (μ), temperatura, actividad de bombas |
| **Architect** | Editor visual de protocolos con generación y análisis de código Python via IA |
| **Módulo de CO2** | Mide la producción de CO2 del cultivo con una Raspberry Pi, dos bombas y una válvula (en desarrollo) |
| **Cámara WebRTC** | Stream de video H.264 1280×720 @ 30 fps |
| **Acceso remoto** | Cloudflare Tunnel — acceso desde cualquier navegador sin abrir puertos |

## Stack

| Capa | Tecnología |
|---|---|
| Backend | Python · Flask · Gunicorn |
| Hardware | BeagleBone Black (ARM Cortex-A8, Debian Linux 32-bit) |
| Frontend | Vanilla JS · jQuery · Google Charts |
| IA | Claude Haiku (API de Anthropic) |
| Módulo de CO2 | Python en Raspberry Pi 4 · sensor MH-Z19C |
| Cámara | FastAPI · aiortc · OpenCV · WebRTC H.264 |
| Acceso remoto | Cloudflare Tunnel |

---

## Panel de control

`lanzador_real.py` / `ChiBioNexus-Real.exe` — GUI de escritorio Windows para el hardware real.

| Página | Función |
|---|---|
| **Inicio** | Estado del sistema (red, BeagleBone, cámara, túnel) · diagnóstico · reporte `.txt` |
| **Red** | Servicios NSSM (ChibioCamera, ChibioTunnel) · botón "Instalar todo" |
| **Índices** | Detectar y persistir índices WiFi/USB · compartir red a la BeagleBone |
| **Cámara** | Preview del stream en el navegador |
| **Ajustes** | Dominios del túnel · cambiar entre modo túnel / LAN |

Primera ejecución: wizard para elegir entre túnel Cloudflare y acceso solo-LAN. El botón **"Abrir Nexus"** en la barra superior selecciona automáticamente la URL correcta. Incluye tour guiado de 8 pasos.

---

## Compilar ejecutables

```powershell
pip install pyinstaller
.\compilar.ps1
```

Genera en la raíz del proyecto:

- **`ChiBioNexus-Demo.exe`** — simulador completo sin hardware (3 reactores ficticios, Architect, IA)
- **`ChiBioNexus-Real.exe`** — panel de control PC; colocarlo junto al repositorio clonado para que "Instalar todo" encuentre los scripts y dependencias

---

## Despliegue en BeagleBone Black

Esta sección describe la instalación directa por USB. El montaje actual usa una Raspberry Pi 4 y servicios systemd, descrito en `docs/operacion/despliegue.md` del repositorio del proyecto.

**Hardware requerido:** [BeagleBone Black](https://beagleboard.org/black) con Debian, dispositivo Chi.Bio por I2C, PC Windows conectado por USB.

```bash
# Copiar proyecto
scp -r chibio_nexus/ root@192.168.7.2:/root/chibio/

# En la BeagleBone (via PuTTY → 192.168.7.2)
cd /root/chibio && bash scripts/beaglebone/setup_beaglebone.sh

# Iniciar servidor
bash scripts/beaglebone/cb.sh
```

Compartir la red del PC a la BeagleBone desde `lanzador_real.py` (página Índices) o con `scripts\pc\compartir_red_beaglebone.ps1`.

Para reiniciar el servidor:

```bash
pkill -f gunicorn && sleep 2 && bash scripts/beaglebone/cb.sh
```

> Cambios en `static/` — solo `Ctrl+Shift+R`. Cambios en `templates/` o `app.py` — reiniciar gunicorn.

---

## Estructura del proyecto

<p align="center">
  <img src="assets/logo.png" alt="Chi.Bio Nexus" width="120"/>
</p>

```
chibio_nexus/
├── app.py                     ← Servidor Flask (BeagleBone)
├── mock_server.py             ← Servidor simulado (demo sin hardware)
├── prompts.py                  ← Prompts de la IA (compartidos por app.py y el simulador)
├── tests/                     ← Pruebas (pip install pytest; python -m pytest tests)
├── co2_pi/                    ← Módulo de CO2 (servicio de la Raspberry Pi)
├── protocolos/                ← Protocolos de Architect listos para importar
├── lanzador_dev.py            ← Lanzador del simulador
├── lanzador_real.py           ← Panel de control GUI (PC, hardware real)
├── compilar.ps1               ← Genera ChiBioNexus-Demo.exe y ChiBioNexus-Real.exe (PyInstaller)
├── config.example.py          ← Template de configuración (clave de la API de Anthropic)
├── config_pc.example.py       ← Template de configuración del PC (túnel, hostnames)
├── requirements.txt           ← Dependencias BeagleBone
├── requirements-windows.txt   ← Dependencias PC Windows
├── assets/
│   ├── logo.png               ← Logo del proyecto
│   ├── logo_negro.png
│   └── nexus.ico              ← Icono de los ejecutables
├── camera/
│   └── webrtc_server.py       ← Servidor de cámara WebRTC
├── scripts/
│   ├── pc/                    ← Scripts Windows (PC)
│   │   ├── instalar_todo.ps1            ← Setup completo (1 click)
│   │   ├── instalar_servicios.ps1       ← Instala servicios NSSM
│   │   ├── activar_servicios_pc.ps1     ← Inicia servicios ya instalados
│   │   ├── desactivar_servicios_pc.ps1  ← Detiene servicios ya instalados
│   │   ├── reiniciar_servicio.ps1       ← Reinicia un servicio NSSM específico
│   │   ├── detener_servicio.ps1         ← Detiene un servicio NSSM específico
│   │   └── compartir_red_beaglebone.ps1 ← Configuración de red ICS
│   └── beaglebone/             ← Scripts Linux (BeagleBone)
│       ├── cb.sh                         ← Inicio del servidor
│       └── setup_beaglebone.sh           ← Instalación inicial
├── templates/
│   ├── index.html             ← Interfaz principal (Nexus)
│   ├── architect.html         ← Editor de protocolos (Architect)
│   └── mobile_blocked.html    ← Página de bloqueo para dispositivos móviles
└── static/
    ├── HTMLScripts.js         ← Script original Chi.Bio
    ├── logo.png
    ├── logo_negro.png
    ├── css/
    │   ├── nexus.css
    │   └── architect.css
    └── js/
        ├── nexus.js
        └── architect.js
```

---

## 📜 Créditos y Contexto

Desarrollado por **Juan David Romero Montes** y **Francisco Javier Burgos Flórez** en la Universidad Nacional de Colombia, Sede La Paz, en el marco de las actividades académicas de sus autores.

Se hace uso del hardware open-source [Chi.Bio](https://chi.bio/) (Harrison & Dunlop, 2020).

---
## Afiliación institucional

Escuela de Pregrado, Dirección Académica, Vicerrectoría de Sede, Universidad Nacional de Colombia, Sede La Paz, Cesar, Colombia.


