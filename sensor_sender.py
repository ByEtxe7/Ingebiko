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
spi.max_speed_hz = 1000000
spi.mode = 0b11

REG_POWER_CTL = 0x2D
REG_DATAX0 = 0x32
SPI_READ = 0x80
SPI_MULTI_BYTE = 0x40

# Parámetros de muestreo FFT
# Nota: Con SAMPLE_RATE = 200 y N_SAMPLES = 256, cada bloque tarda ~1.28 s
SAMPLE_RATE = 200
N_SAMPLES = 256
DT = 1.0 / SAMPLE_RATE

# Factor de escala ADXL345 por defecto (±2g, 10-bit -> ~3.9 mg/LSB -> m/s²)
LSB_TO_MS2 = 0.0039 * 9.80665


def init_adxl345():
    spi.xfer2([REG_POWER_CTL, 0x08])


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
# 4. CAPTURA DE VIBRACIÓN, FFT Y SEVERIDAD
# ==========================================
def read_vibration_metrics() -> tuple[float, float, list[dict]]:
    muestras = []
    next_sample_time = time.monotonic()

    while len(muestras) < N_SAMPLES:
        ejes = read_adxl345()
        if ejes:
            # Usamos el eje Z (cambia a 'x' si montaste el sensor en el eje X)
            x, y, z = ejes
            muestras.append(z * LSB_TO_MS2)

        next_sample_time += DT
        sleep_time = next_sample_time - time.monotonic()
        if sleep_time > 0:
            time.sleep(sleep_time)

    arr = np.array(muestras, dtype=float)
    arr = arr - np.mean(arr)  # Quitar componente DC (gravedad)

    # Ventana Hanning y FFT
    ventana = np.hanning(N_SAMPLES)
    yf = np.fft.rfft(arr * ventana)
    xf = np.fft.rfftfreq(N_SAMPLES, DT)
    # Compensación de amplitud de ventana Hanning (* 2)
    amplitudes = (4.0 / N_SAMPLES) * np.abs(yf)

    # Ignoramos el bin 0 Hz para buscar el pico principal real
    idx_pico = int(np.argmax(amplitudes[1:]) + 1)
    main_peak_freq = round(float(xf[idx_pico]), 2)

    # Severidad de vibración (velocidad RMS en mm/s integrada desde FFT, banda >= 10 Hz)
    vel_sq_sum = 0.0
    fft_list = []
    for f, a in zip(xf, amplitudes):
        f_val = round(float(f), 2)
        a_val = round(float(a), 4)
        fft_list.append({"freq": f_val, "amp": a_val})

        if f >= 10.0:
            # v_pico = a_pico / (2 * pi * f); v_rms = v_pico / sqrt(2) -> en mm/s (* 1000)
            v_rms_mms = (a / (2.0 * math.pi * f * math.sqrt(2.0))) * 1000.0
            vel_sq_sum += v_rms_mms ** 2

    severity = round(math.sqrt(vel_sq_sum), 3)
    return main_peak_freq, severity, fft_list


# ==========================================
# 5. BUCLE PRINCIPAL DE ENVÍO
# ==========================================
def main():
    init_adxl345()
    print(f"Iniciando lectura real de '{MOTOR_ID}' hacia {API_URL}...")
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
                            f"OK -> Temp: {temp} °C | Sev: {severity} mm/s | "
                            f"Pico: {peak_freq} Hz | Bins FFT: {len(fft_data)}"
                        )
            except urllib.error.URLError as err:
                print(f"Error de conexión con la API: {err}")

    except KeyboardInterrupt:
        print("\nLectura detenida por el usuario.")
    finally:
        spi.close()


if __name__ == "__main__":
    main()