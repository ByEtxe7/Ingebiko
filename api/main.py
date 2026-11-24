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


class MotorIndicator(BaseModel):
    motor_id: str = Field(default="motor_01", min_length=1, max_length=50)
    temperature: float = Field(..., ge=-40.0, le=200.0, description="Motor temperature (°C)")
    vibration_severity: float = Field(..., ge=0.0, description="Calculated FFT vibration severity")
    peak_freq: float = Field(..., ge=0.0, le=500.0, description="Main peak frequency (Hz)")
    peak_amp: float = Field(..., ge=0.0, description="Main peak amplitude")
    timestamp: Optional[datetime] = Field(default=None, description="ISO 8601 time mark")


@app.get("/health")
def health_check():
    return {"status": "ok", "influxdb_connected": client.ping()}


@app.post("/api/v1/measurements", status_code=201)
def ingest_measurement(data: MotorIndicator):
    ts = data.timestamp or datetime.now(timezone.utc)
    try:
        point = (
            Point("motor_status")
            .tag("motor_id", data.motor_id)
            .field("temperature", float(data.temperature))
            .field("vibration_severity", float(data.vibration_severity))
            .field("peak_freq", float(data.peak_freq))
            .field("peak_amp", float(data.peak_amp))
            .time(ts, WritePrecision.MS)
        )
        write_api.write(bucket=INFLUXDB_BUCKET, org=INFLUXDB_ORG, record=point)
        return {"status": "stored", "timestamp": ts.isoformat()}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"InfluxDB write error: {exc}")


@app.get("/api/v1/measurements")
def read_measurements(minutes: int = Query(default=15, ge=1, le=10080)):
    flux_query = f"""
    from(bucket: "{INFLUXDB_BUCKET}")
      |> range(start: -{minutes}m)
      |> filter(fn: (r) => r._measurement == "motor_status")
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
                    "motor_id": record.values.get("motor_id"),
                    "temperature": record.values.get("temperature"),
                    "vibration_severity": record.values.get("vibration_severity"),
                    "peak_freq": record.values.get("peak_freq"),
                    "peak_amp": record.values.get("peak_amp"),
                })
        return {"count": len(results), "data": results}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"InfluxDB query error: {exc}")