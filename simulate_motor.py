import json
import math
import os
import random
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

# Usa la variable de entorno si corre en Docker (http://api:8000/api/v1/measurements)
# o localhost si lo ejecutas directamente en la Raspberry Pi
API_URL = os.getenv("API_URL", "http://localhost:8000/api/v1/measurements")
MOTOR_ID = "motor_01"


def generate_telemetry(step: int) -> dict:
    # 1. Temperatura: sube progresivamente desde 25 °C hasta estabilizarse cerca de 52 °C
    base_temp = 25.0 + 27.0 * (1.0 - math.exp(-step / 45.0))
    temperature = round(base_temp + random.uniform(-0.25, 0.25), 2)

    # 2. Simulación de anomalía cada 25 segundos (durante 5 segundos)
    is_anomaly = 20 <= (step % 25) <= 24

    if is_anomaly:
        peak_freq = round(50.0 + random.uniform(8.0, 14.0), 2)
        peak_amp = round(random.uniform(0.85, 1.35), 3)
        severity_x = round(random.uniform(3.8, 5.2), 3)
    else:
        peak_freq = round(50.0 + math.sin(step * 0.2) * 0.6 + random.uniform(-0.2, 0.2), 2)
        peak_amp = round(0.28 + random.uniform(-0.04, 0.05), 3)
        severity_x = round(1.25 + (temperature - 25.0) * 0.015 + random.uniform(-0.08, 0.08), 3)

    # AJUSTA ESTAS CLAVES según lo que te muestre /docs o openapi.json
    return {
        "motor_id": MOTOR_ID,
        "temperature": temperature,
        "severity_x": severity_x,
        "main_peak_frecuency_x": peak_freq,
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
                    if resp.status in (200, 201):
                        print(
                            f"[{step:03d}s] OK ({resp.status}) -> Temp: {payload['temperature']} °C | "
                            f"Sev_x: {payload['severity_x']} | Freq: {payload['main_peak_frecuency_x']} Hz"
                        )
            except urllib.error.HTTPError as err:
                detalle = err.read().decode("utf-8", errors="replace")
                print(f"[{step:03d}s] Error HTTP {err.code} en la API: {detalle}")
            except urllib.error.URLError as err:
                print(f"[{step:03d}s] Error de red con la API: {err}")

            step += 1
            elapsed = time.monotonic() - start_time
            time.sleep(max(0.0, 1.0 - elapsed))

    except KeyboardInterrupt:
        print("\nSimulación detenida por el usuario.")


if __name__ == "__main__":
    main()