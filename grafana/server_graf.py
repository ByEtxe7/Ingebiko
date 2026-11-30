import time
import asyncio
import spidev
import numpy as np
from collections import deque
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS

# --- CONFIGURACIÓN INFLUXDB (Revisa tus datos en docker-compose.yml) ---
INFLUX_URL = "http://localhost:8086"
INFLUX_TOKEN = "PON_AQUI_TU_TOKEN_DE_INFLUXDB"
INFLUX_ORG = "ingebiko"
INFLUX_BUCKET = "motor_monitor"

influx_client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
write_api = influx_client.write_api(write_options=SYNCHRONOUS)

# --- CONFIGURACIÓN SPI ADXL345 ---
spi = spidev.SpiDev()
spi.open(0, 0)
spi.max_speed_hz = 2000000  # 2 MHz
spi.mode = 0b11

REG_BW_RATE = 0x2C
REG_POWER_CTL = 0x2D
REG_DATAX0 = 0x32
SPI_READ = 0x80
SPI_MULTI_BYTE = 0x40

# Factor de escala ADXL345 (±2g full-res): 3.9 mg/LSB -> mm/s^2
LSB_TO_MM_S2 = 0.0039 * 9806.65

def init_sensor():
    spi.xfer2([REG_BW_RATE, 0x0B])   # Tasa de muestreo a 200 Hz
    spi.xfer2([REG_POWER_CTL, 0x08]) # Modo medición

def read_accel_z():
    comando = [REG_DATAX0 | SPI_READ | SPI_MULTI_BYTE] + [0x00] * 6
    respuesta = spi.xfer2(comando)
    datos = respuesta[1:]
    if len(datos) == 6:
        return int.from_bytes(bytes(datos[4:6]), byteorder='little', signed=True)
    return 0

init_sensor()

# --- PARÁMETROS FFT Y SEVERIDAD ISO ---
SAMPLE_RATE = 200
N_SAMPLES = 256
dt = 1.0 / SAMPLE_RATE
ventana = np.hanning(N_SAMPLES)
HANNING_CORR = 2.0

freqs_np = np.fft.rfftfreq(N_SAMPLES, dt)
freqs = freqs_np.tolist()
ISO_MASK = (freqs_np >= 10.0) & (freqs_np <= 100.0)

buffer_z = deque(maxlen=N_SAMPLES)
while len(buffer_z) < N_SAMPLES:
    buffer_z.append(read_accel_z())
    time.sleep(dt)

def procesar_vibracion():
    """Calcula espectro FFT, velocidad RMS (mm/s) y severidad ISO 20816-3."""
    z_raw = np.array(buffer_z, dtype=float)
    z_raw -= np.mean(z_raw)

    # 1. FFT cruda (para mantener la escala visual de tu gráfico original)
    yf_raw = np.fft.rfft(z_raw * ventana)
    amp_raw = ((2.0 / N_SAMPLES) * np.abs(yf_raw)).tolist()

    # 2. Conversión a mm/s^2 para cálculo físico ISO
    z_mm_s2 = z_raw * LSB_TO_MM_S2
    yf_phys = np.fft.rfft(z_mm_s2 * ventana)
    amp_accel = (2.0 * HANNING_CORR / N_SAMPLES) * np.abs(yf_phys)

    # Frecuencia dominante en banda 10-100 Hz
    idx_pico = np.argmax(amp_accel[ISO_MASK])
    freq_pico = float(freqs_np[ISO_MASK][idx_pico])
    amp_pico = float(amp_accel[ISO_MASK][idx_pico])

    # Integración a velocidad (mm/s) y cálculo v_RMS
    vel_bins = amp_accel[ISO_MASK] / (2.0 * np.pi * freqs_np[ISO_MASK])
    v_rms = float(np.sqrt(0.5 * np.sum(vel_bins ** 2)) / np.sqrt(1.5))

    # Clasificación ISO 20816-3 (0=A Bueno, 1=B Satisfactorio, 2=C Alerta, 3=D Peligro)
    if v_rms < 1.8:
        nivel_iso, texto_iso = 0, "ZONA A (Bueno)"
    elif v_rms < 4.5:
        nivel_iso, texto_iso = 1, "ZONA B (Satisfactorio)"
    elif v_rms < 7.1:
        nivel_iso, texto_iso = 2, "ZONA C (Alerta)"
    else:
        nivel_iso, texto_iso = 3, "ZONA D (Peligro)"

    return amp_raw, v_rms, nivel_iso, texto_iso, freq_pico, amp_pico

# --- TAREA EN SEGUNDO PLANO PARA INFLUXDB / GRAFANA ---
async def bucle_adquisicion_influx():
    """Muestrea el sensor continuamente y envía métricas a InfluxDB cada 1 segundo."""
    ultimo_envio = time.time()
    while True:
        buffer_z.append(read_accel_z())
        ahora = time.time()

        if ahora - ultimo_envio >= 1.0:
            ultimo_envio = ahora
            _, v_rms, nivel_iso, _, freq_pico, amp_pico = procesar_vibracion()
            try:
                punto = (
                    Point("bibrazioa")
                    .tag("makina", "motor_01")
                    .tag("ardatza", "Z")
                    .field("v_rms_mm_s", round(v_rms, 3))
                    .field("severidad_iso", nivel_iso)
                    .field("freq_dominante_hz", round(freq_pico, 2))
                    .field("amp_pico_mm_s2", round(amp_pico, 2))
                )
                write_api.write(bucket=INFLUX_BUCKET, org=INFLUX_ORG, record=punto)
            except Exception as e:
                print(f"Error enviando a InfluxDB: {e}")

        await asyncio.sleep(dt)

@asynccontextmanager
async def lifespan(app: FastAPI):
    tarea = asyncio.create_task(bucle_adquisicion_influx())
    yield
    tarea.cancel()
    spi.close()
    influx_client.close()

app = FastAPI(lifespan=lifespan)

# --- DASHBOARD WEB EN TIEMPO REAL (HTML + Chart.js) ---
HTML_TEMPLATE = f"""
<!DOCTYPE html>
<html lang="es">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>FFT ADXL345 - Raspberry Pi</title>
    <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
    <style>
        body {{ font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #f8fafc; text-align: center; margin: 0; padding: 20px; }}
        .container {{ max-width: 900px; margin: 0 auto; background: #1e293b; padding: 20px; border-radius: 12px; box-shadow: 0 10px 25px rgba(0,0,0,0.5); }}
        h1 {{ color: #38bdf8; font-size: 1.5rem; margin-bottom: 5px; }}
        p {{ color: #94a3b8; font-size: 0.9rem; margin-top: 0; }}
        .info-bar {{ display: flex; justify-content: center; gap: 20px; margin-bottom: 15px; font-weight: bold; }}
        canvas {{ max-height: 420px; }}
        .status {{ display: inline-block; padding: 4px 12px; border-radius: 20px; font-size: 0.8rem; font-weight: bold; margin-bottom: 15px; }}
        .online {{ background: #059669; color: white; }}
        .offline {{ background: #dc2626; color: white; }}
    </style>
</head>
<body>
    <div class="container">
        <h1>Análisis Espectral FFT en Tiempo Real</h1>
        <p>Sensor ADXL345 | Eje Z | Enviando a InfluxDB / Grafana</p>
        <div id="status" class="status offline">Desconectado</div>
        <div class="info-bar">
            <span id="vrms">v_RMS: 0.00 mm/s</span>
            <span id="iso">Severidad: --</span>
        </div>
        <canvas id="fftChart"></canvas>
    </div>

    <script>
        const ctx = document.getElementById('fftChart').getContext('2d');
        const freqs = {freqs};
        const statusEl = document.getElementById('status');
        const vrmsEl = document.getElementById('vrms');
        const isoEl = document.getElementById('iso');

        const chart = new Chart(ctx, {{
            type: 'line',
            data: {{
                labels: freqs.map(f => f.toFixed(1) + ' Hz'),
                datasets: [{{
                    label: 'Amplitud FFT',
                    data: new Array(freqs.length).fill(0),
                    borderColor: '#38bdf8',
                    backgroundColor: 'rgba(56, 189, 248, 0.15)',
                    fill: true,
                    borderWidth: 2,
                    pointRadius: 0,
                    tension: 0.1
                }}]
            }},
            options: {{
                responsive: true,
                animation: false,
                scales: {{
                    x: {{ title: {{ display: true, text: 'Frecuencia (Hz)', color: '#94a3b8' }}, ticks: {{ color: '#94a3b8' }}, grid: {{ color: '#334155' }} }},
                    y: {{ title: {{ display: true, text: 'Amplitud', color: '#94a3b8' }}, min: 0, max: 40, ticks: {{ color: '#94a3b8' }}, grid: {{ color: '#334155' }} }}
                }},
                plugins: {{ legend: {{ display: false }} }}
            }}
        }});

        const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        const ws = new WebSocket(`${{wsProtocol}}//${{window.location.host}}/ws`);

        ws.onopen = () => {{
            statusEl.textContent = "Conectado en Vivo";
            statusEl.className = "status online";
        }};

        ws.onmessage = (event) => {{
            const data = JSON.parse(event.data);
            chart.data.datasets[0].data = data.amplitud;
            chart.update('none');
            vrmsEl.textContent = `v_RMS: ${{data.v_rms.toFixed(2)}} mm/s`;
            isoEl.textContent = `Severidad: ${{data.texto_iso}}`;
        }};

        ws.onclose = () => {{
            statusEl.textContent = "Desconectado";
            statusEl.className = "status offline";
        }};
    </script>
</body>
</html>
"""

@app.get("/")
async def get():
    return HTMLResponse(HTML_TEMPLATE)

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            amp_raw, v_rms, _, texto_iso, _, _ = procesar_vibracion()
            await websocket.send_json({{
                "amplitud": amp_raw,
                "v_rms": v_rms,
                "texto_iso": texto_iso
            }})
            await asyncio.sleep(0.03)  # ~30 FPS en la web sin duplicar lecturas SPI
    except WebSocketDisconnect:
        pass