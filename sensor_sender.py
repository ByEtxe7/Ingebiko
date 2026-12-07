import json
import math
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

import adafruit_ads1x15.ads1115 as ADS
import board
import busio
import numpy as np
import spidev
from adafruit_ads1x15.analog_in import AnalogIn

# ==========================================
# 1. CONFIGURACIÓN DE LA API
# ==========================================
API_URL = "http://localhost:8000/api/v1/measurements"
MOTOR_ID = "motor_01"

# ==========================================
# 2. CONFIGURACIÓN DEL ACELERÓMETRO (ADXL345)
# ==========================================
spi = spidev.SpiDev()
spi.open(0, 0)
spi.max_speed_hz = 2000000
spi.mode = 0b11

REG_BW_RATE = 0x2C
REG_DATA_FORMAT = 0x31
REG_POWER_CTL = 0x2D
REG_DATAX0 = 0x32
SPI_READ = 0x80
SPI_MULTI_BYTE = 0x40

# Parámetros de muestreo FFT:
# SAMPLE_RATE = 200 Hz -> Rango 0 - 100 Hz
# N_SAMPLES = 256 -> Paso de ~1.28 segundos (129 bins, resolución 0.78 Hz)
SAMPLE_RATE = 200
N_SAMPLES = 256
DT = 1.0 / SAMPLE_RATE

# Factor de escala ADXL345 (FULL_RES -> ~3.9 mg/LSB -> m/s²)
LSB_TO_MS2 = 0.0039 * 9.80665

# Límite inferior ISO (10 Hz) para evitar división cercana a cero al integrar a velocidad
MIN_FREQ_ISO_HZ = 10.0

# Noise Power Bandwidth (ENBW) de la ventana Hanning para cálculo RMS exacto
HANNING_ENBW = 1.5


def init_adxl345():
    spi.xfer2([REG_BW_RATE, 0x0A])      # Filtro paso bajo a 50 Hz (evita aliasing a 200 Hz)
    spi.xfer2([REG_DATA_FORMAT, 0x09])  # FULL_RES (3.9 mg/LSB) + rango ±4g
    spi.xfer2([REG_POWER_CTL, 0x08])    # Modo medición


def read_adxl345():
    cmd = [REG_DATAX0 | SPI_READ | SPI_MULTI_BYTE] + [0x00] * 6
    resp = spi.xfer2(cmd)
    data = resp[1:]
    if len(data) == 6:
        x = int.from_bytes(bytes(data[0:2]), byteorder="little", signed=True)
        y = int.from_bytes(bytes(data[2:4]), byteorder="little", signed=True)
        z = int.from_bytes(bytes(data[4:6]), byteorder="little", signed=True)
        return x, y, z
    return None


# ==========================================
# 3. CONFIGURACIÓN DEL TERMISTOR NTC (ADS1115)
# ==========================================
VCC = 3.30
R_FIJA = 10000.0
R_NOMINAL = 10000.0
T_NOMINAL = 298.15
BETA = 3988.0

i2c = busio.I2C(board.SCL, board.SDA)
ads = ADS.ADS1115(i2c, address=0x48)
ads.gain = 1
canal_a0 = AnalogIn(ads, 0)


def read_temperature() -> float:
    voltaje = canal_a0.voltage
    if 0.01 < voltaje < (VCC - 0.01):
        r_ntc = R_FIJA * ((VCC / voltaje) - 1.0)
        inv_t = (1.0 / T_NOMINAL) + (1.0 / BETA) * math.log(r_ntc / R_NOMINAL)
        return round((1.0 / inv_t) - 273.15, 2)
    return 0.0


# ==========================================
# 4. CAPTURA 3D (X, Y, Z), FFT EN VELOCIDAD (mm/s RMS) Y SEVERIDAD
# ==========================================
def read_vibration_metrics() -> tuple[float, float, list[dict]]:
    muestras_x = []
    muestras_y = []
    muestras_z = []
    t_inicio = time.monotonic()          # <--- 1. ARRANCAMOS EL CRONÓMETRO
    next_sample_time = t_inicio

    while len(muestras_x) < N_SAMPLES:
        ejes = read_adxl345()
        if ejes:
            x, y, z = ejes
            muestras_x.append(x * LSB_TO_MS2)
            muestras_y.append(y * LSB_TO_MS2)
            muestras_z.append(z * LSB_TO_MS2)

        next_sample_time += DT
        sleep_time = next_sample_time - time.monotonic()
        if sleep_time > 0:
            time.sleep(sleep_time)

    dt_real = (time.monotonic() - t_inicio) / N_SAMPLES  # <--- 2. CALCULAMOS EL TIEMPO REAL POR MUESTRA
    print(f"Frecuencia real de muestreo: {1.0 / dt_real:.2f} Hz")

    # 1. Eliminar componente DC (gravedad) en cada eje por separado
    arr_x = np.array(muestras_x, dtype=float)
    arr_y = np.array(muestras_y, dtype=float)
    arr_z = np.array(muestras_z, dtype=float)

    arr_x -= np.mean(arr_x)
    arr_y -= np.mean(arr_y)
    arr_z -= np.mean(arr_z)

    # 2. Aplicar ventana Hanning y factor de corrección para amplitud pico (m/s²)
    ventana = np.hanning(N_SAMPLES)
    factor_pico = 2.0 / np.sum(ventana)

    fft_x = np.abs(np.fft.rfft(arr_x * ventana)) * factor_pico
    fft_y = np.abs(np.fft.rfft(arr_y * ventana)) * factor_pico
    fft_z = np.abs(np.fft.rfft(arr_z * ventana)) * factor_pico

    # 3. Magnitud espacial resultante 3D de aceleración pico (m/s²)
    acc_pico_3d = np.sqrt(fft_x**2 + fft_y**2 + fft_z**2)
    xf = np.fft.rfftfreq(N_SAMPLES, dt_real)             # <--- 3. USAMOS dt_real EN LUGAR DE DT

    # 4. Integración en frecuencia: Aceleración pico (m/s²) -> Velocidad RMS (mm/s)
    vel_rms_3d = np.zeros_like(acc_pico_3d)
    vel_rms_x = np.zeros_like(fft_x)
    mascara_iso = xf >= MIN_FREQ_ISO_HZ

    vel_rms_3d[mascara_iso] = (
        acc_pico_3d[mascara_iso] / (2.0 * np.pi * xf[mascara_iso] * np.sqrt(2.0))
    ) * 1000.0
    vel_rms_x[mascara_iso] = (
    fft_x[mascara_iso] / (2.0 * np.pi * xf[mascara_iso] * np.sqrt(2.0))
    ) * 1000.0

    # 5. Buscar la frecuencia del pico dominante en el espectro de velocidad
    idx_pico = int(np.argmax(vel_rms_3d))
    main_peak_freq = round(float(xf[idx_pico]), 2)

    # 6. Severidad global ISO (mm/s RMS) corregida con el ENBW de Hanning (1.5)
    vel_sq_sum = float(np.sum(vel_rms_3d[mascara_iso] ** 2))
    severity = round(math.sqrt(vel_sq_sum / HANNING_ENBW), 3)

    # 7. Construir lista de puntos (0 a 100 Hz, amp en mm/s RMS) para la API
    fft_list = [
        {"freq": round(float(f), 2), "amp": round(float(v), 4)}
        for f, v in zip(xf, vel_rms_3d)
    ]

    return main_peak_freq, severity, fft_list


# ==========================================
# 5. BUCLE PRINCIPAL DE ENVÍO
# ==========================================
def main():
    init_adxl345()
    print(f"Iniciando lectura 3D (0-100 Hz, paso ~1.28 s) de '{MOTOR_ID}' hacia {API_URL}...")
    print("Pulsa Ctrl+C para detener.\n")

    try:
        while True:
            temp = read_temperature()
            peak_freq, severity, fft_data = read_vibration_metrics()

            payload = {
                "motor_id": MOTOR_ID,
                "main_peak_frecuency_x": peak_freq,
                "severity_x": severity,
                "temperature": temp,
                "fft_x": fft_data,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

            data_bytes = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                API_URL,
                data=data_bytes,
                headers={"Content-Type": "application/json"},
                method="POST",
            )

            try:
                with urllib.request.urlopen(req, timeout=3) as resp:
                    if resp.status == 201:
                        print(
                            f"OK -> Temp: {temp} °C | Sev 3D: {severity} mm/s | "
                            f"Pico Vel: {peak_freq} Hz | Bins FFT: {len(fft_data)}"
                        )
            except urllib.error.URLError as err:
                print(f"Error de conexión con la API: {err}")

    except KeyboardInterrupt:
        print("\nLectura detenida por el usuario.")
    finally:
        spi.close()


if __name__ == "__main__":
    main()