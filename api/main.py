import os
from datetime import datetime, timezone
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from influxdb_client import InfluxDBClient, Point, WritePrecision
from influxdb_client.client.write_api import SYNCHRONOUS
from pydantic import BaseModel, Field

INFLUXDB_URL = os.getenv("INFLUXDB_URL", "http://influxdb2:8086")
INFLUXDB_TOKEN = os.getenv("INFLUXDB_TOKEN", "ideko-super-secret-token-2026")
INFLUXDB_ORG = os.getenv("INFLUXDB_ORG", "ideko-ehu")
INFLUXDB_BUCKET = os.getenv("INFLUXDB_BUCKET", "motor_monitoring")

app = FastAPI(title="IDEKO Motor Monitoring API", version="1.0.0")

client = InfluxDBClient(url=INFLUXDB_URL, token=INFLUXDB_TOKEN, org=INFLUXDB_ORG)
write_api = client.write_api(write_options=SYNCHRONOUS)
query_api = client.query_api()


class FFTPoint(BaseModel):
    freq: float = Field(..., ge=0.0, description="Frequency bin (Hz)")
    amp: float = Field(..., ge=0.0, description="Amplitude at frequency bin")


class MotorIndicator(BaseModel):
    motor_id: str = Field(default="motor_01", min_length=1, max_length=50)
    main_peak_frecuency_x: float = Field(..., ge=0.0, description="Main peak frequency X (Hz)")
    severity_x: float = Field(..., ge=0.0, description="Calculated FFT vibration severity X")
    temperature: float = Field(..., ge=-40.0, le=200.0, description="Motor temperature (°C)")
    fft_x: list[FFTPoint] = Field(default_factory=list, description="FFT spectrum points (freq, amp)")
    timestamp: Optional[datetime] = Field(default=None, description="ISO 8601 time mark")


@app.get("/health")
def health_check():
    return {"status": "ok", "influxdb_connected": client.ping()}


@app.post("/api/v1/measurements", status_code=201)
def ingest_measurement(data: MotorIndicator):
    ts = data.timestamp or datetime.now(timezone.utc)
    try:
        points = [
            Point("Ideko")
            .tag("Motorra", data.motor_id)
            .field("main_peak_frecuency_x", float(data.main_peak_frecuency_x))
            .field("severity_x", float(data.severity_x))
            .field("temperature", float(data.temperature))
            .time(ts, WritePrecision.MS)
        ]

        for bin_fft in data.fft_x:
            points.append(
                Point("Ideko_fft_x")
                .tag("Motorra", data.motor_id)
                .tag("freq_hz", f"{bin_fft.freq:.2f}")
                .field("amp", float(bin_fft.amp))
                .time(ts, WritePrecision.MS)
            )

        write_api.write(bucket=INFLUXDB_BUCKET, org=INFLUXDB_ORG, record=points)
        return {
            "status": "stored",
            "timestamp": ts.isoformat(),
            "fft_bins_stored": len(data.fft_x),
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"InfluxDB write error: {exc}")


@app.get("/api/v1/measurements")
def read_measurements(minutes: int = Query(default=15, ge=1, le=10080)):
    flux_query = f"""
    from(bucket: "{INFLUXDB_BUCKET}")
      |> range(start: -{minutes}m)
      |> filter(fn: (r) => r._measurement == "Ideko")
      |> pivot(rowKey:["_time"], columnKey: ["_field"], valueColumn: "_value")
      |> sort(columns: ["_time"], desc: true)
    """
    try:
        tables = query_api.query(flux_query, org=INFLUXDB_ORG)
        results = []
        for table in tables:
            for record in table.records:
                results.append({
                    "time_mark": record.get_time().isoformat(),
                    "motor_id": record.values.get("Motorra"),
                    "main_peak_frecuency_x": record.values.get("main_peak_frecuency_x"),
                    "severity_x": record.values.get("severity_x"),
                    "temperature": record.values.get("temperature"),
                })
        return {"count": len(results), "data": results}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"InfluxDB query error: {exc}")