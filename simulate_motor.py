import json
import math
import random
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

# Cambia "localhost" por la IP de tu Raspberry Pi si ejecutas el script desde el PC
# y los contenedores están corriendo en la Raspberry (ej. "http://192.168.1.50:8000/api/v1/measurements")
API_URL = "http://localhost:8000/api/v1/measurements"
MOTOR_ID = "motor_01"


def generate_telemetry(step: int) -> dict:
    # 1. Temperatura: sube progresivamente desde 25 °C hasta estabilizarse cerca de 52 °C
    base_temp = 25.0 + 27.0 * (1.0 - math.exp(-step / 45.0))
    temperature = round(base_temp + random.uniform(-0.25, 0.25), 2)

    # 2. Simulación de anomalía cada 25 segundos (durante 5 segundos)
    is_anomaly = 20 <= (step % 25) <= 24

    if is_anomaly:
        # Pico de vibración por desbalanceo o resonancia
        peak_freq = round(50.0 + random.uniform(8.0, 14.0), 2)
        peak_amp = round(random.uniform(0.85, 1.35), 3)
        vibration_severity = round(random.uniform(3.8, 5.2), 3)
    else:
        # Funcionamiento normal (~50 Hz = 3000 RPM)
        peak_freq = round(50.0 + math.sin(step * 0.2) * 0.6 + random.uniform(-0.2, 0.2), 2)
        peak_amp = round(0.28 + random.uniform(-0.04, 0.05), 3)
        vibration_severity = round(1.25 + (temperature - 25.0) * 0.015 + random.uniform(-0.08, 0.08), 3)

    return {
        "motor_id": MOTOR_ID,
        "temperature": temperature,
        "vibration_severity": vibration_severity,
        "peak_freq": peak_freq,
        "peak_amp": peak_amp,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def main():
    print(f"Iniciando simulación de '{MOTOR_ID}' hacia {API_URL} (1 Hz)...")
    print("Pulsa Ctrl+C para detener.\n")
    step = 0

    try:
        while True:
            start_time = time.monotonic()
            payload = generate_telemetry(step)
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
                            f"[{step:03d}s] OK -> Temp: {payload['temperature']} °C | "
                            f"Sev: {payload['vibration_severity']} | "
                            f"Freq: {payload['peak_freq']} Hz | Amp: {payload['peak_amp']}"
                        )
            except urllib.error.URLError as err:
                print(f"[{step:03d}s] Error de conexión con la API: {err}")

            step += 1
            # Mantiene exactamente 1 segundo por ciclo compensando el tiempo de envío
            elapsed = time.monotonic() - start_time
            time.sleep(max(0.0, 1.0 - elapsed))

    except KeyboardInterrupt:
        print("\nSimulación detenida por el usuario.")


if __name__ == "__main__":
    main()